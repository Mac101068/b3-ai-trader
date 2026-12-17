//+------------------------------------------------------------------+
//|                                                  PonteMacB3.mq5 |\n//|                                     b3-ai-trader - Camada 1 / 7  |\n//|                                                                  |\n//|  ATENCAO: este EA foi reescrito para comunicacao PURAMENTE por    |\n//|  arquivos. Nao ha dependencia de DLL, sockets ou importacoes.     |\n//|  O intercambio com o Python (ponte_macos.py) ocorre via arquivos |\n//|  MQL5\\Files\\ponte_tele_<ativo>.json (MT5 -> Python) e          |\n//|  ponte_cmd_<ativo>.txt (Python -> MT5).                          |\n//|                                                                  |\n//|  Modo arquivo (InpModoArquivo=true por padrao) garante operacao   |\n//|  sem erros 4014 de autorizacao de DLL.                           |\n//+------------------------------------------------------------------+
#property copyright "b3-ai-trader"
#property version   "2.00"
#property description "Ponte por arquivos natives MT5 <-> Python (Windows/macOS). EA = cliente."

#include <Trade\Trade.mqh>

//--- flags enviadas no campo "flags" do JSON
#define FLAG_TICK   1   // atualizacao vinda de OnTick
#define FLAG_BOOK   2   // atualizacao vinda de OnBookEvent
#define FLAG_AGRESSAO_COMPRA 32  // tick negociado no ask (comprador agrediu)
#define FLAG_AGRESSAO_VENDA  64  // tick negociado no bid (vendedor agrediu)

//+------------------------------------------------------------------+
//| Entradas                                                         |
//+------------------------------------------------------------------+
input group "Execucao"
input ulong  InpMagic           = 0;             // Magic base (0 = 20260101); efetivo = base + hash do simbodo
input ulong  InpSlippage        = 20;            // Desvio maximo (pontos)
input double InpLotePadrao      = 1.0;           // Lote quando nao informado
input bool   InpStopGainPontos  = true;          // true = stop/gain em pontos; false = precos absolutos
input bool   InpModoArquivo     = true;          // true = comunicacao puramente por arquivos (sem socket/DLL)

input group "Seguranca"
input ulong  InpContaDemo       = 25408677;      // Conta demo autorizada para operar. Qualquer outra conta (incluindo real) bloqueia ordens.
input bool   InpBloquearReal    = true;          // true = recusa operar em conta real (ACCOUNT_TRADE_MODE_REAL)

