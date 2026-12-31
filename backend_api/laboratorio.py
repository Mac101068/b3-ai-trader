"""Modulo da aba Laboratorio (v1): regras de saida e medicao inicial por ativo."""

import csv
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

_RAIZ_LAB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CSV_LAB_PATH = os.path.join(_RAIZ_LAB, "dados", "laboratorio.csv")
_CACHE_CSV_RESUMO: Dict[str, Any] = {"mtime": None, "dados": {}}
_CACHE_OTIM_PARCIAIS: Dict[str, Any] = {"ts": 0.0, "dados": None}
_TTL_CACHE_OTIM_S = 300.0

try:
    from backend_api.otimizador_parciais import ler_cache_otimizacao_parciais
except ImportError:
    from otimizador_parciais import ler_cache_otimizacao_parciais  # type: ignore


REGRAS_GERAIS: Dict[str, Any] = {
    "breakeven": "Acionado na 1ª parcial (com folga positiva), evitando devolver trades vencedores.",
    "entrada_padrao_contratos": 4,
    "distribuicao_entrada": "2 saem na primeira parcial, 1 na segunda, 1 carrega.",
    "metas": {
        "internacional": "+US$ 10 por operacao",
        "b3": "+R$ 100 por contrato",
    },
    "fluxo_trabalho": ["medir", "calibrar", "automatizar"],
    "aviso_ustec": "O trailing do USTEC sera calibrado pelos dados medidos.",
}

OBSERVACAO_MEDICAO_INICIAL = (
    "Fluxo aproximado pelo volume do minuto; o teste decisivo e o agressor por bid/ask em Tick."
)

BRICK_PADRAO_LAB: Dict[str, float] = {
    "USTEC": 5.0, "US500": 0.5, "BTCUSD": 15.0, "XAUUSD": 3.5,
    "USDJPY": 0.09, "AUDJPY": 0.09, "CADJPY": 0.09,
    "AUDUSD": 0.0004, "AUDCAD": 0.0005, "GBPUSD": 0.0008,
    "USDCAD": 0.0007, "USDCHF": 0.0005, "EURUSD": 0.0006,
    "WING27": 75.0, "WDOF27": 3.0, "MNQ": 40.0, "NQ": 40.0,
}

