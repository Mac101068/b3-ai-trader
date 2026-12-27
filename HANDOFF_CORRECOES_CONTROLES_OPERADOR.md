# Handoff: correções dos controles do operador

- **Registrado em:** 27/12/2026
- **Base:** commit `83ec86b`, branch `main`
- **Arquivo que acompanha este documento:** `correcoes-b3-ai-trader.patch`
- **Situação:** correções prontas e testadas em simulação. **Ainda não aplicadas** na máquina do robô nem enviadas ao GitHub.

> **Regras:** somente contas DEMO. Não versionar `.env` nem `.env.b3`. Não fazer `git push` sem pedido explícito.
> O repositório é público: não anotar aqui IP, usuário ou senha.

## 1. Estado de cada item

| Item | Estado |
|---|---|
| 5 testes desatualizados do otimizador | Pronto no patch |
| 7 avisos do `ruff` | Pronto no patch |
| Pânico não fechava o Giro nem mantinha o bloqueio | Pronto no patch |
| "Operar" desligado não parava o Giro | Pronto no patch |
| `ZERAR` fechava ordens manuais | Pronto no patch; exige recompilar o EA |
| Ordens da ordem mãe podem duplicar | A fazer |
| Limite de perda diária não existe | A fazer; faltam os valores |
| Capital e risco por operação não afetam o lote | A fazer |
| "Stop financeiro" só fecha no lucro | A fazer |
| Ordem manual demora a confirmar no painel | A fazer |

**Validado:** 98 testes passando e `ruff` limpo, em Linux com Python 3.13.
**Não validado:** compilação do EA e funcionamento com MT5, Redis e painel reais.

## 2. O que o patch altera

### Pânico
- Fecha ordem mãe, Giro e manuais, e cancela as pendentes manuais.
- Confere no MT5, tenta uma segunda vez e informa se sobrou posição.
- O bloqueio fica salvo no Redis (`b3:controle:bloqueio`) e resiste a reinícios e reconexões.
- Enquanto bloqueado, recusa também ordens manuais e inversões pelo painel.
- Só libera por `POST /api/controle/desbloquear` ou pelo botão no painel.
- O painel ganha dois botões: **PÂNICO: zerar tudo e bloquear** e **liberar novas entradas**.

### "Operar" desligado
- O Giro não abre novas pernas. As abertas continuam com alvo e stop.
- **Mudança de comportamento:** sem configuração salva, "operar" conta como desligado e o Giro não abre nada.

### `ZERAR`
- O EA deixa de fechar posições com magic 0 (manuais).
- O zerar por ativo grava `ZERAR` e `GIRO_ZERAR` juntos, para um comando não apagar o outro.

### Arquivos alterados
`backend_api/main.py`, `backend_api/models.py`, `core_engine/auto_calibrador.py`, `core_engine/executor.py`, `core_engine/ponte_macos.py`, `frontend_web/app.js`, `frontend_web/index.html`, `mql5_bridge/PonteMacB3.mq5`, `scripts/relatorio_diario.py`, `tests/test_otimizador_renko.py` e `tests/test_controles_operador.py` (novo).

## 3. Como aplicar

Execute na máquina do robô, na pasta do projeto.

### 3.1 Preparar
- [ ] Fechar todas as posições DEMO e cancelar as pendentes.
- [ ] Parar os dois perfis:

```powershell
.\scripts\parar_app.ps1
.\scripts\parar_b3.ps1
```

- [ ] Conferir a base e criar uma branch:

```powershell
git status --short
git log -1 --format=%h
git switch -c correcoes-controles
```

O segundo comando deve mostrar `83ec86b`. Se houver arquivos modificados ou outro commit, **pare e revise antes de aplicar**.

### 3.2 Aplicar e testar
- [ ] Copiar o patch para a pasta do projeto e rodar:

```powershell
git apply --check correcoes-b3-ai-trader.patch
git apply correcoes-b3-ai-trader.patch
python -m pip install -r backend_api/requirements-dev.txt tzdata
python -m ruff check .
python -m pytest
```

Se o `--check` mostrar erro, não force a aplicação. Use o patch original, sem abrir e salvar em editor: se as quebras de linha forem convertidas para o padrão do Windows, ele deixa de aplicar. Resultado esperado: `98 passed` e nenhum aviso do `ruff`.

### 3.3 Atualizar o EA nos dois terminais MT5
- [ ] Copiar `mql5_bridge\PonteMacB3.mq5` para `MQL5\Experts` de cada terminal.
- [ ] Compilar no MetaEditor (`F7`) e confirmar 0 erros.
- [ ] Recarregar o EA em todos os gráficos.

Sem este passo, o `ZERAR` continua fechando as ordens manuais.

### 3.4 Reiniciar

```powershell
.\scripts\iniciar_app.ps1
.\scripts\iniciar_b3.ps1
```

- [ ] Recarregar o painel com `Ctrl+F5`.
- [ ] Conferir se "operar" e os ativos autorizados estão salvos nos dois perfis.

## 4. Testes na conta DEMO

Faça primeiro em um perfil e depois no outro, com o menor lote possível.