//+------------------------------------------------------------------+
//| Estado global                                                      |
//+------------------------------------------------------------------+
CTrade   g_trade;
double   g_bookBid          = 0.0;
double   g_bookAsk          = 0.0;
double   g_ultimoBid        = 0.0;   // bid/ask do tick anterior (classifica agressor)
double   g_ultimoAsk        = 0.0;
double   g_ultimoMid        = 0.0;
ulong    g_magic            = 0;     // magic efetivo (unico por ativo)
ulong    g_magic_giro       = 0;     // magic do giro Renko (separado da entrada)
long     g_envios           = 0;
long     g_comandos         = 0;
bool     g_arquivo          = false;   // modo arquivo (ativo por padrao)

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
   double last = SymbolInfoDouble(_Symbol, SYMBOL_LAST);
   const double bid  = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   const double ask  = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   const long   vol  = (long)iVolume(_Symbol, PERIOD_CURRENT, 0);

   if(last <= 0.0)
      last = bid;                       // alguns simbolos nao publicam SYMBOL_LAST

   // Vela de 1 minuto real do MT5 (igual ao grafico do terminal).
   const datetime t0 = iTime(_Symbol, PERIOD_M1, 0);
   const double o0 = iOpen(_Symbol, PERIOD_M1, 0);
   const double h0 = iHigh(_Symbol, PERIOD_M1, 0);
   const double l0 = iLow(_Symbol, PERIOD_M1, 0);
   const double c0 = iClose(_Symbol, PERIOD_M1, 0);
   const datetime t1 = iTime(_Symbol, PERIOD_M1, 1);
   const double o1 = iOpen(_Symbol, PERIOD_M1, 1);
   const double h1 = iHigh(_Symbol, PERIOD_M1, 1);
   const double l1 = iLow(_Symbol, PERIOD_M1, 1);
   const double c1 = iClose(_Symbol, PERIOD_M1, 1);

   string s = "{";
   
   // Construtor JSON simples - evita StringFormat com quotes escapadas
   s += "\"ativo\":\"" + _Symbol + "\",";
   s += "\"ts\":" + IntegerToString((long)TimeCurrent()) + ",";
   s += "\"last\":" + Preco(last) + ",";
   s += "\"vol\":" + IntegerToString(vol) + ",";
   s += "\"flags\":" + IntegerToString(flags) + ",";
   s += "\"bid\":" + Preco(bid) + ",";
   s += "\"ask\":" + Preco(ask) + ",";
   s += "\"book_bid\":" + Preco(g_bookBid) + ",";
   s += "\"book_ask\":" + Preco(g_bookAsk) + ",";
   s += "\"point\":" + DoubleToString(_Point, 8) + ",";
   
   // bar1m
   s += "\"bar1m\":{";
   s += "\"t\":" + IntegerToString((long)t0) + ",";
   s += "\"o\":" + Preco(o0) + ",";
   s += "\"h\":" + Preco(h0) + ",";
   s += "\"l\":" + Preco(l0) + ",";
   s += "\"c\":" + Preco(c0);
   s += "},";
   
   // bar1m_prev
   s += "\"bar1m_prev\":{";
   s += "\"t\":" + IntegerToString((long)t1) + ",";
   s += "\"o\":" + Preco(o1) + ",";
   s += "\"h\":" + Preco(h1) + ",";
   s += "\"l\":" + Preco(l1) + ",";
   s += "\"c\":" + Preco(c1);
   s += "},";
   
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
//| Envia uma linha por arquivo (telemetria MT5 -> Python)           |
//+------------------------------------------------------------------+
bool EnviarArquivo(const string texto)
{
   const string nome = "ponte_tele_" + SimboloArquivo() + ".json";

   const int h = FileOpen(nome, FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE)
   {
      PrintFormat("[ponte] FileOpen(%s) falhou (erro=%d)", nome, GetLastError());
      return false;
   }
   FileWriteString(h, texto);
   FileClose(h);
   g_envios++;
   return true;
}

//+------------------------------------------------------------------+
//| Le comandos deixados pelo Python em ponte_cmd_<ativo>.txt        |
//+------------------------------------------------------------------+
void LerArquivo()
{
   const string nome = "ponte_cmd_" + SimboloArquivo() + ".txt";
   if(!FileIsExist(nome))
      return;

   const int h = FileOpen(nome, FILE_READ|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE)
      return;

   string conteudo = "";
   while(!FileIsEnding(h))
      conteudo += FileReadString(h) + "\n";
   FileClose(h);
   FileDelete(nome);

   int pos = StringFind(conteudo, "\n");
   while(pos >= 0)
   {
      string linha = StringSubstr(conteudo, 0, pos);
      conteudo = StringSubstr(conteudo, pos + 1);
      ProcessarComando(linha);
      pos = StringFind(conteudo, "\n");
   }
}

