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
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode())


def decisao_recente(ativo, motivo=None):
    itens = r.lrange(f"b3:executor:decisoes:ativo:{ativo}", -10, -1)
    for raw in reversed(itens):
        d = json.loads(raw)
        if motivo is None or d.get("motivo") == motivo:
            return d
    return None


print("=== ZERAR BTCUSD ===", flush=True)
print("abertas antes:", list(r.hgetall("b3:executor:abertas").keys()), flush=True)
status, resp = http("POST", "/api/controle/ativo", {"ativo": "BTCUSD", "acao": "zerar"})
print("POST", status, resp, flush=True)
fechou = False
for _ in range(20):
    time.sleep(0.5)
    d = decisao_recente("BTCUSD", "zerar_operador")
    if d:
        fechou = True
        print("saida registrada:", d.get("motivo"), d.get("resultado"), d.get("pnl_bps"), flush=True)
        break
print("fechou pelo zerar:", fechou, flush=True)
time.sleep(3)
print("abertas 3s depois:", list(r.hgetall("b3:executor:abertas").keys()), flush=True)

print("=== STOP FINANCEIRO USD ===", flush=True)
status, dados = http("GET", "/api/status")
config = dados["configuracao_risco"]
print("stop antes:", config.get("stop_financeiro_usd"), flush=True)
config["stop_financeiro_usd"] = 10.0
status, resp = http("POST", "/api/configuracao", config)
print("POST config", status, "stop_financeiro_usd=", resp["configuracao"].get("stop_financeiro_usd"), flush=True)
achou = None
inicio = time.time()
while time.time() - inicio < 40:
    for ativo in ("USTEC", "US500", "USDJPY", "BTCUSD"):
        itens = r.lrange(f"b3:executor:decisoes:ativo:{ativo}", -20, -1)
        for raw in reversed(itens):
            d = json.loads(raw)
            if d.get("motivo") == "stop_financeiro" and str(d.get("ts", "")) >= time.strftime("%Y-%m-%dT%H:%M", time.gmtime(inicio - 60)):
                achou = d
                break
        if achou:
            break
    if achou:
        break
    time.sleep(1)
if achou:
    print("stop financeiro acionado:", json.dumps(achou, ensure_ascii=False), flush=True)
else:
    print("NENHUM stop_financeiro em 40s", flush=True)
