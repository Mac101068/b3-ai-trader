"""Auto-Calibrador por Regime de Frequencia (Camada Segura e Reversivel).

Mede a frequencia real do mercado por ativo durante o pregao usando dados ja
disponiveis no Redis (velas M1, telemetria, custos round-trip reais) e classifica
cada ativo em um de quatro regimes:

    - BAIXA:   mercado calmo/lento (ex. sessao asiatica)
    - NORMAL:  faixa tipica do ativo (mantem calibracao base)
    - ALTA:    volatilidade/frequencia elevada (ex. abertura NY/B3)
    - EXTREMO: pico de ATR ou spread anomalo (ex. noticia / payroll)

Principios de seguranca obrigatorios:
    1. Nunca sobrescreve a configuracao base manual (``b3:config:renko`` ou
       ``b3:config:seguranca``). Mantem ``base`` separado de ``efetivo``.
    2. Padrao inicial e ``SUGERIR`` (shadow mode): mede, aplica histerese,
       cooldown e grava historico de aprendizado em JSONL/Redis sem tocar em
       nenhuma ordem ou parametro real.
    3. Em ``AUTO`` (ativado explicitamente pelo operador, global ou por ativo),
       aplica somente dentro de bandas rigidas (clamp), acima do piso economico
       de ``2.5x custo RT`` e respeitando o tick real da B3 (WIN=5, WDO=0.5).
    4. Histerese temporal (confirmacao consecutiva) + cooldown minimo evitam
       "efeito serrote".
    5. Ao sair de ``AUTO`` ou acionar reversao, restaura imediatamente os
       parametros ``base`` do ativo.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from backend_api.otimizador_renko import (
        CUSTO_RT_BPS_POR_ATIVO,
        CUSTO_RT_PADRAO_BPS,
        MULT_PISO_ECONOMICO,
        TICK_POR_ATIVO,
    )
except Exception:  # pragma: no cover - fallback caso rode fora da raiz
    CUSTO_RT_BPS_POR_ATIVO = {
        "AUDCAD": 1.80, "AUDUSD": 1.60, "BTCUSD": 2.50, "EURUSD": 0.90,
        "GBPUSD": 0.90, "USDCAD": 1.20, "USDCHF": 1.20, "USDJPY": 1.00,
        "XAUUSD": 0.80, "USTEC": 0.60, "US500": 0.70, "WIN": 0.50, "WDO": 1.30,
    }
    CUSTO_RT_PADRAO_BPS = 1.20
    MULT_PISO_ECONOMICO = 2.5
    TICK_POR_ATIVO = {"WIN": 5.0, "IND": 5.0, "WDO": 0.5, "DOL": 0.5}

MODOS_VALIDOS = ("OFF", "SUGERIR", "AUTO")
REGIMES_VALIDOS = ("FECHADO", "BAIXA", "NORMAL", "ALTA", "EXTREMO")
IDADE_VELA_FECHADO_S = 300.0     # > 5 min sem vela M1 nova + sem bricks = mercado fechado

# Parametros de estabilidade (anti-serrote)
JANELA_CURTA_M1 = 15        # ultimos 15 min
JANELA_LONGA_M1 = 120       # referencia 2h
MIN_VELAS_PARA_CLASSIFICAR = 12
CONFIRMACAO_REGIME_S = 180.0     # 3 min sustentando novo regime
COOLDOWN_AJUSTE_S = 600.0        # 10 min entre ajustes normais
COOLDOWN_EXTREMO_S = 60.0        # protecao mais rapida ao entrar em EXTREMO

# Bandas duras (clamp) em relacao a base manual
BRICK_MIN_MULT = 0.65
BRICK_MAX_MULT = 2.00
SEG_MIN_MULT = 0.75
SEG_MAX_MULT = 1.80
ESPACO_MIN = 1.0
ESPACO_MAX = 4.0

# Multiplicadores alvo por regime (somente aplicados se confirmados e clamped)
PERFIL_REGIME: Dict[str, Dict[str, Any]] = {
    "FECHADO": {"brick_mult": 1.00, "espaco_delta": 0.0, "seg_mult": 1.00, "pausar_extremo": False},
    "BAIXA":   {"brick_mult": 0.80, "espaco_delta": 0.0, "seg_mult": 0.85, "pausar_extremo": False},
    "NORMAL":  {"brick_mult": 1.00, "espaco_delta": 0.0, "seg_mult": 1.00, "pausar_extremo": False},
    "ALTA":    {"brick_mult": 1.35, "espaco_delta": 0.5, "seg_mult": 1.30, "pausar_extremo": False},
    "EXTREMO": {"brick_mult": 1.75, "espaco_delta": 1.0, "seg_mult": 1.60, "pausar_extremo": True},
}

CHAVE_AUTOCAL_CONFIG = "b3:config:autocalibrador"
CHAVE_AUTOCAL_ESTADO = "b3:estado:autocalibrador"
CHAVE_AUTOCAL_HIST = "b3:autocalibrador:historico"
MAX_HISTORICO_REDIS = 200


def _agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _custo_rt_bps(ativo: str) -> float:
    sym = str(ativo or "").strip().upper()
    if sym in CUSTO_RT_BPS_POR_ATIVO:
        return float(CUSTO_RT_BPS_POR_ATIVO[sym])
    if sym.startswith(("WIN", "IND")):
        return float(CUSTO_RT_BPS_POR_ATIVO["WIN"])
    if sym.startswith(("WDO", "DOL")):
        return float(CUSTO_RT_BPS_POR_ATIVO["WDO"])
    return float(CUSTO_RT_PADRAO_BPS)


def _tick_b3(ativo: str) -> float:
    sym = str(ativo or "").strip().upper()
    if sym.startswith(("WIN", "IND")):
        return float(TICK_POR_ATIVO["WIN"])
    if sym.startswith(("WDO", "DOL")):
        return float(TICK_POR_ATIVO["WDO"])
    return 0.0


def _arredondar_brick(valor: float, ativo: str, ref_preco: float) -> float:
    """Arredonda o brick respeitando tick real B3 ou casas tipicas do ativo."""
    v = float(valor or 0.0)
    if not math.isfinite(v) or v <= 0:
        return 0.0
    tick = _tick_b3(ativo)
    if tick > 0:
        passos = max(1, round(v / tick))
        return round(passos * tick, 4)
    sym = str(ativo or "").strip().upper()
    if sym == "BTCUSD":
        return round(v, 0) if v >= 10 else round(v, 2)
    if sym in ("USTEC", "US500", "HK50"):
        return round(v, 2) if v < 5 else round(v * 2.0) / 2.0
    if sym == "XAUUSD":
        return round(v, 2)
    if sym.endswith("JPY"):
        return round(v, 3)
    if ref_preco > 0 and ref_preco < 20:
        return round(v, 5)
    return round(v, 4)


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        fv = float(v)
        return fv if math.isfinite(fv) else default
    except (TypeError, ValueError):
        return default


def calcular_metricas_frequencia(
    ativo: str,
    velas_m1: Optional[List[Dict[str, Any]]],
    telemetria: Optional[Dict[str, Any]],
    brick_ref: float,
    agora_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """Calcula indicadores objetivos de frequencia e volatilidade do ativo."""
    tele = telemetria if isinstance(telemetria, dict) else {}
    velas = [v for v in (velas_m1 or []) if isinstance(v, dict)]
    n = len(velas)
    ranges: List[float] = []
    fechamentos: List[float] = []
    ultimo_ts_vela = 0.0
    for v in velas:
        h = _safe_float(v.get("h"))
        lo = _safe_float(v.get("l"))
        c = _safe_float(v.get("c"))
        tv = _safe_float(v.get("t") or v.get("time"))
        if tv > ultimo_ts_vela:
            ultimo_ts_vela = tv
        if c > 0:
            fechamentos.append(c)
        if h > 0 and lo > 0 and h >= lo:
            ranges.append(h - lo)

    last_px = _safe_float(tele.get("last"))
    if last_px <= 0 and fechamentos:
        last_px = fechamentos[-1]

    atr_curto = sum(ranges[-JANELA_CURTA_M1:]) / min(len(ranges), JANELA_CURTA_M1) if ranges else 0.0
    ref_ranges = ranges[-JANELA_LONGA_M1:] if ranges else []
    atr_longo = sum(ref_ranges) / len(ref_ranges) if ref_ranges else 0.0

    # Prioriza atr_ratio calculado na telemetria quando presente e valido
    atr_ratio_tele = _safe_float(tele.get("atr_ratio"), 0.0)
    if atr_ratio_tele > 0:
        atr_ratio = atr_ratio_tele
        fonte_atr = "telemetria"
    elif atr_longo > 1e-12 and len(ref_ranges) >= MIN_VELAS_PARA_CLASSIFICAR:
        atr_ratio = atr_curto / atr_longo
        fonte_atr = "velas_m1"
    else:
        atr_ratio = 1.0
        fonte_atr = "indisponivel"

    # Conta tijolos Renko por minuto nas janelas curta e longa
    bricks_min_curto = 0.0
    bricks_min_longo = 0.0
    extensao_media_pts = 0.0
    conv_alta_pct: Optional[float] = None
    conv_baixa_pct: Optional[float] = None
    total_bricks = 0

    def _contar_bricks(serie: List[float], bk: float) -> Tuple[int, float, Optional[float], Optional[float]]:
        if len(serie) < 2 or bk <= 0:
            return 0, 0.0, None, None
        dirs: List[int] = []
        ref = serie[0]
        for px in serie[1:]:
            if not math.isfinite(px) or px <= 0:
                continue
            passos = 0
            while px - ref >= bk and passos < 50:
                ref += bk
                dirs.append(1)
                passos += 1
            while ref - px >= bk and passos < 50:
                ref -= bk
                dirs.append(-1)
                passos += 1
        if not dirs:
            return 0, 0.0, None, None
        altas_tot = altas_c = baixas_tot = baixas_c = 0
        pernas: List[int] = []
        run = 1
        for i in range(1, len(dirs)):
            if dirs[i - 1] == 1:
                altas_tot += 1
                if dirs[i] == 1:
                    altas_c += 1
            else:
                baixas_tot += 1
                if dirs[i] == -1:
                    baixas_c += 1
            if dirs[i] == dirs[i - 1]:
                run += 1
            else:
                pernas.append(run)
                run = 1
        pernas.append(run)
        ext = (sum(pernas) / len(pernas)) * bk if pernas else 0.0
        ca = round((altas_c / altas_tot) * 100.0, 1) if altas_tot > 0 else None
        cb = round((baixas_c / baixas_tot) * 100.0, 1) if baixas_tot > 0 else None
        return len(dirs), round(ext, 6), ca, cb

    if brick_ref > 0 and len(fechamentos) >= 2:
        serie_l = fechamentos[-JANELA_LONGA_M1:]
        serie_c = fechamentos[-JANELA_CURTA_M1:]
        total_bricks, extensao_media_pts, conv_alta_pct, conv_baixa_pct = _contar_bricks(serie_l, brick_ref)
        b_curto, _, _, _ = _contar_bricks(serie_c, brick_ref)
        if len(serie_l) > 1:
            bricks_min_longo = total_bricks / float(len(serie_l))
        if len(serie_c) > 1:
            bricks_min_curto = b_curto / float(len(serie_c))

    freq_ratio = (bricks_min_curto / bricks_min_longo) if bricks_min_longo > 1e-6 else atr_ratio

    # Spread atual vs custo round-trip de referencia do ativo
    spread_bps = _safe_float(tele.get("spread_bps"), 0.0)
    if spread_bps <= 0 and last_px > 0:
        bid = _safe_float(tele.get("bid"))
        ask = _safe_float(tele.get("ask"))
        if bid > 0 and ask >= bid:
            spread_bps = ((ask - bid) / last_px) * 10000.0
    custo_rt = _custo_rt_bps(ativo)
    spread_ratio = (spread_bps / custo_rt) if (spread_bps > 0 and custo_rt > 0) else 0.0

    # Score composto de frequencia (peso maior para ATR e frequencia de tijolos)
    freq_score = round((0.60 * atr_ratio) + (0.40 * freq_ratio), 3)
    suficiente = (n >= MIN_VELAS_PARA_CLASSIFICAR) or (fonte_atr == "telemetria")

    ts_ref = time.time() if agora_ts is None else float(agora_ts)
    idade_vela_s = round(max(0.0, ts_ref - ultimo_ts_vela), 1) if ultimo_ts_vela > 0 else None
    mercado_fechado = bool(tele.get("mercado_fechado")) or (
        idade_vela_s is not None and idade_vela_s > IDADE_VELA_FECHADO_S and bricks_min_curto <= 0.0
    ) or (
        spread_ratio >= 2.50 and atr_ratio < 0.65 and bricks_min_curto <= 0.0
    )

    return {
        "velas_m1": n,
        "last": round(last_px, 6) if last_px > 0 else 0.0,
        "atr_curto": round(atr_curto, 6),
        "atr_longo": round(atr_longo, 6),
        "atr_ratio": round(atr_ratio, 3),
        "fonte_atr": fonte_atr,
        "bricks_total_ref": total_bricks,
        "bricks_min_curto": round(bricks_min_curto, 3),
        "bricks_min_longo": round(bricks_min_longo, 3),
        "freq_ratio": round(freq_ratio, 3),
        "freq_score": freq_score,
        "extensao_media_pts": round(extensao_media_pts, 6),
        "conv_alta_pct": conv_alta_pct,
        "conv_baixa_pct": conv_baixa_pct,
        "spread_bps": round(spread_bps, 3),
        "custo_rt_bps": round(custo_rt, 3),
        "spread_ratio": round(spread_ratio, 2),
        "idade_vela_s": idade_vela_s,
        "mercado_fechado": mercado_fechado,
        "amostra_suficiente": suficiente,
    }


def classificar_regime(metricas: Dict[str, Any]) -> Tuple[str, str]:
    """Classifica o regime bruto e devolve (regime, motivo)."""
    if metricas.get("mercado_fechado"):
        return "FECHADO", "mercado_fechado_ou_sem_ticks"

    if not metricas.get("amostra_suficiente"):
        return "NORMAL", "amostra_insuficiente"

    spread_ratio = _safe_float(metricas.get("spread_ratio"))
    atr_ratio = _safe_float(metricas.get("atr_ratio"), 1.0)
    freq_score = _safe_float(metricas.get("freq_score"), 1.0)

    # Prioridade 1: protecao por spread anomalo (noticia/rollover/baixa liquidez)
    if spread_ratio >= 2.50:
        return "EXTREMO", f"spread_anomalo ({spread_ratio:.2f}x custo RT)"

    # Prioridade 2: pico de volatilidade/frequencia
    if atr_ratio >= 2.00 or freq_score >= 2.05:
        return "EXTREMO", f"volatilidade_extrema (atr={atr_ratio:.2f}x, freq={freq_score:.2f}x)"

    # Prioridade 3: mercado acelerado (ex. abertura NY / B3)
    if atr_ratio >= 1.35 or freq_score >= 1.35:
        return "ALTA", f"frequencia_alta (atr={atr_ratio:.2f}x, freq={freq_score:.2f}x)"

    # Prioridade 4: mercado lento (ex. sessao asiatica)
    if atr_ratio <= 0.72 and freq_score <= 0.78:
        return "BAIXA", f"frequencia_baixa (atr={atr_ratio:.2f}x, freq={freq_score:.2f}x)"

    return "NORMAL", f"dentro_da_faixa (atr={atr_ratio:.2f}x, freq={freq_score:.2f}x)"


def calcular_parametros_regime(
    ativo: str,
    regime: str,
    brick_base: float,
    espaco_base: float,
    seg_base: Optional[Dict[str, float]],
    metricas: Dict[str, Any],
) -> Dict[str, Any]:
    """Calcula parametros sugeridos para o regime respeitando todas as travas."""
    perfil = PERFIL_REGIME.get(regime, PERFIL_REGIME["NORMAL"])
    last_px = _safe_float(metricas.get("last"))
    custo_rt = _custo_rt_bps(ativo)

    # 1) Brick Renko com piso economico (2.5x custo RT), clamp [0.65x..2.0x] e tick real
    piso_econ = 0.0
    if last_px > 0 and custo_rt > 0:
        piso_econ = last_px * ((custo_rt * MULT_PISO_ECONOMICO) / 10000.0)

    brick_sug = 0.0
    brick_base_ok = _safe_float(brick_base)
    trava_piso = False
    if brick_base_ok > 0:
        alvo_bruto = brick_base_ok * float(perfil["brick_mult"])
        alvo_clamped = max(brick_base_ok * BRICK_MIN_MULT, min(brick_base_ok * BRICK_MAX_MULT, alvo_bruto))
        if piso_econ > 0 and alvo_clamped < piso_econ:
            # Nunca reduzir abaixo do piso economico (mas tambem nunca abaixo da base se base ja estava no limite)
            alvo_clamped = min(brick_base_ok, piso_econ) if brick_base_ok >= piso_econ else brick_base_ok
            trava_piso = True
        brick_sug = _arredondar_brick(alvo_clamped, ativo, last_px)
        if brick_sug <= 0:
            brick_sug = brick_base_ok

    # 2) Espaco entre pernas do Giro (anti-empilhamento)
    esp_base_ok = max(ESPACO_MIN, min(ESPACO_MAX, _safe_float(espaco_base, 2.0)))
    esp_sug = max(ESPACO_MIN, min(ESPACO_MAX, round(esp_base_ok + float(perfil["espaco_delta"]), 2)))

    # 3) Seguranca USD/BRL (break_even_usd / trailing_gatilho_usd / trailing_distancia_usd)
    seg_in = seg_base if isinstance(seg_base, dict) else {}
    be_b = max(0.0, _safe_float(seg_in.get("break_even_usd")))
    ts_g_b = max(0.0, _safe_float(seg_in.get("trailing_gatilho_usd")))
    ts_d_b = max(0.0, _safe_float(seg_in.get("trailing_distancia_usd")))
    mult_s = max(SEG_MIN_MULT, min(SEG_MAX_MULT, float(perfil["seg_mult"])))

    be_s = round(be_b * mult_s, 2) if be_b > 0 else 0.0
    ts_g_s = round(ts_g_b * mult_s, 2) if ts_g_b > 0 else 0.0
    ts_d_s = round(ts_d_b * mult_s, 2) if ts_d_b > 0 else 0.0
    if be_s > 0 and ts_g_s > 0 and ts_g_s <= be_s:
        ts_g_s = round(be_s * 1.35, 2)
    if be_s > 0 and ts_d_s > 0 and ts_d_s < be_s * 0.4:
        ts_d_s = round(be_s * 0.4, 2)

    return {
        "brick": brick_sug,
        "brick_base": brick_base_ok,
        "brick_piso_econ": round(piso_econ, 6) if piso_econ > 0 else 0.0,
        "trava_piso_aplicada": trava_piso,
        "espaco_bricks": esp_sug,
        "espaco_base": esp_base_ok,
        "seguranca": {
            "break_even_usd": be_s,
            "trailing_gatilho_usd": ts_g_s,
            "trailing_distancia_usd": ts_d_s,
        },
        "seguranca_base": {
            "break_even_usd": be_b,
            "trailing_gatilho_usd": ts_g_b,
            "trailing_distancia_usd": ts_d_b,
        },
        "pausar_extremo_sugerido": bool(perfil["pausar_extremo"]),
    }


@dataclass
class _EstadoAtivo:
    regime_efetivo: str = "NORMAL"
    regime_candidato: str = "NORMAL"
    candidato_desde: float = 0.0
    ultimo_ajuste_ts: float = 0.0
    ultimo_motivo: str = "inicial"
    mudancas: int = 0
    efetivo: Dict[str, Any] = field(default_factory=dict)
    sugerido: Dict[str, Any] = field(default_factory=dict)
    metricas: Dict[str, Any] = field(default_factory=dict)
    ultima_avaliacao_em: str = ""
    ultima_troca_em: str = ""


class AutoCalibrador:
    """Gerencia o estado de regime por ativo com histerese, cooldown e log JSONL."""

    def __init__(
        self,
        modo_padrao: str = "SUGERIR",
        pausar_extremo: bool = False,
        confirmacao_s: float = CONFIRMACAO_REGIME_S,
        cooldown_s: float = COOLDOWN_AJUSTE_S,
        cooldown_extremo_s: float = COOLDOWN_EXTREMO_S,
        arquivo_log: Optional[Path] = None,
    ) -> None:
        m = str(modo_padrao or "SUGERIR").strip().upper()
        self.modo_global: str = m if m in MODOS_VALIDOS else "SUGERIR"
        self.modos_ativo: Dict[str, str] = {}
        self.pausar_extremo: bool = bool(pausar_extremo)
        self.confirmacao_s: float = max(0.0, float(confirmacao_s))
        self.cooldown_s: float = max(0.0, float(cooldown_s))
        self.cooldown_extremo_s: float = max(0.0, float(cooldown_extremo_s))
        self.arquivo_log: Optional[Path] = arquivo_log
        self.estados: Dict[str, _EstadoAtivo] = {}
        self.historico: List[Dict[str, Any]] = []

    def atualizar_config(self, cfg: Optional[Dict[str, Any]]) -> None:
        """Sincroniza configuracao persistida no Redis sem quebrar valores validos."""
        if not isinstance(cfg, dict):
            return
        mg = str(cfg.get("modo_global") or "").strip().upper()
        if mg in MODOS_VALIDOS:
            self.modo_global = mg
        if "pausar_extremo" in cfg:
            self.pausar_extremo = bool(cfg.get("pausar_extremo"))
        por_ativo = cfg.get("por_ativo")
        if isinstance(por_ativo, dict):
            novo: Dict[str, str] = {}
            for k, v in por_ativo.items():
                sym = str(k or "").strip().upper()
                mv = str(v or "").strip().upper()
                if sym and mv in MODOS_VALIDOS:
                    novo[sym] = mv
            self.modos_ativo = novo

    def modo_do_ativo(self, ativo: str) -> str:
        sym = str(ativo or "").strip().upper()
        return self.modos_ativo.get(sym, self.modo_global)

    def _registrar_evento(self, evento: Dict[str, Any]) -> None:
        self.historico.append(evento)
        if len(self.historico) > MAX_HISTORICO_REDIS:
            self.historico = self.historico[-MAX_HISTORICO_REDIS:]
        if self.arquivo_log is not None:
            try:
                self.arquivo_log.parent.mkdir(parents=True, exist_ok=True)
                with self.arquivo_log.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(evento, ensure_ascii=False) + "\n")
            except Exception:
                pass

    def avaliar_ativo(
        self,
        ativo: str,
        velas_m1: Optional[List[Dict[str, Any]]],
        telemetria: Optional[Dict[str, Any]],
        brick_base: float,
        espaco_base: float,
        seg_base: Optional[Dict[str, float]],
        agora_ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Avalia um ativo e retorna se deve aplicar mudanca efetiva (apenas em AUTO)."""
        sym = str(ativo or "").strip().upper()
        ts = time.time() if agora_ts is None else float(agora_ts)
        modo = self.modo_do_ativo(sym)
        st = self.estados.setdefault(sym, _EstadoAtivo())
        st.ultima_avaliacao_em = _agora_iso()

        if modo == "OFF":
            return {
                "ativo": sym,
                "modo": "OFF",
                "regime": st.regime_efetivo,
                "regime_bruto": st.regime_efetivo,
                "trocou_regime": False,
                "aplicar": False,
                "restaurar_base": True,
                "pausar_entradas": False,
                "motivo": "desligado",
                "metricas": st.metricas,
                "sugerido": st.sugerido,
            }

        metricas = calcular_metricas_frequencia(sym, velas_m1, telemetria, brick_base, agora_ts=ts)
        regime_bruto, motivo_bruto = classificar_regime(metricas)
        sugerido = calcular_parametros_regime(
            sym, regime_bruto, brick_base, espaco_base, seg_base, metricas
        )
        st.metricas = metricas
        st.sugerido = sugerido

        # Histerese: novo regime precisa permanecer confirmado por confirmacao_s
        if regime_bruto != st.regime_candidato:
            st.regime_candidato = regime_bruto
            st.candidato_desde = ts

        tempo_no_candidato = ts - st.candidato_desde if st.candidato_desde > 0 else 0.0
        cooldown_nec = (
            self.cooldown_extremo_s if regime_bruto in ("EXTREMO", "FECHADO") else self.cooldown_s
        )
        desde_ultimo = (ts - st.ultimo_ajuste_ts) if st.ultimo_ajuste_ts > 0 else 1e9
        confirmacao_nec = (
            min(self.confirmacao_s, 60.0) if regime_bruto in ("EXTREMO", "FECHADO") else self.confirmacao_s
        )

        trocou = False
        if (
            regime_bruto != st.regime_efetivo
            and tempo_no_candidato >= confirmacao_nec
            and desde_ultimo >= cooldown_nec
        ):
            anterior = st.regime_efetivo
            st.regime_efetivo = regime_bruto
            st.ultimo_ajuste_ts = ts
            st.ultimo_motivo = motivo_bruto
            st.mudancas += 1
            st.ultima_troca_em = _agora_iso()
            trocou = True
            self._registrar_evento({
                "em": st.ultima_troca_em,
                "ativo": sym,
                "modo": modo,
                "de": anterior,
                "para": regime_bruto,
                "aplicado": modo == "AUTO",
                "motivo": motivo_bruto,
                "atr_ratio": metricas.get("atr_ratio"),
                "freq_score": metricas.get("freq_score"),
                "spread_ratio": metricas.get("spread_ratio"),
                "brick_base": sugerido.get("brick_base"),
                "brick_novo": sugerido.get("brick"),
                "espaco_novo": sugerido.get("espaco_bricks"),
                "seg_novo": sugerido.get("seguranca"),
            })

        # Calcula os parametros do regime EFETIVO (confirmado) para aplicar em AUTO
        efetivo = calcular_parametros_regime(
            sym, st.regime_efetivo, brick_base, espaco_base, seg_base, metricas
        )
        st.efetivo = efetivo

        aplicar = modo == "AUTO"
        pausar = bool(aplicar and self.pausar_extremo and st.regime_efetivo == "EXTREMO")
        return {
            "ativo": sym,
            "modo": modo,
            "regime": st.regime_efetivo,
            "regime_bruto": regime_bruto,
            "candidato": st.regime_candidato,
            "tempo_candidato_s": round(tempo_no_candidato, 1),
            "trocou_regime": trocou,
            "aplicar": aplicar,
            "restaurar_base": False,
            "pausar_entradas": pausar,
            "motivo": st.ultimo_motivo if not trocou else motivo_bruto,
            "metricas": metricas,
            "sugerido": sugerido,
            "efetivo": efetivo,
        }

    def serializar(self) -> Dict[str, Any]:
        ativos_out: Dict[str, Any] = {}
        for sym, st in sorted(self.estados.items()):
            ativos_out[sym] = {
                "ativo": sym,
                "modo": self.modo_do_ativo(sym),
                "regime": st.regime_efetivo,
                "candidato": st.regime_candidato,
                "motivo": st.ultimo_motivo,
                "mudancas": st.mudancas,
                "ultima_avaliacao_em": st.ultima_avaliacao_em,
                "ultima_troca_em": st.ultima_troca_em,
                "metricas": st.metricas,
                "sugerido": st.sugerido,
                "efetivo": st.efetivo,
            }
        return {
            "modo_global": self.modo_global,
            "modos_ativo": dict(self.modos_ativo),
            "pausar_extremo": self.pausar_extremo,
            "confirmacao_s": self.confirmacao_s,
            "cooldown_s": self.cooldown_s,
            "cooldown_extremo_s": self.cooldown_extremo_s,
            "bandas": {
                "brick_min_mult": BRICK_MIN_MULT,
                "brick_max_mult": BRICK_MAX_MULT,
                "seg_min_mult": SEG_MIN_MULT,
                "seg_max_mult": SEG_MAX_MULT,
                "espaco_min": ESPACO_MIN,
                "espaco_max": ESPACO_MAX,
                "mult_piso_econ": MULT_PISO_ECONOMICO,
            },
            "ativos": ativos_out,
            "historico_recente": list(self.historico[-25:]),
            "atualizado_em": _agora_iso(),
        }