//+------------------------------------------------------------------+
//| Processa um comando vindo do Python (arquivo)                    |
//+------------------------------------------------------------------+
void ProcessarComando(string linha)
{
   StringTrimLeft(linha);
   StringTrimRight(linha);
   if(linha == "")
      return;

   g_comandos++;

   string partes[];
   const int n = StringSplit(linha, '|', partes);
   if(n <= 0)
      return;

   string acao = partes[0];
   StringTrimLeft(acao);
   StringTrimRight(acao);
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

   if(acao == "GIRO_COMPRA" || acao == "GIRO_VENDA")
   {
      double lote_giro = (n > 1 && StringLen(partes[1]) > 0) ? StringToDouble(partes[1]) : InpLotePadrao;
      double preco_giro = (n > 2) ? StringToDouble(partes[2]) : 0.0;
      double gain_giro  = (n > 3) ? StringToDouble(partes[3]) : 0.0;
      double stop_giro  = (n > 4) ? StringToDouble(partes[4]) : 0.0;

      if(lote_giro <= 0.0 || preco_giro <= 0.0)
      {
         PrintFormat("[ponte] GIRO invalido em: %s", linha);
         return;
      }

      if(acao == "GIRO_COMPRA")
         AbrirGiro(true, lote_giro, preco_giro, gain_giro, stop_giro);
      else
         AbrirGiro(false, lote_giro, preco_giro, gain_giro, stop_giro);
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

   double lote = (n > 1 && StringLen(partes[1]) > 0) ? StringToDouble(partes[1]) : InpLotePadrao;
   double stop = (n > 2) ? StringToDouble(partes[2]) : 0.0;
   double gain = (n > 3) ? StringToDouble(partes[3]) : 0.0;

   if(lote <= 0.0)
   {
      PrintFormat("[ponte] lote invalido em: %s", linha);
      return;
   }

   AbrirPosicao(acao == "COMPRA", lote, stop, gain);
}

//+------------------------------------------------------------------+
//| Verifica conta segura (demo/real)                                |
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

   if(InpContaDemo > 0 && (ulong)login != InpContaDemo)
   {
      PrintFormat("[ponte] BLOQUEIO: conta %I64d nao autorizada (esperada %I64u) - ordem recusada", login, InpContaDemo);
      return false;
   }

   return true;
}

//+------------------------------------------------------------------+
//| Executa COMPRA / VENDA                                           |
//+------------------------------------------------------------------+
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

   if(sl > 0.0)
      sl = NormalizeDouble(sl, (int)_Digits);
   if(tp > 0.0)
      tp = NormalizeDouble(tp, (int)_Digits);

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

   // Retorna status para o Python via arquivo
   string status_lado = ok ? "true" : "false";
   string status_retcode = IntToStr(g_trade.ResultRetcode());
   string status_ticket = IntToStr(g_trade.ResultOrder());
   
   string status_msg = "{";
   status_msg += "\"tipo\":\"execucao\",";
   status_msg += "\"comando\":\"" + lado + "\",";
   status_msg += "\"lotes\":" + DoubleToString(lote, 2) + ",";
   status_msg += "\"ok\":" + status_lado + ",";
   status_msg += "\"retcode\":" + status_retcode + ",";
   status_msg += "\"ticket\":" + status_ticket;
   status_msg += "}\n";
   
   EnviarArquivo(status_msg);
   return ok;
}

