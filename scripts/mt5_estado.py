import MetaTrader5 as mt5

if not mt5.initialize():
    print("initialize falhou:", mt5.last_error(), flush=True)
    raise SystemExit(1)
info = mt5.account_info()
print("conta", info.login if info else None, "moeda", info.currency if info else None, "saldo", info.balance if info else None, "equity", info.equity if info else None, flush=True)
for simbolo in ("USTEC", "US500", "USDJPY", "BTCUSD"):
    si = mt5.symbol_info(simbolo)
    if si:
        tv = mt5.symbol_info_tick(simbolo)
        print(
            simbolo,
            "contract_size", si.trade_contract_size,
            "tick_value", si.trade_tick_value,
            "tick_value_profit", si.trade_tick_value_profit,
            "tick_size", si.trade_tick_size,
            "point", si.point,
            "digits", si.digits,
            "bid", tv.bid if tv else None,
            "ask", tv.ask if tv else None,
            flush=True,
        )
pos = mt5.positions_get()
print("posicoes", len(pos) if pos else 0, flush=True)
for p in pos or []:
    print(
        p.symbol, p.type, "vol", p.volume, "open", p.price_open,
        "cur", p.price_current, "sl", p.sl, "tp", p.tp,
        "profit", p.profit, "swap", p.swap, "ticket", p.ticket, flush=True,
    )
mt5.shutdown()
