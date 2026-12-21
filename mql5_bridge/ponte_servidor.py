#!/usr/bin/env python3
"""
ponte_servidor.py - lado Python da ponte com o MT5 (porta 5555).

Por que o servidor fica aqui e nao no EA: o MQL5 so tem sockets CLIENTE
(SocketCreate/SocketConnect). Nao existe SocketBind/SocketListen/SocketAccept.
Entao o EA (PonteMacB3.mq5) conecta neste listener em 127.0.0.1:5555.

Protocolo (linhas terminadas em \\n):
  MT5  -> Python : {"ativo":"WINJ26","last":... ,"vol":...,"flags":...,"bid":...,
                    "ask":...,"book_bid":...,"book_ask":...}
  Python -> MT5  : COMPRA|lotes|stop|gain
                   VENDA|lotes|stop|gain
                   ZERAR

Funciona igual no Windows nativo (python ponte_servidor.py) e no macOS.
Os arquivos do EA ficam em MQL5\\Files do terminal
(Windows: %APPDATA%\\MetaQuotes\\Terminal\\<ID>\\MQL5\\Files).

Uso:
  python ponte_servidor.py                  # escuta e imprime os snapshots
  e em outro terminal, para enviar comando, digite no stdin:
      COMPRA|1|100|200
      ZERAR
"""

import socket
import threading
import time

HOST = "127.0.0.1"
PORT = 5555


def main() -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((HOST, PORT))
    srv.listen(1)
    print(f"[ponte] escutando em {HOST}:{PORT} - abra o EA PonteMacB3 no MT5", flush=True)

    while True:
        conn, addr = srv.accept()
        print(f"[ponte] EA conectado de {addr}", flush=True)

        # thread de envio: le comandos digitados no stdin
        def enviar(conn=conn) -> None:
            while True:
                try:
                    linha = input()
                except EOFError:
                    return
                if not linha.strip():
                    continue
                if not conn.fileno() >= 0:
                    return
                try:
                    conn.sendall((linha.strip() + "\n").encode("utf-8"))
                    print(f"[ponte] -> MT5: {linha.strip()}", flush=True)
                except OSError as exc:
                    print(f"[ponte] erro ao enviar: {exc}", flush=True)
                    return

        threading.Thread(target=enviar, daemon=True).start()

        buf = b""
        try:
            while True:
                dados = conn.recv(8192)
                if not dados:
                    break
                buf += dados
                while b"\n" in buf:
                    linha, buf = buf.split(b"\n", 1)
                    texto = linha.decode("utf-8", "replace").strip()
                    if texto:
                        print(f"[MT5] {texto}", flush=True)
        except OSError as exc:
            print(f"[ponte] conexao encerrada: {exc}", flush=True)
        finally:
            try:
                conn.close()
            except OSError:
                pass
            print("[ponte] EA desconectado, aguardando reconexao...", flush=True)
            time.sleep(0.5)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[ponte] encerrado")