//+------------------------------------------------------------------+
//| Giro Renko: cria ordem limitada (BUY_LIMIT / SELL_LIMIT) com     |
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
      PrintFormat("[ponte] GIRO %s %.2f limite=%s falhou: retcode=%d (%s)", lado, lote, Preco(preco), (int)res.retcode, res.comment);
   else
      PrintFormat("[ponte] GIRO %s %.2f limite=%s sl=%s tp=%s ticket=%I64u", lado, lote, Preco(preco), Preco(sl), Preco(tp), res.order);

   // Retorna status para o Python via arquivo
   string giro_ok = ((ok && (res.retcode == TRADE_RETCODE_DONE || res.retcode == TRADE_RETCODE_PLACED)) ? "true" : "false");
   string giro_retcode = IntToStr((int)res.retcode);
   string giro_ticket = IntToStr(res.order);

   string giro_msg = "{";
   giro_msg += "\"tipo\":\"execucao\",";
   giro_msg += "\"comando\":\"GIRO_" + lado + "\",";
   giro_msg += "\"lotes\":" + DoubleToString(lote, 2) + ",";
   giro_msg += "\"ok\":" + giro_ok + ",";
   giro_msg += "\"retcode\":" + giro_retcode + ",";
   giro_msg += "\"ticket\":" + giro_ticket;
   giro_msg += "}\n";

   EnviarArquivo(giro_msg);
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

   for(int i = OrdersTotal() - 1; i >= 0; i--)
   {
      const ulong ticket = OrderGetTicket(i);
      if(ticket == 0) continue;
      if(OrderGetString(ORDER_SYMBOL) != _Symbol) continue;
      if((ulong)OrderGetInteger(ORDER_MAGIC) != g_magic_giro) continue;
      if(g_trade.OrderDelete(ticket)) canceladas++;
      else PrintFormat("[ponte] GIRO ZERAR: falha ao cancelar %I64u (retcode=%d)", ticket, g_trade.ResultRetcode());
   }

   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      const ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if((ulong)PositionGetInteger(POSITION_MAGIC) != g_magic_giro) continue;
      if(g_trade.PositionClose(ticket)) fechadas++;
      else PrintFormat("[ponte] GIRO ZERAR: falha ao fechar %I64u (retcode=%d)", ticket, g_trade.ResultRetcode());
   }

   PrintFormat("[ponte] GIRO ZERAR executado: %d pendente(s) cancelada(s), %d posicao(oes) fechada(s)", canceladas, fechadas);
   string diag_msg = "{";
   diag_msg += "\"tipo\":\"execucao\",";
   diag_msg += "\"comando\":\"GIRO_ZERAR\",";
   diag_msg += "\"ok\":true,";
   diag_msg += "\"canceladas\":" + IntToStr(canceladas) + ",";
   diag_msg += "\"fechadas\":" + IntToStr(fechadas);
   diag_msg += "}\n";
   EnviarArquivo(diag_msg);
   return fechadas + canceladas;
}

//+------------------------------------------------------------------+
//| Zera todas as posicoes do simbolo com o magic do EA              |
//+------------------------------------------------------------------+
int ZerarTudo()
{
   if(!ContaSegura())
      return 0;

   int fechadas = 0;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      const ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;

      const ulong posMagic = (ulong)PositionGetInteger(POSITION_MAGIC);
      if(posMagic != g_magic && posMagic != InpMagic && posMagic != 20260101UL) continue;

      if(g_trade.PositionClose(ticket)) fechadas++;
      else PrintFormat("[ponte] ZERAR: falha ao fechar %I64u (retcode=%d)", ticket, g_trade.ResultRetcode());
   }

   PrintFormat("[ponte] ZERAR executado: %d posicao(oes) fechada(s)", fechadas);
   string diag_msg = "{";
   diag_msg += "\"tipo\":\"execucao\",";
   diag_msg += "\"comando\":\"ZERAR\",";
   diag_msg += "\"ok\":true,";
   diag_msg += "\"fechadas\":" + IntToStr(fechadas);
   diag_msg += "}\n";
   EnviarArquivo(diag_msg);
   return fechadas;
}

//+------------------------------------------------------------------+
//| MW: reduz o Market Watch a uma lista branca (evita o limite de   |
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
      if(manter_este) continue;

      if(SymbolSelect(nome, false)) removidos++;
   }

   PrintFormat("[ponte] MW limpo: %d simbolos removidos, restam %d selecionados", removidos, SymbolsTotal(true));
   string mw_msg = "{";
   mw_msg += "\"tipo\":\"mw\",";
   mw_msg += "\"removidos\":" + IntToStr(removidos) + ",";
   mw_msg += "\"restantes\":" + IntToStr(SymbolsTotal(true));
   mw_msg += "}\n";
   EnviarArquivo(mw_msg);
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
   if((modo & SYMBOL_FILLING_IOC) != 0) return "IOC";
   if((modo & SYMBOL_FILLING_FOK) != 0) return "FOK";
   return "RETURN";
}

