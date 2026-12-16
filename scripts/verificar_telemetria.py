import json
import time

import redis

r = redis.from_url("redis://127.0.0.1:6379/0", decode_responses=True, socket_timeout=3)
for ativo in ("USTEC", "US500", "USDJPY", "BTCUSD"):
    raw = r.hget("b3:estado:telemetria", ativo)
    t = json.loads(raw or "{}")
    print(
        ativo,
        "conta", t.get("conta"),
        "conta_modo", t.get("conta_modo"),
        "point", t.get("point"),
        "last", t.get("last"),
        "bid", t.get("bid"),
        "ask", t.get("ask"),
        "ts", t.get("ts"),
        "recente", t.get("recebido_em"),
        flush=True,
    )
print("agora", time.time(), flush=True)
