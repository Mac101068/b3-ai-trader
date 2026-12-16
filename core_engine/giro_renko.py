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
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

POINTS_POR_ATIVO = {
    "USTEC": 0.1,
    "US500": 0.01,
    "USDBRL": 0.0001,
    "BTCUSD": 0.01,
    "USDJPY": 0.001,
    "AUDJPY": 0.001,
    "CADJPY": 0.001,
    "NZDJPY": 0.001,
    "SGDJPY": 0.001,
}

CONTRATO_UNIDADES = {
    "USTEC": 1.0,
    "US500": 1.0,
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
    brick_pontos = _env_float("EXECUTOR_GIRO_BRICK_PONTOS", 10.0, 0.1)
    espaco_pontos = _env_float("EXECUTOR_GIRO_ESPACO_PONTOS", 10.0, 0.1)
    alvo_pontos = _env_float("EXECUTOR_GIRO_ALVO_PONTOS", 20.0, 0.1)
    stop_pontos = _env_float("EXECUTOR_GIRO_STOP_PONTOS", 5.0, 0.1)
    blocos = max(1, int(_env_float("EXECUTOR_GIRO_BLOCOS", 1.0, 1.0)))
    timeout_s = _env_float("EXECUTOR_GIRO_TIMEOUT_S", 300.0, 1.0)
    cooldown_s = _env_float("EXECUTOR_GIRO_COOLDOWN_S", 90.0, 0.0)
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
            os.getenv(f"EXECUTOR_LOTE_{ativo}", "0.01" if ativo == "XAUUSD" else ("0.1" if ativo in ["USDJPY","AUDJPY","CADJPY","NZDJPY","SGDJPY","EURUSD","GBPUSD","AUDUSD","USDCHF","AUDCAD"] else ("0.01" if ativo == "BTCUSD" else "1.0")))
        ))
        for ativo in [
            "USTEC", "US500", "BTCUSD", "USDJPY", "AUDJPY", "CADJPY",
            "NZDJPY", "SGDJPY", "EURUSD", "GBPUSD", "XAUUSD", "USDBRL",
            "AUDUSD", "USDCHF", "AUDCAD",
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

    def zerar(self, ativo: str, agora: Optional[float] = None) -> List[str]:
        """Zerar manual do ativo: fecha o giro em andamento e limpa no MT5."""
        ativo = (ativo or "").strip().upper()
        if agora is None:
            agora = time.time()
        estado = self.ativos.get(ativo)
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
            "config": {
                "brick_pontos": self.brick_pontos,
                "espaco_pontos": self.espaco_pontos,
                "alvo_pontos": self.alvo_pontos,
                "stop_pontos": self.stop_pontos,
                "blocos": self.blocos,
                "timeout_s": self.timeout_s,
                "cooldown_s": self.cooldown_s,
                "lote": self.lote,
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