void DiagSimbolos(const string extras)
{
   string filtros[] = {"NAS", "NDX", "US100", "USTEC", "NQ", "QQQ", "INDZ",
                       "US500", "US30", "SPX", "DJ", "GER", "BTC", "USDBRL"};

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
      if(!casa) continue;

      const long modo   = SymbolInfoInteger(nome, SYMBOL_TRADE_MODE);
      const long emodo  = SymbolInfoInteger(nome, SYMBOL_TRADE_EXEMODE);
      const long fill   = SymbolInfoInteger(nome, SYMBOL_FILLING_MODE);
      const double volmin = SymbolInfoDouble(nome, SYMBOL_VOLUME_MIN);
      const double vstep  = SymbolInfoDouble(nome, SYMBOL_VOLUME_STEP);
      const double ask    = SymbolInfoDouble(nome, SYMBOL_ASK);
      const long spread = SymbolInfoInteger(nome, SYMBOL_SPREAD);
      const bool tem_cotacao = (ask > 0.0);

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
      if((int)modo == SYMBOL_TRADE_MODE_FULL) cheios++;
      if(check) negociaveis++;

      string linha = "{\"simbolo\":\"" + nome + "\",\"trade_mode\":\"" + ModoTradeNome(modo) + "\",\"exemode\":" + IntToStr((int)emodo) + ",\"filling\":\"" + FillingNome(fill) + "\",\"vol_min\":" + DoubleToString(volmin, 4) + ",\"vol_step\":" + DoubleToString(vstep, 4) + ",\"ask\":" + DoubleToString(ask, 5) + ",\"spread\":" + IntToStr((int)spread) + ",\"cotacao\":" + (tem_cotacao ? "true" : "false") + ",\"ordercheck_ok\":" + (check ? "true" : "false") + ",\"retcode\":" + IntToStr((int)res.retcode) + ",\"comentario\":\"" + res.comment + "\"}";
      const int n = ArraySize(linhas);
      ArrayResize(linhas, n + 1);
      linhas[n] = linha;
   }

   const string arquivo = "ponte_diag_" + SimboloArquivo() + ".json";
   const int h = FileOpen(arquivo, FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(h != INVALID_HANDLE)
   {
      string header = "{\"total_simbolos\":" + IntToStr(total) + ",\"achados\":" + IntToStr(achados) + ",\"negociaveis\":" + IntToStr(negociaveis) + ",\"trade_mode_full\":" + IntToStr(cheios) + ",\"ea_trade_allowed\":" + IntToStr((int)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED)) + ",\"mql_trade_allowed\":" + IntToStr((int)MQLInfoInteger(MQL_TRADE_ALLOWED)) + ",\"simbolos\":[";
      FileWriteString(h, header);
      for(int i = 0; i < ArraySize(linhas); i++)
         FileWriteString(h, linhas[i] + (i + 1 < ArraySize(linhas) ? ",\n" : "\n"));
      FileWriteString(h, "]\n}");
      FileClose(h);
   }
   else
      PrintFormat("[ponte] DIAG: FileOpen(%s) falhou (erro=%d)", arquivo, GetLastError());

   PrintFormat("[ponte] DIAG: %d simbolos examinados, %d negociaveis, modo FULL=%d, arquivo=%s", achados, negociaveis, cheios, arquivo);
   string diag_ret = "{";
   diag_ret += "\"tipo\":\"diag\",";
   diag_ret += "\"achados\":" + IntToStr(achados) + ",";
   diag_ret += "\"negociaveis\":" + IntToStr(negociaveis) + ",";
   diag_ret += "\"arquivo\":\"" + arquivo + "\"}";
   EnviarArquivo(diag_ret + "\n");
}

