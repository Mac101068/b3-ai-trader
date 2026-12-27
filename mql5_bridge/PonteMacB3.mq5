//+------------------------------------------------------------------+
//|                                                  PonteMacB3.mq5 |
//|                                     b3-ai-trader - Camada 1 / 7  |
//|                                                                  |
//|  ATENCAO: o MQL5 possui apenas sockets CLIENTE. Nao existem      |
//|  SocketBind / SocketListen / SocketAccept. Por isso este EA e o  |
//|  CLIENTE TCP: ele conecta em 127.0.0.1:5555, onde o processo     |
//|  Python (core_engine/ponte_macos.py) escuta. O protocolo e o     |
//|  mesmo no Windows nativo e no macOS/Wine. Os arquivos do EA vao |
//|  para MQL5\Files (Windows: %APPDATA%\MetaQuotes\Terminal\<ID>).  |
//|   - MT5 -> Python : uma linha JSON por evento, terminada em \n   |
//|   - Python -> MT5 : linhas de comando terminadas em \n           |
//|        COMPRA|lotes|stop|gain                                    |
//|        VENDA|lotes|stop|gain                                     |
//|        ZERAR                                                     |
//+------------------------------------------------------------------+
#property copyright "b3-ai-trader"
#property version   "1.00"
#property description "Ponte TCP nativa MT5 <-> Python (Windows/macOS). EA = cliente."

#include <Trade\Trade.mqh>

//--- flags enviadas no campo "flags" do JSON
#define FLAG_TICK   1   // atualizacao vinda de OnTick
#define FLAG_BOOK   2   // atualizacao vinda de OnBookEvent
#define FLAG_AGRESSAO_COMPRA 32  // tick negociado no ask (comprador agrediu)
#define FLAG_AGRESSAO_VENDA  64  // tick negociado no bid (vendedor agrediu)

//+------------------------------------------------------------------+
//| Entradas                                                         |
//+------------------------------------------------------------------+
input group "Conexao"
input string InpHost            = "127.0.0.1";   // Host do listener Python
input uint   InpPort            = 5555;          // Porta
input uint   InpConnectTimeout  = 1000;          // Timeout de conexao (ms)
input uint   InpReconnectMs     = 2000;          // Intervalo de reconexao (ms)
input int    InpTimerMs         = 10;            // Timer do OnTimer (ms)

input group "Execucao"
input ulong  InpMagic           = 0;             // Magic base (0 = 20260101); efetivo = base + hash do simbodo
input ulong  InpSlippage        = 20;            // Desvio maximo (pontos)
input double InpLotePadrao      = 1.0;           // Lote quando nao informado
input bool   InpStopGainPontos  = true;          // true = stop/gain em pontos; false = precos absolutos

input group "Seguranca"
input ulong  InpContaDemo       = 50534540;      // Conta demo autorizada (Tickmill 25408677 / XP B3 50534540). Conta real sempre bloqueada.
input bool   InpBloquearReal    = true;          // true = recusa operar em conta real (ACCOUNT_TRADE_MODE_REAL)

input group "Book de Ofertas"
input bool   InpAssinarBook     = true;          // Assinar o book (MarketBookAdd)

input group "Transporte por arquivo"
input bool   InpModoArquivo     = true;          // fallback: telemetria em MQL5\\Files quando o socket falha

//--- estado global
CTrade   g_trade;
int      g_socket           = INVALID_HANDLE;
string   g_rx               = "";
uint     g_ultimaTentativa  = 0;
double   g_bookBid          = 0.0;
double   g_bookAsk          = 0.0;
double   g_ultimoBid        = 0.0;   // bid/ask do tick anterior (classifica agressor)
double   g_ultimoAsk        = 0.0;
double   g_ultimoMid        = 0.0;
long     g_ultimoVolBar     = 0;     // controle de delta de volume quando o ativo nao publica volume por tick
datetime g_ultimoTempoBar   = 0;
ulong    g_magic            = 0;     // magic efetivo (unico por ativo)
ulong    g_magic_giro       = 0;     // magic do giro Renko (separado da entrada)
long     g_envios           = 0;
long     g_comandos         = 0;
bool     g_arquivo          = false;   // transportando por arquivo (fallback do socket)
uint     g_ultimoAvisoMove   = 0;      // throttle dos avisos de arquivo no log
uint     g_ultimoAvisoSocket = 0;      // throttle dos avisos de socket no log
bool     g_possuiLock        = false;  // trava de instancia unica por simbolo no terminal
long     g_meuTokenId        = 0;      // identificador unico deste grafico para o lock
string   g_lockNome          = "";     // GlobalVariable temporaria de posse por simbolo
string   g_hbNome            = "";     // GlobalVariable temporaria de heartbeat por simbolo
uint     g_ultimoHbMs        = 0;      // controle de atualizacao do heartbeat no OnTimer
string   g_cmdsProcessados[];          // IDs de comandos ja executados (dedup)

//+------------------------------------------------------------------+
//| Formatacao de preco com os digitos do ativo                      |
//+------------------------------------------------------------------+
string Preco(const double valor)
  {
   return DoubleToString(valor, (int)_Digits);
  }

