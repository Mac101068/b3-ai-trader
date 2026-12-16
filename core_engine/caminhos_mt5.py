"""Resolve a pasta MQL5\\Files do MT5 conforme o sistema operacional.

No Windows o MT5 nativo guarda os arquivos do EA em
``%APPDATA%\\MetaQuotes\\Terminal\\<ID>\\MQL5\\Files``. No macOS (Wine) o
caminho antigo continua valendo. A variavel ``PONTE_DIR_MT5`` sempre tem
prioridade sobre a deteccao automatica.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

CAMINHO_MAC = (
    "~/Library/Application Support/net.metaquotes.wine.metatrader5"
    "/drive_c/Program Files/MetaTrader 5/MQL5/Files"
)


def _mais_recente(candidatos: list[Path]) -> Path:
    """Escolhe a pasta do Terminal com o log mais novo (o MT5 em uso)."""

    def chave(pasta: Path) -> float:
        logs = pasta / "logs"
        try:
            mais_novo = max((f.stat().st_mtime for f in logs.iterdir()), default=0.0)
        except OSError:
            mais_novo = 0.0
        if mais_novo:
            return mais_novo
        try:
            return pasta.stat().st_mtime
        except OSError:
            return 0.0

    return max(candidatos, key=chave)


def _terminal_windows() -> Optional[Path]:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    base = Path(appdata) / "MetaQuotes" / "Terminal"
    if not base.is_dir():
        return None
    candidatos = [p for p in base.iterdir() if (p / "MQL5" / "Files").is_dir()]
    if not candidatos:
        comum = base / "Common" / "Files"
        return comum if comum.is_dir() else None

    # Prefere a pasta que ja tem telemetria da ponte; senao, o log mais novo.
    com_ponte = [
        p
        for p in candidatos
        if any((p / "MQL5" / "Files").glob("ponte_tele_*.json"))
    ]
    escolhido = _mais_recente(com_ponte or candidatos)
    return escolhido / "MQL5" / "Files"


def dir_mt5_files() -> Path:
    """Devolve a pasta onde o EA le e grava os arquivos da ponte."""
    explicito = os.environ.get("PONTE_DIR_MT5", "").strip()
    if explicito:
        return Path(os.path.expanduser(explicito))
    if os.name == "nt":
        detectado = _terminal_windows()
        if detectado is not None:
            return detectado
        appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
        return Path(appdata) / "MetaQuotes" / "Terminal" / "Common" / "Files"
    return Path(os.path.expanduser(CAMINHO_MAC))