//+------------------------------------------------------------------+
//| Interpreta uma linha de comando vinda do Python                  |
//+------------------------------------------------------------------+
// (ja definido acima em ProcessarComando)

//+------------------------------------------------------------------+
//| Le o que chegou do Python e separa por \\n                        |
//+------------------------------------------------------------------+
// (ja definido acima em LerArquivo)

//+------------------------------------------------------------------+
//| OnInit                                                           |
//+------------------------------------------------------------------+
int OnInit()
{
   // Magic number unico por ativo: efetivo = base + hash do simbodo,
   // garantindo IDs diferentes mesmo com o mesmo InpMagic entre EAs.
   const ulong base = (InpMagic == 0) ? 20260101UL : InpMagic;
   ulong hash = 0;
   for(int i = 0; i < StringLen(_Symbol); i++)
      hash += (ulong)StringGetCharacter(_Symbol, i);
   g_magic = base + hash;
   g_magic_giro = g_magic + 500000UL;
   g_trade.SetExpertMagicNumber(g_magic);
   g_trade.SetDeviationInPoints(InpSlippage);
   g_trade.SetTypeFillingBySymbol(_Symbol);
   g_trade.SetMarginMode();

   if(InpAssinarBook)
   {
      if(MarketBookAdd(_Symbol))
         PrintFormat("[ponte] book assinado para %s", _Symbol);
      else
         PrintFormat("[ponte] MarketBookAdd falhou para %s (erro=%d) - rode em conta demo/real com book habilitado", _Symbol, GetLastError());
   }

   if(!EventSetMillisecondTimer(InpTimerMs))
   {
      PrintFormat("[ponte] EventSetMillisecondTimer(%d) falhou (erro=%d)", InpTimerMs, GetLastError());
      return INIT_FAILED;
   }

   g_arquivo = InpModoArquivo;   // modo arquivo (ativo por padrao)
   PrintFormat("[ponte] %s init: modo_arquivo=%s timer=%dms build=%d", _Symbol, (InpModoArquivo ? "on" : "off"), InpTimerMs, (int)TerminalInfoInteger(TERMINAL_BUILD));

   // Nao ha mais conexao socket: o OnTimer apenas le arquivos se g_arquivo=true
   return INIT_SUCCEEDED;
}

//+------------------------------------------------------------------+
//| OnDeinit                                                         |
//+------------------------------------------------------------------+
void OnDeinit(const int reason)
{
   EventKillTimer();

   if(InpAssinarBook)
      MarketBookRelease(_Symbol);

   PrintFormat("[ponte] encerrado (motivo=%d) - linhas enviadas=%I64d comandos recebidos=%I64d", reason, g_envios, g_comandos);
}

//+------------------------------------------------------------------+
//| OnTick: preco/volume a cada tick                                 |
//+------------------------------------------------------------------+
void OnTick()
{
   // Modo arquivo: apenas le comandos deixados pelo Python
   if(g_arquivo)
      LerArquivo();

   // Envia snapshot de telemetria para o arquivo (Python -> Redis via ponte_macos.py)
   if(!EnviarArquivo(JsonSnapshot(FLAG_TICK)))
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
   if(symbol != _Symbol) return;

   AtualizarBook();
   // Envia snapshot de book via arquivo (nao usa socket)
   EnviarArquivo(JsonSnapshot(FLAG_BOOK));
}

//+------------------------------------------------------------------+
//| OnTimer: 10ms - le comandos de arquivo e mantem estado           |
//+------------------------------------------------------------------+
void OnTimer()
{
   // Canal de comandos por arquivo: independe de socket.
   if(g_arquivo)
      LerArquivo();

   // Em modo arquivo, nao ha conexao socket para verificar/manter
   // O Python (ponte_macos.py) responsabil-se pela comunicacao Redis
}
#pragma optimize("arch",port)
//+------------------------------------------------------------------+