//+------------------------------------------------------------------+
//| Monta a linha JSON do snapshot                                   |
//+------------------------------------------------------------------+
string JsonSnapshot(const int flags)
  {
   MqlTick tk;
   ZeroMemory(tk);
   const bool tem_tick = SymbolInfoTick(_Symbol, tk);

   double last = (tem_tick && tk.last > 0.0) ? tk.last : SymbolInfoDouble(_Symbol, SYMBOL_LAST);
   const double bid  = (tem_tick && tk.bid > 0.0) ? tk.bid : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   const double ask  = (tem_tick && tk.ask > 0.0) ? tk.ask : SymbolInfoDouble(_Symbol, SYMBOL_ASK);

   if(last <= 0.0)
      last = bid;                       // alguns simbolos nao publicam SYMBOL_LAST

   // Vela de 1 minuto real do MT5 (igual ao grafico do terminal) + volume real da barra para VWAP.
   const datetime t0 = iTime(_Symbol, PERIOD_M1, 0);
   const double o0 = iOpen(_Symbol, PERIOD_M1, 0);
   const double h0 = iHigh(_Symbol, PERIOD_M1, 0);
   const double l0 = iLow(_Symbol, PERIOD_M1, 0);
   const double c0 = iClose(_Symbol, PERIOD_M1, 0);
   const long   v0 = (long)iVolume(_Symbol, PERIOD_M1, 0);
   const datetime t1 = iTime(_Symbol, PERIOD_M1, 1);
   const double o1 = iOpen(_Symbol, PERIOD_M1, 1);
   const double h1 = iHigh(_Symbol, PERIOD_M1, 1);
   const double l1 = iLow(_Symbol, PERIOD_M1, 1);
   const double c1 = iClose(_Symbol, PERIOD_M1, 1);
   const long   v1 = (long)iVolume(_Symbol, PERIOD_M1, 1);

   // Volume real por tick (elimina vies do volume cumulativo de barra inteira).
   double vol_tick = 0.0;
   if(tem_tick && tk.volume_real > 0.0)
      vol_tick = tk.volume_real;
   else if(tem_tick && tk.volume > 0)
      vol_tick = (double)tk.volume;
   else
     {
      if(t0 != g_ultimoTempoBar || v0 < g_ultimoVolBar)
         vol_tick = (double)MathMax((long)1, v0);
      else
         vol_tick = (double)MathMax((long)1, v0 - g_ultimoVolBar);
     }
   g_ultimoTempoBar = t0;
   g_ultimoVolBar   = v0;

   string s = "{";
   s += "\"ativo\":\"" + _Symbol + "\",";
   s += "\"ts\":"     + IntegerToString((long)TimeCurrent()) + ",";
   s += "\"last\":"    + Preco(last)    + ",";
   s += "\"vol\":"     + DoubleToString(vol_tick, 2) + ",";
   s += "\"vol_tick\":" + DoubleToString(vol_tick, 2) + ",";
   s += "\"vol_bar\":" + IntegerToString(v0) + ",";
   s += "\"flags\":"   + IntegerToString(flags) + ",";
   s += "\"bid\":"     + Preco(bid)     + ",";
   s += "\"ask\":"     + Preco(ask)     + ",";
   s += "\"book_bid\":" + DoubleToString(g_bookBid, 2) + ",";
   s += "\"book_ask\":" + DoubleToString(g_bookAsk, 2) + ",";
   s += "\"point\":" + DoubleToString(_Point, 8) + ",";
   s += "\"bar1m\":{\"t\":" + IntegerToString((long)t0) + ",\"o\":" + Preco(o0) + ",\"h\":" + Preco(h0) + ",\"l\":" + Preco(l0) + ",\"c\":" + Preco(c0) + ",\"v\":" + IntegerToString(v0) + "},";
   s += "\"bar1m_prev\":{\"t\":" + IntegerToString((long)t1) + ",\"o\":" + Preco(o1) + ",\"h\":" + Preco(h1) + ",\"l\":" + Preco(l1) + ",\"c\":" + Preco(c1) + ",\"v\":" + IntegerToString(v1) + "},";
   s += "\"conta\":" + IntegerToString((long)AccountInfoInteger(ACCOUNT_LOGIN)) + ",";
   s += "\"conta_modo\":" + IntegerToString((long)AccountInfoInteger(ACCOUNT_TRADE_MODE));
   s += "}";
   return s + "\n";
  }

//+------------------------------------------------------------------+
//| Nome do ativo seguro para nome de arquivo                        |
//+------------------------------------------------------------------+
string SimboloArquivo()
  {
   string s = _Symbol;
   StringReplace(s, " ", "_");
   StringReplace(s, ".", "_");
   StringReplace(s, "#", "_");
   StringReplace(s, "/", "_");
   StringReplace(s, ",", "_");
   return s;
  }

//+------------------------------------------------------------------+
//| Envia a linha por arquivo (tmp + move para o Python nunca ler   |
//| um JSON pela metade)                                            |
//+------------------------------------------------------------------+
bool EnviarArquivo(const string texto)
  {
   const string nome = "ponte_tele_" + SimboloArquivo() + ".json";

   // Grava direto no arquivo final: o tmp+FileMove falhava quando o Python
   // estava lendo o arquivo. O Python ignora leitura parcial de JSON.
   const int h = FileOpen(nome, FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE)
     {
      const uint agora = GetTickCount();
      if(agora - g_ultimoAvisoMove >= 10000)
        {
         g_ultimoAvisoMove = agora;
         PrintFormat("[ponte] FileOpen(%s) falhou (erro=%d)", nome, GetLastError());
        }
      return false;
     }
   FileWriteString(h, texto);
   FileClose(h);
   g_envios++;
   return true;
  }

//+------------------------------------------------------------------+
//| Trava de instancia unica por simbolo (evita ordens duplicadas    |
//| caso o EA seja anexado em 2 graficos do mesmo ativo)             |
//+------------------------------------------------------------------+
long TokenGraficoId(const long cid)
  {
   const long v = (cid >= 0) ? cid : -cid;
   return (long)(v % 1000000007) + 1;
  }

bool GraficoDonoExiste(const long donoId)
  {
   const long meuCid = ChartID();
   long cid = ChartFirst();
   while(cid >= 0)
     {
      if(cid != meuCid && ChartSymbol(cid) == _Symbol && TokenGraficoId(cid) == donoId)
         return true;
      cid = ChartNext(cid);
     }
   return false;
  }

bool AdquirirLockSimbolo()
  {
   g_meuTokenId = TokenGraficoId(ChartID());
   g_lockNome   = "PMB3_LOCK_" + SimboloArquivo();
   g_hbNome     = "PMB3_HB_"   + SimboloArquivo();

   if(!GlobalVariableCheck(g_lockNome))
      GlobalVariableTemp(g_lockNome);
   if(!GlobalVariableCheck(g_hbNome))
      GlobalVariableTemp(g_hbNome);

   const double meuVal = (double)g_meuTokenId;
   const uint   agora  = GetTickCount();

   for(int tentativa = 0; tentativa < 2; tentativa++)
     {
      const double atual = GlobalVariableGet(g_lockNome);
      if(MathAbs(atual - meuVal) < 0.5)
        {
         GlobalVariableSet(g_hbNome, (double)agora);
         g_ultimoHbMs = agora;
         g_possuiLock = true;
         return true;
        }

      if(atual <= 0.5)
        {
         if(GlobalVariableSetOnCondition(g_lockNome, meuVal, atual))
           {
            GlobalVariableSet(g_hbNome, (double)agora);
            g_ultimoHbMs = agora;
            g_possuiLock = true;
            return true;
           }
         continue;
        }

      const long donoId    = (long)MathRound(atual);
      const uint hb        = (uint)MathRound(GlobalVariableGet(g_hbNome));
      const bool hbRecente = (hb == 0U) || ((agora - hb) < 8000U);
      if(GraficoDonoExiste(donoId) && hbRecente)
        {
         g_possuiLock = false;
         return false;
        }

      // Lock orfao (grafico anterior fechado ou EA antigo parado > 8s): assume atomicamente.
      if(GlobalVariableSetOnCondition(g_lockNome, meuVal, atual))
        {
         GlobalVariableSet(g_hbNome, (double)agora);
         g_ultimoHbMs = agora;
         g_possuiLock = true;
         PrintFormat("[ponte] lock orfao de %s assumido por este grafico (chart=%I64d token=%I64d)",
                     _Symbol, ChartID(), g_meuTokenId);
         return true;
        }
     }

   g_possuiLock = false;
   return false;
  }

