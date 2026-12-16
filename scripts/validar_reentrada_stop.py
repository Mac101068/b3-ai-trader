import json
import time
import urllib.request
from datetime import datetime, timezone

import redis

API = "http://127.0.0.1:8000"
r = redis.from_url("redis://127.0.0.1:6379/0", decode_responses=True, socket_timeout=3)


def http(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode())


def ts(d):
    return datetime.fromisoformat(d["ts"])


for _ in range(20):
    try:
        with urllib.request.urlopen(API + "/api/status", timeout=5):
            break
    except Exception:
        time.sleep(0.5)

inicio = datetime.now(timezone.utc)
status, dados = http("GET", "/api/status")
config = dados["configuracao_risco"]
original = config.get("stop_financeiro_usd")
config["stop_financeiro_usd"] = 0.05
status, _ = http("POST", "/api/configuracao", config)
print("stop temporario=0.05", status, "original=", original, flush=True)

achado = None
while (datetime.now(timezone.utc) - inicio).total_seconds() < 60:
    for ativo in list(r.hgetall("b3:executor:abertas").keys()):
        for raw in reversed(r.lrange(f"b3:executor:decisoes:ativo:{ativo}", -20, -1)):
            d = json.loads(raw)
            if d.get("motivo") == "stop_financeiro" and ts(d) >= inicio:
                achado = (ativo, d)
                break
        if achado:
            break
    if achado:
        break
    time.sleep(0.5)

if not achado:
    print("nao disparou em 60s", flush=True)
else:
    ativo, d = achado
    print("disparou", ativo, "saida_em", d["ts"], "pnl_bps", d["pnl_bps"], flush=True)
    time.sleep(5)
    abertas = r.hgetall("b3:executor:abertas")
    print("abertas 5s depois:", list(abertas.keys()), flush=True)
    if ativo in abertas:
        print("REABRIU:", json.loads(abertas[ativo]), flush=True)
    else:
        print("OK: nao reabriu em 5s", flush=True)
    for raw in reversed(r.lrange(f"b3:executor:decisoes:ativo:{ativo}", -10, -1)):
        d2 = json.loads(raw)
        if ts(d2) > ts(d) and (d2.get("decisao") == "entrada" or d2.get("motivo") == "stop_financeiro"):
            print("decisao posterior:", d2.get("decisao"), d2.get("motivo"), d2.get("ts"), flush=True)

status, dados = http("GET", "/api/status")
config = dados["configuracao_risco"]
config["stop_financeiro_usd"] = 10.0
status, resp = http("POST", "/api/configuracao", config)
print("stop restaurado:", status, resp["configuracao"].get("stop_financeiro_usd"), flush=True)
