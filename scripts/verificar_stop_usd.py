import json

import redis

r = redis.from_url("redis://127.0.0.1:6379/0", decode_responses=True, socket_timeout=3)
abertas = r.hgetall("b3:executor:abertas")
for ativo, raw in abertas.items():
    p = json.loads(raw)
    print(ativo, json.dumps(p, ensure_ascii=False), flush=True)
print("telemetria USTEC keys:", list(json.loads(r.hget("b3:estado:telemetria", "USTEC") or "{}").keys())[:40], flush=True)
for ativo in abertas:
    tel = json.loads(r.hget("b3:estado:telemetria", ativo) or "{}")
    print(ativo, "tel", {k: tel.get(k) for k in ("last", "bid", "ask", "point", "posicao", "posicoes", "volume", "pnl", "lucro") if k in tel}, flush=True)
print("decisoes USDJPY:", flush=True)
for raw in r.lrange("b3:executor:decisoes:ativo:USDJPY", -5, -1):
    print(" ", raw, flush=True)
print("decisoes US500:", flush=True)
for raw in r.lrange("b3:executor:decisoes:ativo:US500", -5, -1):
    print(" ", raw, flush=True)