void LiberarLockSimbolo()
  {
   if(!g_possuiLock)
      return;
   if(StringLen(g_lockNome) > 0 && GlobalVariableCheck(g_lockNome))
      GlobalVariableSetOnCondition(g_lockNome, 0.0, (double)g_meuTokenId);
   if(StringLen(g_hbNome) > 0 && GlobalVariableCheck(g_hbNome))
      GlobalVariableSet(g_hbNome, 0.0);
   g_possuiLock = false;
  }

//+------------------------------------------------------------------+
//| Consome um arquivo de comandos do Python (prefixo + ativo).      |
//+------------------------------------------------------------------+
void ProcessarArquivoComandos(const string syms, const string prefixo)
  {
   const string nome = prefixo + syms + ".txt";
   if(!FileIsExist(nome))
      return;

   // Reivindicacao atomica via FileMove: mesmo em transicao, apenas 1 instancia consome o arquivo.
   const string nomeProc = prefixo + syms + ".proc_" + IntegerToString(g_meuTokenId) + ".txt";
   ResetLastError();
   if(!FileMove(nome, 0, nomeProc, FILE_REWRITE))
      return;

   const int h = FileOpen(nomeProc, FILE_READ|FILE_TXT|FILE_ANSI);
   if(h == INVALID_HANDLE)
     {
      FileDelete(nomeProc);
      return;
     }

   string conteudo = "";
   while(!FileIsEnding(h))
      conteudo += FileReadString(h) + "\n";
   FileClose(h);
   FileDelete(nomeProc);

   int pos = StringFind(conteudo, "\n");
   while(pos >= 0)
     {
      const string linha = StringSubstr(conteudo, 0, pos);
      conteudo = StringSubstr(conteudo, pos + 1);
      ProcessarComando(linha);
      pos = StringFind(conteudo, "\n");
     }
  }

//+------------------------------------------------------------------+
//| Le comandos do Giro (ponte_cmd_) e da ordem mae (ponte_cmd_mae_) |
//+------------------------------------------------------------------+
void LerArquivo()
  {
   if(!g_possuiLock)
      return;

   const string syms = SimboloArquivo();
   ProcessarArquivoComandos(syms, "ponte_cmd_");
   ProcessarArquivoComandos(syms, "ponte_cmd_mae_");
  }

//+------------------------------------------------------------------+
//| Envia uma linha terminada em \n (socket ou arquivo)              |
//+------------------------------------------------------------------+
bool EnviarLinha(const string texto)
  {
   if(g_socket == INVALID_HANDLE)
      return g_arquivo ? EnviarArquivo(texto) : false;

   uchar buf[];
   const int len = StringToCharArray(texto, buf, 0, WHOLE_ARRAY, CP_UTF8) - 1; // -1 remove o \0
   if(len <= 0)
      return true;

   const int enviados = SocketSend(g_socket, buf, (uint)len);
   if(enviados != len)
     {
      PrintFormat("[ponte] SocketSend falhou (enviados=%d de %d, erro=%d)", enviados, len, GetLastError());
      return false;
     }
   g_envios++;
   return true;
  }

//+------------------------------------------------------------------+
//| Conecta ao listener Python                                       |
//+------------------------------------------------------------------+
bool Conectar()
  {
   if(g_socket != INVALID_HANDLE)
      return true;

   g_socket = SocketCreate(SOCKET_DEFAULT);
   if(g_socket == INVALID_HANDLE)
     {
      PrintFormat("[ponte] SocketCreate falhou (erro=%d)", GetLastError());
      return false;
     }

   if(!SocketConnect(g_socket, InpHost, InpPort, InpConnectTimeout))
     {
      const int erro = GetLastError();
      const uint agora = GetTickCount();
      if(agora - g_ultimoAvisoSocket >= 60000)
        {
         g_ultimoAvisoSocket = agora;
         PrintFormat("[ponte] SocketConnect %s:%u falhou (erro=%d) - seguindo por arquivo",
                     InpHost, InpPort, erro);
         if(erro == 4014)
            PrintFormat("[ponte] erro 4014: autorize 'Importacao de DLL' nas propriedades do EA e no terminal");
        }
      SocketClose(g_socket);
      g_socket = INVALID_HANDLE;
      return false;
     }

            g_rx = "";
         g_arquivo = false;   // socket voltou: desliga o fallback por arquivo
         PrintFormat("[ponte] conectado ao Python em %s:%u", InpHost, InpPort);
         return true;
  }

//+------------------------------------------------------------------+
//| Atualiza volume acumulado nos top 5 niveis de compra/venda (DOM) |
//+------------------------------------------------------------------+
void AtualizarBook()
  {
   MqlBookInfo info[];
   if(!MarketBookGet(_Symbol, info))
     {
      g_bookBid = 0.0;
      g_bookAsk = 0.0;
      return;
     }

   const int NIVEIS = 5;
   double topBidPx[5]  = {0.0, 0.0, 0.0, 0.0, 0.0};
   double topBidVol[5] = {0.0, 0.0, 0.0, 0.0, 0.0};
   double topAskPx[5]  = {0.0, 0.0, 0.0, 0.0, 0.0};
   double topAskVol[5] = {0.0, 0.0, 0.0, 0.0, 0.0};

   const int total = ArraySize(info);
   for(int i = 0; i < total; i++)
     {
      const double px = info[i].price;
      const double vol = (info[i].volume_real > 0.0) ? info[i].volume_real : (double)info[i].volume;
      if(px <= 0.0 || vol <= 0.0)
         continue;

      if(info[i].type == BOOK_TYPE_BUY)
        {
         // Agrega se o mesmo preco ja estiver no top 5 de compra
         bool achou = false;
         for(int k = 0; k < NIVEIS; k++)
           {
            if(topBidPx[k] > 0.0 && MathAbs(topBidPx[k] - px) < 1e-9)
              {
               topBidVol[k] += vol;
               achou = true;
               break;
              }
           }
         if(!achou)
           {
            int menorIdx = 0;
            for(int k = 1; k < NIVEIS; k++)
              {
               if(topBidPx[k] < topBidPx[menorIdx])
                  menorIdx = k;
              }
            if(px > topBidPx[menorIdx])
              {
               topBidPx[menorIdx]  = px;
               topBidVol[menorIdx] = vol;
              }
           }
        }
      else if(info[i].type == BOOK_TYPE_SELL)
        {
         // Agrega se o mesmo preco ja estiver no top 5 de venda
         bool achou = false;
         for(int k = 0; k < NIVEIS; k++)
           {
            if(topAskPx[k] > 0.0 && MathAbs(topAskPx[k] - px) < 1e-9)
              {
               topAskVol[k] += vol;
               achou = true;
               break;
              }
           }
         if(!achou)
           {
            int alvoIdx = -1;
            for(int k = 0; k < NIVEIS; k++)
              {
               if(topAskPx[k] == 0.0)
                 {
                  alvoIdx = k;
                  break;
                 }
              }
            if(alvoIdx < 0)
              {
               int maiorIdx = 0;
               for(int k = 1; k < NIVEIS; k++)
                 {
                  if(topAskPx[k] > topAskPx[maiorIdx])
                     maiorIdx = k;
                 }
               if(px < topAskPx[maiorIdx])
                  alvoIdx = maiorIdx;
              }
            if(alvoIdx >= 0)
              {
               topAskPx[alvoIdx]  = px;
               topAskVol[alvoIdx] = vol;
              }
           }
        }
     }

   double volBid = 0.0;
   double volAsk = 0.0;
   for(int k = 0; k < NIVEIS; k++)
     {
      volBid += topBidVol[k];
      volAsk += topAskVol[k];
     }

   g_bookBid = volBid;
   g_bookAsk = volAsk;
  }

