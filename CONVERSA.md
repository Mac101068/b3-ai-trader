# Nossa conversa — registro em português

Arquivo de memória do projeto `b3-ai-trader`. Resume o que foi feito, o que foi descoberto e o que falta fazer.
Última atualização: dezembro de 2026.

---

## 1. O que é o sistema

O `b3-ai-trader` liga o MetaTrader 5 (MT5) a um painel web. O MT5 roda no Mac por meio do Wine.

```
MetaTrader 5 (Wine)
   └── EA PonteMacB3 (um por gráfico)
          grava  MQL5/Files/ponte_tele_<ATIVO>.json   (cotação, volume, agressão, book)
          lê     MQL5/Files/ponte_cmd_<ATIVO>.txt     (COMPRA/VENDA/ZERAR/DIAG/MW)
                 │
        ponte_macos.py  ──►  Redis  ──►  executor.py  ──►  painel web (porta 5500)
                 ▲
   injetor_cripto.py (Binance) grava a telemetria do BTCUSD, porque o MT5 não tem cripto
```

Por que arquivos e não socket: o `SocketConnect 127.0.0.1:5555` devolve erro **4014** ("função não permitida") dentro do Wine. Então o EA e o Python conversam por arquivos em `MQL5/Files`.

Ativos canônicos: **USTEC** (índice Nasdaq), **HKDJPY** (câmbio), **BTCUSD** (cripto, via Binance).
A lista de ativos liberados fica em `b3:config:risco` (campo `ativos`). Hoje: `USDJPY, AUDJPY, CADJPY, HKDJPY`.

---

## 2. Descoberta dos símbolos de Nasdaq que aceitam ordem

Pergunta: "Quais símbolos de Nasdaq o MetaQuotes-Demo deixa negociar? O USTEC recusa com 10017."

Para responder sem adivinhar, foi criado o comando **`DIAG`** no EA. Ele enumera os símbolos e chama `OrderCheck` no servidor.

Resultado: **13.170 símbolos** na conta. O erro **10017** significa "negociação desativada".

| Grupo | Situação |
| --- | --- |
| Índices CFD: USTEC 26.595,70 · USTECH100M · US500 · US30 · US30M | `DISABLED` / 10017 |
| ETFs: QQQ, EQQQ, QNDX, NQLT, SPY, VOO | `DISABLED` / 10017 |
| CFDs de câmbio: USDBRL, USDJPY, AUDJPY, CADJPY, HKDJPY, NZDJPY, SGDJPY | liberados (`exemode=2`) |
| Ações Nasdaq com cotação: **NVDA 129,22 · INTC 55,14 · AMD 422,41 · MSFT 457,24** | liberadas, 1 ação por lote, `OrderCheck` = Done |
| Outras 37 ações testadas | sem cotação (`ask=0`, erro 10021 "No prices") |

Contagem do relatório: 91 "Done", 38 "No prices", 19 "Trade disabled".

**Conclusão:** nenhum índice de Nasdaq aceita ordem nessa conta demo. É política do servidor, não configuração da conta. Não há ajuste que libere.

### Proposta (não implementada, esperando aprovação)

Trocar **USTEC → NVDA**:

- menor preço entre as ações com cotação: ~US$ 129 por 1 ação (≈ 2,6% de um capital de US$ 5.000);
- pregão só das 11h30 às 18h (horário de Brasília), diferente do índice;
- não existe lote fracionário: é 1 ação ou nada;
- exige abrir um gráfico NVDA com o EA (passo manual no MT5);
- exige `POINTS_POR_ATIVO["NVDA"] = 0.01` no `executor.py` e `"NVDA"` em `ativos`.

Alternativa em aberto: manter USTEC só como sinal e executar apenas USDBRL.

---

## 3. O MT5 travou

Sintoma: o terminal parou de responder.

O que os logs mostraram:

- o log do terminal parou às **12:18:21** e não escreveu mais nada;
- nesse mesmo instante o MT5 removeu os dois EAs dos gráficos;
- antes disso, muitas linhas `no more than 5000 symbols can be selected`.

Causa: o Market Watch estava no limite de **5.000 símbolos**, com cotação chegando para todos. Isso satura o Wine. O comando `DIAG` piorou a situação, porque selecionava símbolos em massa.

### Correções aplicadas

1. Terminal encerrado (`kill -9`) e reaberto. Sincronizou às 12:21:41: 13.170 símbolos, 0 posições, 0 ordens.
2. Arquivo de seleção do Market Watch (`selected-116592527.dat`, 5,2 MB) copiado para `/tmp` e removido. Voltou com 16 KB.
3. Novo comando **`MW|<lista>`** no EA, que reduz o Market Watch: `MW limpo: 12 símbolos removidos, restam 3 selecionados`.
4. `DIAG` corrigido: não chama mais `SymbolSelect`, então não toca mais no Market Watch.
5. Comando órfão `ponte_cmd_BTCUSD.txt` apagado.

