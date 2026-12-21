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

    # Backup de deals da conta DEMO alvo caso algum terminal esteja logado em outra conta no momento
    backups_deals: dict[str, bytes] = {}
    if saida.exists():
        try:
            with zipfile.ZipFile(saida, "r") as z_old:
                for nome_bkp in ("mt5_deals.json", "mt5_deals_b3.json"):
                    if nome_bkp in z_old.namelist():
                        backups_deals[nome_bkp] = z_old.read(nome_bkp)
        except Exception:
            pass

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

    # copia historicos diarios de PnL (Forex USD e B3 BRL) se existirem
    for hist_nome in ("historico_pnl_diario.json", "historico_pnl_diario_b3.json"):
        src_h = RAIZ / "dados" / hist_nome
        if src_h.exists():
            shutil.copy2(src_h, tmp / hist_nome)

    exportar_estado_redis(tmp, url_redis(), "estado_redis.json")
    # Tambem exporta estado da B3 (Redis DB 1: Giro Hedge B3, config WIN/WDO, decisoes)
    url_b3 = url_redis().rsplit("/", 1)[0] + "/1"
    exportar_estado_redis(tmp, url_b3, "estado_redis_b3.json")

    def _classificar_origem_deal(magic: int, comment: str) -> str:
        c = (comment or "").lower()
        if magic >= 20700000 or "giro" in c:
            return "GIRO"
        if 20200000 <= magic < 20700000 or "ponte" in c or "tele" in c or "b3" in c:
            return "TELEMETRIA"
        if magic == 0:
            return "MANUAL"
        return f"OUTRO({magic})"

    # exporta deals reais recentes do MT5 Forex e MT5 B3 (somente leitura, blindado por conta DEMO)
    def _exportar_deals(
        nome_arq: str,
        mt5_path: str | None = None,
        conta_esperada: int | None = None,
        moeda_padrao: str = "USD",
        exportar_ticks_simbolos: list[str] | None = None,
        prefixo_ticks: str = "ticks_b3",
        janela_ticks_brt: tuple[tuple[int, int], tuple[int, int]] = ((8, 55), (18, 0)),
    ) -> None:
        usou_backup = False
        try:
            import csv
            import datetime as _dt
            import time as _time
            from zoneinfo import ZoneInfo

            import MetaTrader5 as mt5

            ok = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok:
                raise RuntimeError("mt5.initialize falhou")
            try:
                acc = mt5.account_info()
                login_atual = int(acc.login) if acc else None
                if conta_esperada and login_atual != conta_esperada:
                    print(
                        f"AVISO: {nome_arq} esperava conta DEMO {conta_esperada}, mas terminal esta em {login_atual}; "
                        f"preservando backup anterior."
                    )
                    if nome_arq in backups_deals:
                        (tmp / nome_arq).write_bytes(backups_deals[nome_arq])
                        usou_backup = True
                    return

                # Estima offset do servidor MT5 em relacao ao UTC (ex.: Tickmill +7200, XP -10800)
                agora_utc_ts = _time.time()
                offset_srv_s = 0
                candidatos = list(exportar_ticks_simbolos or []) + ["WING27", "WDOF27", "XAUUSD", "GBPUSD", "EURUSD"]
                for sym_tk in candidatos:
                    tk_ref = mt5.symbol_info_tick(sym_tk)
                    if tk_ref is not None and int(getattr(tk_ref, "time", 0) or 0) > 1_500_000_000:
                        diff = float(tk_ref.time) - agora_utc_ts
                        if abs(diff) <= 14 * 3600:
                            offset_srv_s = int(round(diff / 1800.0) * 1800)
                            break

                fim = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) + _dt.timedelta(days=1)
                ini = fim - _dt.timedelta(days=14)
                deals = mt5.history_deals_get(ini, fim) or []
                abertura_por_pos: dict[int, tuple[int, str]] = {}
                for d in deals:
                    if not d.symbol:
                        continue
                    pos_id = int(getattr(d, "position_id", 0) or 0)
                    if int(d.entry) == 0 and pos_id > 0:
                        abertura_por_pos[pos_id] = (int(d.magic), str(getattr(d, "comment", "") or ""))

                lista_deals = []
                for d in deals:
                    if not d.symbol:
                        continue
                    pos_id = int(getattr(d, "position_id", 0) or 0)
                    magic_ef = int(d.magic)
                    comm_ef = str(getattr(d, "comment", "") or "")
                    if pos_id in abertura_por_pos:
                        m_in, c_in = abertura_por_pos[pos_id]
                        if magic_ef == 0 and m_in != 0:
                            magic_ef = m_in
                        if not comm_ef and c_in:
                            comm_ef = c_in
                    lista_deals.append(
                        {
                            "ticket": int(d.ticket),
                            "position_id": pos_id,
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
                            "magic_efetivo": magic_ef,
                            "comment": str(getattr(d, "comment", "") or ""),
                            "origem": _classificar_origem_deal(magic_ef, comm_ef),
                        }
                    )
                (tmp / nome_arq).write_text(
                    json.dumps(
                        {
                            "conta": login_atual,
                            "moeda": str(acc.currency) if acc and acc.currency else moeda_padrao,
                            "saldo": float(acc.balance) if acc else None,
                            "offset_srv_s": offset_srv_s,
                            "exportado_em": _dt.datetime.now(_dt.timezone.utc).isoformat(),
                            "deals": lista_deals,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                print(f"{len(lista_deals)} deals MT5 (conta {login_atual}, offset {offset_srv_s}s) exportados -> {nome_arq}")

                # Exporta ticks reais do ultimo pregao valido para simulacao de Giro/cauda no Kaggle v3
                if exportar_ticks_simbolos:
                    tz_brt = ZoneInfo("America/Sao_Paulo")
                    agora_brt = _dt.datetime.now(tz_brt)
                    (h_i, m_i), (h_f, m_f) = janela_ticks_brt
                    for sym in exportar_ticks_simbolos:
                        mt5.symbol_select(sym, True)
                        ticks = None
                        dia_usado = None
                        # Tenta hoje e, em fim de semana/madrugada sem pregao, recua ate 4 dias atras
                        for recuo_dias in range(0, 5):
                            dia_ref = agora_brt - _dt.timedelta(days=recuo_dias)
                            ini_dia_brt = dia_ref.replace(hour=h_i, minute=m_i, second=0, microsecond=0)
                            fim_dia_brt = dia_ref.replace(hour=h_f, minute=m_f, second=59, microsecond=0)
                            ini_srv_dt = _dt.datetime.fromtimestamp(
                                ini_dia_brt.astimezone(_dt.timezone.utc).timestamp() + offset_srv_s,
                                _dt.timezone.utc,
                            ).replace(tzinfo=None)
                            fim_srv_dt = _dt.datetime.fromtimestamp(
                                fim_dia_brt.astimezone(_dt.timezone.utc).timestamp() + offset_srv_s,
                                _dt.timezone.utc,
                            ).replace(tzinfo=None)
                            cand_ticks = mt5.copy_ticks_range(sym, ini_srv_dt, fim_srv_dt, mt5.COPY_TICKS_ALL)
                            if cand_ticks is not None and len(cand_ticks) >= 200:
                                ticks = cand_ticks
                                dia_usado = dia_ref.strftime("%Y-%m-%d")
                                break
                        if ticks is None or len(ticks) == 0:
                            print(f"aviso: sem ticks de {sym} nos ultimos 5 dias")
                            continue
                        arq_ticks = tmp / f"{prefixo_ticks}_{sym}.csv"
                        n_gravados = 0
                        ult_key = None
                        # Limita densidade em ativos hiper-frequentes (ex. BTCUSD/USTEC >400k ticks) preservando mudancas >= meio tick ou >=1s
                        passo_amostra = 1 if len(ticks) <= 350_000 else max(1, len(ticks) // 300_000)
                        with arq_ticks.open("w", newline="", encoding="utf-8") as fh:
                            w = csv.writer(fh)
                            w.writerow(["t_brt_s", "bid", "ask", "last"])
                            for idx_tk, tk in enumerate(ticks):
                                if passo_amostra > 1 and (idx_tk % passo_amostra != 0) and idx_tk != len(ticks) - 1:
                                    continue
                                bid = float(tk["bid"])
                                ask = float(tk["ask"])
                                last = float(tk["last"])
                                if last <= 0:
                                    last = bid or ask
                                if last <= 0:
                                    continue
                                chave = (bid, ask, last)
                                if chave == ult_key:
                                    continue
                                ult_key = chave
                                # Converte timestamp do servidor para BRT epoch (UTC - 3h)
                                t_utc_s = int(tk["time"]) - offset_srv_s
                                t_brt_s = t_utc_s - 3 * 3600
                                w.writerow([t_brt_s, bid, ask, last])
                                n_gravados += 1
                        print(f"{n_gravados} ticks ({dia_usado}, de {len(ticks)} brutos) exportados -> {arq_ticks.name}")
            finally:
                mt5.shutdown()
        except Exception as exc:
            print(f"aviso: nao exportei {nome_arq} ({exc})")
            if not usou_backup and nome_arq in backups_deals and not (tmp / nome_arq).exists():
                (tmp / nome_arq).write_bytes(backups_deals[nome_arq])
                print(f"       backup anterior restaurado para {nome_arq}")

    _exportar_deals(
        "mt5_deals.json",
        r"C:\Program Files\Tickmill MT5 Terminal\terminal64.exe",
        conta_esperada=25408677,
        moeda_padrao="USD",
        exportar_ticks_simbolos=["USTEC", "XAUUSD", "AUDUSD", "GBPUSD", "BTCUSD"],
        prefixo_ticks="ticks_fx",
        janela_ticks_brt=((0, 0), (23, 59)),
    )
    _exportar_deals(
        "mt5_deals_b3.json",
        r"C:\Program Files\MetaTrader 5 Terminal\terminal64.exe",
        conta_esperada=50534540,
        moeda_padrao="BRL",
        exportar_ticks_simbolos=["WDOF27", "WING27"],
        prefixo_ticks="ticks_b3",
        janela_ticks_brt=((8, 55), (18, 0)),
    )

    # cria zip temporario e substitui atomicamente no final
    saida_tmp = saida.with_suffix(".zip.tmp")
    with zipfile.ZipFile(saida_tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for f in tmp.rglob("*"):
            if f.is_file():
                z.write(f, f.relative_to(tmp))
    saida_tmp.replace(saida)
    shutil.rmtree(tmp)
    print(f"pacote criado: {saida} ({saida.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
