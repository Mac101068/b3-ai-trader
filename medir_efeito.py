"""Compara a taxa de acerto do executor antes e depois de um horario de corte.

Le as decisoes gravadas no Redis (lista global e lista por ativo), separa as
saidas pelo horario de entrada e mostra, em cada periodo: acertos, erros,
expirados, taxa de acerto e pnl em bps.

Uso:
    ./.venv/bin/python medir_efeito.py [CORTE_ISO]

O corte padrao e o momento em que a ponte passou a usar os limiares novos.
"""

from __future__ import annotations

import collections
import json
import os
import sys

import redis

CORTE_PADRAO = "2026-12-14T11:22"
URL_REDIS = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")

CHAVE_GLOBAL = "b3:executor:decisoes"
PREFIXO_ATIVO = "b3:executor:decisoes:ativo:"


def _carregar(r: redis.Redis) -> list[dict]:
    vistos: dict[str, dict] = {}
    chaves = [CHAVE_GLOBAL] + [c for c in r.keys(PREFIXO_ATIVO + "*")]
    for chave in chaves:
        for bruto in r.lrange(chave, 0, -1):
            try:
                registro = json.loads(bruto)
            except json.JSONDecodeError:
                continue
            vistos[bruto] = registro
    return list(vistos.values())


def _resumo(saidas: list[dict]) -> str:
    acertos = sum(1 for s in saidas if s.get("resultado") == "ACERTO")
    erros = sum(1 for s in saidas if s.get("resultado") == "ERRO")
    expirados = sum(1 for s in saidas if s.get("resultado") == "EXPIRADO")
    decididas = acertos + erros
    taxa = acertos / decididas * 100.0 if decididas else 0.0
    pnl = sum(float(s.get("pnl_bps") or 0.0) for s in saidas)
    media = pnl / len(saidas) if saidas else 0.0
    return (
        f"{len(saidas):4d} saidas | {acertos:3d} acertos | {erros:3d} erros | "
        f"{expirados:3d} expirados | taxa {taxa:5.1f}% | "
        f"pnl {pnl:8.1f} bps | media {media:5.2f} bps"
    )


def _extremos(periodo: str, saidas: list[dict], entradas: dict[tuple, dict]) -> None:
    """Mostra ate onde a operacao andou a favor e contra antes de fechar."""
    com_extremos = [s for s in saidas if s.get("mfe_bps") is not None]
    if not com_extremos:
        return
    mfe = [float(s["mfe_bps"]) for s in com_extremos]
    mae = [float(s["mae_bps"]) for s in com_extremos]
    positivas = [s for s in com_extremos if float(s["mfe_bps"]) > 0]
    voltaram = [s for s in positivas if float(s.get("pnl_bps") or 0.0) < 0]
    def alvo_de(saida: dict) -> float:
        chave = (saida.get("ativo"), str(saida.get("aberto_em") or "")[:19])
        entrada = entradas.get(chave, {})
        return float(entrada.get("alvo_bps") or 0.0)

    alvo_bps = [b for b in (alvo_de(s) for s in com_extremos) if b > 0]
    passaram_metade = [
        s for s in com_extremos if alvo_de(s) > 0 and float(s["mfe_bps"]) >= 0.5 * alvo_de(s)
    ]
    def media(v) -> float:
        return sum(v) / len(v) if v else 0.0

    print(
        f"  {periodo} extremos: mfe medio {media(mfe):5.2f} bps | "
        f"mae medio {media(mae):5.2f} bps | "
        f"favoraveis {len(positivas)}/{len(com_extremos)} ({len(positivas) / len(com_extremos) * 100:4.1f}%) | "
        f"viraram perda {len(voltaram)} | "
        f"passaram 50% do alvo {len(passaram_metade)}/{len(com_extremos)}"
    )
    if alvo_bps:
        print(f"  {periodo} alvo usado: media {media(alvo_bps):.1f} bps")


def main() -> int:
    corte = sys.argv[1] if len(sys.argv) > 1 else CORTE_PADRAO
    r = redis.Redis.from_url(URL_REDIS, decode_responses=True)
    decisoes = _carregar(r)
    saidas = [d for d in decisoes if d.get("decisao") == "saida"]
    if not saidas:
        print("nenhuma saida registrada")
        return 0

    antes = [s for s in saidas if str(s.get("aberto_em") or s.get("ts") or "") < corte]
    depois = [s for s in saidas if str(s.get("aberto_em") or s.get("ts") or "") >= corte]

    print(f"corte: entradas a partir de {corte}")
    print(f"ANTES  {_resumo(antes)}")
    print(f"DEPOIS {_resumo(depois)}")

    entradas = {
        (d.get("ativo"), str(d.get("ts") or "")[:19]): d
        for d in decisoes
        if d.get("decisao") == "entrada"
    }
    for periodo, lista in (("ANTES", antes), ("DEPOIS", depois)):
        _extremos(periodo, lista, entradas)
        por_ativo = collections.defaultdict(list)
        for s in lista:
            por_ativo[s.get("ativo", "?")].append(s)
        for ativo in sorted(por_ativo):
            print(f"  {periodo} {ativo:8s} {_resumo(por_ativo[ativo])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
