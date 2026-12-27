#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Agente: relatorio-diario
Gera o relatorio diario de desempenho dos dois perfis (Forex USD e B3 BRL)
a partir de dados/historico_pnl_diario*.json (somente leitura).

Uso:
    python scripts/relatorio_diario.py                 # ultimo pregao disponivel
    python scripts/relatorio_diario.py --data 2026-12-18
    python scripts/relatorio_diario.py --dias 5        # tabela dos ultimos 5 pregoes
    python scripts/relatorio_diario.py --salvar        # grava tambem em logs/relatorio_<data>.md
"""

import argparse
import json
import sys
from pathlib import Path

try:
    import colorama
    colorama.init()
    GREEN, RED, YELLOW, CYAN, RESET = "\033[92m", "\033[91m", "\033[93m", "\033[96m", "\033[0m"
except ImportError:
    GREEN = RED = YELLOW = CYAN = RESET = ""

RAIZ = Path(__file__).resolve().parent.parent
PERFIS = [
    ("FOREX", "Forex/Ouro/Indices (Tickmill DEMO 25408677)", RAIZ / "dados" / "historico_pnl_diario.json", "US$"),
    ("B3", "B3 (XP DEMO 50534540)", RAIZ / "dados" / "historico_pnl_diario_b3.json", "R$"),
]
ORIGENS = ("TELEMETRIA", "GIRO", "MANUAL")


def fmt(valor, moeda):
    v = float(valor or 0.0)
    return f"{'-' if v < 0 else '+'}{moeda} {abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def cor(valor):
    return GREEN if float(valor or 0) > 0 else (RED if float(valor or 0) < 0 else YELLOW)


def wr(ganhos, perdas):
    t = int(ganhos or 0) + int(perdas or 0)
    return round(100.0 * int(ganhos or 0) / t, 1) if t else 0.0


def carregar(caminho):
    if not caminho.exists():
        return {}
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        return dados if isinstance(dados, dict) else {}
    except Exception as exc:
        print(f"{RED}Erro ao ler {caminho.name}: {exc}{RESET}")
        return {}


def escolher_data(hist, data_pedida):
    datas = sorted(k for k in hist if isinstance(hist[k], dict))
    if not datas:
        return None
    if data_pedida:
        return data_pedida if data_pedida in hist else None
    return datas[-1]  # ultimo pregao gravado (cobre fim de semana/feriado)


def bloco_perfil(nome, titulo, hist, moeda, data, linhas_md):
    dia = hist.get(data) or {}
    if not dia:
        msg = f"[{nome}] sem dados para {data}."
        print(f"{YELLOW}{msg}{RESET}")
        linhas_md.append(f"\n## {titulo}\n\n_{msg}_\n")
        return 0.0

    realizado = float(dia.get("realizado") or 0.0)
    comissao = float(dia.get("comissao") or 0.0)
    flutuante = float(dia.get("flutuante") or 0.0)
    liquido = float(dia.get("liquido") if dia.get("liquido") is not None else realizado + comissao)
    ganhos, perdas = int(dia.get("wins") or 0), int(dia.get("losses") or 0)

    print(f"\n{CYAN}=== {titulo} · {data} ==={RESET}")
    print(f"  Fechados: {dia.get('fechados', 0)}  |  WR: {wr(ganhos, perdas)}% ({ganhos}W/{perdas}L)")
    print(
        f"  Realizado: {cor(realizado)}{fmt(realizado, moeda)}{RESET}  |  Comissao: {fmt(comissao, moeda)}"
        f"  |  Liquido: {cor(liquido)}{fmt(liquido, moeda)}{RESET}  |  Flutuante: {cor(flutuante)}{fmt(flutuante, moeda)}{RESET}"
    )

    linhas_md.append(f"\n## {titulo} — {data}\n")
    linhas_md.append(f"- Fechados: **{dia.get('fechados', 0)}** · WR **{wr(ganhos, perdas)}%** ({ganhos}W/{perdas}L)")
    linhas_md.append(
        f"- Realizado **{fmt(realizado, moeda)}** · Comissão {fmt(comissao, moeda)} · "
        f"Líquido **{fmt(liquido, moeda)}** · Flutuante {fmt(flutuante, moeda)}\n"
    )

    por_origem = dia.get("por_origem") or {}
    if por_origem:
        print("  Por origem:")
        linhas_md.append("| Origem | Fechados | WR | Realizado |\n|---|---:|---:|---:|")
        for o in ORIGENS:
            s = por_origem.get(o)
            if not s:
                continue
            r = float(s.get("realizado") or 0.0)
            print(
                f"    {o:<11} {int(s.get('fechados') or 0):>5} tr  WR {wr(s.get('wins'), s.get('losses')):>5}%  "
                f"{cor(r)}{fmt(r, moeda)}{RESET}"
            )
            linhas_md.append(f"| {o} | {s.get('fechados', 0)} | {wr(s.get('wins'), s.get('losses'))}% | {fmt(r, moeda)} |")
        linhas_md.append("")

    por_ativo = dia.get("por_ativo") or {}
    if por_ativo:
        print("  Por ativo:")
        linhas_md.append("| Ativo | Fechados | WR | Realizado | Comissão | Tel/Giro/Man |\n|---|---:|---:|---:|---:|---|")
        for ativo, s in sorted(por_ativo.items(), key=lambda kv: float((kv[1] or {}).get("realizado") or 0), reverse=True):
            if not isinstance(s, dict):
                continue
            r = float(s.get("realizado") or 0.0)
            mix = f"{s.get('telemetria', '-')}/{s.get('giro', '-')}/{s.get('manual', '-')}"
            print(
                f"    {ativo:<8} {int(s.get('fechados') or 0):>5} tr  WR {wr(s.get('wins'), s.get('losses')):>5}%  "
                f"{cor(r)}{fmt(r, moeda):>14}{RESET}  com {fmt(s.get('comissao'), moeda)}  [T/G/M {mix}]"
            )
            linhas_md.append(
                f"| {ativo} | {s.get('fechados', 0)} | {wr(s.get('wins'), s.get('losses'))}% | "
                f"{fmt(r, moeda)} | {fmt(s.get('comissao'), moeda)} | {mix} |"
            )
        linhas_md.append("")
    return liquido


def tabela_dias(nome, hist, moeda, n, linhas_md):
    datas = sorted(k for k in hist if isinstance(hist[k], dict))[-n:]
    if not datas:
        return
    print(f"\n{CYAN}--- {nome}: ultimos {len(datas)} pregoes ---{RESET}")
    linhas_md.append(f"\n### {nome} — últimos {len(datas)} pregões\n\n| Data | Fechados | WR | Líquido | Acumulado |\n|---|---:|---:|---:|---:|")
    acum = 0.0
    for d in datas:
        x = hist[d]
        liq = float(x.get("liquido") if x.get("liquido") is not None else (x.get("realizado") or 0) + (x.get("comissao") or 0))
        acum += liq
        print(
            f"  {d}  {int(x.get('fechados') or 0):>5} tr  WR {wr(x.get('wins'), x.get('losses')):>5}%  "
            f"{cor(liq)}{fmt(liq, moeda):>14}{RESET}  acum {cor(acum)}{fmt(acum, moeda)}{RESET}"
        )
        linhas_md.append(f"| {d} | {x.get('fechados', 0)} | {wr(x.get('wins'), x.get('losses'))}% | {fmt(liq, moeda)} | {fmt(acum, moeda)} |")


def main():
    ap = argparse.ArgumentParser(description="Relatorio diario B3 AI Trader (Forex + B3)")
    ap.add_argument("--data", help="Data BRT AAAA-MM-DD (padrao: ultimo pregao gravado em cada perfil)")
    ap.add_argument("--dias", type=int, default=0, help="Mostra tambem tabela dos ultimos N pregoes")
    ap.add_argument("--salvar", action="store_true", help="Grava logs/relatorio_<data>.md")
    args = ap.parse_args()

    print(f"{CYAN}{'=' * 64}\n      RELATORIO DIARIO - B3 AI Trader (contas DEMO)\n{'=' * 64}{RESET}")
    linhas_md = ["# Relatório Diário — B3 AI Trader (DEMO)"]
    algum = False
    datas_usadas = []

    for nome, titulo, caminho, moeda in PERFIS:
        hist = carregar(caminho)
        if not hist:
            print(f"{YELLOW}[{nome}] historico nao encontrado: {caminho}{RESET}")
            continue
        data = escolher_data(hist, args.data)
        if not data:
            print(f"{YELLOW}[{nome}] sem pregao {'em ' + args.data if args.data else 'gravado'}.{RESET}")
            continue
        algum = True
        datas_usadas.append(data)
        bloco_perfil(nome, titulo, hist, moeda, data, linhas_md)
        if args.dias > 0:
            tabela_dias(nome, hist, moeda, args.dias, linhas_md)

    if not algum:
        print(f"{RED}Nenhum historico PnL disponivel. Rode o executor para gerar dados.{RESET}")
        return 1

    print(f"\n{CYAN}Obs.: moedas nao sao somadas entre perfis (US$ x R$).{RESET}")
    if args.salvar:
        destino = RAIZ / "logs" / f"relatorio_{max(datas_usadas)}.md"
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text("\n".join(linhas_md) + "\n", encoding="utf-8")
        print(f"{GREEN}Relatorio salvo em {destino}{RESET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