//+------------------------------------------------------------------+
//| Executa COMPRA / VENDA                                           |
//+------------------------------------------------------------------+
bool ContaSegura()
  {
   const long login = AccountInfoInteger(ACCOUNT_LOGIN);
   const long modo  = AccountInfoInteger(ACCOUNT_TRADE_MODE);

   if(InpBloquearReal && modo == ACCOUNT_TRADE_MODE_REAL)
     {
      PrintFormat("[ponte] BLOQUEIO: conta %I64d e REAL - ordem recusada (seguranca)", login);
      return false;
     }

   const ulong ulogin = (ulong)login;
   const bool demo_conhecida = (ulogin == 25408677UL || ulogin == 50534540UL);
   if(InpContaDemo > 0 && ulogin != InpContaDemo && !demo_conhecida)
     {
      PrintFormat("[ponte] BLOQUEIO: conta %I64d nao autorizada (esperada %I64u) - ordem recusada", login, InpContaDemo);
      return false;
     }

   return true;
  }

bool AbrirPosicao(const bool compra, const double lote, const double stop, const double gain)
  {
   if(!ContaSegura())
      return false;

   const double bid   = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   const double ask   = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   const double preco = compra ? ask : bid;

   double sl = 0.0;
   double tp = 0.0;

   if(InpStopGainPontos)
     {
      if(stop > 0.0)
         sl = compra ? preco - stop * _Point : preco + stop * _Point;
      if(gain > 0.0)
         tp = compra ? preco + gain * _Point : preco - gain * _Point;
     }
   else
     {
      sl = stop;
      tp = gain;
     }

   const double tick_sz = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   if(sl > 0.0)
     {
      if(tick_sz > 0.0)
         sl = MathRound(sl / tick_sz) * tick_sz;
      sl = NormalizeDouble(sl, (int)_Digits);
     }
   if(tp > 0.0)
     {
      if(tick_sz > 0.0)
         tp = MathRound(tp / tick_sz) * tick_sz;
      tp = NormalizeDouble(tp, (int)_Digits);
     }

   const bool ok = compra
                   ? g_trade.Buy(lote, _Symbol, 0.0, sl, tp, "PonteMacB3")
                   : g_trade.Sell(lote, _Symbol, 0.0, sl, tp, "PonteMacB3");

   const string lado = compra ? "COMPRA" : "VENDA";
   if(!ok)
      PrintFormat("[ponte] %s %.2f falhou: retcode=%d (%s)", lado, lote,
                  g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
   else
      PrintFormat("[ponte] %s %.2f executada: ticket=%I64u preco=%s sl=%s tp=%s",
                  lado, lote, g_trade.ResultOrder(), Preco(g_trade.ResultPrice()), Preco(sl), Preco(tp));

   EnviarLinha(StringFormat("{\"tipo\":\"execucao\",\"comando\":\"%s\",\"lotes\":%.2f,\"ok\":%s,\"retcode\":%d,\"ticket\":%I64u}\n",
                            lado, lote, (ok ? "true" : "false"), g_trade.ResultRetcode(), g_trade.ResultOrder()));
   return ok;
  }

//+------------------------------------------------------------------+
//| Giro Renko: cria ordem limitada (BUY_LIMIT / SELL_LIMIT) com      |
//| magic proprio. gain/stop recebidos em pontos a partir do limite.  |
//+------------------------------------------------------------------+
bool AbrirGiro(const bool compra, const double lote, const double precoLimite,
               const double gainPontos, const double stopPontos)
  {
   if(!ContaSegura())
      return false;

   const double preco = NormalizeDouble(precoLimite, (int)_Digits);
   if(preco <= 0.0 || lote <= 0.0)
     {
      PrintFormat("[ponte] GIRO invalido: lote=%.2f preco=%s", lote, Preco(preco));
      return false;
     }

   double sl = 0.0;
   double tp = 0.0;
   if(stopPontos > 0.0)
      sl = NormalizeDouble(compra ? preco - stopPontos * _Point : preco + stopPontos * _Point, (int)_Digits);
   if(gainPontos > 0.0)
      tp = NormalizeDouble(compra ? preco + gainPontos * _Point : preco - gainPontos * _Point, (int)_Digits);

   MqlTradeRequest req;
   MqlTradeResult res;
   ZeroMemory(req);
   ZeroMemory(res);
   req.action       = TRADE_ACTION_PENDING;
   req.symbol       = _Symbol;
   req.volume       = lote;
   req.type         = compra ? ORDER_TYPE_BUY_LIMIT : ORDER_TYPE_SELL_LIMIT;
   req.price        = preco;
   req.sl           = sl;
   req.tp           = tp;
   req.deviation    = InpSlippage;
   req.magic        = g_magic_giro;
   req.type_time    = ORDER_TIME_GTC;
   req.type_filling = ORDER_FILLING_RETURN;
   req.comment      = "GiroRenko";

   const bool ok = OrderSend(req, res);
   const string lado = compra ? "COMPRA" : "VENDA";
   if(!ok || (res.retcode != TRADE_RETCODE_DONE && res.retcode != TRADE_RETCODE_PLACED))
      PrintFormat("[ponte] GIRO %s %.2f limite=%s falhou: retcode=%d (%s)",
                  lado, lote, Preco(preco), (int)res.retcode, res.comment);
   else
      PrintFormat("[ponte] GIRO %s %.2f limite=%s sl=%s tp=%s ticket=%I64u",
                  lado, lote, Preco(preco), Preco(sl), Preco(tp), res.order);

   EnviarLinha(StringFormat("{\"tipo\":\"execucao\",\"comando\":\"GIRO_%s\",\"lotes\":%.2f,\"ok\":%s,\"retcode\":%d,\"ticket\":%I64u}\n",
                            lado, lote, ((ok && (res.retcode == TRADE_RETCODE_DONE || res.retcode == TRADE_RETCODE_PLACED)) ? "true" : "false"), (int)res.retcode, res.order));
   return ok;
  }

//+------------------------------------------------------------------+
//| Giro Hedge B3: ordem a mercado com TP (sem stop) e magic proprio |
//+------------------------------------------------------------------+
bool AbrirGiroMercado(const bool compra, const double lote, const double gainPontos)
  {
   if(!ContaSegura())
      return false;

   if(lote <= 0.0)
     {
      PrintFormat("[ponte] GIRO_MERCADO lote invalido: %.2f", lote);
      return false;
     }

   const double bid     = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   const double ask     = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   const double preco   = compra ? ask : bid;
   const double tick_sz = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double tp = 0.0;
   if(gainPontos > 0.0 && preco > 0.0)
     {
      tp = compra ? preco + gainPontos * _Point : preco - gainPontos * _Point;
      if(tick_sz > 0.0)
         tp = MathRound(tp / tick_sz) * tick_sz;
      tp = NormalizeDouble(tp, (int)_Digits);
     }

   g_trade.SetExpertMagicNumber(g_magic_giro);
   const bool ok = compra
                   ? g_trade.Buy(lote, _Symbol, 0.0, 0.0, tp, "GiroHedge")
                   : g_trade.Sell(lote, _Symbol, 0.0, 0.0, tp, "GiroHedge");
   g_trade.SetExpertMagicNumber(g_magic);

   const string lado = compra ? "COMPRA" : "VENDA";
   if(!ok)
      PrintFormat("[ponte] GIRO_MERCADO %s %.2f falhou: retcode=%d (%s)", lado, lote,
                  g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
   else
      PrintFormat("[ponte] GIRO_MERCADO %s %.2f executada: ticket=%I64u preco=%s tp=%s magic=%I64u",
                  lado, lote, g_trade.ResultOrder(), Preco(g_trade.ResultPrice()), Preco(tp), g_magic_giro);

   EnviarLinha(StringFormat("{\"tipo\":\"execucao\",\"comando\":\"GIRO_MERCADO_%s\",\"lotes\":%.2f,\"ok\":%s,\"retcode\":%d,\"ticket\":%I64u}\n",
                            lado, lote, (ok ? "true" : "false"), g_trade.ResultRetcode(), g_trade.ResultOrder()));
   return ok;
  }

//+------------------------------------------------------------------+
//| Giro Hedge B3: fecha a perna mais antiga de um lado (rolagem)    |
//+------------------------------------------------------------------+
bool FecharGiroLado(const bool compra)
  {
   if(!ContaSegura())
      return false;

   ulong ticket_alvo = 0;
   datetime tempo_min = 0;
   const long tipo_alvo = compra ? POSITION_TYPE_BUY : POSITION_TYPE_SELL;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      const ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol)
         continue;
      if((ulong)PositionGetInteger(POSITION_MAGIC) != g_magic_giro)
         continue;
      if(PositionGetInteger(POSITION_TYPE) != tipo_alvo)
         continue;
      const datetime aberto = (datetime)PositionGetInteger(POSITION_TIME);
      if(ticket_alvo == 0 || aberto < tempo_min)
        {
         ticket_alvo = ticket;
         tempo_min = aberto;
        }
     }

   if(ticket_alvo == 0)
      return false;

   g_trade.SetExpertMagicNumber(g_magic_giro);
   const bool ok = g_trade.PositionClose(ticket_alvo);
   g_trade.SetExpertMagicNumber(g_magic);

   const string lado = compra ? "COMPRA" : "VENDA";
   if(ok)
      PrintFormat("[ponte] GIRO_FECHAR_LADO %s ticket=%I64u fechada (rolagem)", lado, ticket_alvo);
   else
      PrintFormat("[ponte] GIRO_FECHAR_LADO %s ticket=%I64u falhou: retcode=%d", lado, ticket_alvo, g_trade.ResultRetcode());
   return ok;
  }

