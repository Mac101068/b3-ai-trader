#!/usr/bin/env python3
"""Testa regras de saida no mesmo historico de caminhos de preco.

Le os arquivos gravados pelo executor em ``dados/caminhos`` (um JSON por
operacao, com o caminho de precos) e remonta cada operacao com varias regras
de stop, alvo e trailing. Assim todas as regras veem o mesmo mercado.

O caminho guarda o preco de saida (bid na compra, ask na venda). A entrada
pagou o outro lado, entao o spread ja esta no resultado de cada regra.

Como o preco e lido: alvo e ordem limitada, fecha no nivel e nao paga
slippage; stop, trailing e timeout saem a mercado e pagam o slippage fixo.

O executor grava uma janela fixa de 10 min por sinal (10 min por padrao),
mesmo depois de a posicao fechar, entao uma regra mais larga tem o caminho
inteiro. Arquivos antigos terminam na saida original: nesses, uma regra mais
larga pode nao chegar ao fim e aparece na coluna "trunc".

Tambem ha arquivos de sinal recusado (cooldown, posicao aberta). Eles nao
tiveram posicao real: o preco de entrada e o que a posicao pagaria se tivesse
entrado. Servem para testar filtros.

Uso:
    ./.venv/bin/python testar_saidas.py
    ./.venv/bin/python testar_saidas.py --stops 3,4,5 --alvos 4,6,8 \
        --trailing nenhum,50/50,40/40 --timeout 600
    ./.venv/bin/python testar_saidas.py --ativo USDJPY --ordenar taxa
    ./.venv/bin/python testar_saidas.py --origem todos
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

DIR_PADRAO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dados", "caminhos")


def carregar_caminhos(
    diretorio: str, ativo: Optional[str] = None, origem: str = "entrada"
) -> List[Dict[str, Any]]:
    """Le os JSON de caminho. ``origem`` filtra entrada, recusado ou todos."""
    trades: List[Dict[str, Any]] = []
    for arquivo in sorted(glob.glob(os.path.join(diretorio, "*.json"))):
        try:
            with open(arquivo, "r", encoding="utf-8") as aberto:
                dados = json.load(aberto)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"aviso: {os.path.basename(arquivo)} ignorado ({exc})", file=sys.stderr)
            continue
        if ativo and str(dados.get("ativo") or "").upper() != ativo.upper():
            continue
        # Arquivos antigos nao tem "origem"; eles sao todos de entrada.
        origem_arquivo = str(dados.get("origem") or "entrada").lower()
        if origem != "todos" and origem_arquivo != origem:
            continue
        try:
            pontos = [(int(ms), float(preco)) for ms, preco in dados.get("pontos") or []]
        except (TypeError, ValueError):
            continue
        entrada = float(dados.get("preco_entrada") or 0.0)
        lado = str(dados.get("lado") or "").upper()
        if len(pontos) < 2 or entrada <= 0 or lado not in {"COMPRA", "VENDA"}:
            continue
        pontos.sort(key=lambda ponto: ponto[0])
        trades.append(
            {
                "arquivo": os.path.basename(arquivo),
                "ativo": dados.get("ativo"),
                "lado": lado,
                "preco_entrada": entrada,
                "aberto_em": dados.get("aberto_em"),
                "origem": origem_arquivo,
                "motivo_recusa": dados.get("motivo_recusa"),
                "motivo": dados.get("motivo"),
                "janela_ms": dados.get("janela_ms"),
                "pontos": pontos,
            }
        )
    return trades


def _slippage(lado: str, preco: float, slippage_bps: float) -> float:
    """Preco de saida a mercado, pior que o visto."""
    if slippage_bps <= 0 or preco <= 0:
        return preco
    sinal = 1.0 if lado == "COMPRA" else -1.0
    return preco * (1.0 - sinal * slippage_bps / 10000.0)


def simular(
    trade: Dict[str, Any],
    stop_bps: float,
    alvo_bps: float,
    ativacao: float = 0.0,
    distancia: float = 0.5,
    timeout_s: float = 600.0,
    slippage_bps: float = 0.3,
    prioridade: str = "stop",
) -> Dict[str, Any]:
    """Remonta uma operacao com a regra pedida e devolve motivo e resultado."""
    lado = trade["lado"]
    entrada = trade["preco_entrada"]
    sinal = 1.0 if lado == "COMPRA" else -1.0
    distancia_stop = entrada * stop_bps / 10000.0
    distancia_alvo = entrada * alvo_bps / 10000.0
    stop = entrada - sinal * distancia_stop
    alvo = entrada + sinal * distancia_alvo
    melhor = trade["pontos"][0][1]
    trailing_ativo = False

    def resultado(preco: float, motivo: str, aplicar_slippage: bool, ms: int) -> Dict[str, Any]:
        fill = _slippage(lado, preco, slippage_bps if aplicar_slippage else 0.0)
        pnl = (fill - entrada) * sinal / entrada * 10000.0
        return {
            "motivo": motivo,
            "pnl_bps": round(pnl, 2),
            "ms": ms,
            "truncado": False,
            "trailing": trailing_ativo,
        }

    for ms, preco in trade["pontos"]:
        melhor = max(melhor, preco) if sinal > 0 else min(melhor, preco)
        alvo_ok = preco >= alvo if sinal > 0 else preco <= alvo
        stop_ok = preco <= stop if sinal > 0 else preco >= stop
        if alvo_ok and stop_ok:
            # Um unico ponto tocou os dois niveis: nao da para saber a ordem.
            if prioridade == "alvo":
                stop_ok = False
            else:
                alvo_ok = False
        if alvo_ok:
            return resultado(alvo, "alvo", False, ms)
        if stop_ok:
            # O stop e ordem a mercado no nivel (com slippage) ou no preco do
            # tick quando e trailing, como faz o executor.
            return resultado(preco if trailing_ativo else stop, "stop", True, ms)

        if ativacao > 0 and distancia_stop > 0 and distancia_alvo > 0:
            lucro = (melhor - entrada) * sinal
            if lucro >= ativacao * distancia_alvo:
                novo = melhor - sinal * distancia * distancia_alvo
                if (novo - stop) * sinal > 0:
                    stop = novo
                    trailing_ativo = True

        if timeout_s > 0 and ms >= timeout_s * 1000:
            return resultado(preco, "timeout", True, ms)

    # O caminho acabou antes da regra fechar: resultado truncado.
    ultimo_ms, ultimo_preco = trade["pontos"][-1]
    saida = resultado(ultimo_preco, "fim", True, ultimo_ms)
    saida["truncado"] = True
    return saida


def _resumir(resultados: List[Dict[str, Any]]) -> Dict[str, Any]:
    pnl = [r["pnl_bps"] for r in resultados]
    acertos = sum(1 for r in resultados if r["motivo"] != "fim" and r["pnl_bps"] > 0)
    erros = sum(1 for r in resultados if r["motivo"] != "fim" and r["pnl_bps"] < 0)
    empates = sum(1 for r in resultados if r["motivo"] != "fim" and r["pnl_bps"] == 0)
    truncados = sum(1 for r in resultados if r["truncado"])
    decididas = acertos + erros
    total = sum(pnl)
    return {
        "n": len(resultados),
        "acertos": acertos,
        "erros": erros,
        "empates": empates,
        "truncados": truncados,
        "taxa": acertos / decididas * 100.0 if decididas else 0.0,
        "bps_op": total / len(pnl) if pnl else 0.0,
        "bps_total": total,
    }


def _regra_texto(
    stop_bps: float, alvo_bps: float, ativacao: float, distancia: float, timeout_s: float
) -> str:
    if ativacao > 0:
        trailing = f"trail {ativacao * 100:.0f}/{distancia * 100:.0f}"
    else:
        trailing = "sem trail"
    tempo = f"{timeout_s / 60:.0f}min" if timeout_s > 0 else "sem tempo"
    return f"{stop_bps:g}/{alvo_bps:g} bps | {trailing} | {tempo}"


def _lista_floats(texto: str) -> List[float]:
    return [float(item) for item in texto.split(",") if item.strip()]


def _lista_trailing(texto: str) -> List[Tuple[float, float]]:
    """Aceita "nenhum" e pares como "50/50" (percentual do alvo)."""
    regras: List[Tuple[float, float]] = []
    for item in texto.split(","):
        item = item.strip().lower()
        if not item:
            continue
        if item in {"nenhum", "sem", "off", "0", "0/0"}:
            regras.append((0.0, 0.0))
            continue
        if "/" not in item:
            raise SystemExit(f"trailing invalido: {item} (use 50/50 ou nenhum)")
        ativacao, distancia = item.split("/", 1)
        regras.append((float(ativacao) / 100.0, float(distancia) / 100.0))
    return regras


def main() -> int:
    parser = argparse.ArgumentParser(description="Compara regras de saida no mesmo historico")
    parser.add_argument("--diretorio", default=DIR_PADRAO, help="pasta com os JSON de caminho")
    parser.add_argument("--stops", default="3,4,5,6", help="stops em bps, separados por virgula")
    parser.add_argument("--alvos", default="4,6,8", help="alvos em bps, separados por virgula")
    parser.add_argument(
        "--trailing",
        default="nenhum,50/50,40/40",
        help="trailing: nenhum,50/50,40/40 (percentual da ativacao e da distancia)",
    )
    parser.add_argument("--timeout", type=float, default=600.0, help="tempo maximo em segundos")
    parser.add_argument("--slippage", type=float, default=0.3, help="slippage fixo, em bps")
    parser.add_argument("--prioridade", choices=("stop", "alvo"), default="stop")
    parser.add_argument("--ativo", default=None, help="testa so um ativo")
    parser.add_argument("--ordenar", choices=("bps", "taxa", "total"), default="bps")
    parser.add_argument(
        "--origem",
        choices=("entrada", "recusado", "todos"),
        default="entrada",
        help="entrada = operacoes que existiram; recusado = sinais bloqueados",
    )
    args = parser.parse_args()

    trades = carregar_caminhos(args.diretorio, args.ativo, args.origem)
    if not trades:
        print(f"nenhum caminho valido em {args.diretorio} (origem={args.origem})")
        return 1

    stops = _lista_floats(args.stops)
    alvos = _lista_floats(args.alvos)
    trailings = _lista_trailing(args.trailing)

    print(f"{len(trades)} operacoes em {args.diretorio}")
    print(f"origem: {args.origem}")
    if args.ativo:
        print(f"filtro: ativo={args.ativo.upper()}")
    print(
        f"slippage {args.slippage:g} bps | timeout {args.timeout / 60:.0f} min | "
        f"prioridade no empate: {args.prioridade}"
    )
    print(
        "aviso: arquivo antigo termina na saida original; regras mais largas ficam "
        "truncadas (coluna trunc). O arquivo novo cobre 10 min fixos.\n"
    )

    linhas = []
    for stop_bps in stops:
        for alvo_bps in alvos:
            for ativacao, distancia in trailings:
                resultados = [
                    simular(
                        trade,
                        stop_bps=stop_bps,
                        alvo_bps=alvo_bps,
                        ativacao=ativacao,
                        distancia=distancia or 0.5,
                        timeout_s=args.timeout,
                        slippage_bps=args.slippage,
                        prioridade=args.prioridade,
                    )
                    for trade in trades
                ]
                # O mesmo resultado separado por lado: a venda tem taxa pior,
                # entao a regra pode funcionar em uma ponta e nao na outra.
                por_lado = {
                    lado: _resumir(
                        [r for t, r in zip(trades, resultados, strict=False) if t["lado"] == lado]
                    )
                    for lado in ("COMPRA", "VENDA")
                }
                linhas.append(
                    (
                        _regra_texto(stop_bps, alvo_bps, ativacao, distancia or 0.5, args.timeout),
                        _resumir(resultados),
                        por_lado["COMPRA"],
                        por_lado["VENDA"],
                    )
                )

    chave = {"bps": "bps_op", "taxa": "taxa", "total": "bps_total"}[args.ordenar]
    linhas.sort(key=lambda item: item[1][chave], reverse=True)

    cabecalho = (
        f"{'regra':38s} {'n':>3s} {'ac':>3s} {'er':>3s} {'emp':>3s} "
        f"{'trunc':>5s} {'taxa':>6s} {'bps/op':>7s} {'bps total':>9s}"
    )
    print(cabecalho)
    print("-" * len(cabecalho))
    for texto, resumo, _, _ in linhas:
        print(
            f"{texto:38s} {resumo['n']:3d} {resumo['acertos']:3d} {resumo['erros']:3d} "
            f"{resumo['empates']:3d} {resumo['truncados']:5d} {resumo['taxa']:5.1f}% "
            f"{resumo['bps_op']:7.2f} {resumo['bps_total']:9.1f}"
        )

    # Mesma comparacao, aberta por lado. A venda vinha pior, entao a pergunta
    # aqui e se alguma regra corrige a ponta vendida.
    print("\npor lado (COMPRA | VENDA):")
    cabecalho_lado = (
        f"{'regra':38s} {'n_c':>3s} {'taxa_c':>6s} {'bps_c':>6s} "
        f"{'n_v':>3s} {'taxa_v':>6s} {'bps_v':>6s} {'diferenca':>9s}"
    )
    print(cabecalho_lado)
    print("-" * len(cabecalho_lado))
    for texto, _, compra, venda in linhas:
        diferenca = compra["bps_op"] - venda["bps_op"]
        print(
            f"{texto:38s} {compra['n']:3d} {compra['taxa']:5.1f}% {compra['bps_op']:6.2f} "
            f"{venda['n']:3d} {venda['taxa']:5.1f}% {venda['bps_op']:6.2f} {diferenca:9.2f}"
        )

    print(
        "\nleitura: 'ac' e 'er' contam so saidas decididas; 'emp' sao pnl zero e "
        "'trunc' sao operacoes que o caminho nao deixou terminar."
    )
    print("bps/op e a media sobre todas as operacoes; taxa = ac / (ac + er).")
    print("diferenca = bps/op da compra menos bps/op da venda (positivo: compra melhor).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
