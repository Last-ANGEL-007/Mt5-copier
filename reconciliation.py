"""
reconciliation.py — Position Reconciliation Engine
يزامن الصفقات بين MT5 والـ local state عند startup
"""
import logging
log = logging.getLogger("reconciliation")


async def reconcile_positions(local_state: dict, mt5_module, position_filter=None) -> dict:
    """
    يرجع local_state المحدث بعد المزامنة
    - يضيف orphan positions (موجودة في MT5 لكن مش في local)
    - يشيل closed positions (موجودة في local لكن مش في MT5)
    """
    positions = mt5_module.positions_get() or []
    if position_filter is not None:
        positions = [p for p in positions if position_filter(p)]
    current   = {p.ticket: p for p in positions}

    # Recover orphans
    for ticket, pos in current.items():
        if ticket not in local_state:
            log.warning(f"↺ Recovered orphan #{ticket} | "
                        f"{'BUY' if pos.type==0 else 'SELL'} "
                        f"{pos.symbol} @ {pos.price_open}")
            local_state[ticket] = {
                "ticket": ticket,
                "symbol": pos.symbol,
                "action": "BUY" if pos.type == 0 else "SELL",
                "entry":  pos.price_open,
                "sl":     pos.sl,
                "tp":     pos.tp,
            }

    # Remove closed
    closed = set(local_state.keys()) - set(current.keys())
    for ticket in closed:
        log.info(f"🔒 Position closed (reconciled): #{ticket}")
        local_state.pop(ticket, None)

    if positions or closed:
        log.info(f"✅ Reconciliation: {len(positions)} open | "
                 f"{len(closed)} closed | state synced")

    return local_state