//+------------------------------------------------------------------+
//| Fecha/cancela somente as ordens e posicoes do giro Renko         |
//+------------------------------------------------------------------+
int ZerarGiro()
  {
   if(!ContaSegura())
      return 0;

   int canceladas = 0;
   int fechadas = 0;

   g_trade.SetExpertMagicNumber(g_magic_giro);
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {
      const ulong ticket = OrderGetTicket(i);
      if(ticket == 0)
         continue;
      if(OrderGetString(ORDER_SYMBOL) != _Symbol)
         continue;
      if((ulong)OrderGetInteger(ORDER_MAGIC) != g_magic_giro)
         continue;
      if(g_trade.OrderDelete(ticket))
         canceladas++;
      else
         PrintFormat("[ponte] GIRO ZERAR: falha ao cancelar %I64u (retcode=%d)", ticket, g_trade.ResultRetcode());
     }

   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      const ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol)
         continue;
      if((ulong)PositionGetInteger(POSITION_MAGIC) != g_magic_giro)
         continue;
      if(g_trade.PositionClose(ticket))
         fechadas++;
      else
         PrintFormat("[ponte] GIRO ZERAR: falha ao fechar %I64u (retcode=%d)", ticket, g_trade.ResultRetcode());
     }
   g_trade.SetExpertMagicNumber(g_magic);

   PrintFormat("[ponte] GIRO ZERAR executado: %d pendente(s) cancelada(s), %d posicao(oes) fechada(s)", canceladas, fechadas);
   EnviarLinha(StringFormat("{\"tipo\":\"execucao\",\"comando\":\"GIRO_ZERAR\",\"ok\":true,\"canceladas\":%d,\"fechadas\":%d}\n", canceladas, fechadas));
   return fechadas + canceladas;
  }

//+------------------------------------------------------------------+
//| Zera todas as posicoes do simbolo com o magic do EA              |
//+------------------------------------------------------------------+
bool EhMagicPrincipal(const ulong posMagic)
  {
   // Magic 0 e ordem manual: InpMagic = 0 significa "usar o padrao", nunca "fechar manuais".
   return posMagic != 0 && (posMagic == g_magic || posMagic == InpMagic || posMagic == 20260101UL);
  }

int ZerarTudo()
  {
   if(!ContaSegura())
      return 0;

   int fechadas = 0;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      const ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;

      if(PositionGetString(POSITION_SYMBOL) != _Symbol)
         continue;

      const ulong posMagic = (ulong)PositionGetInteger(POSITION_MAGIC);
      if(!EhMagicPrincipal(posMagic))
         continue;

      if(g_trade.PositionClose(ticket))
         fechadas++;
      else
         PrintFormat("[ponte] ZERAR: falha ao fechar %I64u (retcode=%d)", ticket, g_trade.ResultRetcode());
     }

   PrintFormat("[ponte] ZERAR executado: %d posicao(oes) fechada(s)", fechadas);
   EnviarLinha(StringFormat("{\"tipo\":\"execucao\",\"comando\":\"ZERAR\",\"ok\":true,\"fechadas\":%d}\n", fechadas));
   return fechadas;
  }

