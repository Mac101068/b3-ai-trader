# Análise do projeto e registro das correções

- **Data:** 27/12/2026
- **Base analisada:** commit `83ec86b`, branch `main`
- **Método:** leitura do código, `pytest` e `ruff`. Sem execução com MT5, Redis ou painel reais.

> Este repositório é público: não registrar aqui IP, usuário, senha ou número de conta.

## 1. Onde está cada coisa

| Conteúdo | Local |
|---|---|
| Versão original, sem as correções | branch `main`, commit `83ec86b` |
| Código corrigido | branch `correcoes-controles`, commit `d26553c` |
| Roteiro de aplicação, testes e pendências | `HANDOFF_CORRECOES_CONTROLES_OPERADOR.md`, branch `docs/handoff-correcoes` |
| Esta análise | `ANALISE_E_REGISTRO_CORRECOES.md`, branch `docs/handoff-correcoes` |

**Situação:** a branch corrigida ainda não foi aplicada na máquina do robô nem juntada à `main`.

## 2. Conclusão da análise

O projeto é um bom laboratório em conta DEMO, mas não está pronto para dinheiro real. Os problemas principais são controles de risco que não faziam o que o nome dizia e estratégias ainda sem vantagem demonstrada.

**Pontos fortes**
- Bloqueio de conta real no EA e no Python.
- Nenhum `.env` real nem chave de acesso encontrada no código ou no histórico.
- Testes, CI e histórico de decisões registrado.

## 3. Problemas críticos encontrados

| # | Problema | Situação |
|---|---|---|
| 1 | Pânico não fechava o Giro, e o bloqueio caía quando o EA reconectava | Corrigido na branch |
| 2 | "Operar" desligado não parava o Giro | Corrigido na branch |
| 3 | `ZERAR` também fechava ordens manuais do ativo | Corrigido na branch; exige recompilar o EA |
| 4 | "Stop financeiro" só fecha no lucro | A fazer |
| 5 | Capital e risco por operação não afetam o lote, e não há limite de perda diária | A fazer |
| 6 | Ordens da ordem mãe podem duplicar | A fazer |

## 4. Resultados das estratégias

Números retirados dos documentos do próprio projeto:

| Amostra | Acerto | Resultado |
|---|---|---|
| MACD em BTCUSD, 109 operações (19 e 20/12) | 7,3% | -US$ 515,76 |
| Conta Forex, 615 operações (22/12) | cerca de 64% | -US$ 366,59 |
| Conta B3, 14 operações (22/12) | 9 ganhos, 3 perdas | +R$ 133,00 |

- **Forex:** acertar 64% e perder dinheiro indica perdas médias maiores que os ganhos.
- **B3:** amostra pequena demais para concluir algo.
- **Otimizador Renko:** escolhe e avalia nos mesmos dados, o que tende a inflar o resultado.
- **Laboratório:** simula pesos 50/30/20, mas 2/1/1 contratos equivale a 50/25/25.

## 5. Problemas técnicos em aberto

- A imagem Docker não inclui `core_engine`, que a API importa ao iniciar.
- A API não exige senha por padrão, e o painel não envia o token.
- A confirmação de ordens manuais espera em um canal onde o executor não escreve.
- `executor.py` e `app.js` têm mais de 5.700 linhas cada.
- O auto-calibrador e o Laboratório não têm testes diretos.

## 6. O que foi corrigido

| Commit | Conteúdo |
|---|---|
| `b35984d` | API: pânico com confirmação e desbloqueio |
| `2f347cf` | Motor: pânico e "operar" param o Giro |
| `4868ede` | Painel: botões de pânico e de liberação |
| `9e762a7` | EA: `ZERAR` não fecha ordens manuais |
| `4a11780` | Relatório diário: ajuste de estilo |
| `d26553c` | Testes: controles do operador e otimizador |

| Verificação | Antes | Depois |
|---|---|---|
| `pytest` | 75 passaram, 5 falharam | 98 passaram |
| `ruff` | 7 avisos | nenhum |

As 5 falhas eram testes desatualizados do otimizador, não defeitos do robô.

**Ainda sem validação:** compilação do EA e funcionamento com MT5, Redis e painel reais.

## 7. Decisões pendentes

- Limite de perda diária no Forex (US$) e na B3 (R$).
- Se o limite conta só o resultado realizado ou também o flutuante.
- Se o limite fecha as posições ou apenas bloqueia novas.
- Se o modo demonstração do painel será a próxima entrega.

## 8. Próximos passos

1. Aplicar a branch `correcoes-controles` na máquina do robô, seguindo o roteiro.
2. Fazer os testes da seção 4 do roteiro, somente em conta DEMO.
3. Se todos passarem, juntar as duas branches à `main`.
4. Seguir pelas pendências das seções 6 e 7 do roteiro.