### Estado depois da correção

- EAs religados nos gráficos (`init` às 12:21:40);
- telemetria fluindo e preços andando: USTEC 26.585,50 → 26.598,50 e USDBRL 5,6785 → 5,6798 em 20 s;
- book do USDBRL ativo;
- nenhum aviso de limite de símbolos.

Observação: às 12:21:50 o MT5 tentou um `SELL 1 USTEC` que estava pendente no arquivo antes do travamento. Foi recusado com 10017. Nada ficou aberto.

---

## 4. A máquina ficou lenta

Medição na máquina: **4 núcleos, 8 GB de RAM, load average 15,98** (o normal seria até ~4).

Quem consumia CPU no momento da medição:

| Processo | CPU |
| --- | --- |
| Freebuff (o app desta conversa) | ~70% + 40% de GPU |
| WindowServer (desenho da tela) | 31% |
| `terminal64.exe` do MT5 sob Wine | ~28%, 300 MB |
| Docker parado | 1,6 GB de RAM |

Ou seja: o MT5 não é o único culpado. O próprio app do chat e o Docker pesam bastante.

---

## 5. Testar o Python no Kaggle

Resposta curta: **dá para a parte Python, não para o MT5.**

Roda no Kaggle: Redis, `injetor_cripto.py`, `ponte_macos.py`, `executor.py` e o painel.
Não roda de forma confiável: o MT5 (é Windows e precisa de gráficos com os EAs).

Limites do Kaggle:

- sessão de no máximo **12 horas**; fecha antes, após 20 a 60 min sem interação;
- `/kaggle/working` (20 GB) só sobrevive se você salvar a versão do notebook;
- não há porta de entrada: o painel só aparece por túnel (`cloudflared`);
- a internet exige conta verificada por telefone.

### Arquivos criados em `b3-ai-trader/kaggle/`

| Arquivo | Para que serve |
| --- | --- |
| `b3_ai_trader_kaggle.ipynb` | notebook que sobe Redis, injetor, ponte, executor e painel |
| `b3-ai-trader.zip` | só o código (47 KB), sem `.venv`, sem `.env`, sem `.ex5` |
| `LEIA-ME.md` | passo a passo no Kaggle |

O notebook usa `EXECUTOR_ENVIAR_MT5=0`, então nenhuma ordem é enviada. Testa só o **BTCUSD**, porque é o único ativo com dados sem o MT5.

### Verificado

- notebook é JSON válido e as 5 células de código compilam;
- o zip não contém segredos;
- o injetor rodou com `PONTE_DIR_MT5=/tmp/kaggle_teste` e gravou `ponte_tele_BTCUSD.json` com dados da Binance (521 snapshots em 12 s, BTC 49.149,90).

### Não verificado

- sessão real no Kaggle: não sei se `apt-get install redis-server` funciona na imagem deles;
- se o link do túnel abre.

---

## 6. Como rodar tudo no Mac

```bash
cd b3-ai-trader

# ponte
PONTE_IGNORAR_HORARIO=1 PONTE_ABSORCAO_SEM_BOOK=1 PONTE_LIMIAR_AGRESSAO_SEM_BOOK=0.05 \
  exec ./.venv/bin/python -u core_engine/ponte_macos.py

# injetor (BTCUSD pela Binance)
exec ./.venv/bin/python -u core_engine/injetor_cripto.py

# executor (com envio real ao MT5)
EXECUTOR_ENVIAR_MT5=1 exec ./.venv/bin/python -u core_engine/executor.py

# painel
cd frontend_web && python3 -m http.server 5500 --bind 127.0.0.1
```

Comandos para o EA (arquivo em `MQL5/Files`):

```bash
printf 'COMPRA|1|0|0\n' > ponte_cmd_USTEC.txt     # compra 1 lote
printf 'ZERAR\n'        > ponte_cmd_USTEC.txt     # fecha
printf 'DIAG|NVDA,AMD\n' > ponte_cmd_USDBRL.txt   # consulta o servidor
printf 'MW|USTEC,USDBRL,BTCUSD\n' > ponte_cmd_USDBRL.txt  # limpa o Market Watch
```

Só o EA do gráfico lê o seu próprio arquivo. Não há gráfico BTCUSD, então `ponte_cmd_BTCUSD.txt` não é lido por ninguém.

Recompilar o EA (o caminho precisa ser relativo):

