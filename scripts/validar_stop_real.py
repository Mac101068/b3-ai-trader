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


inicio = datetime.now(timezone.utc)
status, dados = http("GET", "/api/status")
config = dados["configuracao_risco"]
config["stop_financeiro_usd"] = 0.5
status, _ = http("POST", "/api/configuracao", config)
print("stop temporario=0.5", status, flush=True)

achado = None
while (datetime.now(timezone.utc) - inicio).total_seconds() < 150:
    for ativo in ("USTEC", "US500"):
        for raw in reversed(r.lrange(f"b3:executor:decisoes:ativo:{ativo}", -10, -1)):
            d = json.loads(raw)
            if d.get("motivo") == "stop_financeiro" and d.get("ts", "") >= inicio.isoformat():
                achado = (ativo, d)
                break
        if achado:
            break
    if achado:
        break
    time.sleep(0.5)

if achado:
    ativo, d = achado
    print("stop_financeiro em", ativo, "pnl_bps", d.get("pnl_bps"), "ts", d.get("ts"), flush=True)
else:
    print("nenhum stop_financeiro em USTEC/US500 em 150s", flush=True)

time.sleep(3)
status, dados = http("GET", "/api/status")
config = dados["configuracao_risco"]
config["stop_financeiro_usd"] = 10.0
status, resp = http("POST", "/api/configuracao", config)
print("stop restaurado:", status, resp["configuracao"].get("stop_financeiro_usd"), flush=True)

print("abertas simulador:", list(r.hgetall("b3:executor:abertas").keys()), flush=True)
import MetaTrader5 as mt5

if mt5.initialize():
    pos = mt5.positions_get() or []
    print("posicoes MT5:", [(p.symbol, p.ticket, p.profit) for p in pos], flush=True)
    mt5.shutdown()
else:
    print("mt5 initialize falhou", mt5.last_error(), flush=True)
