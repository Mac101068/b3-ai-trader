#!/usr/bin/env python3
"""Empacota os dados de caminho e o estado do Redis para envio ao Kaggle.

Uso:
    ./.venv/bin/python exportar_para_kaggle.py [--saida b3-ai-trader-kaggle.zip]

O arquivo gerado pode ser enviado como dataset privado no Kaggle (Datasets > New Dataset).
O Kaggle usa esses arquivos para rodar testar_saidas.py e medir regras de saida
no mesmo historico, sem precisar do MT5.
"""
from __future__ import annotations

import argparse
import json
import os
import zipfile
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

RAIZ = Path(__file__).resolve().parent
CAMINHOS = RAIZ / "dados" / "caminhos"
CAMINHOS_B3 = RAIZ / "dados" / "caminhos_b3"
SAIDA_PADRAO = RAIZ / "b3-ai-trader-kaggle.zip"


def url_redis() -> str:
    url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    if url.startswith("redis://redis:"):
        url = url.replace("redis://redis:", "redis://127.0.0.1:", 1)
    return url


def exportar_estado_redis(destino: Path, redis_url: str | None = None, nome_arquivo: str = "estado_redis.json") -> None:
    try:
        import redis
    except ImportError:
        print("aviso: redis nao instalado; pulando exportacao do estado")
        return
    try:
        r = redis.Redis.from_url(redis_url or url_redis(), decode_responses=True)
        r.ping()
    except Exception as exc:
        print(f"aviso: Redis indisponivel ({exc}); pulando exportacao do estado")
        return
    estado = {}
    for chave in ("b3:executor:simulado", "b3:executor:abertas", "b3:config:risco", "b3:executor:giro", "b3:config:renko"):
        try:
            if chave.endswith(("simulado", "abertas", "renko")):
                estado[chave] = r.hgetall(chave)
            else:
                v = r.get(chave)
                estado[chave] = json.loads(v) if v else None
        except Exception:
            pass
    # decisoes por ativo
    decisoes = {}
    for chave in r.scan_iter(match="b3:executor:decisoes:ativo:*"):
        nome = chave.decode() if isinstance(chave, bytes) else str(chave)
        itens = r.lrange(nome, 0, -1)
        decisoes[nome] = [json.loads(x) for x in itens if x]
    estado["b3:executor:decisoes:ativo"] = decisoes
    (destino / nome_arquivo).write_text(
        json.dumps(estado, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"estado do Redis exportado -> {nome_arquivo}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--saida", default=str(SAIDA_PADRAO))
    args = parser.parse_args()
    saida = Path(args.saida)
    if saida.exists():
        saida.unlink()

    tmp = RAIZ / ".export_tmp"
    tmp.mkdir(exist_ok=True)
    # limpa
    for f in tmp.iterdir():
        if f.is_file():
            f.unlink()
        elif f.is_dir():
            import shutil
            shutil.rmtree(f)

    # copia caminhos
    import shutil
    if CAMINHOS.exists():
        destino_caminhos = tmp / "dados" / "caminhos"
        destino_caminhos.mkdir(parents=True, exist_ok=True)
        for f in CAMINHOS.glob("*.json"):
            shutil.copy2(f, destino_caminhos / f.name)
        print(f"{len(list(CAMINHOS.glob('*.json')))} arquivos de caminho copiados")
    else:
        print("aviso: pasta dados/caminhos nao existe ainda")

    # copia caminhos B3 (WIN/WDO)
    if CAMINHOS_B3.exists():
        arqs_b3 = list(CAMINHOS_B3.glob("*.json"))
        if arqs_b3:
            destino_b3 = tmp / "dados" / "caminhos_b3"
            destino_b3.mkdir(parents=True, exist_ok=True)
            for f in arqs_b3:
                shutil.copy2(f, destino_b3 / f.name)
            print(f"{len(arqs_b3)} arquivos de caminho B3 copiados")

    # copia scripts de analise para rodar direto no Kaggle
    for script_nome in ("testar_saidas.py", "medir_efeito.py"):
        src = RAIZ / script_nome
        if src.exists():
            shutil.copy2(src, tmp / script_nome)

    exportar_estado_redis(tmp, url_redis(), "estado_redis.json")
    # Tambem exporta estado da B3 (Redis DB 1: Giro Hedge B3, config WIN/WDO, decisoes)
    url_b3 = url_redis().rsplit("/", 1)[0] + "/1"
    exportar_estado_redis(tmp, url_b3, "estado_redis_b3.json")

    # exporta deals reais recentes do MT5 Forex e MT5 B3 (somente leitura, opcional)
    def _exportar_deals(nome_arq: str, mt5_path: str | None = None) -> None:
        try:
            import datetime as _dt
            import MetaTrader5 as mt5
            ok = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok:
                return
            try:
                fim = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) + _dt.timedelta(days=1)
                ini = fim - _dt.timedelta(days=14)
                deals = mt5.history_deals_get(ini, fim) or []
                acc = mt5.account_info()
                lista_deals = [
                    {
                        "ticket": int(d.ticket),
                        "time": int(d.time),
                        "symbol": str(d.symbol),
                        "type": int(d.type),
                        "entry": int(d.entry),
                        "volume": float(d.volume),
                        "price": float(d.price),
                        "profit": float(d.profit),
                        "commission": float(d.commission),
                        "swap": float(d.swap),
                        "magic": int(d.magic),
                    }
                    for d in deals
                    if d.symbol
                ]
                (tmp / nome_arq).write_text(
                    json.dumps(
                        {
                            "conta": int(acc.login) if acc else None,
                            "moeda": str(acc.currency) if acc else "USD",
                            "saldo": float(acc.balance) if acc else None,
                            "deals": lista_deals,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                print(f"{len(lista_deals)} deals MT5 exportados -> {nome_arq}")
            finally:
                mt5.shutdown()
        except Exception as exc:
            print(f"aviso: nao exportei {nome_arq} ({exc})")

    _exportar_deals("mt5_deals.json", r"C:\Program Files\Tickmill MT5 Terminal\terminal64.exe")
    _exportar_deals("mt5_deals_b3.json", r"C:\Program Files\MetaTrader 5 Terminal\terminal64.exe")

    # cria zip
    with zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as z:
        for f in tmp.rglob("*"):
            if f.is_file():
                z.write(f, f.relative_to(tmp))
    shutil.rmtree(tmp)
    print(f"pacote criado: {saida} ({saida.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())