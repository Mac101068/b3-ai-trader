#!/usr/bin/env python3
"""Automatiza 100% do ciclo no Kaggle: exporta, sobe dataset privado, roda notebook e baixa resultados."""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

from dotenv import load_dotenv

PROJETO = pathlib.Path(__file__).resolve().parent.parent
load_dotenv(PROJETO / ".env")


def main() -> int:
    if not os.getenv("KAGGLE_API_TOKEN"):
        print("ERRO: KAGGLE_API_TOKEN nao encontrado no .env")
        return 1

    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    user = api.get_config_value("username")
    if not user:
        print("ERRO: nao consegui identificar o username do Kaggle")
        return 1
    print(f"[1/4] Autenticado no Kaggle como: {user}")

    dataset_slug = f"{user}/b3-ai-trader-kaggle"
    kernel_slug = f"{user}/otimizar-forex-e-ouro-b3-ai-trader"
    so_baixar = "--so-baixar" in sys.argv
    forcar_export = "--forcar-export" in sys.argv

    if not so_baixar:
        # 1. Garante pacote zip atualizado
        zip_path = PROJETO / "b3-ai-trader-kaggle.zip"
        if forcar_export or not zip_path.exists() or (time.time() - zip_path.stat().st_mtime) > 1800:
            print("[1b] Atualizando b3-ai-trader-kaggle.zip...")
            subprocess.run([sys.executable, str(PROJETO / "exportar_para_kaggle.py")], cwd=str(PROJETO), check=True)

        # 2. Sobe ou atualiza dataset privado
        ds_dir = PROJETO / "logs" / "_kaggle_ds_stage"
        if ds_dir.exists():
            shutil.rmtree(ds_dir)
        ds_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(zip_path, ds_dir / zip_path.name)
        (ds_dir / "dataset-metadata.json").write_text(
            json.dumps(
                {
                    "title": "B3 AI Trader - Dados Forex e Ouro",
                    "id": dataset_slug,
                    "licenses": [{"name": "CC0-1.0"}],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        print(f"[2/4] Enviando dataset privado: {dataset_slug} ...")
        ver_antes = None
        try:
            meta_ant = api.dataset_view(dataset_slug)
            ver_antes = getattr(meta_ant, "currentVersionNumber", None) or getattr(meta_ant, "current_version_number", None)
        except Exception:
            pass

        try:
            # Tenta atualizar versao se ja existir
            api.dataset_create_version(
                str(ds_dir),
                version_notes=f"Atualizacao automatica {time.strftime('%Y-%m-%d %H:%M')}",
                quiet=False,
                dir_mode="zip",
            )
            print("      Dataset atualizado (nova versao).")
        except Exception:
            api.dataset_create_new(
                str(ds_dir),
                public=False,
                quiet=False,
                dir_mode="zip",
            )
            print("      Dataset privado criado.")

        # Aguarda a NOVA versao do dataset ser indexada (evita montar versao anterior em cache)
        print(f"      Aguardando indexacao da nova versao (anterior={ver_antes})...", flush=True)
        time.sleep(10)
        for tentativa_ds in range(30):
            try:
                st = str(api.dataset_status(dataset_slug)).lower()
                ver_agora = None
                try:
                    meta_now = api.dataset_view(dataset_slug)
                    ver_agora = getattr(meta_now, "currentVersionNumber", None) or getattr(meta_now, "current_version_number", None)
                except Exception:
                    pass
                nova_pronta = (ver_antes is None or ver_agora is None or ver_agora != ver_antes)
                if st == "ready" and nova_pronta and tentativa_ds >= 2:
                    print(f"      Dataset status: ready (versao={ver_agora})", flush=True)
                    break
            except Exception:
                pass
            time.sleep(4)

        # 3. Envia e executa notebook nos servidores do Kaggle
        kn_dir = PROJETO / "logs" / "_kaggle_kn_stage"
        if kn_dir.exists():
            shutil.rmtree(kn_dir)
        kn_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PROJETO / "kaggle" / "otimizar_forex_kaggle.ipynb", kn_dir / "otimizar_forex_kaggle.ipynb")
        (kn_dir / "kernel-metadata.json").write_text(
            json.dumps(
                {
                    "id": kernel_slug,
                    "title": "Otimizar Forex e Ouro - B3 AI Trader",
                    "code_file": "otimizar_forex_kaggle.ipynb",
                    "language": "python",
                    "kernel_type": "notebook",
                    "is_private": True,
                    "enable_gpu": False,
                    "enable_tpu": False,
                    "enable_internet": False,
                    "dataset_sources": [dataset_slug],
                    "competition_sources": [],
                    "kernel_sources": [],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        print(f"[3/4] Enviando e executando notebook na nuvem: {kernel_slug} ...")
        resp = api.kernels_push(str(kn_dir))
        push_url = str(getattr(resp, "url", resp) or "")
        print("      Push:", push_url)
        if "/code/" in push_url:
            partes = push_url.rstrip("/").split("/code/", 1)[1].split("/")
            if len(partes) >= 2:
                kernel_slug = f"{partes[0]}/{partes[1]}"
    else:
        print(f"[2-3/4] Modo --so-baixar: consultando notebook ja enviado ({kernel_slug}) ...")

    # 4. Acompanha execucao na nuvem ate concluir
    status_final = "unknown"
    for i in range(45):
        time.sleep(4)
        st = api.kernels_status(kernel_slug)
        st_txt = str(getattr(st, "status", st)).upper()
        fail_msg = getattr(st, "failure_message", "") or getattr(st, "failureMessage", "")
        print(f"      status ({(i+1)*4}s): {st_txt}" + (f" | {fail_msg}" if fail_msg else ""), flush=True)
        if "COMPLETE" in st_txt:
            status_final = "COMPLETE"
            break
        if "ERROR" in st_txt or "CANCEL" in st_txt:
            status_final = st_txt
            break

    out_dir = PROJETO / "logs" / "kaggle_output"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"[4/4] Baixando resultados para {out_dir} ...")
    api.kernels_output(kernel_slug, path=str(out_dir))
    arquivos_out = sorted(p.name for p in out_dir.rglob("*") if p.is_file())
    print("      Arquivos baixados:", arquivos_out)

    resumo = out_dir / "resumo_kaggle.txt"
    if resumo.exists():
        print("\n================ RESULTADO DO KAGGLE ================")
        print(resumo.read_text(encoding="utf-8", errors="replace"))
        print("=====================================================")

    return 0 if status_final == "COMPLETE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