```bash
export WINEPREFIX="$HOME/Library/Application Support/net.metaquotes.wine.metatrader5"
cd "$WINEPREFIX/drive_c/Program Files/MetaTrader 5"
"/Users/marcoscamargo/Applications/MetaTrader 5.app/Contents/SharedSupport/wine/bin/wine" \
  metaeditor64.exe /compile:"MQL5\\Experts\\PonteMacB3.mq5" /log
# resultado em logs/metaeditor.log (UTF-16)
```

O `.ex5` novo só carrega reiniciando o `terminal64.exe`.

---

## 7. Pendências

1. **Decidir a troca do ativo**: USTEC → NVDA, ou USTEC só como sinal.
2. Se aprovado: editar `POINTS_POR_ATIVO` e a lista `ativos`, abrir um gráfico NVDA com o EA e testar 1 ação real.
3. Opcional: o executor continua criando ordens de BTCUSD, ativo que não existe no MT5. Vale bloquear.
4. Opcional: fazer o executor ler `b3:canal:execucao` e marcar como não-real as ordens recusadas (10017/10021).
5. Opcional: testar ordem real no HKDJPY (`COMPRA|0.01|0|0` e depois `ZERAR`) com o câmbio aberto — de domingo 19:00 BRT em diante.
6. Aliviar o Mac: fechar o Docker (1,6 GB parado) e manter só 1 gráfico aberto no MT5.

---

## 8. Troca de ativo: USDBRL → HKDJPY

Sintoma: o **USDBRL** ficou com preço **zero** desde as 10:00.

O que os dados mostraram:

- o último tick do USDBRL foi **09/12 às 18:00:02** (5,7061);
- a telemetria e o histórico M1 param no mesmo ponto;
- o EA respondia e enviava linhas, e o gráfico estava inteiro.

**Causa:** não foi falha do gráfico. O CFD do USDBRL só cota na janela da B3, **das 10:00 às 18:00**. Fora dela o preço fica zerado.

O "zero às 10:10" de outro dia também foi explicado: quando o EA reinicia, ele reescreve a telemetria com 0 até chegar o próximo tick.

Observação: o MT5 estava **fechado desde 06:11** (log: `exit with code 0`, sem erro). Foi reaberto e os 5 EAs recarregaram às 06:19:28.

### Troca aplicada

O USDBRL saiu da lista e o **HKDJPY** entrou. Motivos: spread de 7 pontos, lote mínimo 0,01 e cotação na sessão asiática.

| Item | Antes | Depois |
| --- | --- | --- |
| `b3:config:risco` → `ativos` | `USDJPY, AUDJPY, CADJPY, USDBRL` | `USDJPY, AUDJPY, CADJPY, HKDJPY` |
| Gráfico 1 (`chart01.chr`) | USDBRL | HKDJPY (clonado de `chart03.chr`, 3 casas) |

O gráfico novo foi clonado do USDJPY, em vez de editar o antigo, para não trazer escala e objetos do USDBRL. O terminal ficou fechado durante a edição.

Nenhuma ordem foi enviada nesta troca.

### Verificado

- HKDJPY cotando: **20,566 / 20,574**, spread 7 pontos, book disponível;
- `pode_operar=true` e `ativos_autorizados` já com a lista nova (a ponte lê a config ao vivo, sem restart);
- removidos `ponte_tele_USDBRL.json`, `ponte_cmd_USDBRL.txt` e a entrada USDBRL em `b3:estado:telemetria`.

### Não verificado

- a janela do MT5 não foi olhada, só os logs; falta confirmar que os 5 gráficos aparecem com o HKDJPY no lugar do USDBRL;
- a abertura do USDBRL às 10:00 é dedução da sessão da B3; só o fechamento das 18:00 foi medido.

Sem mudança no executor: `_abrir()` já recusa `preco <= 0` com `motivo=preco_invalido`.

### Teste só com o mercado aberto

O teste de ordem no HKDJPY precisa do câmbio aberto. Medição em **sábado, 12/12/2026, 07:42 BRT**:

- último tick dos pares foi **06:30 BRT**; depois disso, só o BTCUSD andou (24 h);
- log do MT5: `no connection to MetaQuotes-Demo` — o servidor fica offline no fim de semana;
- o terminal saiu às **07:32** (`exit with code 0`), sem erro.

O câmbio reabre no **domingo às 19:00 BRT** (segunda 00:00 no horário do servidor). O HKDJPY começa a cotar na sessão asiática.

---

## 9. Palavras que aparecem aqui

- **EA (Expert Advisor)**: programa que roda dentro do MT5 e envia ordens.
- **Book**: fila de ofertas de compra e venda.
- **10017**: erro do MT5 "negociação desativada" — o servidor não deixa negociar o símbolo.
- **10021**: erro "sem preços" — o símbolo não tem cotação na conta.
- **Wine**: camada que faz programas Windows rodarem no macOS.
- **Market Watch**: a lista de símbolos que o MT5 acompanha. Tem limite de 5.000.
