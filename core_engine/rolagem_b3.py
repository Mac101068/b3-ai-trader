"""Rolagem automatica de contratos futuros da B3 (WIN/IND e WDO/DOL).

Regra padrao: troca para o contrato seguinte 1 dia util antes do vencimento (D-1).
- WIN/IND: meses pares (G, J, M, Q, V, Z), vencimento na quarta-feira mais proxima do dia 15.
- WDO/DOL: todos os meses (F, G, H, J, K, M, N, Q, U, V, X, Z), vencimento no 1o dia util do mes.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


TZ_BRT = timezone(timedelta(hours=-3))

LETRAS_MES_WDO: Dict[int, str] = {
    1: "F",
    2: "G",
    3: "H",
    4: "J",
    5: "K",
    6: "M",
    7: "N",
    8: "Q",
    9: "U",
    10: "V",
    11: "X",
    12: "Z",
}

MESES_WIN: Tuple[int, ...] = (2, 4, 6, 8, 10, 12)
LETRAS_MES_WIN: Dict[int, str] = {m: LETRAS_MES_WDO[m] for m in MESES_WIN}

# Feriados nacionais fixos (sem pregao na B3).
FERIADOS_FIXOS_B3: set[Tuple[int, int]] = {
    (1, 1),    # Confraternizacao Universal
    (4, 21),   # Tiradentes
    (5, 1),    # Dia do Trabalho
    (9, 7),    # Independencia
    (10, 12),  # Nossa Senhora Aparecida
    (11, 2),   # Finados
    (11, 15),  # Proclamacao da Republica
    (11, 20),  # Consciencia Negra
    (12, 25),  # Natal
}

_RE_CONTRATO_B3 = re.compile(r"^(WIN|IND|WDO|DOL)([FGHJKMNQUVXZ])(\d{2})$")


def _eh_dia_util_b3(d: date) -> bool:
    if d.weekday() >= 5:  # sabado (5) ou domingo (6)
        return False
    if (d.month, d.day) in FERIADOS_FIXOS_B3:
        return False
    return True


def dia_util_anterior_b3(d: date, passos: int = 1) -> date:
    """Retorna o dia util B3 anterior (ou `passos` dias uteis antes)."""
    atual = d
    restantes = max(1, int(passos))
    while restantes > 0:
        atual -= timedelta(days=1)
        if _eh_dia_util_b3(atual):
            restantes -= 1
    return atual


def _proximo_dia_util_b3(d: date) -> date:
    atual = d
    while not _eh_dia_util_b3(atual):
        atual += timedelta(days=1)
    return atual


def vencimento_wdo(ano: int, mes: int) -> date:
    """Primeiro dia util do mes de vencimento do WDO/DOL."""
    return _proximo_dia_util_b3(date(ano, mes, 1))


def vencimento_win(ano: int, mes: int) -> date:
    """Quarta-feira mais proxima do dia 15 do mes par de vencimento do WIN/IND."""
    d15 = date(ano, mes, 15)
    # weekday(): segunda=0, terca=1, quarta=2, quinta=3, sexta=4, sabado=5, domingo=6
    delta = (2 - d15.weekday())
    if delta > 3:
        delta -= 7
    elif delta < -3:
        delta += 7
    quarta = d15 + timedelta(days=delta)
    if not _eh_dia_util_b3(quarta):
        return dia_util_anterior_b3(quarta, 1)
    return quarta


def _codigo_contrato(prefixo: str, ano: int, mes: int) -> str:
    letra = LETRAS_MES_WDO[mes]
    return f"{prefixo.upper()}{letra}{ano % 100:02d}"


def contrato_vigente_win(
    data_ref: Optional[date] = None,
    dias_antes: int = 1,
    prefixo: str = "WIN",
) -> str:
    """Retorna o contrato WIN/IND vigente considerando rolagem em D-`dias_antes`."""
    hoje = data_ref or datetime.now(TZ_BRT).date()
    candidatos: List[Tuple[date, int, int]] = []
    for ano in (hoje.year, hoje.year + 1):
        for mes in MESES_WIN:
            venc = vencimento_win(ano, mes)
            rolagem = dia_util_anterior_b3(venc, dias_antes) if dias_antes > 0 else venc
            candidatos.append((rolagem, ano, mes))
    candidatos.sort()
    for rolagem, ano, mes in candidatos:
        if hoje < rolagem:
            return _codigo_contrato(prefixo, ano, mes)
    # Fallback seguro
    return _codigo_contrato(prefixo, hoje.year + 1, MESES_WIN[0])


def contrato_vigente_wdo(
    data_ref: Optional[date] = None,
    dias_antes: int = 1,
    prefixo: str = "WDO",
) -> str:
    """Retorna o contrato WDO/DOL vigente considerando rolagem em D-`dias_antes`."""
    hoje = data_ref or datetime.now(TZ_BRT).date()
    candidatos: List[Tuple[date, int, int]] = []
    for ano in (hoje.year, hoje.year + 1):
        for mes in range(1, 13):
            venc = vencimento_wdo(ano, mes)
            rolagem = dia_util_anterior_b3(venc, dias_antes) if dias_antes > 0 else venc
            candidatos.append((rolagem, ano, mes))
    candidatos.sort()
    for rolagem, ano, mes in candidatos:
        if hoje < rolagem:
            return _codigo_contrato(prefixo, ano, mes)
    return _codigo_contrato(prefixo, hoje.year + 1, 1)


def resolver_simbolo_b3(
    simbolo: str,
    data_ref: Optional[date] = None,
    dias_antes: int = 1,
) -> str:
    """Se `simbolo` for contrato WIN/IND/WDO/DOL, devolve o vigente; senao devolve inalterado."""
    s = str(simbolo or "").strip().upper()
    m = _RE_CONTRATO_B3.match(s)
    if not m:
        return s
    prefixo = m.group(1)
    if prefixo in ("WIN", "IND"):
        return contrato_vigente_win(data_ref=data_ref, dias_antes=dias_antes, prefixo=prefixo)
    return contrato_vigente_wdo(data_ref=data_ref, dias_antes=dias_antes, prefixo=prefixo)


def resolver_ativos_b3(
    ativos: Iterable[str],
    data_ref: Optional[date] = None,
    dias_antes: int = 1,
) -> Tuple[List[str], Dict[str, str]]:
    """Substitui contratos B3 vencidos pelos vigentes sem duplicar."""
    novos: List[str] = []
    trocas: Dict[str, str] = {}
    vistos: set[str] = set()
    for item in ativos:
        orig = str(item or "").strip().upper()
        if not orig:
            continue
        vigente = resolver_simbolo_b3(orig, data_ref=data_ref, dias_antes=dias_antes)
        if vigente != orig:
            trocas[orig] = vigente
        if vigente not in vistos:
            vistos.add(vigente)
            novos.append(vigente)
    return novos, trocas


def atualizar_env_b3(
    env_path: str | Path = ".env.b3",
    data_ref: Optional[date] = None,
    dias_antes: int = 1,
) -> Dict[str, str]:
    """Atualiza contratos B3 vencidos nas chaves de ativos do `.env.b3`."""
    caminho = Path(env_path)
    if not caminho.is_file():
        return {}

    win_vig = contrato_vigente_win(data_ref=data_ref, dias_antes=dias_antes, prefixo="WIN")
    wdo_vig = contrato_vigente_wdo(data_ref=data_ref, dias_antes=dias_antes, prefixo="WDO")
    trocas: Dict[str, str] = {}

    linhas = caminho.read_text(encoding="utf-8").splitlines(keepends=True)
    novas_linhas: List[str] = []
    alterou = False

    for linha in linhas:
        stripped = linha.strip()
        if not stripped or stripped.startswith("#") or "=" not in linha:
            novas_linhas.append(linha)
            continue

        chave, resto = linha.split("=", 1)
        chave_limpa = chave.strip()
        # Preserva quebra de linha original
        eol = "\r\n" if linha.endswith("\r\n") else ("\n" if linha.endswith("\n") else "")
        val = resto.rstrip("\r\n")

        nova_chave = chave_limpa
        # Atualiza sufixo de contrato na propria chave (ex.: EXECUTOR_STOP_BPS_WDOF27)
        for pref, vig in (("WIN", win_vig), ("IND", contrato_vigente_win(data_ref, dias_antes, "IND")),
                          ("WDO", wdo_vig), ("DOL", contrato_vigente_wdo(data_ref, dias_antes, "DOL"))):
            m_k = re.search(rf"({pref}[FGHJKMNQUVXZ]\d{{2}})$", chave_limpa)
            if m_k and m_k.group(1) != vig:
                trocas[m_k.group(1)] = vig
                nova_chave = chave_limpa[: m_k.start(1)] + vig
                alterou = True
                break

        novo_val = val
        if chave_limpa in {
            "EXECUTOR_ATIVOS",
            "EXECUTOR_GIRO_ATIVOS",
            "EXECUTOR_MACD_ZERO_ATIVOS",
            "EXECUTOR_INVERTER_ATIVOS",
        }:
            itens = [x.strip().upper() for x in val.split(",") if x.strip()]
            resolvidos, t_val = resolver_ativos_b3(itens, data_ref=data_ref, dias_antes=dias_antes)
            if t_val or resolvidos != itens:
                trocas.update(t_val)
                novo_val = ",".join(resolvidos)
                alterou = True

        if nova_chave != chave_limpa or novo_val != val:
            novas_linhas.append(f"{nova_chave}={novo_val}{eol}")
        else:
            novas_linhas.append(linha)

    if alterou:
        caminho.write_text("".join(novas_linhas), encoding="utf-8")
    return trocas


async def aplicar_rolagem_b3_redis_async(
    redis_client: Any,
    data_ref: Optional[date] = None,
    dias_antes: int = 1,
) -> Dict[str, str]:
    """Limpa contratos B3 vencidos no Redis e migra configs para os contratos vigentes."""
    if redis_client is None:
        return {}
    trocas: Dict[str, str] = {}

    # 1) b3:config:renko (hash ou string)
    try:
        tipo_renko = await redis_client.type("b3:config:renko")
        if tipo_renko == "hash":
            renko_map = await redis_client.hgetall("b3:config:renko")
            for k, v in list(renko_map.items()):
                k_up = str(k).strip().upper()
                vig = resolver_simbolo_b3(k_up, data_ref=data_ref, dias_antes=dias_antes)
                if vig != k_up:
                    trocas[k_up] = vig
                    if vig not in renko_map:
                        # Se WINJ27 estava com brick 10 errado, usa 75 para WIN; WDO preserva valor
                        val_novo = "75.0" if (vig.startswith("WIN") and float(v or 0) < 20) else v
                        await redis_client.hset("b3:config:renko", vig, val_novo)
                    await redis_client.hdel("b3:config:renko", k)
        elif tipo_renko == "string":
            raw = await redis_client.get("b3:config:renko")
            cfg = json.loads(raw) if raw else {}
            if isinstance(cfg, dict):
                mudou = False
                for k in list(cfg.keys()):
                    k_up = str(k).strip().upper()
                    vig = resolver_simbolo_b3(k_up, data_ref=data_ref, dias_antes=dias_antes)
                    if vig != k_up:
                        trocas[k_up] = vig
                        val_old = cfg.pop(k)
                        if vig not in cfg:
                            cfg[vig] = val_old
                        mudou = True
                if mudou:
                    await redis_client.set("b3:config:renko", json.dumps(cfg))
    except Exception:
        pass

    # 2) b3:config:risco
    try:
        risco_raw = await redis_client.get("b3:config:risco")
        if risco_raw:
            risco = json.loads(risco_raw)
            if isinstance(risco, dict):
                mudou = False
                if risco.get("ativo"):
                    a_up = str(risco["ativo"]).strip().upper()
                    a_vig = resolver_simbolo_b3(a_up, data_ref=data_ref, dias_antes=dias_antes)
                    if a_vig != a_up:
                        trocas[a_up] = a_vig
                        risco["ativo"] = a_vig
                        mudou = True
                if isinstance(risco.get("ativos"), list):
                    novos_a, t_a = resolver_ativos_b3(risco["ativos"], data_ref=data_ref, dias_antes=dias_antes)
                    if t_a or novos_a != risco["ativos"]:
                        trocas.update(t_a)
                        risco["ativos"] = novos_a
                        mudou = True
                if mudou:
                    await redis_client.set("b3:config:risco", json.dumps(risco))
    except Exception:
        pass

    # 3) Remove ativos vencidos da telemetria, controle e historico de velas
    for chave_hash in ("b3:estado:telemetria", "b3:controle:ativos"):
        try:
            chaves = await redis_client.hkeys(chave_hash)
            for k in chaves:
                k_up = str(k).strip().upper()
                vig = resolver_simbolo_b3(k_up, data_ref=data_ref, dias_antes=dias_antes)
                if vig != k_up:
                    trocas[k_up] = vig
                    await redis_client.hdel(chave_hash, k)
                    if chave_hash == "b3:estado:telemetria":
                        await redis_client.delete(f"b3:historico:velas1m:{k_up}")
        except Exception:
            pass

    return trocas


def rolagem_automatica_ativa() -> bool:
    return os.getenv("EXECUTOR_B3_ROLAGEM_AUTO", "1").strip().lower() not in {
        "0", "false", "nao", "off"
    }


def dias_antes_rolagem() -> int:
    try:
        return max(0, int(os.getenv("EXECUTOR_B3_ROLAGEM_DIAS_ANTES", "1")))
    except ValueError:
        return 1