ATIVOS_LABORATORIO: List[Dict[str, Any]] = [
    {
        "ativo": "USTEC",
        "nome": "USTEC (Nasdaq 100 CFD)",
        "mercado": "Internacional",
        "meta": "+US$ 10 por operacao",
        "posicao_maxima_contratos": 4,
        "primeira_parcial": "+10 pts, 50% (2 ctrs) + BE (+1 pt)",
        "segunda_parcial_breakeven": "+20 pts, 30% (1 contrato)",
        "resto": "20% carrega (1 contrato) · Stop 10 pts",
        "trailing": "+25 pts (distância 8 pts)",
        "trailing_a_calibrar": False,
        "medicao_inicial": {
            "disponivel": True,
            "fonte": "Kaggle (proxy, volume 1 por tick)",
            "data": "Medicao inicial",
            "resumo": "Sem vantagem — so vale a fita real.",
            "detalhes": [
                "Proxy com volume 1 por tick nao mostrou vantagem estatistica.",
                "Validacao definitiva depende da fita real (agressor por bid/ask em Tick).",
            ],
        },
    },
    {
        "ativo": "WING27",
        "nome": "WING27 (WIN - Mini Indice B3)",
        "mercado": "B3",
        "meta": "+R$ 100 por contrato",
        "posicao_maxima_contratos": 4,
        "primeira_parcial": "+40 pts, 50% (2 ctrs) + BE (+5 pts)",
        "segunda_parcial_breakeven": "+80 pts, 30% (1 contrato)",
        "resto": "1 contrato carrega · Stop 65 pts",
        "trailing": "+120 pts (distância 40 pts)",
        "trailing_a_calibrar": False,
        "medicao_inicial": {
            "disponivel": False,
            "fonte": "Pendente (Passo 2 - telemetria ao vivo)",
            "data": "—",
            "resumo": "Sem medicao inicial do Kaggle; aguarda ligacao ao vivo com o Redis.",
            "detalhes": [],
        },
    },
    {
        "ativo": "WDOF27",
        "nome": "WDOF27 (WDO - Mini Dolar B3)",
        "mercado": "B3",
        "meta": "+R$ 100 por contrato",
        "posicao_maxima_contratos": 4,
        "primeira_parcial": "+2 pts, 50% (2 ctrs) + BE (+0.5 pt)",
        "segunda_parcial_breakeven": "+4 pts, 30% (1 contrato)",
        "resto": "1 contrato carrega · Stop 3 pts",
        "trailing": "+5 pts (distância 1.5 pts)",
        "trailing_a_calibrar": False,
        "medicao_inicial": {
            "disponivel": False,
            "fonte": "Pendente (Passo 2 - telemetria ao vivo)",
            "data": "—",
            "resumo": "Sem medicao inicial do Kaggle; aguarda ligacao ao vivo com o Redis.",
            "detalhes": [],
        },
    },
    {
        "ativo": "MNQ",
        "nome": "MNQ (Micro E-mini Nasdaq 100)",
        "mercado": "Internacional",
        "meta": "+US$ 10 por operacao",
        "posicao_maxima_contratos": 4,
        "primeira_parcial": "Renko 40/50 pts (8R/10R, 1R = 5 pts)",
        "segunda_parcial_breakeven": "— (2 / 1 / 1 contratos)",
        "resto": "—",
        "trailing": "a calibrar",
        "trailing_a_calibrar": True,
        "medicao_inicial": {
            "disponivel": True,
            "fonte": "Kaggle (volume real)",
            "data": "17–23/12",
            "resumo": (
                "Renko 40/50 pts, volume real: convergencia de alta 66,4% (40 pts) e "
                "67,1% (50 pts) no proximo brick; convergencia de baixa 57,0% e 58,2%."
            ),
            "detalhes": [
                "MNQ (17–23/12, volume real): alta 66,4% (40 pts) e 67,1% (50 pts); baixa 57,0% e 58,2%.",
                "NQ x MNQ (21–23/12): convergencia no proximo brick MNQ 53,8–63,9%.",
            ],
        },
    },
    {
        "ativo": "NQ",
        "nome": "NQ (E-mini Nasdaq 100)",
        "mercado": "Internacional",
        "meta": "+US$ 10 por operacao",
        "posicao_maxima_contratos": 4,
        "primeira_parcial": "Renko 40/50 pts (8R/10R, 1R = 5 pts)",
        "segunda_parcial_breakeven": "— (2 / 1 / 1 contratos)",
        "resto": "—",
        "trailing": "a calibrar",
        "trailing_a_calibrar": True,
        "medicao_inicial": {
            "disponivel": True,
            "fonte": "Kaggle",
            "data": "21–23/12",
            "resumo": (
                "NQ x MNQ, 21–23/12: convergencia no proximo brick NQ 51,1–60,5% e MNQ 53,8–63,9%."
            ),
            "detalhes": [
                "NQ x MNQ (21–23/12): convergencia no proximo brick NQ 51,1–60,5%.",
                "Comparativo MNQ no mesmo periodo: 53,8–63,9%.",
            ],
        },
    },
    *[
        {
            "ativo": sym,
            "nome": desc,
            "mercado": "Internacional",
            "meta": "+US$ 10 por operacao",
            "posicao_maxima_contratos": 4,
            "primeira_parcial": p1_txt,
            "segunda_parcial_breakeven": p2_txt,
            "resto": resto_txt,
            "trailing": ts_txt,
            "trailing_a_calibrar": False,
            "medicao_inicial": {
                "disponivel": False,
                "fonte": "Telemetria MT5 + CSV (Passo 2)",
                "data": "—",
                "resumo": "Regras calibradas pela amostra historica do laboratorio.",
                "detalhes": [],
            },
        }
        for sym, desc, p1_txt, p2_txt, resto_txt, ts_txt in [
            ("US500", "US500 (S&P 500 CFD)", "+3 pts, 50% (2 ctrs) + BE", "+6 pts, 30% (1 contrato)", "1 carrega · Stop 5 pts", "+10 pts (dist. 3 pts)"),
            ("USDJPY", "USDJPY (Dolar / Iene)", "+0.025, 50% (2 ctrs) + BE", "+0.050, 30% (1 contrato)", "1 carrega · Stop 0.040", "+0.080 (dist. 0.025)"),
            ("BTCUSD", "BTCUSD (Bitcoin / Dolar)", "+50 pts, 50% (2 ctrs) + BE", "+100 pts, 30% (1 contrato)", "1 carrega · Stop 70 pts", "+140 pts (dist. 45 pts)"),
            ("XAUUSD", "XAUUSD (Ouro / Dolar)", "+1.0 pt, 50% (2 ctrs) + BE (+0.2)", "+2.0 pts, 30% (1 contrato)", "1 carrega · Stop 2.0 pts", "+4.0 pts (dist. 1.2 pts)"),
            ("EURUSD", "EURUSD (Euro / Dolar)", "+0.0003, 50% (2 ctrs) + BE", "+0.0006, 30% (1 contrato)", "1 carrega · Stop 0.0005", "+0.0010 (dist. 0.0003)"),
            ("GBPUSD", "GBPUSD (Libra / Dolar)", "+0.0003, 50% (2 ctrs) + BE", "+0.0006, 30% (1 contrato)", "1 carrega · Stop 0.0005", "+0.0010 (dist. 0.0003)"),
            ("AUDUSD", "AUDUSD (Dolar Australiano / Dolar)", "+0.0003, 50% (2 ctrs) + BE", "+0.0006, 30% (1 contrato)", "1 carrega · Stop 0.0005", "+0.0010 (dist. 0.0003)"),
            ("USDCAD", "USDCAD (Dolar / Dolar Canadense)", "+0.0003, 50% (2 ctrs) + BE", "+0.0006, 30% (1 contrato)", "1 carrega · Stop 0.0005", "+0.0010 (dist. 0.0003)"),
            ("USDCHF", "USDCHF (Dolar / Franco Suico)", "+0.0003, 50% (2 ctrs) + BE", "+0.0006, 30% (1 contrato)", "1 carrega · Stop 0.0005", "+0.0010 (dist. 0.0003)"),
            ("AUDJPY", "AUDJPY (Dolar Australiano / Iene)", "+0.025, 50% (2 ctrs) + BE", "+0.050, 30% (1 contrato)", "1 carrega · Stop 0.040", "+0.080 (dist. 0.025)"),
            ("CADJPY", "CADJPY (Dolar Canadense / Iene)", "+0.025, 50% (2 ctrs) + BE", "+0.050, 30% (1 contrato)", "1 carrega · Stop 0.040", "+0.080 (dist. 0.025)"),
            ("AUDCAD", "AUDCAD (Dolar Australiano / Canadense)", "+0.0003, 50% (2 ctrs) + BE", "+0.0006, 30% (1 contrato)", "1 carrega · Stop 0.0005", "+0.0010 (dist. 0.0003)"),
        ]
    ],
]

