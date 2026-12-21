import json

import redis

r = redis.Redis.from_url('redis://127.0.0.1:6379/0')
d = json.loads(r.get('b3:executor:giro'))
stats = d['stats']
print('GLOBAL STATS:')
for k,v in stats.items():
    print(f'  {k}: {v}')
print()
blocos = max(1, stats['blocos'])
print('WIN RATE: {:.1f}%'.format(100*stats['acertos']/blocos))
print('LOSS RATE: {:.1f}%'.format(100*stats['erros']/blocos))
print('CANCEL RATE: {:.1f}%'.format(100*stats['cancelados']/blocos))
print('AVG PNL PTS/TRADE: {:.1f}'.format(stats['pnl_pontos_total']/blocos))
print('AVG PNL USD/TRADE: {:.2f}'.format(stats['pnl_usd_total']/blocos))
print()
print('Config:', json.dumps(d['config'], indent=2))
print()
print('Ativos com giro ativo:', [a for a,e in d['ativos'].items() if e.get('giro')])
print('Total ativos:', len(d['ativos']))
# Break-even win rate for 5:20 R:R
print()
print('Break-even win rate (alvo 5 / stop 20): {:.1f}%'.format(100*20/(5+20)))
print('Break-even win rate (alvo 10 / stop 10): {:.1f}%'.format(100*10/(10+10)))
print('Break-even win rate (alvo 20 / stop 5): {:.1f}%'.format(100*5/(20+5)))
