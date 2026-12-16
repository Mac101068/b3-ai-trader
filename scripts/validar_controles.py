import json
import time
import urllib.request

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
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode())


def telemetria(ativo):
    bruto = r.hget("b3:estado:telemetria", ativo)
    return json.loads(bruto) if bruto else None


print("--- pause USTEC ---")
status, dados = http("POST", "/api/controle/ativo", {"ativo": "USTEC", "acao": "pause"})
print("POST", status, dados)
print("redis", r.hgetall("b3:controle:ativos"))
time.sleep(1.5)
tel = telemetria("USTEC") or {}
print("telemetria USTEC pausado_por_operador=", tel.get("pausado_por_operador"), "pode_operar=", tel.get("pode_operar"))

print("--- play USTEC ---")
status, dados = http("POST", "/api/controle/ativo", {"ativo": "USTEC", "acao": "play"})
print("POST", status, dados)
time.sleep(1.5)
print("redis", r.hgetall("b3:controle:ativos"))
tel = telemetria("USTEC") or {}
print("telemetria USTEC pausado_por_operador=", tel.get("pausado_por_operador"), "pode_operar=", tel.get("pode_operar"))

print("--- zerar BTCUSD ---")
antes = [k for k in r.hgetall("b3:executor:abertas") if k.upper() == "BTCUSD"]
print("abertas antes:", antes)
status, dados = http("POST", "/api/controle/ativo", {"ativo": "BTCUSD", "acao": "zerar"})
print("POST", status, dados)
for _ in range(15):
    time.sleep(0.5)
    depois = [k for k in r.hgetall("b3:executor:abertas") if k.upper() == "BTCUSD"]
    if antes and not depois:
        break
print("abertas depois:", depois)
decisoes = [json.loads(x) for x in r.lrange("b3:executor:decisoes:ativo:BTCUSD", -5, -1)]
for d in decisoes:
    print("decisao", d.get("decisao"), d.get("motivo"), d.get("resultado"), d.get("pnl_bps"))
