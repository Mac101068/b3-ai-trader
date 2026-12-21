import json
import os

import redis
from dotenv import load_dotenv

load_dotenv()
r = redis.from_url(os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"), decode_responses=True, socket_timeout=5)
print("controle", r.hgetall("b3:controle:ativos"), flush=True)
tel = json.loads(r.hget("b3:estado:telemetria", "USTEC") or "{}")
print("USTEC pausado", tel.get("pausado_por_operador"), "pode_operar", tel.get("pode_operar"), flush=True)
print("config", r.get("b3:config:risco"), flush=True)
print("ia", r.get("b3:estado:ia"), flush=True)
ab = r.hgetall("b3:executor:abertas")
print("abertas keys", list(ab.keys()), flush=True)
for k, v in ab.items():
    p = json.loads(v)
    print("aberta", k, p.get("lado"), p.get("preco_entrada"), "ultimo", p.get("preco_ultimo"), flush=True)
