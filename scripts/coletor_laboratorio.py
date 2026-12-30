"""Coletor incremental do Laboratorio: converte dados/caminhos/*.json e dados/caminhos_b3/*.json em dados/laboratorio.csv."""

import csv
import glob
import json
import os
from datetime import datetime

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSV_PATH = os.path.join(RAIZ, "dados", "laboratorio.csv")
PASTAS_CAMINHOS = [
    os.path.join(RAIZ, "dados", "caminhos", "*.json"),
    os.path.join(RAIZ, "dados", "caminhos_b3", "*.json"),
]
MIN_PONTOS = 10

COLUNAS = [
    "arquivo",
    "data",
    "ativo",
    "lado",
    "origem",
    "aberto_em",
    "fechado_em",
    "duracao_s",
    "preco_entrada",
    "preco_saida",
    "motivo",
    "n_pontos",
    "pnl_real_pts",
    "mfe_pts",
    "mae_pts",
    "p1_hit",
    "p2_hit",
    "be_hit",
    "trailing_hit",
    "status_regras",
    "pnl_regras_pts",
]

REGRAS_SAIDA = {
    "USTEC": {"p1": 10.0, "p2": 20.0, "be_na_p1": True, "be_offset": 1.0, "trailing_gatilho": 25.0, "trailing_dist": 8.0, "stop": 10.0},
    "US500": {"p1": 3.0, "p2": 6.0, "be_na_p1": True, "be_offset": 0.5, "trailing_gatilho": 10.0, "trailing_dist": 3.0, "stop": 5.0},
    "WING27": {"p1": 40.0, "p2": 80.0, "be_na_p1": True, "be_offset": 5.0, "trailing_gatilho": 120.0, "trailing_dist": 40.0, "stop": 65.0},
    "WDOF27": {"p1": 2.0, "p2": 4.0, "be_na_p1": True, "be_offset": 0.5, "trailing_gatilho": 5.0, "trailing_dist": 1.5, "stop": 3.0},
    "BTCUSD": {"p1": 50.0, "p2": 100.0, "be_na_p1": True, "be_offset": 5.0, "trailing_gatilho": 140.0, "trailing_dist": 45.0, "stop": 70.0},
    "XAUUSD": {"p1": 1.0, "p2": 2.0, "be_na_p1": True, "be_offset": 0.2, "trailing_gatilho": 4.0, "trailing_dist": 1.2, "stop": 2.0},
    "EURUSD": {"p1": 0.0003, "p2": 0.0006, "be_na_p1": True, "be_offset": 0.00005, "trailing_gatilho": 0.0010, "trailing_dist": 0.0003, "stop": 0.0005},
    "GBPUSD": {"p1": 0.0003, "p2": 0.0006, "be_na_p1": True, "be_offset": 0.00005, "trailing_gatilho": 0.0010, "trailing_dist": 0.0003, "stop": 0.0005},
    "AUDUSD": {"p1": 0.0003, "p2": 0.0006, "be_na_p1": True, "be_offset": 0.00005, "trailing_gatilho": 0.0010, "trailing_dist": 0.0003, "stop": 0.0005},
    "USDCAD": {"p1": 0.0003, "p2": 0.0006, "be_na_p1": True, "be_offset": 0.00005, "trailing_gatilho": 0.0010, "trailing_dist": 0.0003, "stop": 0.0005},
    "USDCHF": {"p1": 0.0003, "p2": 0.0006, "be_na_p1": True, "be_offset": 0.00005, "trailing_gatilho": 0.0010, "trailing_dist": 0.0003, "stop": 0.0005},
    "AUDCAD": {"p1": 0.0003, "p2": 0.0006, "be_na_p1": True, "be_offset": 0.00005, "trailing_gatilho": 0.0010, "trailing_dist": 0.0003, "stop": 0.0005},
    "USDJPY": {"p1": 0.025, "p2": 0.050, "be_na_p1": True, "be_offset": 0.005, "trailing_gatilho": 0.080, "trailing_dist": 0.025, "stop": 0.040},
    "AUDJPY": {"p1": 0.025, "p2": 0.050, "be_na_p1": True, "be_offset": 0.005, "trailing_gatilho": 0.080, "trailing_dist": 0.025, "stop": 0.040},
    "CADJPY": {"p1": 0.025, "p2": 0.050, "be_na_p1": True, "be_offset": 0.005, "trailing_gatilho": 0.080, "trailing_dist": 0.025, "stop": 0.040},
}


def _duracao_segundos(aberto_em: str, fechado_em: str):
    if not aberto_em or not fechado_em:
        return ""
    try:
        dt0 = datetime.fromisoformat(aberto_em)
        dt1 = datetime.fromisoformat(fechado_em)
        return int((dt1 - dt0).total_seconds())
    except ValueError:
        return ""