//+------------------------------------------------------------------+
//| MW: reduz o Market Watch a uma lista branca (evita o limite de     |
//| 5000 simbolos e o consumo absurdo de quotes). Ex.: MW|USTEC,USDBRL |
//+------------------------------------------------------------------+
void LimparMarketWatch(const string manter)
  {
   string lista[];
   StringSplit(manter, ',', lista);
   const int nl = ArraySize(lista);
   for(int k = 0; k < nl; k++)
     {
      StringToUpper(lista[k]);
      StringTrimLeft(lista[k]);
      StringTrimRight(lista[k]);
     }

   int removidos = 0;
   for(int i = SymbolsTotal(true) - 1; i >= 0; i--)
     {
      const string nome = SymbolName(i, true);
      string up = nome;
      StringToUpper(up);

      bool manter_este = false;
      for(int k = 0; k < nl; k++)
         if(up == lista[k])
           {
            manter_este = true;
            break;
           }
      if(manter_este)
         continue;

      if(SymbolSelect(nome, false))
         removidos++;
     }

   PrintFormat("[ponte] MW limpo: %d simbolos removidos, restam %d selecionados",
               removidos, SymbolsTotal(true));
   EnviarLinha(StringFormat("{\"tipo\":\"mw\",\"removidos\":%d,\"restantes\":%d}\n",
                            removidos, SymbolsTotal(true)));
  }

//+------------------------------------------------------------------+
//| DIAG: descobre quais simbolos aceitam ordem (OrderCheck no       |
//| servidor). Usado para achar um indice de Nasdaq negociavel.      |
//+------------------------------------------------------------------+
string ModoTradeNome(const long modo)
  {
   switch((int)modo)
     {
      case SYMBOL_TRADE_MODE_DISABLED:  return "DISABLED";
      case SYMBOL_TRADE_MODE_LONGONLY:  return "LONGONLY";
      case SYMBOL_TRADE_MODE_SHORTONLY: return "SHORTONLY";
      case SYMBOL_TRADE_MODE_CLOSEONLY: return "CLOSEONLY";
      case SYMBOL_TRADE_MODE_FULL:      return "FULL";
     }
   return "DESCONHECIDO";
  }

string FillingNome(const long modo)
  {
   if((modo & SYMBOL_FILLING_IOC) != 0)
      return "IOC";
   if((modo & SYMBOL_FILLING_FOK) != 0)
      return "FOK";
   return "RETURN";
  }

void DiagSimbolos(const string extras)
  {
   string filtros[] = {"NAS", "NDX", "US100", "USTEC", "NQ", "QQQ", "INDZ",
                       "US500", "US30", "SPX", "DJ", "GER", "BTC", "USDBRL"};

   // Lista extra de nomes exatos (DIAG|AAPL,MSFT,...)
   string exatos[];
   if(StringLen(extras) > 0)
     {
      string bruto[];
      StringSplit(extras, ',', bruto);
      const int nb = ArraySize(bruto);
      ArrayResize(exatos, nb);
      for(int b = 0; b < nb; b++)
        {
         exatos[b] = bruto[b];
         StringToUpper(exatos[b]);
         StringTrimLeft(exatos[b]);
         StringTrimRight(exatos[b]);
        }
     }

   const int total = SymbolsTotal(false);

   string linhas[];
   int achados = 0;
   int negociaveis = 0;
   int cheios = 0;

   for(int i = 0; i < total; i++)
     {
      const string nome = SymbolName(i, false);
      string up = nome;
      StringToUpper(up);

      bool casa = false;
      const int ne = ArraySize(exatos);
      for(int e = 0; e < ne; e++)
         if(up == exatos[e])
           {
            casa = true;
            break;
           }

      if(!casa)
        {
         const int nf = ArraySize(filtros);
         for(int f = 0; f < nf; f++)
            if(StringFind(up, filtros[f]) >= 0)
              {
               casa = true;
               break;
              }
        }
      if(!casa)
         continue;

      // NAO chama SymbolSelect: o Market Watch tem limite de 5000 simbolos
      // e selecionar em massa (DIAG anterior) travava o terminal. Simbolos
      // fora do Market Watch voltam com cotacao 0 e servem so como indicio.
      const long   modo   = SymbolInfoInteger(nome, SYMBOL_TRADE_MODE);
      const long   emodo  = SymbolInfoInteger(nome, SYMBOL_TRADE_EXEMODE);
      const long   fill   = SymbolInfoInteger(nome, SYMBOL_FILLING_MODE);
      const double volmin = SymbolInfoDouble(nome, SYMBOL_VOLUME_MIN);
      const double vstep  = SymbolInfoDouble(nome, SYMBOL_VOLUME_STEP);
      const double ask    = SymbolInfoDouble(nome, SYMBOL_ASK);
      const long   spread = SymbolInfoInteger(nome, SYMBOL_SPREAD);
      const bool   tem_cotacao = (ask > 0.0);

      // OrderCheck consulta o servidor: devolve o motivo exato da recusa
      MqlTradeRequest req;
      MqlTradeCheckResult res;
      ZeroMemory(req);
      ZeroMemory(res);
      req.action    = TRADE_ACTION_DEAL;
      req.symbol    = nome;
      req.volume    = (volmin > 0.0 ? volmin : 0.01);
      req.type      = ORDER_TYPE_BUY;
      req.price     = ask;
      req.deviation = InpSlippage;
      req.magic     = g_magic;
      req.type_filling = ((fill & SYMBOL_FILLING_IOC) != 0) ? ORDER_FILLING_IOC
                        : (((fill & SYMBOL_FILLING_FOK) != 0) ? ORDER_FILLING_FOK
                                                             : ORDER_FILLING_RETURN);

      const bool check = OrderCheck(req, res);

      achados++;
      if((int)modo == SYMBOL_TRADE_MODE_FULL)
         cheios++;
      if(check)
         negociaveis++;

      const string linha = StringFormat(
         "{\"simbolo\":\"%s\",\"trade_mode\":\"%s\",\"exemode\":%d,\"filling\":\"%s\","
         "\"vol_min\":%.4f,\"vol_step\":%.4f,\"ask\":%.5f,\"spread\":%d,\"cotacao\":%s,"
         "\"ordercheck_ok\":%s,\"retcode\":%d,\"comentario\":\"%s\"}",
         nome, ModoTradeNome(modo), (int)emodo, FillingNome(fill),
         volmin, vstep, ask, (int)spread, (tem_cotacao ? "true" : "false"),
         (check ? "true" : "false"), (int)res.retcode, res.comment);
      const int n = ArraySize(linhas);
      ArrayResize(linhas, n + 1);
      linhas[n] = linha;
     }

   const string arquivo = "ponte_diag_" + SimboloArquivo() + ".json";
   const int h = FileOpen(arquivo, FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(h != INVALID_HANDLE)
     {
      FileWriteString(h, StringFormat("{\"total_simbolos\":%d,\"achados\":%d,\"negociaveis\":%d,"
                                      "\"trade_mode_full\":%d,\"conta_trade_allowed\":%d,"
                                      "\"ea_trade_allowed\":%d,\"simbolos\":[\n",
                                      total, achados, negociaveis, cheios,
                                      (int)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED),
                                      (int)MQLInfoInteger(MQL_TRADE_ALLOWED)));
      for(int i = 0; i < ArraySize(linhas); i++)
         FileWriteString(h, linhas[i] + (i + 1 < ArraySize(linhas) ? ",\n" : "\n"));
      FileWriteString(h, "]}\n");
      FileClose(h);
     }
   else
      PrintFormat("[ponte] DIAG: FileOpen(%s) falhou (erro=%d)", arquivo, GetLastError());

   PrintFormat("[ponte] DIAG: %d simbolos examinados, %d negociaveis, modo FULL=%d, arquivo=%s",
               achados, negociaveis, cheios, arquivo);
   EnviarLinha(StringFormat("{\"tipo\":\"diag\",\"achados\":%d,\"negociaveis\":%d,\"arquivo\":\"%s\"}\n",
                            achados, negociaveis, arquivo));
  }

