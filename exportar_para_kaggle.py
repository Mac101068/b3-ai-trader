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
SAIDA_PADRAO = RAIZ / "b3-ai-trader-kaggle.zip"


def url_redis() -> str:
    url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    if url.startswith("redis://redis:"):
        url = url.replace("redis://redis:", "redis://127.0.0.1:", 1)
    return url


def exportar_estado_redis(destino: Path) -> None:
    try:
        import redis
    except ImportError:
        print("aviso: redis nao instalado; pulando exportacao do estado")
        return
    try:
        r = redis.Redis.from_url(url_redis(), decode_responses=True)
        r.ping()
    except Exception as exc:
        print(f"aviso: Redis indisponivel ({exc}); pulando exportacao do estado")
        return
    estado = {}
    for chave in ("b3:executor:simulado", "b3:executor:abertas", "b3:config:risco"):
        try:
            if ":" in chave and chave.endswith("simulado"):
                estado[chave] = r.hgetall(chave)
            elif chave.endswith("abertas"):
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
    (destino / "estado_redis.json").write_text(
        json.dumps(estado, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("estado do Redis exportado")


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
    if CAMINHOS.exists():
        import shutil
        destino_caminhos = tmp / "dados" / "caminhos"
        destino_caminhos.mkdir(parents=True, exist_ok=True)
        for f in CAMINHOS.glob("*.json"):
            shutil.copy2(f, destino_caminhos / f.name)
        print(f"{len(list(CAMINHOS.glob('*.json')))} arquivos de caminho copiados")
    else:
        print("aviso: pasta dados/caminhos nao existe ainda")

    exportar_estado_redis(tmp)

    # cria zip
    with zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as z:
        for f in tmp.rglob("*"):
            if f.is_file():
                z.write(f, f.relative_to(tmp))
    import shutil
    shutil.rmtree(tmp)
    print(f"pacote criado: {saida} ({saida.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PY