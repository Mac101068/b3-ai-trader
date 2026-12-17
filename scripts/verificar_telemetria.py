import json
import os
import time

import redis
from dotenv import load_dotenv

load_dotenv()
r = redis.from_url(os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"), decode_responses=True, socket_timeout=5)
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