//+------------------------------------------------------------------+
//| Interpreta uma linha de comando vinda do Python                  |
//+------------------------------------------------------------------+
void ProcessarComando(string linha)
  {
   StringTrimLeft(linha);
   StringTrimRight(linha);
   if(linha == "")
      return;

   // Dedup por ID unico (campo final "|ID:<id>")
   string partesTmp[];
   const int nTmp = StringSplit(linha, '|', partesTmp);
   string idCmd = "";
   string linhaExec = linha;
   if(nTmp > 1 && StringFind(partesTmp[nTmp-1], "ID:") == 0)
     {
      idCmd = StringSubstr(partesTmp[nTmp-1], 3);
      // remove o campo ID da linha antes de processar
      linhaExec = "";
      for(int i = 0; i < nTmp - 1; i++)
        {
         if(i > 0)
            linhaExec += "|";
         linhaExec += partesTmp[i];
        }
      // verifica se ja processado
      for(int i = 0; i < ArraySize(g_cmdsProcessados); i++)
        {
         if(g_cmdsProcessados[i] == idCmd)
           {
            // comando duplicado: ignora
            return;
           }
        }
      // registra o ID
      const int sz = ArraySize(g_cmdsProcessados);
      ArrayResize(g_cmdsProcessados, sz + 1);
      g_cmdsProcessados[sz] = idCmd;
     }

   // a partir daqui usa a linha sem o campo ID
   linha = linhaExec;

   g_comandos++;

   string partes[];
   const int n = StringSplit(linha, '|', partes);

   string acao = partes[0];
   StringToUpper(acao);

   if(acao == "ZERAR")
     {
      ZerarTudo();
      return;
     }

   if(acao == "GIRO_ZERAR")
     {
      ZerarGiro();
      return;
     }

   if(acao == "GIRO_MERCADO_COMPRA" || acao == "GIRO_MERCADO_VENDA")
     {
      const double lote_gm = (n > 1 && StringLen(partes[1]) > 0) ? StringToDouble(partes[1]) : InpLotePadrao;
      const double gain_gm = (n > 2) ? StringToDouble(partes[2]) : 0.0;
      AbrirGiroMercado(acao == "GIRO_MERCADO_COMPRA", lote_gm, gain_gm);
      return;
     }

   if(acao == "GIRO_FECHAR_LADO")
     {
      string lado_fl = (n > 1) ? partes[1] : "";
      StringToUpper(lado_fl);
      if(lado_fl == "COMPRA" || lado_fl == "VENDA")
         FecharGiroLado(lado_fl == "COMPRA");
      return;
     }

   if(acao == "GIRO_COMPRA" || acao == "GIRO_VENDA")
     {
      const double lote_giro = (n > 1 && StringLen(partes[1]) > 0) ? StringToDouble(partes[1]) : InpLotePadrao;
      const double preco_giro = (n > 2) ? StringToDouble(partes[2]) : 0.0;
      const double gain_giro = (n > 3) ? StringToDouble(partes[3]) : 0.0;
      const double stop_giro = (n > 4) ? StringToDouble(partes[4]) : 0.0;
      if(lote_giro <= 0.0 || preco_giro <= 0.0)
        {
         PrintFormat("[ponte] GIRO invalido em: %s", linha);
         return;
        }
      AbrirGiro(acao == "GIRO_COMPRA", lote_giro, preco_giro, gain_giro, stop_giro);
      return;
     }

   if(acao == "DIAG")
     {
      DiagSimbolos(n > 1 ? partes[1] : "");
      return;
     }

   if(acao == "MW")
     {
      LimparMarketWatch(n > 1 ? partes[1] : "");
      return;
     }

   if(acao != "COMPRA" && acao != "VENDA")
     {
      PrintFormat("[ponte] comando desconhecido: %s", linha);
      return;
     }

   const double lote = (n > 1 && StringLen(partes[1]) > 0) ? StringToDouble(partes[1]) : InpLotePadrao;
   const double stop = (n > 2) ? StringToDouble(partes[2]) : 0.0;
   const double gain = (n > 3) ? StringToDouble(partes[3]) : 0.0;

   if(lote <= 0.0)
     {
      PrintFormat("[ponte] lote invalido em: %s", linha);
      return;
     }

   AbrirPosicao(acao == "COMPRA", lote, stop, gain);
  }

//+------------------------------------------------------------------+
//| Le o que chegou do Python e separa por \n                        |
//+------------------------------------------------------------------+
void LerSocket()
  {
   if(g_socket == INVALID_HANDLE)
      return;

   uint disponivel = SocketIsReadable(g_socket);
   while(disponivel > 0)
     {
      uchar buf[];
      const int lidos = SocketRead(g_socket, buf, (uint)MathMin((int)disponivel, 8192), 10);
      if(lidos <= 0)
         break;

      g_rx += CharArrayToString(buf, 0, lidos, CP_UTF8);

      if(StringLen(g_rx) > 65536)        // protecao contra lixo sem \n
        {
         Print("[ponte] buffer de recepcao estourou, descartando");
         g_rx = "";
         break;
        }

      disponivel = SocketIsReadable(g_socket);
     }

   int pos = StringFind(g_rx, "\n");
   while(pos >= 0)
     {
      const string linha = StringSubstr(g_rx, 0, pos);
      g_rx = StringSubstr(g_rx, pos + 1);
      ProcessarComando(linha);
      pos = StringFind(g_rx, "\n");
     }
  }