MEDICOES_INICIAIS: List[Dict[str, Any]] = [
    {
        "id": "mnq_volume_real",
        "ativo": "MNQ",
        "fonte": "Kaggle (volume real)",
        "data": "17–23/12",
        "descricao": (
            "Renko 40/50 pts, volume real: convergencia de alta 66,4% (40 pts) e "
            "67,1% (50 pts) no proximo brick; convergencia de baixa 57,0% e 58,2%."
        ),
    },
    {
        "id": "nq_x_mnq",
        "ativo": "NQ / MNQ",
        "fonte": "Kaggle",
        "data": "21–23/12",
        "descricao": "Convergencia no proximo brick NQ 51,1–60,5% e MNQ 53,8–63,9%.",
    },
    {
        "id": "ustec_proxy",
        "ativo": "USTEC",
        "fonte": "Kaggle (proxy, volume 1 por tick)",
        "data": "Medicao inicial",
        "descricao": "Sem vantagem — so vale a fita real.",
    },
]


def _calcular_metricas_renko_velas(velas: list, brick: float) -> Dict[str, Any]:
    """Calcula bricks Renko, convergencia de alta/baixa e extensao media a partir das velas M1."""
    vazio = {"bricks_medidos": 0, "conv_alta_pct": None, "conv_baixa_pct": None, "extensao_media_pts": None}
    if not velas or brick <= 0:
        return vazio
    fechamentos: List[float] = []
    for v in velas:
        if isinstance(v, dict) and v.get("c") is not None:
            try:
                c = float(v["c"])
                if c > 0:
                    fechamentos.append(c)
            except (TypeError, ValueError):
                pass
    if len(fechamentos) < 2:
        return vazio

    dirs: List[int] = []
    ref = fechamentos[0]
    for px in fechamentos[1:]:
        while px - ref >= brick:
            ref += brick
            dirs.append(1)
        while ref - px >= brick:
            ref -= brick
            dirs.append(-1)

    if len(dirs) < 2:
        return {**vazio, "bricks_medidos": len(dirs)}

    altas_tot = altas_cont = baixas_tot = baixas_cont = 0
    pernas: List[int] = []
    run = 1
    for i in range(1, len(dirs)):
        if dirs[i - 1] == 1:
            altas_tot += 1
            if dirs[i] == 1:
                altas_cont += 1
        else:
            baixas_tot += 1
            if dirs[i] == -1:
                baixas_cont += 1
        if dirs[i] == dirs[i - 1]:
            run += 1
        else:
            pernas.append(run)
            run = 1
    pernas.append(run)

    ext_media = round((sum(pernas) / len(pernas)) * brick, 2) if pernas else None
    return {
        "bricks_medidos": len(dirs),
        "conv_alta_pct": round((altas_cont / altas_tot) * 100.0, 1) if altas_tot > 0 else None,
        "conv_baixa_pct": round((baixas_cont / baixas_tot) * 100.0, 1) if baixas_tot > 0 else None,
        "extensao_media_pts": ext_media,
    }


