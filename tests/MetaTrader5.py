# -*- coding: utf-8 -*-
"""Mock MetaTrader5 — for testing core_bot on Linux (no real terminal)."""
from types import SimpleNamespace

# ── Constants ────────────────────────────────────────────────────────────
TIMEFRAME_M15 = 15
ORDER_TYPE_BUY = 0
ORDER_TYPE_SELL = 1
ORDER_TYPE_BUY_LIMIT = 2
ORDER_TYPE_SELL_LIMIT = 3
ORDER_TYPE_BUY_STOP = 4
ORDER_TYPE_SELL_STOP = 5
TRADE_ACTION_DEAL = 1
TRADE_ACTION_PENDING = 5
TRADE_ACTION_SLTP = 6
TRADE_ACTION_REMOVE = 8
ORDER_TIME_GTC = 0
ORDER_FILLING_FOK = 0
ORDER_FILLING_IOC = 1
ORDER_FILLING_RETURN = 2
TRADE_RETCODE_DONE = 10009
TRADE_RETCODE_REQUOTE = 10004
TRADE_RETCODE_PRICE_CHANGED = 10020
TRADE_RETCODE_PRICE_OFF = 10021
TRADE_RETCODE_INVALID_STOPS = 10016
TRADE_RETCODE_MARKET_CLOSED = 10018
TRADE_RETCODE_TRADE_DISABLED = 10027
TRADE_RETCODE_NO_MONEY = 10019
TRADE_RETCODE_LIMIT_VOLUME = 10024
TRADE_RETCODE_NO_CHANGES = 10025

# ── Test state (mutable from tests) ──────────────────────────────────────
STATE = {
    "price": 4550.0,
    "positions": [],
    "orders": [],
    "deals": [],
    "account": SimpleNamespace(login=1, balance=100.0, equity=100.0),
    "order_log": [],          # every order_send request lands here
    "order_retcode": TRADE_RETCODE_DONE,
    "server_offset": 0,
    "auto_add_position": False,
}

def _sym_info(name):
    return SimpleNamespace(
        name=name, point=0.01, digits=2,
        trade_tick_size=0.01, trade_tick_value=0.01,  # 0.01$ per tick for 1 lot? keep simple
        volume_min=0.01, volume_step=0.01, volume_max=100.0,
        trade_stops_level=0, visible=True, bid=STATE["price"], ask=STATE["price"]+0.2,
    )

# XAU realistic: tick_value=1$ per 0.01 lot per... use per-1-lot: 1$ per 0.01 move => tv=1.0, ts=0.01
def symbol_info(symbol):
    if symbol and ("XAU" in symbol.upper() or "GOLD" in symbol.upper()):
        s = _sym_info(symbol)
        s.trade_tick_value = 1.0   # $1 per 0.01 move per 1.0 lot
        s.trade_tick_size = 0.01
        return s
    if symbol in ("BTCUSD", "EURUSD"):
        return _sym_info(symbol)
    return None

def symbol_info_tick(symbol):
    if symbol_info(symbol) is None:
        return None
    import time as _t
    p = STATE["price"]
    srv = _t.time() + STATE.get("server_offset", 0)
    return SimpleNamespace(bid=p, ask=round(p + 0.2, 2), last=p, time=int(srv))

def symbol_select(symbol, enable=True): return True
def initialize(**kw): return True
def shutdown(): return True
def terminal_info(): return SimpleNamespace(trade_allowed=True)
def account_info(): return STATE["account"]
def positions_get(symbol=None, ticket=None):
    pos = STATE["positions"]
    if symbol: pos = [p for p in pos if p.symbol == symbol]
    if ticket: pos = [p for p in pos if p.ticket == ticket]
    return tuple(pos)
def orders_get(symbol=None):
    o = STATE["orders"]
    if symbol: o = [x for x in o if x.symbol == symbol]
    return tuple(o)
def history_deals_get(*a, **kw): return tuple(STATE["deals"])
def copy_rates_from_pos(symbol, tf, start, count):
    base = STATE["price"]
    return [{"high": base+2, "low": base-2, "close": base} for _ in range(count)]
def order_calc_profit(order_type, symbol, lot, p1, p2):
    info = symbol_info(symbol)
    if not info: return None
    diff = (p2 - p1) if order_type == ORDER_TYPE_BUY else (p1 - p2)
    return diff / info.trade_tick_size * info.trade_tick_value * lot
def order_send(req):
    STATE["order_log"].append(dict(req))
    # محاكاة SLTP: عدّل المركز المطابق
    if req.get("action") == TRADE_ACTION_SLTP:
        for p in STATE["positions"]:
            if p.ticket == req.get("position"):
                if req.get("sl") is not None: p.sl = req["sl"]
                if req.get("tp") is not None: p.tp = req["tp"]
    # محاكاة DEAL: أضف position جديد (زي البروكر الحقيقي) لو مفعّل
    # محاكاة إغلاق: DEAL على position موجود (req["position"]) → شيل المركز
    if req.get("action") == TRADE_ACTION_DEAL and req.get("position"):
        STATE["positions"] = [p for p in STATE["positions"]
                              if p.ticket != req.get("position")]
    if req.get("action") == TRADE_ACTION_DEAL and STATE.get("auto_add_position"):
        STATE["positions"].append(SimpleNamespace(
            ticket=999111, symbol=req["symbol"], type=req.get("type",0),
            price_open=req.get("price",STATE["price"]), sl=req.get("sl",0.0),
            tp=req.get("tp",0.0), volume=req.get("volume",0.01), profit=0.0,
            comment=req.get("comment","mock"), magic=req.get("magic",0), time=0))
    return SimpleNamespace(retcode=STATE["order_retcode"], order=999111,
                           deal=999112, comment="mock")
def last_error(): return (0, "mock")
