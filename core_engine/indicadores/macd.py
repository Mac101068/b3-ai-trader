"""MACD classico 12/26/9 em bps, reutilizavel por M1, ticks e microbarras.

Unidade (igual a `ponte_macos.indicador_direcao`):
    macd_bps = (EMA_fast - EMA_slow) / preco * 10000
    sinal    = EMA9 do macd_bps
    hist     = macd_bps - sinal   (>0 = comprador, <0 = vendedor)

Dois modos de uso:

* `MACDCalculator` stateful: alimentado por preco (fechamento de barra ou tick),
  mantem as EMAs e pode ser serializado para persistir no Redis.
* `macd_fechamentos` stateless: replica a formula sobre uma lista de closes,
  util em testes e backtest.

O modo tick usa `deadzone_bps` para ignorar ruido de spread e `max_age_s` para
considerar a amostra vencida quando o feed para; nada aqui toma decisao de ordem.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class MACDParams:
    """Parametros do MACD. Os periodos seguem o padrao 12/26/9."""

    fast: int = 12
    slow: int = 26
    signal: int = 9
    # Amostras necessarias antes de o lado/virada serem considerados validos.
    min_amostras: int = 30
    # Ignora atualizacoes com variacao relativa menor que isto (bps); 0 = ligado.
    deadzone_bps: float = 0.0
    # Idade maxima da ultima amostra em segundos; 0 = sem expiracao.
    max_age_s: float = 0.0


def _alpha(periodo: int) -> float:
    return 2.0 / (periodo + 1.0)


class MACDCalculator:
    """Calculadora incremental do MACD em bps com estado restauravel."""

    def __init__(self, params: Optional[MACDParams] = None) -> None:
        self.p = params or MACDParams()
        self._pc: Optional[float] = None
        self._pl: Optional[float] = None
        self._sc: float = 0.0
        self.n: int = 0
        self.macd: float = 0.0
        self.sinal: float = 0.0
        self.hist: float = 0.0
        # 1 = comprador, -1 = vendedor, 0 = indefinido (so vale apos pronto).
        self.lado: int = 0
        self.viradas: int = 0
        self.ultimo_ts: Optional[float] = None
        self.ultimo_preco: Optional[float] = None

    @property
    def pronto(self) -> bool:
        """True quando ha amostras suficientes para confiar no lado."""
        return self.n >= self.p.min_amostras

    def valido(self, agora: Optional[float] = None) -> bool:
        """Pronto e dentro da idade maxima da amostra (quando max_age_s > 0)."""
        if not self.pronto:
            return False
        if self.p.max_age_s <= 0.0 or self.ultimo_ts is None:
            return True
        agora = agora if agora is not None else time.time()
        return agora - self.ultimo_ts <= self.p.max_age_s

    def atualizar(self, preco: float, ts: Optional[float] = None) -> Dict[str, Any]:
        """Alimenta um preco (close de barra ou mid de tick) e devolve o snapshot."""
        try:
            preco_f = float(preco)
        except (TypeError, ValueError):
            return self.snapshot()
        if preco_f <= 0.0:
            return self.snapshot()
        ts = ts if ts is not None else time.time()

        # Deadzone: ignora microvariacoes de spread no modo tick.
        if (
            self.ultimo_preco is not None
            and self.ultimo_preco > 0.0
            and self.p.deadzone_bps > 0.0
        ):
            delta_bps = abs(preco_f - self.ultimo_preco) / self.ultimo_preco * 10000.0
            if delta_bps < self.p.deadzone_bps:
                return self.snapshot()

        if self._pc is None or self._pl is None:
            self._pc = preco_f
            self._pl = preco_f
            self._sc = 0.0
        else:
            af = _alpha(self.p.fast)
            al = _alpha(self.p.slow)
            self._pc = preco_f * af + self._pc * (1.0 - af)
            self._pl = preco_f * al + self._pl * (1.0 - al)

        self.n += 1
        self.macd = (self._pc - self._pl) / preco_f * 10000.0
        asig = _alpha(self.p.signal)
        self._sc = self.macd * asig + self._sc * (1.0 - asig)
        self.sinal = self._sc
        self.hist = self.macd - self._sc

        novo_lado = 1 if self.hist > 0.0 else (-1 if self.hist < 0.0 else 0)
        if self.pronto:
            if novo_lado != 0 and self.lado != 0 and novo_lado != self.lado:
                self.viradas += 1
            if novo_lado != 0:
                self.lado = novo_lado

        self.ultimo_ts = float(ts)
        self.ultimo_preco = preco_f
        return self.snapshot()

    def snapshot(self) -> Dict[str, Any]:
        """Visao simples e serializavel do estado atual."""
        return {
            "macd": round(self.macd, 4),
            "sinal": round(self.sinal, 4),
            "hist": round(self.hist, 4),
            "pronto": self.pronto,
            "valido": self.valido(),
            "amostras": self.n,
            "lado": self.lado,
            "viradas": self.viradas,
            "ultimo_ts": self.ultimo_ts,
        }

    def to_state(self) -> Dict[str, Any]:
        """Estado completo para persistencia (EMAs e contadores)."""
        return {
            "pc": self._pc,
            "pl": self._pl,
            "sc": self._sc,
            "n": self.n,
            "macd": self.macd,
            "sinal": self.sinal,
            "hist": self.hist,
            "lado": self.lado,
            "viradas": self.viradas,
            "ultimo_ts": self.ultimo_ts,
            "ultimo_preco": self.ultimo_preco,
            "params": asdict(self.p),
        }

    @classmethod
    def from_state(cls, estado: Dict[str, Any]) -> "MACDCalculator":
        """Restaura um calculador a partir de `to_state`."""
        dados = dict(estado or {})
        params_brutos = dados.get("params") or {}
        campos = MACDParams.__dataclass_fields__.keys()
        params = MACDParams(**{k: v for k, v in params_brutos.items() if k in campos})
        calc = cls(params)
        calc._pc = dados.get("pc")
        calc._pl = dados.get("pl")
        calc._sc = float(dados.get("sc") or 0.0)
        calc.n = int(dados.get("n") or 0)
        calc.macd = float(dados.get("macd") or 0.0)
        calc.sinal = float(dados.get("sinal") or 0.0)
        calc.hist = float(dados.get("hist") or 0.0)
        calc.lado = int(dados.get("lado") or 0)
        calc.viradas = int(dados.get("viradas") or 0)
        calc.ultimo_ts = dados.get("ultimo_ts")
        calc.ultimo_preco = dados.get("ultimo_preco")
        return calc


def macd_fechamentos(
    closes: List[float],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> Dict[str, Any]:
    """MACD stateless sobre uma lista de fechamentos (mesma formula da ponte M1).

    Usado por testes e backtest; o motor usa `MACDCalculator` quando o estado
    precisa persistir entre snapshots.
    """
    if not closes:
        return {"macd": 0.0, "sinal": 0.0, "hist": 0.0}

    af = _alpha(fast)
    al = _alpha(slow)
    asig = _alpha(signal)
    pc = pl = float(closes[0])
    sc = 0.0
    macd_bps = 0.0
    hist = 0.0
    for px in closes:
        try:
            preco = float(px)
        except (TypeError, ValueError):
            continue
        if preco <= 0.0:
            continue
        pc = preco * af + pc * (1.0 - af)
        pl = preco * al + pl * (1.0 - al)
        macd_bps = (pc - pl) / preco * 10000.0
        sc = macd_bps * asig + sc * (1.0 - asig)
        hist = macd_bps - sc
    return {
        "macd": round(macd_bps, 4),
        "sinal": round(sc, 4),
        "hist": round(hist, 4),
    }