//+------------------------------------------------------------------+
//| OnInit                                                           |
//+------------------------------------------------------------------+
int OnInit()
  {
   if(!AdquirirLockSimbolo())
     {
      PrintFormat("[ponte] DUPLICATA BLOQUEADA em %s (chart=%I64d): ja existe outra instancia ativa de PonteMacB3 neste ativo. Removendo duplicata.",
                  _Symbol, ChartID());
      return INIT_FAILED;
     }

   // Magic number unico por ativo: efetivo = base + hash do simbodo,
   // garantindo IDs diferentes mesmo com o mesmo InpMagic entre EAs.
   const ulong base = (InpMagic == 0) ? 20260101UL : InpMagic;
   ulong hash = 0;
   for(int i = 0; i < StringLen(_Symbol); i++)
      hash += (ulong)StringGetCharacter(_Symbol, i);
   g_magic = base + hash;
   g_magic_giro = g_magic + 500000UL;
   g_trade.SetExpertMagicNumber(g_magic);
   PrintFormat("[ponte] magic number efetivo para %s: %I64u (base=%I64u hash=%I64u) giro=%I64u", _Symbol, g_magic, base, hash, g_magic_giro);
   g_trade.SetDeviationInPoints(InpSlippage);
   g_trade.SetTypeFillingBySymbol(_Symbol);
   g_trade.SetMarginMode();

   if(InpAssinarBook)
     {
      if(MarketBookAdd(_Symbol))
         PrintFormat("[ponte] book assinado para %s", _Symbol);
      else
         PrintFormat("[ponte] MarketBookAdd falhou para %s (erro=%d) - rode em conta demo/real com book habilitado",
                     _Symbol, GetLastError());
     }

   if(!EventSetMillisecondTimer(InpTimerMs))
     {
      PrintFormat("[ponte] EventSetMillisecondTimer(%d) falhou (erro=%d)", InpTimerMs, GetLastError());
      if(InpAssinarBook)
         MarketBookRelease(_Symbol);
      LiberarLockSimbolo();
      return INIT_FAILED;
     }

   g_arquivo = InpModoArquivo;   // liga o fallback por arquivo desde o inicio
   PrintFormat("[ponte] %s init: host=%s:%u modo_arquivo=%s trade_terminal=%d trade_ea=%d dll_terminal=%d dll_ea=%d build=%d",
               _Symbol, InpHost, InpPort, (InpModoArquivo ? "on" : "off"),
               (int)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED),
               (int)MQLInfoInteger(MQL_TRADE_ALLOWED),
               (int)TerminalInfoInteger(TERMINAL_DLLS_ALLOWED),
               (int)MQLInfoInteger(MQL_DLLS_ALLOWED),
               (int)TerminalInfoInteger(TERMINAL_BUILD));

   Conectar();   // se o Python ainda nao subiu, o OnTimer tenta de novo
   return INIT_SUCCEEDED;
  }

//+------------------------------------------------------------------+
//| OnDeinit                                                         |
//+------------------------------------------------------------------+
void OnDeinit(const int reason)
  {
   EventKillTimer();

   if(g_possuiLock)
     {
      if(InpAssinarBook)
         MarketBookRelease(_Symbol);
      LiberarLockSimbolo();
     }

   if(g_socket != INVALID_HANDLE)
     {
      SocketClose(g_socket);
      g_socket = INVALID_HANDLE;
     }

   PrintFormat("[ponte] encerrado %s (chart=%I64d motivo=%d) - linhas enviadas=%I64d comandos recebidos=%I64d",
               _Symbol, ChartID(), reason, g_envios, g_comandos);
  }

//+------------------------------------------------------------------+
//| OnTick: preco/volume a cada tick                                 |
//+------------------------------------------------------------------+
void OnTick()
  {
   if(!g_possuiLock)
      return;
   if(g_socket == INVALID_HANDLE && !g_arquivo)
      return;

   // Classifica o agressor comparando o ultimo negocio com o topo do book
   // anterior: negociou no ask = comprador agrediu; no bid = vendedor.
   // Alguns simbolos (ex.: USTEC/USDBRL na MetaQuotes-Demo) nao publicam
   // SYMBOL_LAST (tick.last == 0): nesse caso usa a movimentacao do
   // bid/ask para inferir o lado agressor.
   int flags = FLAG_TICK;
   MqlTick tick;
   if(SymbolInfoTick(_Symbol, tick))
     {
      double lastPrice = tick.last;
      if(lastPrice <= 0.0)
         lastPrice = tick.bid;

      if(lastPrice > 0.0 && g_ultimoAsk > 0.0 && lastPrice >= g_ultimoAsk)
         flags |= FLAG_AGRESSAO_COMPRA;
      else
         if(lastPrice > 0.0 && g_ultimoBid > 0.0 && lastPrice <= g_ultimoBid)
            flags |= FLAG_AGRESSAO_VENDA;

      // Fallback para simbolos sem last negociado (USTEC/USDBRL): usa
      // movimento do mid price para inferir o agressor.
      if(!(flags & (FLAG_AGRESSAO_COMPRA | FLAG_AGRESSAO_VENDA)))
        {
         const double mid = (tick.bid + tick.ask) * 0.5;
         if(g_ultimoMid > 0.0)
           {
            if(mid > g_ultimoMid)
               flags |= FLAG_AGRESSAO_COMPRA;
            else
               if(mid < g_ultimoMid)
                  flags |= FLAG_AGRESSAO_VENDA;
           }
        }

      g_ultimoBid = tick.bid;
      g_ultimoAsk = tick.ask;
      const double midNow = (tick.bid + tick.ask) * 0.5;
      g_ultimoMid = midNow;
     }

   if(InpAssinarBook && g_bookBid <= 0.0 && g_bookAsk <= 0.0)
      AtualizarBook();

   if(!EnviarLinha(JsonSnapshot(flags)))
     {
      const uint agora = GetTickCount();
      if(agora - g_ultimoAvisoMove >= 10000)
        {
         g_ultimoAvisoMove = agora;
         PrintFormat("[ponte] falha ao enviar snapshot (erro=%d)", GetLastError());
        }
     }
  }

//+------------------------------------------------------------------+
//| OnBookEvent: book de ofertas                                     |
//+------------------------------------------------------------------+
void OnBookEvent(const string &symbol)
  {
   if(!g_possuiLock || symbol != _Symbol)
      return;

   AtualizarBook();

   if(g_socket != INVALID_HANDLE || g_arquivo)
      EnviarLinha(JsonSnapshot(FLAG_BOOK));
  }

//+------------------------------------------------------------------+
//| OnTimer: 10ms - le comandos e mantem a conexao viva               |
//+------------------------------------------------------------------+
void OnTimer()
  {
   if(!g_possuiLock)
      return;

   const uint agoraHb = GetTickCount();
   if(agoraHb - g_ultimoHbMs >= 500U)
     {
      g_ultimoHbMs = agoraHb;
      if(StringLen(g_hbNome) > 0)
         GlobalVariableSet(g_hbNome, (double)agoraHb);
     }

   // Canal de comandos por arquivo: independe do socket.
   LerArquivo();

   if(g_socket == INVALID_HANDLE || !SocketIsConnected(g_socket))
     {
      if(g_socket != INVALID_HANDLE)
        {
         Print("[ponte] conexao perdida");
         SocketClose(g_socket);
         g_socket = INVALID_HANDLE;
         g_rx = "";
        }

      g_arquivo = InpModoArquivo;   // mantem a telemetria fluindo pelo arquivo

      const uint agora = GetTickCount();
      if(agora - g_ultimaTentativa >= InpReconnectMs)
        {
         g_ultimaTentativa = agora;
         Conectar();
        }
      return;
     }

   LerSocket();
  }
//+------------------------------------------------------------------+