def carregar_resumo_csv_laboratorio(csv_path: str = _CSV_LAB_PATH) -> Dict[str, Dict[str, Any]]:
    """Agrega metricas reais de dados/laboratorio.csv por ativo (com cache por mtime)."""
    if not csv_path or not os.path.isfile(csv_path):
        return {}
    try:
        mtime = os.path.getmtime(csv_path)
    except OSError:
        return {}
    if csv_path == _CSV_LAB_PATH and _CACHE_CSV_RESUMO.get("mtime") == mtime:
        return dict(_CACHE_CSV_RESUMO.get("dados") or {})

    acum: Dict[str, Dict[str, Any]] = {}
    try:
        with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                sym = str(row.get("ativo") or "").strip().upper()
                if not sym:
                    continue
                b = acum.setdefault(sym, {
                    "n": 0, "p1": 0, "p2": 0, "be": 0, "ts": 0,
                    "mfe": [], "mae": [], "pnl_real": [], "pnl_reg": [],
                })
                b["n"] += 1
                if str(row.get("p1_hit") or "").strip() in ("1", "True", "true"):
                    b["p1"] += 1
                if str(row.get("p2_hit") or "").strip() in ("1", "True", "true"):
                    b["p2"] += 1
                if str(row.get("be_hit") or "").strip() in ("1", "True", "true"):
                    b["be"] += 1
                if str(row.get("trailing_hit") or "").strip() in ("1", "True", "true"):
                    b["ts"] += 1
                for col, dest in (("mfe_pts", "mfe"), ("mae_pts", "mae"), ("pnl_real_pts", "pnl_real"), ("pnl_regras_pts", "pnl_reg")):
                    val = row.get(col)
                    if val not in (None, ""):
                        try:
                            b[dest].append(float(val))
                        except (TypeError, ValueError):
                            pass
    except Exception:
        return {}

    out: Dict[str, Dict[str, Any]] = {}
    for sym, b in acum.items():
        n = b["n"]
        if n <= 0:
            continue
        pnls = b["pnl_real"]
        regs = b["pnl_reg"]
        wr_real = round((sum(1 for p in pnls if p > 0) / len(pnls)) * 100.0, 1) if pnls else None
        out[sym] = {
            "n": n,
            "p1_pct": round((b["p1"] / n) * 100.0, 1),
            "p2_pct": round((b["p2"] / n) * 100.0, 1),
            "be_pct": round((b["be"] / n) * 100.0, 1),
            "trailing_pct": round((b["ts"] / n) * 100.0, 1),
            "mfe_medio": round(sum(b["mfe"]) / len(b["mfe"]), 4) if b["mfe"] else None,
            "mae_medio": round(sum(b["mae"]) / len(b["mae"]), 4) if b["mae"] else None,
            "pnl_real_medio": round(sum(pnls) / len(pnls), 4) if pnls else None,
            "pnl_regras_medio": round(sum(regs) / len(regs), 4) if regs else None,
            "win_rate_real_pct": wr_real,
        }

    if csv_path == _CSV_LAB_PATH:
        _CACHE_CSV_RESUMO["mtime"] = mtime
        _CACHE_CSV_RESUMO["dados"] = out
    return out


async def verificar_fontes_dados(
    redis: Any = None,
    chave_telemetria: str = "b3:estado:telemetria",
) -> Dict[str, Any]:
    """Verifica disponibilidade do Redis e telemetria sem quebrar quando offline."""
    redis_ok = False
    telemetria_ok = False
    ativos_telemetria = 0
    erro: Optional[str] = None

    if redis is None:
        erro = "Cliente Redis nao inicializado"
    else:
        try:
            await redis.ping()
            redis_ok = True
            ativos_telemetria = int(await redis.hlen(chave_telemetria) or 0)
            telemetria_ok = ativos_telemetria > 0
        except Exception as exc:
            erro = str(exc)

    return {
        "redis_disponivel": redis_ok,
        "telemetria_disponivel": telemetria_ok,
        "ativos_telemetria": ativos_telemetria,
        "status_ao_vivo": "conectado" if telemetria_ok else "sem dados ao vivo",
        "modo": "passo_2_ao_vivo" if telemetria_ok else "v1_medicao_inicial",
        "detalhe": erro,
    }


