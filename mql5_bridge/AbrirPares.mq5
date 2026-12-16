//+------------------------------------------------------------------+
//| AbrirPares.mq5 - abre um grafico M1 por par e aplica o template  |
//| PonteMacB3.tpl, que ja carrega o EA PonteMacB3.                  |
//| Rode uma vez pelo Navigator > Scripts > AbrirPares.              |
//| Funciona igual no Windows nativo e no macOS/Wine: os caminhos     |
//| MQL5\Profiles\Templates e MQL5\Experts sao relativos a pasta de   |
//| dados do terminal.                                                |
//+------------------------------------------------------------------+
#property script_show_inputs
#property strict

input string InpPares    = "USDJPY,AUDJPY,CADJPY,USDBRL";  // pares separados por virgula
input string InpTemplate = "PonteMacB3.tpl";               // template em MQL5\Profiles\Templates

//+------------------------------------------------------------------+
ulong LocalizarGrafico(const string simbolo)
  {
   for(ulong id = ChartFirst(); id != 0 && id != INVALID_HANDLE; id = ChartNext(id))
      if(ChartSymbol(id) == simbolo)
         return id;
   return 0;
  }

//+------------------------------------------------------------------+
void OnStart()
  {
   string lista[];
   const int total = StringSplit(InpPares, ',', lista);

   for(int i = 0; i < total; i++)
     {
      string par = lista[i];
      StringTrimLeft(par);
      StringTrimRight(par);
      StringToUpper(par);
      if(par == "")
         continue;

      if(!SymbolSelect(par, true))
        {
         PrintFormat("AbrirPares: %s nao existe ou nao pode ser selecionado", par);
         continue;
        }

      ulong id = LocalizarGrafico(par);
      if(id == 0)
         id = ChartOpen(par, PERIOD_M1);
      if(id == 0)
        {
         PrintFormat("AbrirPares: falha ao abrir %s (erro %d)", par, GetLastError());
         continue;
        }

      ChartSetSymbolPeriod(id, par, PERIOD_M1);
      if(!ChartApplyTemplate(id, InpTemplate))
         PrintFormat("AbrirPares: template %s falhou em %s (erro %d)",
                     InpTemplate, par, GetLastError());
      ChartSetSymbolPeriod(id, par, PERIOD_M1);
      ChartRedraw(id);
      PrintFormat("AbrirPares: grafico %s pronto (id=%I64u)", par, id);
     }

   PrintFormat("AbrirPares: %d pares processados", total);
  }
//+------------------------------------------------------------------+