def _simular_regras(ativo: str, entrada: float, sinal: float, pontos: list) -> dict:
    regra = REGRAS_SAIDA.get(ativo)
    if not regra:
        return {
            "p1_hit": "",
            "p2_hit": "",
            "be_hit": "",
            "trailing_hit": "",
            "status_regras": "sem_regras_definidas",
            "pnl_regras_pts": "",
        }

    w1, w2, w_resto = 0.50, 0.30, 0.20
    p1 = regra["p1"]
    p2 = regra["p2"]
    be_na_p1 = bool(regra.get("be_na_p1"))
    be_offset = float(regra.get("be_offset") or 0.0)
    t_gat = regra["trailing_gatilho"]
    t_dist = regra["trailing_dist"]
    stop = regra["stop"]

    p1_hit = 0
    p2_hit = 0
    be_hit = 0
    trailing_hit = 0
    pnl_realizado = 0.0
    pico_fav = 0.0
    trailing_ativo = False
    status = "sem_resolucao"

    ultimo_px = entrada
    for pt in pontos:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            continue
        try:
            px = float(pt[1])
        except (TypeError, ValueError):
            continue
        ultimo_px = px
        fav = (px - entrada) * sinal
        if fav > pico_fav:
            pico_fav = fav

        if not p1_hit and fav >= p1:
            p1_hit = 1
            pnl_realizado += w1 * p1
            if be_na_p1:
                be_hit = 1
        if not p2_hit and fav >= p2:
            p2_hit = 1
            be_hit = 1
            pnl_realizado += w2 * p2
        if t_dist is not None and fav >= t_gat:
            trailing_ativo = True

        if trailing_ativo and t_dist is not None and fav <= (pico_fav - t_dist):
            trailing_hit = 1
            pnl_realizado += w_resto * fav
            status = "trailing"
            break
        if be_hit and fav <= be_offset:
            w_aberto = (0.0 if p1_hit else w1) + (0.0 if p2_hit else w2) + w_resto
            pnl_realizado += w_aberto * be_offset
            status = "breakeven"
            break
        if not be_hit and stop is not None and fav <= -stop:
            w_aberto = (0.0 if p1_hit else w1) + (0.0 if p2_hit else w2) + w_resto
            pnl_realizado += w_aberto * (-stop)
            status = "stop"
            break

    if status == "sem_resolucao":
        ultimo_fav = (ultimo_px - entrada) * sinal
        w_aberto = (0.0 if p1_hit else w1) + (0.0 if p2_hit else w2) + w_resto
        pnl_realizado += w_aberto * ultimo_fav

    return {
        "p1_hit": p1_hit,
        "p2_hit": p2_hit,
        "be_hit": be_hit,
        "trailing_hit": trailing_hit,
        "status_regras": status,
        "pnl_regras_pts": round(pnl_realizado, 6),
    }


def _processar_arquivo(caminho: str):
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            dados = json.load(f)
    except Exception:
        return None

    if not isinstance(dados, dict):
        return None
    pontos = dados.get("pontos")
    if not isinstance(pontos, list) or len(pontos) < MIN_PONTOS:
        return None

    lado = str(dados.get("lado") or "").strip().upper()
    if lado == "COMPRA":
        sinal = 1.0
    elif lado == "VENDA":
        sinal = -1.0
    else:
        return None

    try:
        entrada = float(dados.get("preco_entrada"))
    except (TypeError, ValueError):
        return None
    if entrada <= 0:
        return None

    ativo = str(dados.get("ativo") or "").strip().upper()
    aberto_em = str(dados.get("aberto_em") or "")
    fechado_em = str(dados.get("fechado_em") or "")
    saida_raw = dados.get("preco_saida")
    if saida_raw is None or saida_raw == "":
        preco_saida = ""
        pnl_real_pts = ""
    else:
        preco_saida = float(saida_raw)
        pnl_real_pts = round((preco_saida - entrada) * sinal, 6)

    mfe = 0.0
    mae = 0.0
    for pt in pontos:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            continue
        try:
            px = float(pt[1])
        except (TypeError, ValueError):
            continue
        fav = (px - entrada) * sinal
        adv = (entrada - px) * sinal
        if fav > mfe:
            mfe = fav
        if adv > mae:
            mae = adv

    sim = _simular_regras(ativo, entrada, sinal, pontos)
    return {
        "arquivo": os.path.basename(caminho),
        "data": aberto_em[:10],
        "ativo": ativo,
        "lado": lado,
        "origem": str(dados.get("origem") or ""),
        "aberto_em": aberto_em,
        "fechado_em": fechado_em,
        "duracao_s": _duracao_segundos(aberto_em, fechado_em),
        "preco_entrada": entrada,
        "preco_saida": preco_saida,
        "motivo": str(dados.get("motivo") or ""),
        "n_pontos": len(pontos),
        "pnl_real_pts": pnl_real_pts,
        "mfe_pts": round(mfe, 6),
        "mae_pts": round(mae, 6),
        **sim,
    }


def main(reprocessar: bool = False) -> None:
    os.makedirs(os.path.dirname(CSV_PATH), exist_ok=True)
    existentes = set()
    total_existente = 0
    arquivo_existe = (not reprocessar) and os.path.isfile(CSV_PATH) and os.path.getsize(CSV_PATH) > 0

    if arquivo_existe:
        with open(CSV_PATH, "r", encoding="utf-8-sig", newline="") as f:
            leitor = csv.DictReader(f)
            for linha in leitor:
                total_existente += 1
                nome = (linha.get("arquivo") or "").strip()
                if nome:
                    existentes.add(nome)

    caminhos = []
    for padrao in PASTAS_CAMINHOS:
        caminhos.extend(glob.glob(padrao))
    caminhos.sort(key=lambda p: os.path.basename(p))

    novas = []
    for caminho in caminhos:
        nome = os.path.basename(caminho)
        if nome in existentes:
            continue
        existentes.add(nome)
        linha = _processar_arquivo(caminho)
        if linha is not None:
            novas.append(linha)

    modo = "a" if arquivo_existe else "w"
    with open(CSV_PATH, modo, encoding="utf-8", newline="") as f:
        escritor = csv.DictWriter(f, fieldnames=COLUNAS)
        if not arquivo_existe:
            escritor.writeheader()
        if novas:
            escritor.writerows(novas)

    total_final = total_existente + len(novas)
    print(f"Linhas acrescentadas: {len(novas)} | Total no CSV: {total_final}")


if __name__ == "__main__":
    import sys
    main(reprocessar=("--reprocessar" in sys.argv[1:]))
