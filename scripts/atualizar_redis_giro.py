import json

import redis

r = redis.Redis.from_url('redis://127.0.0.1:6379/0')
d = json.loads(r.get('b3:executor:giro'))
d['config']['alvo_pontos'] = 20.0
d['config']['stop_pontos'] = 5.0
d['config']['blocos'] = 1
d['config']['cooldown_s'] = 90.0
r.set('b3:executor:giro', json.dumps(d))
print('Redis config updated')
print(json.dumps(d['config'], indent=2))
