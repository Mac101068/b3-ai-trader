"""Configuracao comum dos testes: deixa os modulos do projeto importaveis."""

import os
import sys

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

for caminho in (
    RAIZ,
    os.path.join(RAIZ, "core_engine"),
    os.path.join(RAIZ, "backend_api"),
):
    if caminho not in sys.path:
        sys.path.insert(0, caminho)

# Os testes nao devem depender de um .env local nem de Redis/MT5.
os.environ.setdefault("B3_ENV_FILE", os.devnull)
