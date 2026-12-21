import json

import redis

r = redis.Redis.from_url('redis://127.0.0.1:6379/0')
d = json.loads(r.get('b3:executor:giro'))
stats = d['stats']

blocos = stats['blocos']
acertos = stats['acertos']
erros = stats['erros']
cancelados = stats['cancelados']

print('=' * 60)
print('COMPARACAO: PARAMETROS ANTIGOS vs NOVOS')
print('=' * 60)
print()
print('Dados historicos:')
print(f'  Total blocos: {blocos}')
print(f'  Acertos: {acertos} ({100*acertos/blocos:.1f}%)')
print(f'  Erros: {erros} ({100*erros/blocos:.1f}%)')
print(f'  Cancelados: {cancelados} ({100*cancelados/blocos:.1f}%)')
print()

# Old params: alvo 5, stop 20, 2 blocks
old_alvo = 5
old_stop = 20
old_blocos = 2
old_wins = acertos
old_losses = erros
old_pnl_pts = old_wins * old_alvo * old_blocos - old_losses * old_stop * old_blocos
old_pnl_usd_per_pt = stats['pnl_usd_total'] / stats['pnl_pontos_total'] if stats['pnl_pontos_total'] != 0 else 1
old_pnl_usd = old_pnl_pts * old_pnl_usd_per_pt

print('ANTIGO (alvo 5, stop 20, 2 blocos):')
print(f'  PnL pontos: {old_pnl_pts:+.0f}')
print(f'  PnL USD (est.): ${old_pnl_usd:+.2f}')
print(f'  Break-even win rate: {100*old_stop/(old_alvo+old_stop):.1f}%')
print()

# New params: alvo 20, stop 5, 1 block (same win rate assumption)
new_alvo = 20
new_stop = 5
new_blocos = 1
new_wins = acertos  # same win rate assumption
new_losses = erros
new_pnl_pts = new_wins * new_alvo * new_blocos - new_losses * new_stop * new_blocos
new_pnl_usd = new_pnl_pts * old_pnl_usd_per_pt

print('NOVO (alvo 20, stop 5, 1 bloco) - mesma taxa de acerto:')
print(f'  PnL pontos: {new_pnl_pts:+.0f}')
print(f'  PnL USD (est.): ${new_pnl_usd:+.2f}')
print(f'  Break-even win rate: {100*new_stop/(new_alvo+new_stop):.1f}%')
print()

print('MELHORIA (pontos):')
print(f'  Antigo: {old_pnl_pts:+.0f} pts')
print(f'  Novo:   {new_pnl_pts:+.0f} pts')
print(f'  Delta:  {new_pnl_pts - old_pnl_pts:+.0f} pts ({100*(new_pnl_pts-old_pnl_pts)/abs(old_pnl_pts):+.1f}%)')
print()

# Sensitivity: what win rate is needed for new params to break even?
print('ANALISE DE SENSIBILIDADE (novos params, 1 bloco):')
for wr in [5, 10, 11.5, 15, 20, 25, 30]:
    wins = int(blocos * wr / 100)
    losses = blocos - wins - cancelados
    pnl = wins * new_alvo - losses * new_stop
    print(f'  Win rate {wr:5.1f}%: PnL = {pnl:+8.0f} pts  ({"LUCRO" if pnl > 0 else "PREJUIZO"})')

print()
print('NOTA: A taxa de acerto pode mudar com os novos parametros.')
print('Alvo maior (20 vs 5) = mais dificil de acertar.')
print('Stop menor (5 vs 20) = mais facil de perder.')
print('A win rate real com os novos params precisa ser monitorada.')
