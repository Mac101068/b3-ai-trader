#!/usr/bin/env python3
"""Scalper Renko interno: posicao de giro independente da entrada principal.

Constroi tijolos Renko a partir dos ticks da telemetria. Quando fecha um
tijolo novo (COMPRA ou VENDA), abre um "giro" com blocos de ordens limitadas
espacados a cada N pontos (padrao 10). Cada bloco tem alvo de M pontos
(padrao 5) e stop de K pontos (padrao 20).

O giro nao interfere na ordem de entrada do executor: tem estado proprio no
Redis (``b3:executor:giro``) e, no MT5, usa um magic proprio (o EA fecha o
giro com ``GIRO_ZERAR`` e o ``ZERAR`` principal nao o toca).

Variaveis de ambiente:
    EXECUTOR_GIRO_ATIVO         padrao 1 (0 desliga)
    EXECUTOR_GIRO_BRICK_PONTOS  padrao 10 (tamanho do tijolo Renko)
    EXECUTOR_GIRO_ESPACO_PONTOS padrao 10 (distancia entre blocos)
    EXECUTOR_GIRO_ALVO_PONTOS   padrao 20 (alvo de cada bloco)
    EXECUTOR_GIRO_STOP_PONTOS   padrao 5  (stop de cada bloco)
    EXECUTOR_GIRO_BLOCOS        padrao 1  (quantidade de ordens limitadas)
    EXECUTOR_GIRO_TIMEOUT_S     padrao 300 (cancela/fecha o giro parado)
    EXECUTOR_GIRO_COOLDOWN_S    padrao 90 (espera entre giros do ativo)
    EXECUTOR_GIRO_LOTE          padrao = EXECUTOR_LOTE_MT5 (1.0)
"""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

try:
    from ativos_comum import CONTRATO_UNIDADES, POINTS_POR_ATIVO
    from seguranca_usd import calcular_seguranca_usd
except ImportError:  # executado como modulo (python -m core_engine...)
    from core_engine.ativos_comum import CONTRATO_UNIDADES, POINTS_POR_ATIVO
    from core_engine.seguranca_usd import calcular_seguranca_usd


def _resolver_env_file() -> Optional[str]:
    for i, arg in enumerate(sys.argv[1:], start=1):
        if arg == "--env-file" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if arg.startswith("--env-file="):
            return arg.split("=", 1)[1]
    return os.getenv("B3_ENV_FILE") or None


_ENV_FILE = _resolver_env_file()
load_dotenv(_ENV_FILE, override=bool(_ENV_FILE)) if _ENV_FILE else load_dotenv()



def _env_float(nome: str, padrao: float, minimo: float = 0.0) -> float:
    try:
        valor = float(os.getenv(nome, str(padrao)))
    except (TypeError, ValueError):
        return float(padrao)
    return valor if valor >= minimo else float(padrao)