- [ ] **Operar:** com uma perna do Giro aberta, desligar "operar" e salvar. Nenhuma perna nova deve abrir, e a aberta deve manter o alvo.
- [ ] **ZERAR:** com uma posição manual e uma automática no mesmo ativo, zerar pelo card. A manual deve continuar aberta.
- [ ] **Pânico:** com posição manual, Giro e uma pendente manual, acionar o pânico. Tudo deve fechar e o painel deve confirmar.
- [ ] **Bloqueio:** reiniciar os serviços e recarregar o EA. Deve continuar bloqueado.
- [ ] **Liberação:** clicar em liberar. Novas entradas devem voltar a funcionar.
- [ ] **Falha do executor:** sem posições abertas, parar só o executor e acionar o pânico. O painel deve avisar que o fechamento **não foi confirmado**.

Se algum teste falhar, feche as posições direto no MT5, pare os serviços e anote o ativo, o horário e a mensagem.

## 5. Como desfazer

Com as posições fechadas e os serviços parados:

```powershell
git apply -R correcoes-b3-ai-trader.patch
```

Depois, recompile o EA anterior e reinicie os serviços. **A versão antiga ignora o bloqueio salvo do pânico.**

## 6. Próximas alterações

Na ordem sugerida:

1. **Evitar ordem duplicada**
   - Problema: a ordem mãe vai para o arquivo de comandos sem identificador. Se o arquivo for regravado logo após a leitura, ela pode executar duas vezes.
   - Fazer: incluir `|ID:<uuid>` em `_enviar_ordem_mt5`, como o Giro já faz, e ajustar `_cancelar_comando_pendente_mt5`.
   - Aceite: o mesmo identificador entregue duas vezes gera uma só ordem.

2. **Limite de perda diária**
   - Fazer: ao atingir o limite, bloquear novas entradas até o próximo dia ou liberação manual.
   - Decidir o valor no Forex: US$ ______
   - Decidir o valor na B3: R$ ______
   - Decidir se conta só o resultado realizado ou também o flutuante.
   - Decidir se fecha as posições abertas ou apenas bloqueia novas.

3. **Capital e risco por operação**
   - Problema: `capital_total` e `risco_por_operacao_pct` são salvos, mas não entram no lote.
   - Fazer: calcular o lote pelo risco e pela distância do stop, ou remover os campos do painel.
   - Atenção: o Giro abre pernas sem stop individual e precisa de regra própria.

4. **Stop financeiro**
   - Problema: `stop_financeiro_usd` só fecha a posição quando há lucro.
   - Fazer: renomear para "alvo financeiro" e criar um stop de perda separado.

5. **Demora na confirmação das ordens manuais**
   - Problema: a API espera em `b3:cmd:resp_list:<id>`, mas o executor grava em `b3:cmd:resp:<id>`. Pela leitura, a confirmação demora uns 5 segundos ou mais.
   - Fazer: usar o mesmo canal nos dois lados.

6. **Validar as estratégias**
   - Testar em período separado do usado para otimizar, já com custos.
   - Manter o auto-calibrador em `SUGERIR` até lá.

7. **Itens técnicos**
   - Incluir `core_engine` na imagem Docker.
   - Fazer o painel enviar o token da API.
   - Alinhar os pesos do Laboratório: simula 50/30/20, mas 2/1/1 contratos equivale a 50/25/25.

## 7. Acréscimos sugeridos

Não encontrei nenhum destes itens no código. Os dois primeiros podem ser feitos sem acesso à máquina do robô.

1. **Modo demonstração do painel**
   - Para quê: ver e alterar o painel em qualquer computador, sem MT5 e sem ordens.
   - Fazer: script que publica preços, posições e alertas fictícios em um Redis separado, com aviso "DEMONSTRAÇÃO" na tela.
   - Aceite: o painel abre com dados simulados e nenhum comando chega ao MT5.

2. **Vigia do sistema**
   - Para quê: não operar às cegas se a ponte, o executor ou o MT5 pararem.
   - Fazer: cada processo registra um sinal de vida; sem sinal ou com preço antigo, bloquear novas entradas e alertar no painel.
   - Aceite: ao parar a ponte, as entradas ficam bloqueadas em até 30 segundos.

3. **Aviso fora do painel**
   - Para quê: saber de problemas sem estar na frente da máquina.
   - Fazer: mensagem no celular para pânico, sistema parado e limite de perda, mais um resumo diário.
   - Atenção: só envia avisos; não recebe comandos.

4. **Cópia de segurança das configurações**
   - Para quê: a configuração de risco fica só no Redis e já esteve ausente em 22/12.
   - Fazer: exportar diariamente as chaves `b3:config:*` dos dois perfis e ter um comando para restaurar.

5. **Critério para confiar em uma estratégia**
   - Definir antes de testar: número mínimo de operações, fator de lucro e perda máxima aceitável.
   - Estratégia que não cumprir fica só em simulação.

**Evitar por enquanto:** novas estratégias, novos ativos e auto-calibrador em `AUTO`.

## 8. Texto para retomar com o Claude

> Leia `HANDOFF_CORRECOES_CONTROLES_OPERADOR.md` e confira se o patch `correcoes-b3-ai-trader.patch` já foi aplicado. Se não foi, siga a seção 3 comigo, passo a passo. Se já foi, continue pelas seções 6 e 7. Somente contas DEMO e sem `git push`.
