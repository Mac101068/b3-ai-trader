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


def _resolver_env_file() -> Optional[str]:
    for i, arg in enumerate(sys.argv[1:], start=1):
        if arg == "--env-file" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if arg.startswith("--env-file="):
            return arg.split("=", 1)[1]
    return os.getenv("B3_ENV_FILE") or None


_ENV_FILE = _resolver_env_file()
load_dotenv(_ENV_FILE, override=bool(_ENV_FILE)) if _ENV_FILE else load_dotenv()

POINTS_POR_ATIVO = {
    "USTEC": 0.01,
    "US500": 0.01,
    "HK50": 0.01,
    "USDBRL": 0.0001,
    "BTCUSD": 0.01,
    "XAUUSD": 0.01,
    "USDJPY": 0.001,
    "AUDJPY": 0.001,
    "CADJPY": 0.001,
    "NZDJPY": 0.001,
    "SGDJPY": 0.001,
    "EURUSD": 0.00001,
    "GBPUSD": 0.00001,
    "AUDUSD": 0.00001,
    "AUDCAD": 0.00001,
    "USDCAD": 0.00001,
    "USDCHF": 0.00001,
}

CONTRATO_UNIDADES = {
    "USTEC": 1.0,
    "US500": 1.0,
    "HK50": 1.0,
    "BTCUSD": 1.0,
    "USDJPY": 100000.0,
    "AUDJPY": 100000.0,
    "CADJPY": 100000.0,
    "NZDJPY": 100000.0,
    "SGDJPY": 100000.0,
    "EURUSD": 100000.0,
    "GBPUSD": 100000.0,
    "XAUUSD": 100.0,
    "USDBRL": 1.0,
    "AUDUSD": 100000.0,
    "USDCHF": 100000.0,
    "AUDCAD": 100000.0,
    "USDCAD": 100000.0,
}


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
    brick_pontos = _env_float("EXECUTOR_GIRO_BRICK_PONTOS", 10.0, 0.1)
    espaco_pontos = _env_float("EXECUTOR_GIRO_ESPACO_PONTOS", 10.0, 0.1)
    alvo_pontos = _env_float("EXECUTOR_GIRO_ALVO_PONTOS", 20.0, 0.1)
    stop_pontos = _env_float("EXECUTOR_GIRO_STOP_PONTOS", 5.0, 0.1)
    blocos = max(1, int(_env_float("EXECUTOR_GIRO_BLOCOS", 1.0, 1.0)))
    timeout_s = _env_float("EXECUTOR_GIRO_TIMEOUT_S", 300.0, 1.0)
    cooldown_s = _env_float("EXECUTOR_GIRO_COOLDOWN_S", 90.0, 0.0)
    # Parametros especificos do modo hedge_b3 (unidades de preco reais: WIN=50pts, WDO=2pts)
    hedge_max_por_lado = max(1, int(_env_float("EXECUTOR_GIRO_HEDGE_MAX_LADO", 1.0, 1.0)))
    hedge_brick_win = _env_float("EXECUTOR_GIRO_HEDGE_BRICK_WIN", 50.0, 5.0)
    hedge_gain_win = _env_float("EXECUTOR_GIRO_HEDGE_GAIN_WIN", 50.0, 5.0)
    hedge_tol_win = _env_float("EXECUTOR_GIRO_HEDGE_TOL_WIN", 5.0, 0.0)
    hedge_brick_wdo = _env_float("EXECUTOR_GIRO_HEDGE_BRICK_WDO", 2.0, 0.5)
    hedge_gain_wdo = _env_float("EXECUTOR_GIRO_HEDGE_GAIN_WDO", 2.0, 0.5)
    hedge_tol_wdo = _env_float("EXECUTOR_GIRO_HEDGE_TOL_WDO", 0.5, 0.0)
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

        if self.modo == "hedge_b3":
            return self._processar_hedge_b3(ativo, estado, payload, bid, ask, last, pausado, agora)

        mudou = False
        comandos: List[str] = []

        # ------------------------------------------------ Renko (tijolos)
        renko = estado.setdefault(
            "renko", {"preco_base": None, "direcao": None, "tijolos": 0}
        )
        base = _float(renko.get("preco_base"))
        brick = self.brick_pontos * ponto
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
    def _spec_hedge_b3(self, ativo: str) -> Dict[str, Any]:
        """Parametros reais da B3 em unidade de preco (WIN=50pts/R$0,20; WDO=2pts/R$10)."""
        u = (ativo or "").strip().upper()
        if u.startswith("WDO") or u.startswith("DOL"):
            return {
                "brick": self.hedge_brick_wdo,
                "gain": self.hedge_gain_wdo,
                "tol_zero": self.hedge_tol_wdo,
                "tick": 0.5,
                "val_ponto": 10.0,
                "moeda": "BRL",
            }
        # Padrao WIN / IND
        return {
            "brick": self.hedge_brick_win,
            "gain": self.hedge_gain_win,
            "tol_zero": self.hedge_tol_win,
            "tick": 5.0,
            "val_ponto": 0.20,
            "moeda": "BRL",
        }

    def _garantir_hedge(self, ativo: str, estado: Dict[str, Any]) -> Dict[str, Any]:
        spec = self._spec_hedge_b3(ativo)
        h = estado.get("hedge")
        if not isinstance(h, dict):
            h = {
                "modo": "hedge_b3",
                "brick": spec["brick"],
                "gain": spec["gain"],
                "tol_zero": spec["tol_zero"],
                "tick": spec["tick"],
                "val_ponto": spec["val_ponto"],
                "moeda": spec["moeda"],
                "max_por_lado": self.hedge_max_por_lado,
                "abertas": [],
                "pendente": None,
                "realizado_ciclo_pts": 0.0,
                "flutuante_pts": 0.0,
                "pnl_ciclo_pts": 0.0,
                "pnl_ciclo_brl": 0.0,
                "houve_hedge": False,
                "tps": 0,
                "zeragens_zero": 0,
                "pnl_total_pts": 0.0,
                "pnl_total_brl": 0.0,
                "ultimo_evento": None,
                "seq": 0,
            }
            estado["hedge"] = h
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
        fl_pts = 0.0
        for p in h["abertas"]:
            saida = (bid if p["lado"] == "COMPRA" else ask) or last
            s = 1.0 if p["lado"] == "COMPRA" else -1.0
            fl_pts += (saida - float(p["preco_entrada"])) * s
        fl_brl = fl_pts * val_pt * lote
        h["pnl_total_pts"] = round(float(h.get("pnl_total_pts") or 0.0) + fl_pts, 2)
        h["pnl_total_brl"] = round(float(h.get("pnl_total_brl") or 0.0) + fl_brl, 2)
        self.stats["pnl_pontos_total"] = round(float(self.stats["pnl_pontos_total"]) + fl_pts, 2)
        self.stats["pnl_usd_total"] = round(float(self.stats["pnl_usd_total"]) + fl_brl, 2)
        if motivo == "ZERO_CICLO":
            h["zeragens_zero"] = int(h.get("zeragens_zero") or 0) + 1
            self.stats["zeragens_zero"] = int(self.stats.get("zeragens_zero") or 0) + 1
        else:
            self.stats["expirados"] = int(self.stats.get("expirados") or 0) + len(h["abertas"])
        h["abertas"] = []
        h["pendente"] = None
        h["realizado_ciclo_pts"] = 0.0
        h["flutuante_pts"] = 0.0
        h["pnl_ciclo_pts"] = 0.0
        h["pnl_ciclo_brl"] = 0.0
        h["houve_hedge"] = False
        h["ultimo_evento"] = {
            "tipo": motivo,
            "preco": round(last, 4),
            "fl_pts": round(fl_pts, 2),
            "em": _iso(agora),
        }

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
    ) -> Tuple[bool, List[str]]:
        """Giro Hedge Renko B3:
        - WIN: bloco 50 pts, gain 50 pts, sem stop.
        - WDO: bloco 2 pts, gain 2 pts, sem stop.
        - Fechou bloco positivo -> COMPRA (+gain) e ordem limite oposta no fechamento do proximo bloco negativo.
        - Fechou bloco negativo -> VENDA (-gain) e ordem limite oposta no fechamento do proximo bloco positivo.
        - Sempre hedgeado; quando perda do ciclo chega proximo de zero (realizado_ciclo + flutuante >= -tol_zero), zera tudo.
        """
        h = self._garantir_hedge(ativo, estado)
        brick = float(h["brick"])
        gain = float(h["gain"])
        tol_zero = float(h["tol_zero"])
        tick = float(h["tick"])
        val_pt = float(h["val_ponto"])
        max_lado = int(h["max_por_lado"])
        lote = self.lote_por_ativo.get(ativo, self.lote)
        dentro_horario = bool(payload.get("dentro_horario", True))

        mudou = False
        comandos: List[str] = []

        # Fora da janela B3 (ex.: fechamento 17:15): zera posicoes abertas e nao abre novas.
        if not dentro_horario:
            if h["abertas"] or h["pendente"]:
                self._zerar_ciclo_hedge(ativo, estado, h, bid, ask, last, agora, "FECHAMENTO_B3")
                comandos.append("GIRO_ZERAR")
                mudou = True
            return mudou, comandos

        renko = estado.setdefault("renko", {"preco_base": None, "direcao": None, "tijolos": 0})
        base = _float(renko.get("preco_base"))
        if base <= 0:
            renko["preco_base"] = _no_ponto(last, tick)
            return True, []

        def _abrir_perna(lado_p: str, px_ref: float, origem: str) -> None:
            nonlocal mudou
            cont = sum(1 for x in h["abertas"] if x["lado"] == lado_p)
            if cont >= max_lado:
                return
            ent = (ask if lado_p == "COMPRA" else bid) or px_ref
            ent = _no_ponto(ent, tick)
            s = 1.0 if lado_p == "COMPRA" else -1.0
            alvo = _no_ponto(ent + s * gain, tick)
            h["seq"] = int(h.get("seq") or 0) + 1
            h["abertas"].append({
                "id": h["seq"],
                "lado": lado_p,
                "origem": origem,
                "lote": lote,
                "preco_entrada": ent,
                "preco_alvo": alvo,
                "preco_stop": None,
                "aberto_em": _iso(agora),
            })
            if len({x["lado"] for x in h["abertas"]}) >= 2:
                h["houve_hedge"] = True
            self.stats["blocos"] = int(self.stats.get("blocos") or 0) + 1
            self.stats["giros"] = int(self.stats.get("giros") or 0) + 1
            h["ultimo_evento"] = {"tipo": f"ABRIU_{lado_p}", "origem": origem, "preco": ent, "alvo": alvo, "em": _iso(agora)}
            mudou = True

        # 1) Verifica se ordem limite pendente no fechamento do bloco oposto foi acionada
        pend = h.get("pendente")
        if isinstance(pend, dict) and not pausado:
            lado_pend = str(pend.get("lado") or "")
            px_pend = float(pend.get("preco") or 0.0)
            disparou = (last <= px_pend + 1e-9) if lado_pend == "VENDA" else (last >= px_pend - 1e-9)
            if disparou:
                _abrir_perna(lado_pend, px_pend, "LIMITE_HEDGE")
                h["pendente"] = None
                mudou = True

        # 2) Verifica alvos (TP sem stop) de todas as pernas abertas
        lados_tp_tick = set()
        if h["abertas"]:
            mantidas = []
            for p in h["abertas"]:
                px_saida = (bid if p["lado"] == "COMPRA" else ask) or last
                bateu = (px_saida >= float(p["preco_alvo"]) - 1e-9) if p["lado"] == "COMPRA" else (px_saida <= float(p["preco_alvo"]) + 1e-9)
                if bateu:
                    lados_tp_tick.add(p["lado"])
                    s = 1.0 if p["lado"] == "COMPRA" else -1.0
                    pts = (float(p["preco_alvo"]) - float(p["preco_entrada"])) * s
                    brl = pts * val_pt * float(p.get("lote") or lote)
                    h["realizado_ciclo_pts"] = round(float(h.get("realizado_ciclo_pts") or 0.0) + pts, 2)
                    h["pnl_total_pts"] = round(float(h.get("pnl_total_pts") or 0.0) + pts, 2)
                    h["pnl_total_brl"] = round(float(h.get("pnl_total_brl") or 0.0) + brl, 2)
                    h["tps"] = int(h.get("tps") or 0) + 1
                    self.stats["acertos"] = int(self.stats.get("acertos") or 0) + 1
                    self.stats["pnl_pontos_total"] = round(float(self.stats["pnl_pontos_total"]) + pts, 2)
                    self.stats["pnl_usd_total"] = round(float(self.stats["pnl_usd_total"]) + brl, 2)
                    h["ultimo_evento"] = {"tipo": f"TP_{p['lado']}", "pts": round(pts, 2), "brl": round(brl, 2), "em": _iso(agora)}
                    mudou = True
                else:
                    mantidas.append(p)
            h["abertas"] = mantidas
            if not h["abertas"]:
                h["realizado_ciclo_pts"] = 0.0
                h["houve_hedge"] = False

        # 3) Calcula flutuante e aplica zeragem de ciclo quando perda chegar proximo de zero
        fl_pts = 0.0
        for p in h["abertas"]:
            px_mark = (bid if p["lado"] == "COMPRA" else ask) or last
            s = 1.0 if p["lado"] == "COMPRA" else -1.0
            p["pnl_pts"] = round((px_mark - float(p["preco_entrada"])) * s, 2)
            p["pnl_brl"] = round(p["pnl_pts"] * val_pt * float(p.get("lote") or lote), 2)
            fl_pts += p["pnl_pts"]
        pnl_ciclo_pts = round(float(h.get("realizado_ciclo_pts") or 0.0) + fl_pts, 2)
        h["flutuante_pts"] = round(fl_pts, 2)
        h["pnl_ciclo_pts"] = pnl_ciclo_pts
        h["pnl_ciclo_brl"] = round(pnl_ciclo_pts * val_pt * lote, 2)

        if h["abertas"] and h.get("houve_hedge") and pnl_ciclo_pts >= -tol_zero:
            self._zerar_ciclo_hedge(ativo, estado, h, bid, ask, last, agora, "ZERO_CICLO")
            comandos.append("GIRO_ZERAR")
            mudou = True

        # 4) Atualiza tijolos Renko: fechou bloco positivo -> compra + limite oposta no proximo bloco (e vice-versa)
        for _ in range(30):
            if last >= base + brick - 1e-9:
                base = _no_ponto(base + brick, tick)
                renko["direcao"] = "COMPRA"
                renko["tijolos"] = int(renko.get("tijolos") or 0) + 1
                self.stats["tijolos"] = int(self.stats.get("tijolos") or 0) + 1
                self.stats["sinais"] = int(self.stats.get("sinais") or 0) + 1
                estado["ultimo_sinal"] = {"lado": "COMPRA", "preco": base, "em": _iso(agora), "ts": agora}
                if not pausado:
                    # Se acabou de bater TP de COMPRA com VENDA presa (hedge), agenda limite no proximo bloco
                    # para permitir zeragem no zero-a-zero caso o mercado recue 1 bloco.
                    if "COMPRA" in lados_tp_tick and h["abertas"]:
                        px_lim = _no_ponto(base + brick, tick)
                        h["pendente"] = {
                            "lado": "COMPRA",
                            "preco": px_lim,
                            "preco_alvo": _no_ponto(px_lim + gain, tick),
                            "criado_em": _iso(agora),
                        }
                    else:
                        _abrir_perna("COMPRA", base, "RENKO_ALTA")
                        px_lim = _no_ponto(base - brick, tick)
                        h["pendente"] = {
                            "lado": "VENDA",
                            "preco": px_lim,
                            "preco_alvo": _no_ponto(px_lim - gain, tick),
                            "criado_em": _iso(agora),
                        }
                mudou = True
            elif last <= base - brick + 1e-9:
                base = _no_ponto(base - brick, tick)
                renko["direcao"] = "VENDA"
                renko["tijolos"] = int(renko.get("tijolos") or 0) + 1
                self.stats["tijolos"] = int(self.stats.get("tijolos") or 0) + 1
                self.stats["sinais"] = int(self.stats.get("sinais") or 0) + 1
                estado["ultimo_sinal"] = {"lado": "VENDA", "preco": base, "em": _iso(agora), "ts": agora}
                if not pausado:
                    if "VENDA" in lados_tp_tick and h["abertas"]:
                        px_lim = _no_ponto(base - brick, tick)
                        h["pendente"] = {
                            "lado": "VENDA",
                            "preco": px_lim,
                            "preco_alvo": _no_ponto(px_lim - gain, tick),
                            "criado_em": _iso(agora),
                        }
                    else:
                        _abrir_perna("VENDA", base, "RENKO_BAIXA")
                        px_lim = _no_ponto(base + brick, tick)
                        h["pendente"] = {
                            "lado": "COMPRA",
                            "preco": px_lim,
                            "preco_alvo": _no_ponto(px_lim + gain, tick),
                            "criado_em": _iso(agora),
                        }
                mudou = True
            else:
                break
        renko["preco_base"] = base
        return mudou, comandos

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

    # ------------------------------------------------------------ persistencia
    def serializar(self) -> Dict[str, Any]:
        stats = dict(self.stats)
        stats["pnl_usd_total"] = round(float(stats.get("pnl_usd_total") or 0.0), 2)
        stats["pnl_pontos_total"] = round(float(stats.get("pnl_pontos_total") or 0.0), 2)
        return {
            "atualizado_em": _iso(),
            "ativo": bool(self.ativo),
            "modo": self.modo,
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
                "hedge_brick_win": self.hedge_brick_win,
                "hedge_gain_win": self.hedge_gain_win,
                "hedge_tol_win": self.hedge_tol_win,
                "hedge_brick_wdo": self.hedge_brick_wdo,
                "hedge_gain_wdo": self.hedge_gain_wdo,
                "hedge_tol_wdo": self.hedge_tol_wdo,
            },
            "stats": stats,
            "ativos": self.ativos,
        }

    def carregar(self, dados: Dict[str, Any]) -> None:
        if not isinstance(dados, dict):
            return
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
                    self.ativos[str(ativo).strip().upper()] = estado