def _float(valor: Any) -> float:
    try:
        return float(valor or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _iso(ts: Optional[float] = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).isoformat()


def _no_ponto(valor: float, ponto: float) -> float:
    if ponto <= 0:
        return round(valor, 8)
    return round(round(valor / ponto) * ponto, 8)


class GiroRenko:
    """Estado e regras do scalper Renko (posicao de giro)."""

    ativo = os.getenv("EXECUTOR_GIRO_ATIVO", "1").strip().lower() not in {
        "0", "false", "nao", "no", "off",
    }
    modo = os.getenv("EXECUTOR_GIRO_MODO", "blocos").strip().lower()
    # Filtro MACD do Giro: compra so com histograma > 0, venda so com histograma < 0.
    filtro_macd = os.getenv("EXECUTOR_GIRO_MACD_FILTRO", "1").strip().lower() not in {
        "0", "false", "nao", "no", "off",
    }
    brick_pontos = _env_float("EXECUTOR_GIRO_BRICK_PONTOS", 10.0, 0.1)
    espaco_pontos = _env_float("EXECUTOR_GIRO_ESPACO_PONTOS", 10.0, 0.1)
    alvo_pontos = _env_float("EXECUTOR_GIRO_ALVO_PONTOS", 20.0, 0.1)
    stop_pontos = _env_float("EXECUTOR_GIRO_STOP_PONTOS", 5.0, 0.1)
    blocos = max(1, int(_env_float("EXECUTOR_GIRO_BLOCOS", 1.0, 1.0)))
    timeout_s = _env_float("EXECUTOR_GIRO_TIMEOUT_S", 300.0, 1.0)
    cooldown_s = _env_float("EXECUTOR_GIRO_COOLDOWN_S", 90.0, 0.0)
    # Parametros especificos do modo hedge_b3 (unidades de preco reais: WIN=50pts, WDO=2pts, Forex/Ouro)
    # Lista opcional de ativos permitidos no giro (vazio = todos os ativos da telemetria)
    ativos_permitidos = {
        a.strip().upper()
        for a in os.getenv("EXECUTOR_GIRO_ATIVOS", "").split(",")
        if a.strip()
    }
    # Bloqueia abertura de novas pernas no Giro quando tendencia_macro esta NEUTRO (lateralidade)
    hedge_bloquear_neutro = os.getenv("EXECUTOR_GIRO_BLOQUEAR_NEUTRO", "1").strip().lower() not in {
        "0", "false", "nao", "no", "off",
    }
    # Limite de contratos abertos por lado (ex.: 5 compras + 5 vendas) e espacamento minimo entre pernas (2x brick)
    hedge_max_por_lado = max(1, int(_env_float("EXECUTOR_GIRO_HEDGE_MAX_LADO", 5.0, 1.0)))
    hedge_espaco_bricks = _env_float("EXECUTOR_GIRO_HEDGE_ESPACO_BRICKS", 2.0, 1.0)
    hedge_stop_bricks = _env_float("EXECUTOR_GIRO_HEDGE_STOP_BRICKS", 3.0, 0.0)
    hedge_brick_win = _env_float("EXECUTOR_GIRO_HEDGE_BRICK_WIN", 75.0, 5.0)
    hedge_gain_win = _env_float("EXECUTOR_GIRO_HEDGE_GAIN_WIN", 75.0, 5.0)
    hedge_tol_win = _env_float("EXECUTOR_GIRO_HEDGE_TOL_WIN", 5.0, 0.0)
    hedge_brick_wdo = _env_float("EXECUTOR_GIRO_HEDGE_BRICK_WDO", 10.0, 0.5)
    hedge_gain_wdo = _env_float("EXECUTOR_GIRO_HEDGE_GAIN_WDO", 10.0, 0.5)
    hedge_tol_wdo = _env_float("EXECUTOR_GIRO_HEDGE_TOL_WDO", 0.5, 0.0)
    # Protecao de cauda: stop de ciclo de emergencia por ativo (em BRL na B3, USD no Forex; 0 desliga)
    hedge_stop_emerg_wdo = _env_float("EXECUTOR_GIRO_STOP_EMERG_WDO", 400.0, 0.0)
    hedge_stop_emerg_win = _env_float("EXECUTOR_GIRO_STOP_EMERG_WIN", 500.0, 0.0)
    hedge_stop_emerg_usd = _env_float("EXECUTOR_GIRO_STOP_EMERG_USD", 120.0, 0.0)
    hedge_stop_emerg_cooldown_s = _env_float("EXECUTOR_GIRO_STOP_EMERG_COOLDOWN_S", 120.0, 0.0)
    # Forex e Ouro: blocos calibrados na faixa 15R-20R (4.8-6.3 bps) e maos equalizadas (~$5/TP)
    # tol negativo exige lucro bruto minimo para cobrir comissao antes de zerar/rolar no 0x0
    hedge_brick_xau = _env_float("EXECUTOR_GIRO_HEDGE_BRICK_XAU", 3.5, 0.5)
    hedge_tol_xau = _env_float("EXECUTOR_GIRO_HEDGE_TOL_XAU", -0.15, -10.0)
    hedge_brick_gbp = _env_float("EXECUTOR_GIRO_HEDGE_BRICK_GBP", 0.0008, 0.0001)
    hedge_brick_aud = _env_float("EXECUTOR_GIRO_HEDGE_BRICK_AUD", 0.0004, 0.0001)
    hedge_brick_jpy = _env_float("EXECUTOR_GIRO_HEDGE_BRICK_JPY", 0.090, 0.01)
    hedge_brick_fx = _env_float("EXECUTOR_GIRO_HEDGE_BRICK_FX", 0.0006, 0.0001)
    hedge_tol_fx = _env_float("EXECUTOR_GIRO_HEDGE_TOL_FX", -0.00010, -0.01)
    hedge_brick_por_ativo = {
        ativo: _env_float(f"EXECUTOR_GIRO_HEDGE_BRICK_{ativo}", 0.0, 0.0)
        for ativo in [
            "XAUUSD", "GBPUSD", "AUDUSD", "AUDCAD", "USDCAD", "USDCHF", "USDJPY", "EURUSD",
            "USTEC", "US500", "HK50", "BTCUSD",
        ]
    }
    hedge_espaco_por_ativo = {
        ativo: _env_float(f"EXECUTOR_GIRO_HEDGE_ESPACO_BRICKS_{ativo}", 0.0, 0.0)
        for ativo in [
            "XAUUSD", "GBPUSD", "AUDUSD", "AUDCAD", "USDCAD", "USDCHF", "USDJPY", "EURUSD",
            "USTEC", "US500", "HK50", "BTCUSD", "WING27", "WDOF27",
        ]
    }
    hedge_max_lado_por_ativo = {
        ativo: int(_env_float(f"EXECUTOR_GIRO_HEDGE_MAX_LADO_{ativo}", 0.0, 0.0))
        for ativo in [
            "XAUUSD", "GBPUSD", "AUDUSD", "AUDCAD", "USDCAD", "USDCHF", "USDJPY", "EURUSD",
            "USTEC", "US500", "HK50", "BTCUSD", "WING27", "WDOF27",
        ]
    }
    # Overrides individuais de alvo (TP), modo Straddle (abre COMPRA+VENDA por bloco),
    # zeragem 0x0 de ciclo, tolerancia de 0x0 e stop de emergencia por ativo.
    hedge_gain_por_ativo = {
        ativo: _env_float(f"EXECUTOR_GIRO_HEDGE_GAIN_{ativo}", 0.0, 0.0)
        for ativo in [
            "XAUUSD", "GBPUSD", "AUDUSD", "AUDCAD", "USDCAD", "USDCHF", "USDJPY", "EURUSD",
            "USTEC", "US500", "HK50", "BTCUSD", "WING27", "WDOF27",
        ]
    }
    hedge_straddle_por_ativo = {
        ativo: os.getenv(f"EXECUTOR_GIRO_HEDGE_STRADDLE_{ativo}", "").strip().lower() in {
            "1", "true", "sim", "yes", "on",
        }
        for ativo in [
            "XAUUSD", "GBPUSD", "AUDUSD", "AUDCAD", "USDCAD", "USDCHF", "USDJPY", "EURUSD",
            "USTEC", "US500", "HK50", "BTCUSD", "WING27", "WDOF27",
        ]
        if os.getenv(f"EXECUTOR_GIRO_HEDGE_STRADDLE_{ativo}", "").strip() != ""
    }
    hedge_zerar_0x0_por_ativo = {
        ativo: os.getenv(f"EXECUTOR_GIRO_HEDGE_ZERAR_0X0_{ativo}", "").strip().lower() not in {
            "0", "false", "nao", "no", "off",
        }
        for ativo in [
            "XAUUSD", "GBPUSD", "AUDUSD", "AUDCAD", "USDCAD", "USDCHF", "USDJPY", "EURUSD",
            "USTEC", "US500", "HK50", "BTCUSD", "WING27", "WDOF27",
        ]
        if os.getenv(f"EXECUTOR_GIRO_HEDGE_ZERAR_0X0_{ativo}", "").strip() != ""
    }
    hedge_tol_zero_por_ativo = {
        ativo: _env_float(f"EXECUTOR_GIRO_HEDGE_TOL_ZERO_{ativo}", 0.0, -1e9)
        for ativo in [
            "XAUUSD", "GBPUSD", "AUDUSD", "AUDCAD", "USDCAD", "USDCHF", "USDJPY", "EURUSD",
            "USTEC", "US500", "HK50", "BTCUSD", "WING27", "WDOF27",
        ]
        if os.getenv(f"EXECUTOR_GIRO_HEDGE_TOL_ZERO_{ativo}", "").strip() != ""
    }
    hedge_stop_emerg_por_ativo = {
        ativo: _env_float(f"EXECUTOR_GIRO_STOP_EMERG_{ativo}", 0.0, 0.0)
        for ativo in [
            "XAUUSD", "GBPUSD", "AUDUSD", "AUDCAD", "USDCAD", "USDCHF", "USDJPY", "EURUSD",
            "USTEC", "US500", "HK50", "BTCUSD", "WING27", "WDOF27",
        ]
        if os.getenv(f"EXECUTOR_GIRO_STOP_EMERG_{ativo}", "").strip() != ""
    }
    # Filtro de exaustao via telemetria: bloqueia compras no topo e vendas no fundo
    hedge_filtro_exaustao = os.getenv("EXECUTOR_GIRO_FILTRO_EXAUSTAO", "1").strip().lower() not in {
        "0", "false", "nao", "no", "off",
    }
    hedge_filtro_exaustao_por_ativo = {
        ativo: os.getenv(f"EXECUTOR_GIRO_FILTRO_EXAUSTAO_{ativo}", "").strip().lower() not in {
            "0", "false", "nao", "no", "off",
        }
        for ativo in [
            "XAUUSD", "GBPUSD", "AUDUSD", "AUDCAD", "USDCAD", "USDCHF", "USDJPY", "EURUSD",
            "USTEC", "US500", "HK50", "BTCUSD", "WING27", "WDOF27",
        ]
        if os.getenv(f"EXECUTOR_GIRO_FILTRO_EXAUSTAO_{ativo}", "").strip() != ""
    }
    hedge_exaustao_ttl_s = _env_float("EXECUTOR_GIRO_EXAUSTAO_TTL_S", 120.0, 10.0)
    hedge_exaustao_margem_bricks = _env_float("EXECUTOR_GIRO_EXAUSTAO_MARGEM_BRICKS", 1.5, 0.25)
    hedge_exaustao_seq_tijolos = max(2, int(_env_float("EXECUTOR_GIRO_EXAUSTAO_SEQ_TIJOLOS", 3.0, 2.0)))
    # Definicao estrutural de topo e fundo: faixa movel dos ultimos N segundos (padrao 20 min)
    hedge_faixa_janela_s = _env_float("EXECUTOR_GIRO_FAIXA_JANELA_S", 1200.0, 120.0)
    hedge_faixa_topo_pct = _env_float("EXECUTOR_GIRO_FAIXA_TOPO_PCT", 0.75, 0.55)
    hedge_faixa_fundo_pct = _env_float("EXECUTOR_GIRO_FAIXA_FUNDO_PCT", 0.25, 0.05)
    lote = _env_float(
        "EXECUTOR_GIRO_LOTE",
        _env_float("EXECUTOR_LOTE_MT5", 1.0, 0.01),
        0.01,
    )
    # Lotes padrao por ativo para equalizar exposicao entre contratos de tamanhos diferentes.
    # Cada ativo pode ter seu proprio lote via env EXECUTOR_GIRO_LOTE_<ATIVO>.
    # Se nao definido, usa-se padrao: XAUUSD=0.01, Forex=0.1, indices/BTC=0.01 ou 1.0.
    lote_por_ativo = {
        ativo: float(os.getenv(
            f"EXECUTOR_GIRO_LOTE_{ativo}",
            os.getenv(f"EXECUTOR_LOTE_{ativo}", "0.01" if ativo == "XAUUSD" else ("0.1" if ativo in ["USDJPY","AUDJPY","CADJPY","NZDJPY","SGDJPY","EURUSD","GBPUSD","AUDUSD","USDCHF","AUDCAD","USDCAD"] else ("0.01" if ativo == "BTCUSD" else "1.0")))
        ))
        for ativo in [
            "USTEC", "US500", "HK50", "BTCUSD", "USDJPY", "AUDJPY", "CADJPY",
            "NZDJPY", "SGDJPY", "EURUSD", "GBPUSD", "XAUUSD", "USDBRL",
            "AUDUSD", "USDCHF", "AUDCAD", "USDCAD",
        ]
    }

    def __init__(self) -> None:
        self.ativos: Dict[str, Dict[str, Any]] = {}
        self.stats: Dict[str, Any] = self._novo_stats()
        self.blocos_custom: Dict[str, float] = {}
        self.hedge_espaco_dinamico: Dict[str, float] = {}
        self._ultimo_publish_flut: Dict[str, Tuple[float, float]] = {}
        # Janela movel de topo/fundo por ativo: lista de [bucket_ts, high, low] a cada 5s
        self._faixas: Dict[str, List[List[float]]] = {}
        # Timestamp da ultima alteracao de posicoes abertas no Giro (evita briga com ordens em transito)
        self._ultimo_evento_ts: Dict[str, float] = {}
        # Data do pregao (YYYY-MM-DD em America/Sao_Paulo) para virada diaria automatica
        self.data_pregao: str = ""

    def semear_faixa(self, ativo: str, velas1m: List[Dict[str, Any]], agora: Optional[float] = None) -> int:
        """Semeia a faixa movel de topo/fundo (20m) a partir das velas M1 do Redis."""
        sym = (ativo or "").strip().upper()
        if not sym or not isinstance(velas1m, list):
            return 0
        if agora is None:
            agora = time.time()
        limite_ts = agora - self.hedge_faixa_janela_s
        amostras: List[List[float]] = []
        for v in velas1m:
            if not isinstance(v, dict):
                continue
            try:
                t = float(v.get("t") or 0.0)
                hi = float(v.get("h") or 0.0)
                lo = float(v.get("l") or 0.0)
            except (TypeError, ValueError):
                continue
            if t >= limite_ts and hi > 0 and lo > 0:
                amostras.append([t, hi, lo])
        if amostras:
            amostras.sort(key=lambda item: item[0])
            self._faixas[sym] = amostras
        return len(amostras)

    def _atualizar_faixa(self, ativo: str, preco: float, agora: float) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        """Atualiza janela movel de topo/fundo e devolve (fundo, topo, pos_0_a_1)."""
        if preco <= 0:
            return None, None, None
        bucket = float(int(agora // 5) * 5)
        lista = self._faixas.setdefault(ativo, [])
        if lista and abs(lista[-1][0] - bucket) < 1e-6:
            if preco > lista[-1][1]:
                lista[-1][1] = preco
            if preco < lista[-1][2]:
                lista[-1][2] = preco
        else:
            lista.append([bucket, preco, preco])
        limite = agora - self.hedge_faixa_janela_s
        while len(lista) > 1 and lista[0][0] < limite:
            lista.pop(0)
        if not lista:
            return None, None, None
        topo = max(x[1] for x in lista)
        fundo = min(x[2] for x in lista)
        amp = topo - fundo
        pos = (preco - fundo) / amp if amp > 1e-9 else 0.5
        return fundo, topo, max(0.0, min(1.0, pos))

    def definir_bloco(self, ativo: str, brick_size: float) -> bool:
        """Define tamanho de bloco Renko customizado (em unidade de preco) para o ativo."""
        sym = (ativo or "").strip().upper()
        try:
            val = float(brick_size)
        except (TypeError, ValueError):
            return False
        if not sym or val <= 0:
            return False
        self.blocos_custom[sym] = val
        estado = self.ativos.get(sym)
        if estado is not None:
            renko = estado.get("renko")
            h = estado.get("hedge")
            if isinstance(h, dict):
                tick = float(h.get("tick") or 0.0)
                novo_val = _no_ponto(val, tick) if tick > 0 else val
                if novo_val > 0:
                    h["brick"] = novo_val
                    gain_env = float(self.hedge_gain_por_ativo.get(sym) or 0.0)
                    h["gain"] = _no_ponto(gain_env, tick) if (gain_env > 0 and tick > 0) else (gain_env if gain_env > 0 else novo_val)
                    if isinstance(renko, dict) and not h.get("abertas") and not h.get("pendente"):
                        renko["preco_base"] = None
            elif isinstance(renko, dict) and not estado.get("giro"):
                renko["preco_base"] = None
        return True

    def definir_espaco_dinamico(self, ativo: str, espaco_bricks: Optional[float]) -> bool:
        """Define override dinamico temporario de espaco_bricks (None/<=0 restaura base)."""
        sym = (ativo or "").strip().upper()
        if not sym:
            return False
        if espaco_bricks is None:
            self.hedge_espaco_dinamico.pop(sym, None)
            return True
        try:
            val = float(espaco_bricks)
        except (TypeError, ValueError):
            return False
        if val <= 0:
            self.hedge_espaco_dinamico.pop(sym, None)
            return True
        self.hedge_espaco_dinamico[sym] = max(1.0, min(4.0, val))
        return True

    @staticmethod
    def _novo_stats() -> Dict[str, Any]:
        return {
            "tijolos": 0,
            "sinais": 0,
            "giros": 0,
            "blocos": 0,
            "acertos": 0,
            "erros": 0,
            "expirados": 0,
            "cancelados": 0,
            "zeragens_zero": 0,
            "stops_emergencia": 0,
            "bloqueios_exaustao": 0,
            "pnl_usd_total": 0.0,
            "pnl_pontos_total": 0.0,
        }

    def _estado(self, ativo: str) -> Dict[str, Any]:
        estado = self.ativos.get(ativo)
        if estado is None:
            estado = {
                "ativo": ativo,
                "preco": 0.0,
                "bid": 0.0,
                "ask": 0.0,
                "ponto": 0.0,
                "renko": {"preco_base": None, "direcao": None, "tijolos": 0},
                "giro": None,
                "ultimo_sinal": None,
                "cooldown_ate": 0.0,
            }
            self.ativos[ativo] = estado
        return estado

    # ------------------------------------------------------------- execucao
    @staticmethod
    def _macd_permite(lado: str, payload: Dict[str, Any]) -> bool:
        """Filtro MACD do histograma: compra so > 0; venda so < 0."""
        hist = payload.get("direcao_macd")
        if hist is None:
            return True
        try:
            v = float(hist)
        except (TypeError, ValueError):
            return True
        if lado == "COMPRA":
            return v > 0.0
        if lado == "VENDA":
            return v < 0.0
        return True

    def _abrir_giro(
        self,
        ativo: str,
        estado: Dict[str, Any],
        lado: str,
        ponto: float,
        bid: float,
        ask: float,
        last: float,
        agora: float,
    ) -> Dict[str, Any]:
        sinal = 1.0 if lado == "COMPRA" else -1.0
        base = (ask if lado == "COMPRA" else bid) or last
        blocos: List[Dict[str, Any]] = []
        for indice in range(self.blocos):
            preco_limit = _no_ponto(base - sinal * indice * self.espaco_pontos * ponto, ponto)
            preco_alvo = _no_ponto(preco_limit + sinal * self.alvo_pontos * ponto, ponto)
            preco_stop = _no_ponto(preco_limit - sinal * self.stop_pontos * ponto, ponto)
            blocos.append(
                {
                    "indice": indice,
                    "preco_limit": preco_limit,
                    "preco_alvo": preco_alvo,
                    "preco_stop": preco_stop,
                    "status": "PENDENTE",
                    "preco_entrada": None,
                    "preco_saida": None,
                    "aberto_em": None,
                    "fechado_em": None,
                    "resultado": None,
                    "pnl_pontos": 0.0,
                    "pnl_usd": 0.0,
                }
            )
        giro = {
            "lado": lado,
            "preco_sinal": round(last, 8),
            "preco_base": round(base, 8),
            "ponto": ponto,
            "criado_em": _iso(agora),
            "criado_ts": agora,
            "blocos": blocos,
        }
        estado["giro"] = giro
        estado["ultimo_sinal"] = {
            "lado": lado,
            "preco": round(last, 8),
            "em": _iso(agora),
            "ts": agora,
        }
        self.stats["sinais"] += 1
        self.stats["giros"] += 1
        return giro

    def _pnl_usd(self, ativo: str, lado: str, entrada: float, saida: float) -> float:
        delta = (saida - entrada) * (1.0 if lado == "COMPRA" else -1.0)
        unidades = CONTRATO_UNIDADES.get(ativo, 1.0)
        lote = self.lote_por_ativo.get(ativo, self.lote)
        return delta * unidades * lote

    def _fechar_bloco(
        self,
        ativo: str,
        lado: str,
        bloco: Dict[str, Any],
        resultado: str,
        preco_saida: float,
        agora: float,
        ponto: float,
    ) -> None:
        entrada = _float(bloco.get("preco_entrada"))
        bloco["status"] = "FECHADO"
        bloco["resultado"] = resultado
        bloco["preco_saida"] = round(preco_saida, 8)
        bloco["fechado_em"] = _iso(agora)
        sinal = 1.0 if lado == "COMPRA" else -1.0
        pontos = (preco_saida - entrada) / ponto * sinal if ponto > 0 and entrada > 0 else 0.0
        pnl = self._pnl_usd(ativo, lado, entrada, preco_saida) if entrada > 0 else 0.0
        bloco["pnl_pontos"] = round(pontos, 2)
        bloco["pnl_usd"] = round(pnl, 2)
        self.stats["pnl_usd_total"] += pnl
        self.stats["pnl_pontos_total"] += pontos
        if resultado == "ACERTO":
            self.stats["acertos"] += 1
        elif resultado == "ERRO":
            self.stats["erros"] += 1
        else:
            self.stats["expirados"] += 1

    def _encerrar_giro(
        self, estado: Dict[str, Any], agora: float
    ) -> None:
        estado["giro"] = None
        estado["cooldown_ate"] = agora + self.cooldown_s

    def _timeout_giro(
        self,
        ativo: str,
        estado: Dict[str, Any],
        giro: Dict[str, Any],
        bid: float,
        ask: float,
        last: float,
        agora: float,
        ponto: float,
    ) -> bool:
        for bloco in giro["blocos"]:
            if bloco["status"] == "PENDENTE":
                bloco["status"] = "CANCELADO"
                bloco["fechado_em"] = _iso(agora)
                self.stats["cancelados"] += 1
            elif bloco["status"] == "ABERTO":
                saida = ((bid if giro["lado"] == "COMPRA" else ask) or last)
                self._fechar_bloco(ativo, giro["lado"], bloco, "EXPIRADO", saida, agora, ponto)
        self._encerrar_giro(estado, agora)
        return True

    # ---------------------------------------------------------------- publico
    def processar(
        self,
        ativo: str,
        payload: Dict[str, Any],
        pausado: bool = False,
        agora: Optional[float] = None,
        seguranca: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, List[str]]:
        """Consome um tick. Devolve (mudou_estado, comandos_para_o_MT5)."""
        ativo = (ativo or "").strip().upper()
        if not ativo:
            return False, []
        if agora is None:
            agora = time.time()
        estado = self._estado(ativo)
        ponto = _float(payload.get("point")) or POINTS_POR_ATIVO.get(ativo, 0.0)
        if ponto <= 0:
            return False, []
        bid = _float(payload.get("bid"))
        ask = _float(payload.get("ask"))
        last = _float(payload.get("last"))
        if last <= 0:
            last = bid or ask
        if last <= 0:
            return False, []
        estado["preco"] = round(last, 8)
        estado["bid"] = round(bid, 8)
        estado["ask"] = round(ask, 8)
        estado["ponto"] = ponto
        if not self.ativo:
            return False, []
        if self.ativos_permitidos and ativo not in self.ativos_permitidos:
            return False, []

        if self.modo == "hedge_b3":
            return self._processar_hedge_b3(ativo, estado, payload, bid, ask, last, pausado, agora, seguranca=seguranca)

        mudou = False
        comandos: List[str] = []

        # ------------------------------------------------ Renko (tijolos)
        renko = estado.setdefault(
            "renko", {"preco_base": None, "direcao": None, "tijolos": 0}
        )
        base = _float(renko.get("preco_base"))
        brick_custom = self.blocos_custom.get(ativo)
        brick = float(brick_custom) if brick_custom and brick_custom > 0 else self.brick_pontos * ponto
        sinais: List[Tuple[str, float]] = []
        if base <= 0:
            renko["preco_base"] = round(last, 8)
            mudou = True
        else:
            for _ in range(50):
                if last >= base + brick - 1e-12:
                    base += brick
                    renko["direcao"] = "COMPRA"
                    renko["tijolos"] = int(renko.get("tijolos") or 0) + 1
                    self.stats["tijolos"] += 1
                    sinais.append(("COMPRA", base))
                    mudou = True
                elif last <= base - brick + 1e-12:
                    base -= brick
                    renko["direcao"] = "VENDA"
                    renko["tijolos"] = int(renko.get("tijolos") or 0) + 1
                    self.stats["tijolos"] += 1
                    sinais.append(("VENDA", base))
                    mudou = True
                else:
                    break
            renko["preco_base"] = round(base, 8)

        # ------------------------------------------------ giro em andamento
        giro = estado.get("giro")
        if giro:
            lado = giro["lado"]
            for bloco in giro["blocos"]:
                if bloco["status"] == "PENDENTE":
                    if lado == "COMPRA":
                        tocou = ask > 0 and ask <= bloco["preco_limit"] + 1e-12
                    else:
                        tocou = bid > 0 and bid >= bloco["preco_limit"] - 1e-12
                    if tocou:
                        bloco["status"] = "ABERTO"
                        bloco["preco_entrada"] = bloco["preco_limit"]
                        bloco["aberto_em"] = _iso(agora)
                        self.stats["blocos"] += 1
                        mudou = True
                if bloco["status"] == "ABERTO":
                    saida_compra = bid or last
                    saida_venda = ask or last
                    if lado == "COMPRA":
                        if saida_compra >= bloco["preco_alvo"]:
                            self._fechar_bloco(
                                ativo, lado, bloco, "ACERTO", bloco["preco_alvo"], agora, ponto
                            )
                            mudou = True
                        elif saida_compra <= bloco["preco_stop"]:
                            self._fechar_bloco(
                                ativo, lado, bloco, "ERRO", bloco["preco_stop"], agora, ponto
                            )
                            mudou = True
                    else:
                        if saida_venda <= bloco["preco_alvo"]:
                            self._fechar_bloco(
                                ativo, lado, bloco, "ACERTO", bloco["preco_alvo"], agora, ponto
                            )
                            mudou = True
                        elif saida_venda >= bloco["preco_stop"]:
                            self._fechar_bloco(
                                ativo, lado, bloco, "ERRO", bloco["preco_stop"], agora, ponto
                            )
                            mudou = True

            # Timeout do giro: cancela pendentes e fecha abertos a mercado.
            if agora - float(giro.get("criado_ts") or agora) >= self.timeout_s:
                self._timeout_giro(ativo, estado, giro, bid, ask, last, agora, ponto)
                comandos.append("GIRO_ZERAR")
                mudou = True
            elif all(b["status"] not in ("PENDENTE", "ABERTO") for b in giro["blocos"]):
                self._encerrar_giro(estado, agora)
                comandos.append("GIRO_ZERAR")
                mudou = True

        # ------------------------------------------------ novo sinal
        giro = estado.get("giro")
        if (
            sinais
            and giro is None
            and not pausado
            and agora >= float(estado.get("cooldown_ate") or 0.0)
            and (not self.filtro_macd or self._macd_permite(sinais[-1][0], payload))
        ):
            lado, _ = sinais[-1]
            novo = self._abrir_giro(ativo, estado, lado, ponto, bid, ask, last, agora)
            acao = "GIRO_COMPRA" if lado == "COMPRA" else "GIRO_VENDA"
            lote_giro = self.lote_por_ativo.get(ativo, self.lote)
            for bloco in novo["blocos"]:
                comandos.append(
                    f"{acao}|{lote_giro:g}|{bloco['preco_limit']:.6f}"
                    f"|{self.alvo_pontos:g}|{self.stop_pontos:g}"
                )
            mudou = True

        return mudou, comandos

    # ------------------------------------------------------- modo hedge_b3
    def _aplicar_overrides_hedge(self, u: str, spec: Dict[str, Any]) -> Dict[str, Any]:
        """Aplica overrides individuais (gain, tol_zero, stop_emerg, straddle, zerar_0x0)."""
        tick = float(spec.get("tick") or 0.01)
        gain_ov = float(self.hedge_gain_por_ativo.get(u) or 0.0)
        if gain_ov > 0.0:
            spec["gain"] = max(tick, _no_ponto(gain_ov, tick))
        if u in self.hedge_tol_zero_por_ativo:
            spec["tol_zero"] = float(self.hedge_tol_zero_por_ativo[u])
        if u in self.hedge_stop_emerg_por_ativo:
            spec["stop_emerg"] = float(self.hedge_stop_emerg_por_ativo[u])
        spec["straddle"] = bool(self.hedge_straddle_por_ativo.get(u, False))
        spec["zerar_0x0"] = bool(self.hedge_zerar_0x0_por_ativo.get(u, True))
        return spec

    def _spec_hedge_b3(self, ativo: str, preco_ref: float = 0.0) -> Dict[str, Any]:
        """Parametros reais por classe (B3: WIN/WDO em BRL; Forex/Ouro em USD)."""
        u = (ativo or "").strip().upper()
        custom = self.blocos_custom.get(u)
        if u.startswith("WDO") or u.startswith("DOL"):
            brick = _no_ponto(custom, 0.5) if custom and custom > 0 else self.hedge_brick_wdo
            gain = brick if custom and custom > 0 else self.hedge_gain_wdo
            return self._aplicar_overrides_hedge(u, {
                "brick": max(0.5, brick),
                "gain": max(0.5, gain),
                "tol_zero": self.hedge_tol_wdo,
                "tick": 0.5,
                "val_ponto": 10.0,
                "moeda": "BRL",
                "stop_emerg": self.hedge_stop_emerg_wdo,
            })
        if u.startswith("WIN") or u.startswith("IND"):
            brick = _no_ponto(custom, 5.0) if custom and custom > 0 else self.hedge_brick_win
            gain = brick if custom and custom > 0 else self.hedge_gain_win
            return self._aplicar_overrides_hedge(u, {
                "brick": max(5.0, brick),
                "gain": max(5.0, gain),
                "tol_zero": self.hedge_tol_win,
                "tick": 5.0,
                "val_ponto": 0.20,
                "moeda": "BRL",
                "stop_emerg": self.hedge_stop_emerg_win,
            })
        if u == "XAUUSD":
            tick = 0.01
            brick = _no_ponto(custom, tick) if custom and custom > 0 else self.hedge_brick_xau
            return self._aplicar_overrides_hedge(u, {
                "brick": max(0.5, brick),
                "gain": max(0.5, brick),
                "tol_zero": self.hedge_tol_xau,
                "tick": tick,
                "val_ponto": 100.0,
                "moeda": "USD",
                "stop_emerg": self.hedge_stop_emerg_usd,
            })
        if u in ("USTEC", "US500", "HK50", "BTCUSD"):
            tick = 0.01
            padrao_idx = self.hedge_brick_por_ativo.get(u) or (
                5.0 if u == "USTEC" else (1.0 if u == "US500" else (750.0 if u == "BTCUSD" else 15.0))
            )
            brick = _no_ponto(custom, tick) if custom and custom > 0 else padrao_idx
            return self._aplicar_overrides_hedge(u, {
                "brick": max(0.5, brick),
                "gain": max(0.5, brick),
                "tol_zero": 0.0,
                "tick": tick,
                "val_ponto": 1.0,
                "moeda": "USD",
                "stop_emerg": self.hedge_stop_emerg_usd,
            })
        if u.endswith("JPY"):
            tick = 0.001
            padrao_jpy = self.hedge_brick_por_ativo.get(u) or self.hedge_brick_jpy
            brick = _no_ponto(custom, tick) if custom and custom > 0 else padrao_jpy
            ref_jpy = preco_ref if (u == "USDJPY" and preco_ref > 0) else _float((self.ativos.get("USDJPY") or {}).get("preco"))
            val_pt = (100000.0 / ref_jpy) if ref_jpy > 0 else (100000.0 / 161.5)
            return self._aplicar_overrides_hedge(u, {
                "brick": max(0.01, brick),
                "gain": max(0.01, brick),
                "tol_zero": -0.012,
                "tick": tick,
                "val_ponto": round(val_pt, 4),
                "moeda": "USD",
                "stop_emerg": self.hedge_stop_emerg_usd,
            })
        # Pares Forex 5 digitos (GBPUSD, AUDUSD, EURUSD, USDCAD, USDCHF, AUDCAD...)
        tick = POINTS_POR_ATIVO.get(u, 0.00001)
        padrao_fx = (
            self.hedge_brick_por_ativo.get(u)
            or (
                self.hedge_brick_gbp if u == "GBPUSD"
                else (self.hedge_brick_aud if u == "AUDUSD" else self.hedge_brick_fx)
            )
        )
        brick = _no_ponto(custom, tick) if custom and custom > 0 else padrao_fx
        if u.endswith("USD"):
            val_pt = 100000.0
        elif u.startswith("USD") and preco_ref > 0:
            val_pt = 100000.0 / preco_ref
        elif u.endswith("CAD"):
            ref_cad = _float((self.ativos.get("USDCAD") or {}).get("preco")) or 1.444
            val_pt = 100000.0 / ref_cad
        elif u.endswith("CHF"):
            ref_chf = _float((self.ativos.get("USDCHF") or {}).get("preco")) or 0.867
            val_pt = 100000.0 / ref_chf
        else:
            val_pt = 100000.0
        tol_fx = -0.00012 if u.endswith("CAD") else (-0.00008 if u.endswith("CHF") else self.hedge_tol_fx)
        return self._aplicar_overrides_hedge(u, {
            "brick": max(tick * 10.0, brick),
            "gain": max(tick * 10.0, brick),
            "tol_zero": tol_fx,
            "tick": tick,
            "val_ponto": round(val_pt, 4),
            "moeda": "USD",
            "stop_emerg": self.hedge_stop_emerg_usd,
        })

    def _garantir_hedge(self, ativo: str, estado: Dict[str, Any]) -> Dict[str, Any]:
        spec = self._spec_hedge_b3(ativo, _float(estado.get("preco")))
        h = estado.get("hedge")
        max_lado_ef = self.hedge_max_lado_por_ativo.get(ativo) or self.hedge_max_por_lado
        if not isinstance(h, dict):
            h = {
                "modo": "hedge_b3",
                "brick": spec["brick"],
                "gain": spec["gain"],
                "tol_zero": spec["tol_zero"],
                "tick": spec["tick"],
                "val_ponto": spec["val_ponto"],
                "moeda": spec["moeda"],
                "stop_emerg": spec["stop_emerg"],
                "straddle": bool(spec.get("straddle", False)),
                "zerar_0x0": bool(spec.get("zerar_0x0", True)),
                "cooldown_emerg_ate": 0.0,
                "max_por_lado": max_lado_ef,
                "abertas": [],
                "pendente": None,
                "realizado_ciclo_pts": 0.0,
                "flutuante_pts": 0.0,
                "flutuante_brl": 0.0,
                "pnl_ciclo_pts": 0.0,
                "pnl_ciclo_brl": 0.0,
                "qtd_compra": 0,
                "pm_compra": None,
                "pnl_compra_brl": 0.0,
                "qtd_venda": 0,
                "pm_venda": None,
                "pnl_venda_brl": 0.0,
                "zona_topo": None,
                "zona_fundo": None,
                "faixa_topo": None,
                "faixa_fundo": None,
                "pos_faixa_pct": None,
                "bloqueios_exaustao_compra": 0,
                "bloqueios_exaustao_venda": 0,
                "houve_hedge": False,
                "tps": 0,
                "zeragens_zero": 0,
                "stops_emergencia": 0,
                "pnl_total_pts": 0.0,
                "pnl_total_brl": 0.0,
                "ultimo_evento": None,
                "seq": 0,
                "seg_peak_usd": 0.0,
                "seg_floor_usd": 0.0,
                "seg_motivo": None,
                "segurancas_usd": 0,
            }
            estado["hedge"] = h
        else:
            # Sincroniza limite vigente, stop de emergencia e moeda ao recarregar estado persistido do Redis.
            h["max_por_lado"] = max_lado_ef
            h["moeda"] = spec["moeda"]
            h["val_ponto"] = spec["val_ponto"]
            h["stop_emerg"] = spec["stop_emerg"]
            h["tol_zero"] = spec["tol_zero"]
            h["straddle"] = bool(spec.get("straddle", False))
            h["zerar_0x0"] = bool(spec.get("zerar_0x0", True))
            # Pernas ja abertas preservam seu proprio preco_alvo; brick/gain novos passam a valer para novos tijolos/pernas.
            h["brick"] = spec["brick"]
            h["gain"] = spec["gain"]
            h.setdefault("cooldown_emerg_ate", 0.0)
            h.setdefault("flutuante_brl", 0.0)
            h.setdefault("stops_emergencia", 0)
            h.setdefault("zona_topo", None)
            h.setdefault("zona_fundo", None)
            h.setdefault("bloqueios_exaustao_compra", 0)
            h.setdefault("bloqueios_exaustao_venda", 0)
            h.setdefault("seg_peak_usd", 0.0)
            h.setdefault("seg_floor_usd", 0.0)
            h.setdefault("seg_motivo", None)
            h.setdefault("segurancas_usd", 0)
        return h

    def _zerar_ciclo_hedge(
        self,
        ativo: str,
        estado: Dict[str, Any],
        h: Dict[str, Any],
        bid: float,
        ask: float,
        last: float,
        agora: float,
        motivo: str,
    ) -> None:
        lote = self.lote_por_ativo.get(ativo, self.lote)
        val_pt = float(h.get("val_ponto") or 1.0)
        tick = float(h.get("tick") or 1.0)
        prec_pts = 5 if tick < 0.01 else 2
        fl_pts = 0.0
        for p in h["abertas"]:
            saida = (bid if p["lado"] == "COMPRA" else ask) or last
            s = 1.0 if p["lado"] == "COMPRA" else -1.0
            fl_pts += (saida - float(p["preco_entrada"])) * s
        fl_brl = fl_pts * val_pt * lote
        h["pnl_total_pts"] = round(float(h.get("pnl_total_pts") or 0.0) + fl_pts, prec_pts)
        h["pnl_total_brl"] = round(float(h.get("pnl_total_brl") or 0.0) + fl_brl, 2)
        self.stats["pnl_pontos_total"] = round(float(self.stats["pnl_pontos_total"]) + fl_pts, prec_pts)
        self.stats["pnl_usd_total"] = round(float(self.stats["pnl_usd_total"]) + fl_brl, 2)
        if motivo == "ZERO_CICLO":
            h["zeragens_zero"] = int(h.get("zeragens_zero") or 0) + 1
            self.stats["zeragens_zero"] = int(self.stats.get("zeragens_zero") or 0) + 1
        elif motivo == "STOP_EMERGENCIA":
            h["stops_emergencia"] = int(h.get("stops_emergencia") or 0) + 1
            self.stats["stops_emergencia"] = int(self.stats.get("stops_emergencia") or 0) + 1
            h["cooldown_emerg_ate"] = agora + self.hedge_stop_emerg_cooldown_s
        elif motivo == "SEGURANCA_USD":
            h["segurancas_usd"] = int(h.get("segurancas_usd") or 0) + 1
            self.stats["segurancas_usd"] = int(self.stats.get("segurancas_usd") or 0) + 1
        else:
            self.stats["expirados"] = int(self.stats.get("expirados") or 0) + len(h["abertas"])
        h["abertas"] = []
        h["pendente"] = None
        h["realizado_ciclo_pts"] = 0.0
        h["flutuante_pts"] = 0.0
        h["flutuante_brl"] = 0.0
        h["pnl_ciclo_pts"] = 0.0
        h["pnl_ciclo_brl"] = 0.0
        h["seg_peak_usd"] = 0.0
        h["seg_floor_usd"] = 0.0
        h["seg_motivo"] = None
        h["qtd_compra"] = 0
        h["pm_compra"] = None
        h["pnl_compra_brl"] = 0.0
        h["qtd_venda"] = 0
        h["pm_venda"] = None
        h["pnl_venda_brl"] = 0.0
        h["houve_hedge"] = False
        h["ultimo_evento"] = {
            "tipo": motivo,
            "preco": round(last, 4),
            "fl_pts": round(fl_pts, 2),
            "em": _iso(agora),
        }
        self._ultimo_evento_ts[ativo] = agora

    def _processar_hedge_b3(
        self,
        ativo: str,
        estado: Dict[str, Any],
        payload: Dict[str, Any],
        bid: float,
        ask: float,
        last: float,
        pausado: bool,
        agora: float,
        seguranca: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, List[str]]:
        """Giro Scalper Hedge Renko B3 (sempre no maximo 2 ordens: 1 COMPRA + 1 VENDA):
        - Fechou tijolo verde -> realiza TP se houver COMPRA no alvo e abre nova COMPRA imediatamente (+gain).
        - Fechou tijolo vermelho -> realiza TP se houver VENDA no alvo e abre nova VENDA imediatamente (-gain).
        - Nunca abre 2 ordens do mesmo lado (max_por_lado = 1 -> no maximo 1 COMPRA + 1 VENDA).
        - Quando ja existe perna oposta presa e o realizado do ciclo cobre sua perda (realizado + pnl >= -tol_zero),
          quita/rola a perna antiga no zero-a-zero e abre nova perna no nivel atual, mantendo o scalper sempre girando.
        - Quando hedgeado (1C + 1V) e o ciclo inteiro chega a >= -tol_zero, zera tudo (ZERO_CICLO).
        """
        h = self._garantir_hedge(ativo, estado)
        brick = float(h["brick"])
        gain = float(h["gain"])
        tol_zero = float(h["tol_zero"])
        tick = float(h["tick"])
        prec_pts = 5 if tick < 0.01 else 2
        prec_px = 5 if tick < 0.01 else 4
        val_pt = float(h["val_ponto"])
        max_lado = max(1, int(h["max_por_lado"]))
        lote = self.lote_por_ativo.get(ativo, self.lote)
        dentro_horario = bool(payload.get("dentro_horario", True))

        mudou = False
        comandos: List[str] = []

        # Limpa qualquer pendente residual do modelo antigo (sem linha amarela adiantada).
        if h.get("pendente") is not None:
            h["pendente"] = None
            mudou = True

        # Fora da janela B3 (ex.: fechamento 17:15): zera posicoes abertas e nao abre novas.
        if not dentro_horario:
            if h["abertas"]:
                self._zerar_ciclo_hedge(ativo, estado, h, bid, ask, last, agora, "FECHAMENTO_B3")
                comandos.append("GIRO_ZERAR")
                mudou = True
            return mudou, comandos

        renko = estado.setdefault("renko", {"preco_base": None, "direcao": None, "tijolos": 0, "seq_dir": 0})
        base = _float(renko.get("preco_base"))
        if base <= 0:
            renko["preco_base"] = _no_ponto(last, tick)
            return True, []

        delta_atual = _float(payload.get("delta"))
        absorcao = payload.get("absorcao")
        margem_ex = brick * self.hedge_exaustao_margem_bricks

        # Atualiza faixa estrutural (topo e fundo reais nos ultimos 20m)
        faixa_fundo, faixa_topo, pos_faixa = self._atualizar_faixa(ativo, last, agora)
        amp_faixa = (faixa_topo - faixa_fundo) if (faixa_topo is not None and faixa_fundo is not None) else 0.0
        faixa_valida = amp_faixa >= 3.0 * brick - 1e-9
        h["faixa_fundo"] = round(faixa_fundo, 4) if faixa_fundo is not None else None
        h["faixa_topo"] = round(faixa_topo, 4) if faixa_topo is not None else None
        h["pos_faixa_pct"] = round(pos_faixa * 100.0, 1) if (pos_faixa is not None and faixa_valida) else None

        esta_no_topo = faixa_valida and pos_faixa is not None and pos_faixa >= self.hedge_faixa_topo_pct
        esta_no_fundo = faixa_valida and pos_faixa is not None and pos_faixa <= self.hedge_faixa_fundo_pct

        # Atualiza zonas de exaustao pela telemetria SOMENTE quando confirmadas no topo ou fundo real
        filtro_exaustao_ativo = self.hedge_filtro_exaustao_por_ativo.get(ativo, self.hedge_filtro_exaustao)
        if filtro_exaustao_ativo:
            if isinstance(absorcao, dict):
                lado_abs = str(absorcao.get("lado") or "").strip().upper()
                px_abs = _no_ponto(last, tick)
                if lado_abs == "VENDA" and esta_no_topo:
                    # Exaustao compradora confirmada no TOPO real -> bloqueia novas COMPRAS
                    h["zona_topo"] = {
                        "preco": px_abs,
                        "ate_ts": agora + self.hedge_exaustao_ttl_s,
                        "ate_em": _iso(agora + self.hedge_exaustao_ttl_s),
                        "delta": round(delta_atual, 1),
                        "pos_pct": h["pos_faixa_pct"],
                        "origem": "ABSORCAO",
                    }
                    # Se havia zona_fundo colada (< 2 bricks), invalida
                    zf_cur = h.get("zona_fundo")
                    if isinstance(zf_cur, dict) and abs(px_abs - float(zf_cur.get("preco") or 0.0)) < 2.0 * brick:
                        h["zona_fundo"] = None
                    mudou = True
                elif lado_abs == "COMPRA" and esta_no_fundo:
                    # Exaustao vendedora confirmada no FUNDO real -> bloqueia novas VENDAS
                    h["zona_fundo"] = {
                        "preco": px_abs,
                        "ate_ts": agora + self.hedge_exaustao_ttl_s,
                        "ate_em": _iso(agora + self.hedge_exaustao_ttl_s),
                        "delta": round(delta_atual, 1),
                        "pos_pct": h["pos_faixa_pct"],
                        "origem": "ABSORCAO",
                    }
                    zt_cur = h.get("zona_topo")
                    if isinstance(zt_cur, dict) and abs(px_abs - float(zt_cur.get("preco") or 0.0)) < 2.0 * brick:
                        h["zona_topo"] = None
                    mudou = True

            # Valida/expira zonas existentes (por tempo, rompimento ou perda de coerencia com a faixa)
            zt = h.get("zona_topo")
            if isinstance(zt, dict):
                px_zt = float(zt.get("preco") or 0.0)
                fora_do_topo = faixa_valida and faixa_fundo is not None and px_zt < (faixa_fundo + 0.60 * amp_faixa)
                if agora > float(zt.get("ate_ts") or 0.0) or last > px_zt + 2.0 * brick or fora_do_topo:
                    h["zona_topo"] = None
                    mudou = True
            zf = h.get("zona_fundo")
            if isinstance(zf, dict):
                px_zf = float(zf.get("preco") or 0.0)
                fora_do_fundo = faixa_valida and faixa_fundo is not None and px_zf > (faixa_fundo + 0.40 * amp_faixa)
                if agora > float(zf.get("ate_ts") or 0.0) or last < px_zf - 2.0 * brick or fora_do_fundo:
                    h["zona_fundo"] = None
                    mudou = True

        def _motivo_bloqueio_exaustao(lado_p: str, px_ref: float) -> Optional[str]:
            if not filtro_exaustao_ativo:
                return None
            if lado_p == "COMPRA":
                zt = h.get("zona_topo")
                if isinstance(zt, dict) and agora <= float(zt.get("ate_ts") or 0.0):
                    if px_ref >= float(zt.get("preco") or 0.0) - margem_ex - 1e-9:
                        return f"EXAUSTAO_TOPO_{zt.get('origem', 'ABSORCAO')}"
                if (
                    esta_no_topo
                    and renko.get("direcao") == "COMPRA"
                    and int(renko.get("seq_dir") or 0) >= self.hedge_exaustao_seq_tijolos
                    and delta_atual < 0
                ):
                    ttl_div = min(60.0, self.hedge_exaustao_ttl_s)
                    h["zona_topo"] = {
                        "preco": _no_ponto(px_ref, tick),
                        "ate_ts": agora + ttl_div,
                        "ate_em": _iso(agora + ttl_div),
                        "delta": round(delta_atual, 1),
                        "pos_pct": h["pos_faixa_pct"],
                        "origem": "DELTA",
                    }
                    return "EXAUSTAO_TOPO_DELTA"
            elif lado_p == "VENDA":
                zf = h.get("zona_fundo")
                if isinstance(zf, dict) and agora <= float(zf.get("ate_ts") or 0.0):
                    if px_ref <= float(zf.get("preco") or 0.0) + margem_ex + 1e-9:
                        return f"EXAUSTAO_FUNDO_{zf.get('origem', 'ABSORCAO')}"
                if (
                    esta_no_fundo
                    and renko.get("direcao") == "VENDA"
                    and int(renko.get("seq_dir") or 0) >= self.hedge_exaustao_seq_tijolos
                    and delta_atual > 0
                ):
                    ttl_div = min(60.0, self.hedge_exaustao_ttl_s)
                    h["zona_fundo"] = {
                        "preco": _no_ponto(px_ref, tick),
                        "ate_ts": agora + ttl_div,
                        "ate_em": _iso(agora + ttl_div),
                        "delta": round(delta_atual, 1),
                        "pos_pct": h["pos_faixa_pct"],
                        "origem": "DELTA",
                    }
                    return "EXAUSTAO_FUNDO_DELTA"
            return None

        def _checar_tps(px_compra_saida: float, px_venda_saida: float) -> None:
            nonlocal mudou
            if not h["abertas"]:
                return
            mantidas = []
            stop_atingido = False
            for p in h["abertas"]:
                px_saida = px_compra_saida if p["lado"] == "COMPRA" else px_venda_saida
                bateu = (
                    (px_saida >= float(p["preco_alvo"]) - 1e-9)
                    if p["lado"] == "COMPRA"
                    else (px_saida <= float(p["preco_alvo"]) + 1e-9)
                )
                if bateu:
                    s = 1.0 if p["lado"] == "COMPRA" else -1.0
                    pts = (float(p["preco_alvo"]) - float(p["preco_entrada"])) * s
                    brl = pts * val_pt * float(p.get("lote") or lote)
                    h["realizado_ciclo_pts"] = round(float(h.get("realizado_ciclo_pts") or 0.0) + pts, prec_pts)
                    h["pnl_total_pts"] = round(float(h.get("pnl_total_pts") or 0.0) + pts, prec_pts)
                    h["pnl_total_brl"] = round(float(h.get("pnl_total_brl") or 0.0) + brl, 2)
                    h["tps"] = int(h.get("tps") or 0) + 1
                    self.stats["acertos"] = int(self.stats.get("acertos") or 0) + 1
                    self.stats["pnl_pontos_total"] = round(float(self.stats["pnl_pontos_total"]) + pts, prec_pts)
                    self.stats["pnl_usd_total"] = round(float(self.stats["pnl_usd_total"]) + brl, 2)
                    h["ultimo_evento"] = {
                        "tipo": f"TP_{p['lado']}",
                        "pts": round(pts, prec_pts),
                        "brl": round(brl, 2),
                        "em": _iso(agora),
                    }
                    self._ultimo_evento_ts[ativo] = agora
                    mudou = True
                else:
                    sl_p = p.get("preco_stop")
                    if sl_p is not None and float(sl_p) > 0:
                        bateu_sl = (
                            (px_saida <= float(sl_p) + 1e-9)
                            if p["lado"] == "COMPRA"
                            else (px_saida >= float(sl_p) - 1e-9)
                        )
                        if bateu_sl:
                            stop_atingido = True
                    mantidas.append(p)
            h["abertas"] = mantidas
            if stop_atingido and h["abertas"]:
                self._zerar_ciclo_hedge(ativo, estado, h, bid, ask, last, agora, "STOP_PERNA")
                comandos.append("GIRO_ZERAR")
                mudou = True
            if not h["abertas"]:
                h["realizado_ciclo_pts"] = 0.0
                h["houve_hedge"] = False
                h["seg_peak_usd"] = 0.0
                h["seg_floor_usd"] = 0.0
                h["seg_motivo"] = None

        def _rolar_perna_quitada(lado_p: str, px_ref: float) -> bool:
            """Se ja existe perna presa nesse lado e o realizado do ciclo cobre sua perda, quita no 0x0."""
            nonlocal mudou
            tendencia_macro = str(payload.get("tendencia_macro") or "").strip().upper()
            if self.hedge_bloquear_neutro and tendencia_macro and tendencia_macro not in ("ALTA", "BAIXA"):
                return False
            if (tendencia_macro == "ALTA" and lado_p == "VENDA") or (tendencia_macro == "BAIXA" and lado_p == "COMPRA"):
                return False
            mesmas = [x for x in h["abertas"] if x["lado"] == lado_p]
            if len(mesmas) < max_lado:
                return False
            # Escolhe a perna mais antiga/distante do mesmo lado
            p_old = mesmas[0]
            px_saida = (bid if lado_p == "COMPRA" else ask) or px_ref
            s = 1.0 if lado_p == "COMPRA" else -1.0
            pnl_old = round((px_saida - float(p_old["preco_entrada"])) * s, prec_pts)
            real_ciclo = float(h.get("realizado_ciclo_pts") or 0.0)
            if pnl_old < 0 and (real_ciclo + pnl_old) >= -tol_zero - 1e-9:
                brl_old = pnl_old * val_pt * float(p_old.get("lote") or lote)
                h["realizado_ciclo_pts"] = round(real_ciclo + pnl_old, prec_pts)
                h["pnl_total_pts"] = round(float(h.get("pnl_total_pts") or 0.0) + pnl_old, prec_pts)
                h["pnl_total_brl"] = round(float(h.get("pnl_total_brl") or 0.0) + brl_old, 2)
                self.stats["pnl_pontos_total"] = round(float(self.stats["pnl_pontos_total"]) + pnl_old, prec_pts)
                self.stats["pnl_usd_total"] = round(float(self.stats["pnl_usd_total"]) + brl_old, 2)
                h["zeragens_zero"] = int(h.get("zeragens_zero") or 0) + 1
                self.stats["zeragens_zero"] = int(self.stats.get("zeragens_zero") or 0) + 1
                h["abertas"].remove(p_old)
                comandos.append(f"GIRO_FECHAR_LADO|{lado_p}")
                tp_pm_pos = _unificar_tp_pm_lado(lado_p)
                if tp_pm_pos is not None:
                    comandos.append(f"GIRO_TP_PM|{lado_p}|{tp_pm_pos:.6f}")
                h["ultimo_evento"] = {
                    "tipo": f"ROLAGEM_{lado_p}",
                    "preco": round(px_saida, prec_px),
                    "pts": pnl_old,
                    "brl": round(brl_old, 2),
                    "em": _iso(agora),
                }
                self._ultimo_evento_ts[ativo] = agora
                mudou = True
                return True
            return False

        def _unificar_tp_pm_lado(lado_p: str) -> Optional[float]:
            """Quando o lado tem >= 2 pernas abertas, unifica o TP de todas em PM +/- gain."""
            mesmas_u = [x for x in h["abertas"] if x["lado"] == lado_p]
            if len(mesmas_u) < 2:
                return None
            soma_lt = sum(float(x.get("lote") or lote) for x in mesmas_u)
            if soma_lt <= 0:
                return None
            pm_u = sum(float(x["preco_entrada"]) * float(x.get("lote") or lote) for x in mesmas_u) / soma_lt
            s_u = 1.0 if lado_p == "COMPRA" else -1.0
            tp_pm = _no_ponto(pm_u + s_u * gain, tick)
            for x in mesmas_u:
                x["preco_alvo"] = tp_pm
            return tp_pm

        def _abrir_perna(lado_p: str, px_ref: float, origem: str) -> bool:
            nonlocal mudou
            if self.filtro_macd and not self._macd_permite(lado_p, payload):
                hist_macd = _float(payload.get("direcao_macd"))
                chave_bloq = "bloqueios_macd_compra" if lado_p == "COMPRA" else "bloqueios_macd_venda"
                h[chave_bloq] = int(h.get(chave_bloq) or 0) + 1
                self.stats["bloqueios_macd"] = int(self.stats.get("bloqueios_macd") or 0) + 1
                h["ultimo_evento"] = {
                    "tipo": f"BLOQ_MACD_{lado_p}",
                    "motivo": "macd_contrario",
                    "direcao_macd": round(hist_macd, 4),
                    "preco": _no_ponto(px_ref, tick),
                    "em": _iso(agora),
                }
                mudou = True
                return False
            tendencia_macro = str(payload.get("tendencia_macro") or "").strip().upper()
            if self.hedge_bloquear_neutro and tendencia_macro and tendencia_macro not in ("ALTA", "BAIXA"):
                return False
            if (tendencia_macro == "ALTA" and lado_p == "VENDA") or (tendencia_macro == "BAIXA" and lado_p == "COMPRA"):
                return False
            mesmas = [x for x in h["abertas"] if x["lado"] == lado_p]
            if len(mesmas) >= max_lado:
                return False
            ent = _no_ponto(px_ref, tick)
            # Anti-empilhamento: so abre outro contrato do mesmo lado a partir de espaco_bricks * brick
            espaco_ef = (
                self.hedge_espaco_dinamico.get(ativo)
                or self.hedge_espaco_por_ativo.get(ativo)
                or self.hedge_espaco_bricks
            )
            dist_min = brick * max(1.0, float(espaco_ef))
            for x in mesmas:
                if abs(ent - float(x.get("preco_entrada") or 0.0)) < dist_min - 1e-9:
                    return False
            # Filtro de exaustao: bloqueia compra no topo e venda no fundo,
            # EXCETO a 1a perna de protecao (hedge) quando o lado oposto ja esta preso no negativo.
            lado_oposto = "VENDA" if lado_p == "COMPRA" else "COMPRA"
            s_op = 1.0 if lado_oposto == "COMPRA" else -1.0
            opostas_negativas = any(
                x["lado"] == lado_oposto and ((ent - float(x.get("preco_entrada") or 0.0)) * s_op) < -brick * 0.5
                for x in h["abertas"]
            )
            precisa_protecao_hedge = (len(mesmas) == 0) and opostas_negativas
            motivo_bloq = None if precisa_protecao_hedge else _motivo_bloqueio_exaustao(lado_p, ent)
            if motivo_bloq:
                chave_bloq = "bloqueios_exaustao_compra" if lado_p == "COMPRA" else "bloqueios_exaustao_venda"
                h[chave_bloq] = int(h.get(chave_bloq) or 0) + 1
                self.stats["bloqueios_exaustao"] = int(self.stats.get("bloqueios_exaustao") or 0) + 1
                h["ultimo_evento"] = {
                    "tipo": f"BLOQ_{lado_p}",
                    "motivo": motivo_bloq,
                    "preco": ent,
                    "delta": round(delta_atual, 1),
                    "em": _iso(agora),
                }
                mudou = True
                return False
            s = 1.0 if lado_p == "COMPRA" else -1.0
            alvo = _no_ponto(ent + s * gain, tick)
            stop_px = (
                _no_ponto(ent - s * (brick * self.hedge_stop_bricks), tick)
                if self.hedge_stop_bricks > 0
                else None
            )
            h["seq"] = int(h.get("seq") or 0) + 1
            h["abertas"].append({
                "id": h["seq"],
                "lado": lado_p,
                "origem": origem,
                "lote": lote,
                "preco_entrada": ent,
                "preco_alvo": alvo,
                "preco_stop": stop_px,
                "aberto_em": _iso(agora),
            })
            if len({x["lado"] for x in h["abertas"]}) >= 2:
                h["houve_hedge"] = True
            ponto_mt5 = _float(estado.get("ponto")) or POINTS_POR_ATIVO.get(ativo, tick)
            passo_mt5 = max(1, int(round(tick / ponto_mt5))) if ponto_mt5 > 0 else 1
            gain_mt5 = max(passo_mt5, int(round((gain / ponto_mt5) / passo_mt5)) * passo_mt5) if ponto_mt5 > 0 else int(round(gain))
            comandos.append(f"GIRO_MERCADO_{lado_p}|{lote:g}|{gain_mt5}")
            tp_pm_novo = _unificar_tp_pm_lado(lado_p)
            if tp_pm_novo is not None:
                alvo = tp_pm_novo
                comandos.append(f"GIRO_TP_PM|{lado_p}|{tp_pm_novo:.6f}")
            self.stats["blocos"] = int(self.stats.get("blocos") or 0) + 1
            self.stats["giros"] = int(self.stats.get("giros") or 0) + 1
            h["ultimo_evento"] = {
                "tipo": f"ABRIU_{lado_p}",
                "origem": origem,
                "preco": ent,
                "alvo": alvo,
                "em": _iso(agora),
            }
            self._ultimo_evento_ts[ativo] = agora
            mudou = True
            return True

        def _recalcular_flutuante() -> float:
            fl = 0.0
            soma_c_px = 0.0
            soma_c_lote = 0.0
            pnl_c_brl = 0.0
            qtd_c = 0
            soma_v_px = 0.0
            soma_v_lote = 0.0
            pnl_v_brl = 0.0
            qtd_v = 0
            for p in h["abertas"]:
                px_mark = (bid if p["lado"] == "COMPRA" else ask) or last
                s = 1.0 if p["lado"] == "COMPRA" else -1.0
                lt = float(p.get("lote") or lote)
                p["pnl_pts"] = round((px_mark - float(p["preco_entrada"])) * s, prec_pts)
                p["pnl_brl"] = round(p["pnl_pts"] * val_pt * lt, 2)
                fl += p["pnl_pts"]
                if p["lado"] == "COMPRA":
                    soma_c_px += float(p["preco_entrada"]) * lt
                    soma_c_lote += lt
                    pnl_c_brl += p["pnl_brl"]
                    qtd_c += 1
                else:
                    soma_v_px += float(p["preco_entrada"]) * lt
                    soma_v_lote += lt
                    pnl_v_brl += p["pnl_brl"]
                    qtd_v += 1
            h["qtd_compra"] = qtd_c
            h["pm_compra"] = round(soma_c_px / soma_c_lote, prec_px) if soma_c_lote > 0 else None
            h["pnl_compra_brl"] = round(pnl_c_brl, 2)
            h["qtd_venda"] = qtd_v
            h["pm_venda"] = round(soma_v_px / soma_v_lote, prec_px) if soma_v_lote > 0 else None
            h["pnl_venda_brl"] = round(pnl_v_brl, 2)
            pnl_c = round(float(h.get("realizado_ciclo_pts") or 0.0) + fl, prec_pts)
            h["flutuante_pts"] = round(fl, prec_pts)
            h["flutuante_brl"] = round(pnl_c_brl + pnl_v_brl, 2)
            h["pnl_ciclo_pts"] = pnl_c
            h["pnl_ciclo_brl"] = round(pnl_c * val_pt * lote, 2)
            return fl

        # 1) Verifica alvos (TP sem stop) com o preco atual
        _checar_tps(bid or last, ask or last)

        # 1b) Reversao da tendencia macro: se houver pernas abertas contrarias, zera o ciclo antes de abrir novas
        tendencia_macro_atual = str(payload.get("tendencia_macro") or "").strip().upper()
        if tendencia_macro_atual in ("ALTA", "BAIXA") and any(
            (tendencia_macro_atual == "ALTA" and p.get("lado") == "VENDA")
            or (tendencia_macro_atual == "BAIXA" and p.get("lado") == "COMPRA")
            for p in h["abertas"]
        ):
            self._zerar_ciclo_hedge(ativo, estado, h, bid, ask, last, agora, "REVERSAO_MACRO")
            comandos.append("GIRO_ZERAR")
            mudou = True

        # 2) Atualiza tijolos Renko:
        #    - Padrao (straddle=False): tijolo verde compra e tijolo vermelho vende (max N por lado).
        #    - Straddle (straddle=True): cada tijolo fechado abre COMPRA e VENDA simultaneamente.
        straddle_ativo = bool(h.get("straddle", False))
        zerar_0x0_ativo = bool(h.get("zerar_0x0", True))
        em_cooldown_emerg = agora < float(h.get("cooldown_emerg_ate") or 0.0)
        for _ in range(30):
            if last >= base + brick - 1e-9:
                base = _no_ponto(base + brick, tick)
                renko["seq_dir"] = (int(renko.get("seq_dir") or 0) + 1) if renko.get("direcao") == "COMPRA" else 1
                renko["direcao"] = "COMPRA"
                renko["tijolos"] = int(renko.get("tijolos") or 0) + 1
                self.stats["tijolos"] = int(self.stats.get("tijolos") or 0) + 1
                self.stats["sinais"] = int(self.stats.get("sinais") or 0) + 1
                estado["ultimo_sinal"] = {"lado": "COMPRA", "preco": base, "em": _iso(agora), "ts": agora}
                if not pausado and not em_cooldown_emerg:
                    if straddle_ativo:
                        _checar_tps(bid or base, ask or base)
                        _rolar_perna_quitada("COMPRA", base)
                        _rolar_perna_quitada("VENDA", base)
                        _abrir_perna("COMPRA", ask or base, "RENKO_STRADDLE_ALTA")
                        _abrir_perna("VENDA", bid or base, "RENKO_STRADDLE_ALTA")
                    else:
                        # TP interno alinhado ao bid/ask reais do MT5 (nao ao preco do tijolo), evitando fechar so na contabilidade
                        _checar_tps(bid or base, ask or base)
                        _rolar_perna_quitada("COMPRA", base)
                        _abrir_perna("COMPRA", ask or base, "RENKO_ALTA")
                mudou = True
            elif last <= base - brick + 1e-9:
                base = _no_ponto(base - brick, tick)
                renko["seq_dir"] = (int(renko.get("seq_dir") or 0) + 1) if renko.get("direcao") == "VENDA" else 1
                renko["direcao"] = "VENDA"
                renko["tijolos"] = int(renko.get("tijolos") or 0) + 1
                self.stats["tijolos"] = int(self.stats.get("tijolos") or 0) + 1
                self.stats["sinais"] = int(self.stats.get("sinais") or 0) + 1
                estado["ultimo_sinal"] = {"lado": "VENDA", "preco": base, "em": _iso(agora), "ts": agora}
                if not pausado and not em_cooldown_emerg:
                    if straddle_ativo:
                        _checar_tps(bid or base, ask or base)
                        _rolar_perna_quitada("COMPRA", base)
                        _rolar_perna_quitada("VENDA", base)
                        _abrir_perna("COMPRA", ask or base, "RENKO_STRADDLE_BAIXA")
                        _abrir_perna("VENDA", bid or base, "RENKO_STRADDLE_BAIXA")
                    else:
                        _checar_tps(bid or base, ask or base)
                        _rolar_perna_quitada("VENDA", base)
                        _abrir_perna("VENDA", bid or base, "RENKO_BAIXA")
                mudou = True
            else:
                break
        renko["preco_base"] = base

        # 3) Recalcula flutuante, zera o ciclo no 0x0 (quando habilitado) ou aciona Stop de Ciclo de Emergencia
        fl_pts = _recalcular_flutuante()
        fl_fin = float(h.get("flutuante_brl") or 0.0)

        # 3b) Seguranca USD do ciclo: break-even e trailing stop (MACD + Giro Hedge).
        # O piso e sempre positivo e cobre o custo de saida; ao cair ate ele, zera o ciclo.
        if not h["abertas"]:
            h["seg_peak_usd"] = 0.0
            h["seg_floor_usd"] = 0.0
            h["seg_motivo"] = None
        else:
            pnl_ciclo_usd = float(h.get("pnl_ciclo_brl") or 0.0)
            pico_ant = float(h.get("seg_peak_usd") or 0.0)
            piso_ant = float(h.get("seg_floor_usd") or 0.0)
            n_pernas = max(1, len(h["abertas"]))
            spread = max(0.0, (ask - bid) if (ask > 0 and bid > 0 and ask > bid) else 0.0)
            custo_saida_usd = (spread + tick) * val_pt * lote * n_pernas
            calc_seg = calcular_seguranca_usd(
                pnl_ciclo_usd, pico_ant, piso_ant, seguranca, custo_saida_usd
            )
            h["seg_peak_usd"] = calc_seg["pico_usd"]
            h["seg_floor_usd"] = calc_seg["piso_usd"]
            if calc_seg.get("motivo"):
                h["seg_motivo"] = calc_seg["motivo"]
            if calc_seg.get("acionar"):
                self._zerar_ciclo_hedge(ativo, estado, h, bid, ask, last, agora, "SEGURANCA_USD")
                comandos.append("GIRO_ZERAR")
                mudou = True

        stop_emerg = float(h.get("stop_emerg") or 0.0)
        if zerar_0x0_ativo and h["abertas"] and h.get("houve_hedge") and float(h["pnl_ciclo_pts"]) >= -tol_zero:
            self._zerar_ciclo_hedge(ativo, estado, h, bid, ask, last, agora, "ZERO_CICLO")
            comandos.append("GIRO_ZERAR")
            mudou = True
        elif h["abertas"] and stop_emerg > 0.0 and fl_fin <= -stop_emerg:
            self._zerar_ciclo_hedge(ativo, estado, h, bid, ask, last, agora, "STOP_EMERGENCIA")
            comandos.append("GIRO_ZERAR")
            mudou = True
        elif h["abertas"] and not mudou:
            ult_fl, ult_ts = self._ultimo_publish_flut.get(ativo, (fl_pts, 0.0))
            if (agora - ult_ts) >= 2.0 and abs(fl_pts - ult_fl) >= max(tick * 0.5, 1e-6):
                mudou = True
        if mudou:
            self._ultimo_publish_flut[ativo] = (float(h.get("flutuante_pts") or 0.0), agora)

        return mudou, comandos

    @staticmethod
    def _eh_pos_giro(pos: Dict[str, Any]) -> bool:
        coment = str(pos.get("comentario") or pos.get("comment") or "").upper()
        try:
            magic = int(pos.get("magic") or 0)
        except (TypeError, ValueError):
            magic = 0
        return ("GIRO" in coment) or (magic >= 20500000)

    @staticmethod
    def _eh_pos_manual(pos: Dict[str, Any]) -> bool:
        orig = str(pos.get("origem") or "").strip().upper()
        if orig == "MANUAL":
            return True
        if orig in {"GIRO", "TELEMETRIA", "MACD"}:
            return False
        coment = str(pos.get("comentario") or pos.get("comment") or "").upper()
        try:
            magic = int(pos.get("magic") or 0)
        except (TypeError, ValueError):
            magic = 0
        return (magic == 0) and ("GIRO" not in coment) and ("PONTEMACB3" not in coment)

    def _agrupar_posicoes_giro_com_manuais(
        self, posicoes_mt5: List[Dict[str, Any]]
    ) -> Dict[Tuple[str, str], List[Dict[str, Any]]]:
        """Agrupa posicoes GiroHedge por (ativo, lado) e incorpora ordens MANUAIS do mesmo lado
        para que entradas manuais no MT5 atualizem o Preco Medio (PM) e o TP PM da operacao."""
        giro_por_lado: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        manuais_por_lado: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for pos in posicoes_mt5 or []:
            if not isinstance(pos, dict):
                continue
            sym = str(pos.get("ativo") or pos.get("simbolo") or "").strip().upper()
            lado = str(pos.get("lado") or "").strip().upper()
            if not sym or lado not in {"COMPRA", "VENDA"}:
                continue
            if self._eh_pos_giro(pos):
                giro_por_lado.setdefault((sym, lado), []).append(pos)
            elif self._eh_pos_manual(pos):
                manuais_por_lado.setdefault((sym, lado), []).append(pos)

        combinado: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for chave, lista_g in giro_por_lado.items():
            combinado[chave] = list(lista_g) + list(manuais_por_lado.get(chave, []))
        return combinado

    def reconciliar_mt5(
        self,
        posicoes_mt5: List[Dict[str, Any]],
        agora: Optional[float] = None,
        guarda_s: float = 2.5,
    ) -> List[str]:
        """Sincroniza o estado interno do Giro Hedge com as posicoes reais no MT5
        (incluindo ordens manuais abertas no mesmo lado do Giro para recalcular o PM).

        Quando posicoes sao fechadas diretamente no MT5, reconcilia imediatamente
        para remover linhas e parciais da tela sem atraso.
        """
        if not self.ativo or self.modo != "hedge_b3":
            return []
        if agora is None:
            agora = time.time()

        por_ativo_lado = self._agrupar_posicoes_giro_com_manuais(posicoes_mt5)
        por_ativo: Dict[str, List[Dict[str, Any]]] = {}
        for (sym, _lado), lista in por_ativo_lado.items():
            por_ativo.setdefault(sym, []).extend(lista)

        reconciliados: List[str] = []
        for ativo, estado in self.ativos.items():
            if self.ativos_permitidos and ativo not in self.ativos_permitidos:
                continue
            h = estado.get("hedge")
            if not isinstance(h, dict):
                continue

            mt5_lista = sorted(
                por_ativo.get(ativo, []),
                key=lambda x: (int(x.get("aberto_em") or 0), int(x.get("ticket") or 0)),
            )
            abertas = h.get("abertas") or []
            ultimo_ev = float(self._ultimo_evento_ts.get(ativo) or 0.0)
            fechou_no_mt5 = len(mt5_lista) < len(abertas)
            guarda_ef = 1.0 if fechou_no_mt5 else guarda_s
            if ultimo_ev > 0.0 and (agora - ultimo_ev) < guarda_ef:
                continue

            last = _float(estado.get("preco"))
            spec_r = self._spec_hedge_b3(ativo, last)
            tick = float(h.get("tick") or 0.0) or float(spec_r["tick"])
            prec_pts = 5 if tick < 0.01 else 2
            prec_px = 5 if tick < 0.01 else 4
            gain = float(h.get("gain") or h.get("brick") or spec_r["gain"])
            val_pt = float(h.get("val_ponto") or 0.0) or float(spec_r["val_ponto"])
            lote_padrao = self.lote_por_ativo.get(ativo, self.lote)
            bid = _float(estado.get("bid")) or last
            ask = _float(estado.get("ask")) or last

            c_int = [x for x in abertas if x.get("lado") == "COMPRA"]
            v_int = [x for x in abertas if x.get("lado") == "VENDA"]
            c_mt5 = [x for x in mt5_lista if str(x.get("lado") or "").upper() == "COMPRA"]
            v_mt5 = [x for x in mt5_lista if str(x.get("lado") or "").upper() == "VENDA"]

            def _pm_lote(
                lista: List[Dict[str, Any]], lote_padrao: float = lote_padrao
            ) -> Tuple[Optional[float], float]:
                sl = sum(_float(x.get("lote")) or lote_padrao for x in lista)
                if sl <= 0:
                    return None, 0.0
                sp = sum(_float(x.get("preco_entrada")) * (_float(x.get("lote")) or lote_padrao) for x in lista)
                return sp / sl, sl

            ids_int = {int(x.get("id") or 0) for x in abertas if int(x.get("id") or 0) > 0}
            ids_mt5 = {int(x.get("ticket") or 0) for x in mt5_lista if int(x.get("ticket") or 0) > 0}
            divergiu = (len(c_int) != len(c_mt5)) or (len(v_int) != len(v_mt5)) or (bool(ids_mt5) and ids_int != ids_mt5)
            if not divergiu and c_mt5:
                pm_ci, lt_ci = _pm_lote(c_int)
                pm_cm, lt_cm = _pm_lote(c_mt5)
                if pm_ci is None or pm_cm is None or abs(pm_ci - pm_cm) > tick + 1e-6 or abs(lt_ci - lt_cm) > 1e-6:
                    divergiu = True
            if not divergiu and v_mt5:
                pm_vi, lt_vi = _pm_lote(v_int)
                pm_vm, lt_vm = _pm_lote(v_mt5)
                if pm_vi is None or pm_vm is None or abs(pm_vi - pm_vm) > tick + 1e-6 or abs(lt_vi - lt_vm) > 1e-6:
                    divergiu = True
            if not divergiu:
                continue

            novas_abertas: List[Dict[str, Any]] = []
            fl_pts = 0.0
            soma_c_px = 0.0
            soma_c_lote = 0.0
            pnl_c_brl = 0.0
            qtd_c = 0
            soma_v_px = 0.0
            soma_v_lote = 0.0
            pnl_v_brl = 0.0
            qtd_v = 0

            for p in mt5_lista:
                lado_p = "COMPRA" if str(p.get("lado") or "").upper() == "COMPRA" else "VENDA"
                s = 1.0 if lado_p == "COMPRA" else -1.0
                ent = _no_ponto(_float(p.get("preco_entrada")), tick)
                alvo_raw = _float(p.get("alvo"))
                alvo = _no_ponto(alvo_raw, tick) if alvo_raw > 0 else _no_ponto(ent + s * gain, tick)
                lt = _float(p.get("lote")) or lote_padrao
                px_mark = _float(p.get("preco_atual")) or (bid if lado_p == "COMPRA" else ask) or ent
                pnl_pts = round((px_mark - ent) * s, prec_pts)
                if "lucro_usd" in p and p.get("lucro_usd") is not None:
                    pnl_brl = round(_float(p.get("lucro_usd")), 2)
                else:
                    pnl_brl = round(pnl_pts * val_pt * lt, 2)
                aberto_ts = int(p.get("aberto_em") or 0)
                aberto_iso = _iso(float(aberto_ts)) if aberto_ts > 0 else _iso(agora)
                ticket = int(p.get("ticket") or 0)
                if ticket <= 0:
                    h["seq"] = int(h.get("seq") or 0) + 1
                    ticket = h["seq"]
                novas_abertas.append({
                    "id": ticket,
                    "lado": lado_p,
                    "origem": "MANUAL" if self._eh_pos_manual(p) else "MT5_SYNC",
                    "lote": lt,
                    "preco_entrada": ent,
                    "preco_alvo": alvo,
                    "preco_stop": None,
                    "aberto_em": aberto_iso,
                    "pnl_pts": pnl_pts,
                    "pnl_brl": pnl_brl,
                })
                fl_pts += pnl_pts
                if lado_p == "COMPRA":
                    soma_c_px += ent * lt
                    soma_c_lote += lt
                    pnl_c_brl += pnl_brl
                    qtd_c += 1
                else:
                    soma_v_px += ent * lt
                    soma_v_lote += lt
                    pnl_v_brl += pnl_brl
                    qtd_v += 1

            h["abertas"] = novas_abertas
            h["qtd_compra"] = qtd_c
            h["pm_compra"] = round(soma_c_px / soma_c_lote, prec_px) if soma_c_lote > 0 else None
            h["pnl_compra_brl"] = round(pnl_c_brl, 2)
            h["qtd_venda"] = qtd_v
            h["pm_venda"] = round(soma_v_px / soma_v_lote, prec_px) if soma_v_lote > 0 else None
            h["pnl_venda_brl"] = round(pnl_v_brl, 2)
            # Mantem TP unificado no PM para lados com >= 2 pernas apos reconciliacao
            if qtd_c >= 2 and h["pm_compra"] is not None:
                tp_pm_c = _no_ponto(float(h["pm_compra"]) + gain, tick)
                for x in novas_abertas:
                    if x["lado"] == "COMPRA":
                        x["preco_alvo"] = tp_pm_c
            if qtd_v >= 2 and h["pm_venda"] is not None:
                tp_pm_v = _no_ponto(float(h["pm_venda"]) - gain, tick)
                for x in novas_abertas:
                    if x["lado"] == "VENDA":
                        x["preco_alvo"] = tp_pm_v
            if not novas_abertas:
                h["realizado_ciclo_pts"] = 0.0
                h["flutuante_pts"] = 0.0
                h["pnl_ciclo_pts"] = 0.0
                h["pnl_ciclo_brl"] = 0.0
                h["houve_hedge"] = False
            else:
                if qtd_c > 0 and qtd_v > 0:
                    h["houve_hedge"] = True
                elif qtd_c == 0 or qtd_v == 0:
                    h["houve_hedge"] = False
                pnl_c = round(float(h.get("realizado_ciclo_pts") or 0.0) + fl_pts, prec_pts)
                h["flutuante_pts"] = round(fl_pts, prec_pts)
                h["pnl_ciclo_pts"] = pnl_c
                h["pnl_ciclo_brl"] = round(pnl_c * val_pt * lote_padrao, 2)
            h["ultimo_evento"] = {
                "tipo": "MT5_SYNC",
                "antes": f"{len(c_int)}C/{len(v_int)}V",
                "depois": f"{qtd_c}C/{qtd_v}V",
                "em": _iso(agora),
            }
            self._ultimo_publish_flut[ativo] = (float(h.get("flutuante_pts") or 0.0), agora)
            reconciliados.append(f"{ativo}({len(c_int)}C/{len(v_int)}V->{qtd_c}C/{qtd_v}V)")

        return reconciliados

    def alvos_pm_desalinhados(
        self,
        posicoes_mt5: List[Dict[str, Any]],
        agora: Optional[float] = None,
        guarda_s: float = 2.0,
        tickets_ignorados: Optional[set] = None,
    ) -> List[Tuple[str, str, float]]:
        """Devolve [(ativo, lado, tp_pm)] quando um lado GiroHedge (+ manuais do mesmo lado)
        tem >= 2 pernas no MT5 com TP fora do PM +/- gain."""
        if not self.ativo or self.modo != "hedge_b3":
            return []
        if agora is None:
            agora = time.time()

        por_ativo_lado = self._agrupar_posicoes_giro_com_manuais(posicoes_mt5)

        pendentes: List[Tuple[str, str, float]] = []
        for (sym, lado), lista in por_ativo_lado.items():
            if self.ativos_permitidos and sym not in self.ativos_permitidos:
                continue
            if not lista:
                continue
            ultimo_ev = float(self._ultimo_evento_ts.get(sym) or 0.0)
            if ultimo_ev > 0.0 and (agora - ultimo_ev) < guarda_s:
                continue
            estado = self.ativos.get(sym) or {}
            h = estado.get("hedge") if isinstance(estado.get("hedge"), dict) else None
            last = _float(estado.get("preco")) or _float(lista[0].get("preco_atual"))
            spec = self._spec_hedge_b3(sym, last)
            tick = float(h.get("tick") or 0.0) if h else float(spec["tick"])
            gain = float(h.get("gain") or h.get("brick") or 0.0) if h else float(spec["gain"])
            if tick <= 0 or gain <= 0:
                continue
            elegiveis = [
                p for p in lista
                if not (tickets_ignorados and int(p.get("ticket") or 0) in tickets_ignorados)
            ]
            if not elegiveis:
                continue
            soma_lt = sum(_float(p.get("lote")) or 1.0 for p in elegiveis)
            if soma_lt <= 0:
                continue
            pm = sum(_float(p.get("preco_entrada")) * (_float(p.get("lote")) or 1.0) for p in elegiveis) / soma_lt
            s = 1.0 if lado == "COMPRA" else -1.0
            tp_pm = _no_ponto(pm + s * gain, tick)
            tol = max(tick * 0.5, 1e-6)
            if any(abs(_float(p.get("alvo")) - tp_pm) > tol for p in elegiveis):
                pendentes.append((sym, lado, tp_pm))
                if h and isinstance(h.get("abertas"), list):
                    for x in h["abertas"]:
                        if x.get("lado") == lado and not (
                            tickets_ignorados and int(x.get("id") or 0) in tickets_ignorados
                        ):
                            x["preco_alvo"] = tp_pm
        return pendentes

    def zerar(self, ativo: str, agora: Optional[float] = None) -> List[str]:
        """Zerar manual do ativo: fecha o giro em andamento e limpa no MT5."""
        ativo = (ativo or "").strip().upper()
        if agora is None:
            agora = time.time()
        estado = self.ativos.get(ativo)
        if estado and estado.get("hedge") and (estado["hedge"].get("abertas") or estado["hedge"].get("pendente")):
            last = _float(estado.get("preco"))
            bid = _float(estado.get("bid")) or last
            ask = _float(estado.get("ask")) or last
            self._zerar_ciclo_hedge(ativo, estado, estado["hedge"], bid, ask, last, agora, "ZERAR_MANUAL")
            return ["GIRO_ZERAR"]
        if estado and estado.get("giro"):
            giro = estado["giro"]
            ponto = _float(giro.get("ponto")) or POINTS_POR_ATIVO.get(ativo, 0.0)
            last = _float(estado.get("preco"))
            bid = _float(estado.get("bid")) or last
            ask = _float(estado.get("ask")) or last
            for bloco in giro["blocos"]:
                if bloco["status"] == "PENDENTE":
                    bloco["status"] = "CANCELADO"
                    bloco["fechado_em"] = _iso(agora)
                    self.stats["cancelados"] += 1
                elif bloco["status"] == "ABERTO":
                    saida = bid if giro["lado"] == "COMPRA" else ask
                    self._fechar_bloco(
                        ativo, giro["lado"], bloco, "EXPIRADO", saida or last, agora, ponto
                    )
            self._encerrar_giro(estado, agora)
        return ["GIRO_ZERAR"]

    def verificar_timeouts(
        self, agora: Optional[float] = None
    ) -> Tuple[bool, List[Tuple[str, List[str]]]]:
        """Fecha giros parados mesmo sem tick novo (ex.: mercado fechou)."""
        if self.modo == "hedge_b3":
            return False, []
        if agora is None:
            agora = time.time()
        mudou = False
        eventos: List[Tuple[str, List[str]]] = []
        for ativo, estado in self.ativos.items():
            giro = estado.get("giro")
            if not giro:
                continue
            if agora - float(giro.get("criado_ts") or agora) < self.timeout_s:
                continue
            ponto = _float(giro.get("ponto")) or POINTS_POR_ATIVO.get(ativo, 0.0)
            last = _float(estado.get("preco"))
            bid = _float(estado.get("bid")) or last
            ask = _float(estado.get("ask")) or last
            self._timeout_giro(ativo, estado, giro, bid, ask, last, agora, ponto)
            eventos.append((ativo, ["GIRO_ZERAR"]))
            mudou = True
        return mudou, eventos

    def resetar_dia(self, nova_data: str) -> bool:
        """Zera contadores diarios na virada do dia (00:00 BRT), preservando posicoes abertas."""
        nova_data = str(nova_data or "").strip()
        if not nova_data:
            return False
        if not self.data_pregao:
            self.data_pregao = nova_data
            return False
        if self.data_pregao == nova_data:
            return False
        self.stats = self._novo_stats()
        for estado in self.ativos.values():
            if not isinstance(estado, dict):
                continue
            h = estado.get("hedge")
            if isinstance(h, dict):
                h["tps"] = 0
                h["zeragens_zero"] = 0
                h["stops_emergencia"] = 0
                h["pnl_total_pts"] = 0.0
                h["pnl_total_brl"] = 0.0
                h["bloqueios_exaustao_compra"] = 0
                h["bloqueios_exaustao_venda"] = 0
        self.data_pregao = nova_data
        return True

    def _moeda_giro(self) -> str:
        """Determina a moeda do perfil deste Giro (BRL para B3, USD para Forex/Ouro)."""
        if _ENV_FILE and str(_ENV_FILE).lower().endswith(".env.b3"):
            return "BRL"
        ativos_ref = set(self.ativos_permitidos) | set(self.ativos.keys())
        if ativos_ref and all(a.startswith(("WIN", "IND", "WDO", "DOL", "BIT")) for a in ativos_ref):
            return "BRL"
        return "USD"

    # ------------------------------------------------------------ persistencia
    def serializar(self) -> Dict[str, Any]:
        stats = dict(self.stats)
        stats["pnl_usd_total"] = round(float(stats.get("pnl_usd_total") or 0.0), 2)
        stats["pnl_pontos_total"] = round(float(stats.get("pnl_pontos_total") or 0.0), 2)
        moeda_giro = self._moeda_giro()
        return {
            "atualizado_em": _iso(),
            "data_pregao": self.data_pregao,
            "ativo": bool(self.ativo),
            "modo": self.modo,
            "moeda": moeda_giro,
            "mercado": "B3" if moeda_giro == "BRL" else "FOREX",
            "config": {
                "modo": self.modo,
                "brick_pontos": self.brick_pontos,
                "espaco_pontos": self.espaco_pontos,
                "alvo_pontos": self.alvo_pontos,
                "stop_pontos": self.stop_pontos,
                "blocos": self.blocos,
                "timeout_s": self.timeout_s,
                "cooldown_s": self.cooldown_s,
                "lote": self.lote,
                "hedge_max_por_lado": self.hedge_max_por_lado,
                "hedge_espaco_bricks": self.hedge_espaco_bricks,
                "hedge_brick_win": self.hedge_brick_win,
                "hedge_gain_win": self.hedge_gain_win,
                "hedge_tol_win": self.hedge_tol_win,
                "hedge_brick_wdo": self.hedge_brick_wdo,
                "hedge_gain_wdo": self.hedge_gain_wdo,
                "hedge_tol_wdo": self.hedge_tol_wdo,
                "hedge_stop_emerg_wdo": self.hedge_stop_emerg_wdo,
                "hedge_stop_emerg_win": self.hedge_stop_emerg_win,
                "hedge_stop_emerg_usd": self.hedge_stop_emerg_usd,
                "hedge_stop_emerg_cooldown_s": self.hedge_stop_emerg_cooldown_s,
                "hedge_filtro_exaustao": bool(self.hedge_filtro_exaustao),
                "hedge_exaustao_ttl_s": self.hedge_exaustao_ttl_s,
                "hedge_exaustao_seq_tijolos": self.hedge_exaustao_seq_tijolos,
                "hedge_straddle_por_ativo": dict(self.hedge_straddle_por_ativo),
                "hedge_zerar_0x0_por_ativo": dict(self.hedge_zerar_0x0_por_ativo),
                "hedge_gain_por_ativo": {k: v for k, v in self.hedge_gain_por_ativo.items() if v > 0},
                "ativos_permitidos": sorted(self.ativos_permitidos),
                "blocos_custom": dict(self.blocos_custom),
            },
            "stats": stats,
            "ativos": self.ativos,
        }

    def carregar(self, dados: Dict[str, Any]) -> None:
        if not isinstance(dados, dict):
            return
        if dados.get("data_pregao"):
            self.data_pregao = str(dados.get("data_pregao")).strip()
        stats = dados.get("stats")
        if isinstance(stats, dict):
            for chave in self.stats:
                if chave in stats:
                    try:
                        self.stats[chave] = float(stats[chave]) if chave.startswith("pnl_") else int(stats[chave])
                    except (TypeError, ValueError):
                        pass
        ativos = dados.get("ativos")
        if isinstance(ativos, dict):
            for ativo, estado in ativos.items():
                if isinstance(estado, dict):
                    sym = str(ativo).strip().upper()
                    self.ativos[sym] = estado
                    if self.modo == "hedge_b3" or isinstance(estado.get("hedge"), dict):
                        self._garantir_hedge(sym, estado)