async def obter_dados_laboratorio(
    redis: Any = None,
    chave_telemetria: str = "b3:estado:telemetria",
    chave_velas: str = "b3:historico:velas1m",
    chave_renko: str = "b3:config:renko",
) -> Dict[str, Any]:
    """Retorna o payload completo do endpoint GET /api/laboratorio com metricas ao vivo."""
    fontes = await verificar_fontes_dados(redis=redis, chave_telemetria=chave_telemetria)
    tele_map: Dict[str, Dict[str, Any]] = {}
    bricks_cfg: Dict[str, float] = {}
    velas_map: Dict[str, list] = {}

    if redis is not None and fontes.get("redis_disponivel"):
        try:
            pipe = redis.pipeline()
            pipe.hgetall(chave_telemetria)
            pipe.hgetall(chave_renko)
            for item in ATIVOS_LABORATORIO:
                pipe.get(f"{chave_velas}:{item['ativo']}")
            res = await pipe.execute()
            tele_raw = res[0] or {}
            renko_raw = res[1] or {}
            for k, v in tele_raw.items():
                try:
                    dec = json.loads(v)
                    if isinstance(dec, dict):
                        tele_map[str(k).strip().upper()] = dec
                except Exception:
                    pass
            for k, v in renko_raw.items():
                try:
                    fv = float(v)
                    if fv > 0:
                        bricks_cfg[str(k).strip().upper()] = fv
                except (TypeError, ValueError):
                    pass
            for idx, item in enumerate(ATIVOS_LABORATORIO):
                bruto_v = res[2 + idx]
                if bruto_v:
                    try:
                        dec_v = json.loads(bruto_v)
                        if isinstance(dec_v, list):
                            velas_map[item["ativo"]] = dec_v
                    except Exception:
                        pass
        except Exception:
            pass

    resumo_csv = carregar_resumo_csv_laboratorio()
    otim_parciais = ler_cache_otimizacao_parciais() or {}
    otim_ativos = otim_parciais.get("ativos") if isinstance(otim_parciais, dict) else {}

    ativos_out: List[Dict[str, Any]] = []
    for base in ATIVOS_LABORATORIO:
        sym = base["ativo"]
        t = tele_map.get(sym)
        velas = velas_map.get(sym, [])
        brick_ref = bricks_cfg.get(sym) or BRICK_PADRAO_LAB.get(sym, 1.0)
        renko_m = _calcular_metricas_renko_velas(velas, brick_ref)
        tem_vivo = bool(t) or len(velas) > 0
        trailing_sug = None
        if sym == "USTEC" and renko_m.get("extensao_media_pts") is not None:
            trailing_sug = max(5.0, round(float(renko_m["extensao_media_pts"]) * 0.4, 1))

        ao_vivo = {
            "disponivel": tem_vivo,
            "last": t.get("last") if t else None,
            "bid": t.get("bid") if t else None,
            "ask": t.get("ask") if t else None,
            "spread_bps": t.get("spread_bps") if t else None,
            "delta": t.get("delta") if t else None,
            "janela_ticks": t.get("janela_ticks") if t else None,
            "velas_m1": len(velas),
            "brick_ref": brick_ref,
            **renko_m,
            "trailing_sugerido_pts": trailing_sug,
        }
        ativos_out.append({
            **base,
            "ao_vivo": ao_vivo,
            "estatisticas_csv": resumo_csv.get(sym),
            "calibracao_parciais": otim_ativos.get(sym),
        })

    return {
        "versao": "passo_2",
        "regras_gerais": REGRAS_GERAIS,
        "metas": REGRAS_GERAIS["metas"],
        "ativos": ativos_out,
        "otimizacao_parciais": otim_parciais,
        "medicao_inicial": {
            "observacao": OBSERVACAO_MEDICAO_INICIAL,
            "itens": MEDICOES_INICIAIS,
        },
        "fontes_dados": fontes,
        "passo_2": "Motor de metricas ligado ao Redis (telemetria + velas M1).",
        "atualizado_em": datetime.now(timezone.utc).isoformat(),
    }
