from __future__ import annotations

import json
import math
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

_LOCK = threading.RLock()
_AUDIT_FILE = Path('trade_audit_state.json')
_CACHE: dict[tuple[str, int], tuple[float, tuple[bool, str]]] = {}


def configure_audit_file(bot_tag: str):
    """FIX (تدقيق 20/7): ملف تدقيق لكل بوت بدل ملف واحد مشترك.

    الملف المشترك بين 7 عمليات كان يسبب:
      1) سباق read-modify-write (الـ RLock يحمي داخل العملية الواحدة فقط)
      2) تصادم مفاتيح التذاكر — أرقام التذاكر per-broker فممكن بروكرين
         يستخدما نفس الرقم وclose_trade_audit تحذف صف بوت آخر.
    يُستدعى من run_bot() فور معرفة BOT_TAG.
    """
    global _AUDIT_FILE
    _AUDIT_FILE = Path(f'trade_audit_state_{_safe_tag(bot_tag)}.json')

# Channel guard v2 defaults (overridable from .env / Windows environment)
EVAL_DAYS = int(os.getenv('CHANNEL_GUARD_DAYS', '7'))
MAX_RECENT_TRADES = int(os.getenv('CHANNEL_GUARD_MAX_TRADES', '30'))
MIN_DECISIVE_TRADES = int(os.getenv('CHANNEL_GUARD_MIN_DECISIVE', '10'))
STAT_MIN_DECISIVE_TRADES = int(os.getenv('CHANNEL_GUARD_STAT_MIN_DECISIVE', '20'))
STAT_MAX_PROFIT_FACTOR = float(os.getenv('CHANNEL_GUARD_BAD_PF', '0.80'))
MAX_CURRENT_LOSS_STREAK = int(os.getenv('CHANNEL_GUARD_LOSS_STREAK', '4'))
BE_TOLERANCE_USD = abs(float(os.getenv('CHANNEL_GUARD_BE_TOLERANCE', '0.10')))
PAUSE_HOURS = int(os.getenv('CHANNEL_GUARD_PAUSE_HOURS', '24'))
CACHE_SECONDS = int(os.getenv('CHANNEL_GUARD_CACHE_SECONDS', '60'))
RECOVERY_MIN_DECISIVE = int(os.getenv('CHANNEL_GUARD_RECOVERY_MIN_DECISIVE', '12'))
RECOVERY_MIN_LOSSES = int(os.getenv('CHANNEL_GUARD_RECOVERY_MIN_LOSSES', '6'))
RECOVERY_BAD_RATE = float(os.getenv('CHANNEL_GUARD_RECOVERY_BAD_RATE', '25'))
RECOVERY_BAD_PF = float(os.getenv('CHANNEL_GUARD_RECOVERY_BAD_PF', '0.65'))
RECOVERY_MIN_DEFICIT = float(os.getenv('CHANNEL_GUARD_RECOVERY_MIN_DEFICIT', '5.0'))


def _safe_tag(bot_tag: str) -> str:
    return ''.join(c if c.isalnum() or c in ('-', '_') else '_' for c in str(bot_tag).upper())


def _pause_file(bot_tag: str) -> Path:
    # One pause file per Python process/broker avoids concurrent writes by the 7 bots.
    return Path(f'channel_pauses_{_safe_tag(bot_tag)}.json')


def _read_json(path: Path, default: Any):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        pass
    return default


def _write_json(path: Path, data: Any):
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def _classify_pnl(pnl: float, tolerance: float) -> str:
    if pnl > tolerance:
        return 'WIN'
    if pnl < -tolerance:
        return 'LOSS'
    return 'BE'


def _current_loss_streak(classified_rows: list[tuple[float, float, str]]) -> int:
    """Count only the current tail of real losses; WIN or BE breaks the streak."""
    streak = 0
    for _, _, outcome in reversed(classified_rows):
        if outcome == 'LOSS':
            streak += 1
        else:
            break
    return streak


def _recovery_stats(classified_rows: list[tuple[float, float, str]]) -> dict[str, float]:
    deficit = 0.0
    cycles = 0
    recovered = 0
    in_cycle = False
    for _, pnl, outcome in classified_rows:
        if outcome == 'LOSS':
            if not in_cycle:
                cycles += 1
                in_cycle = True
            deficit += abs(float(pnl))
        elif outcome == 'WIN' and in_cycle:
            deficit -= max(0.0, float(pnl))
            if deficit <= BE_TOLERANCE_USD:
                recovered += 1
                deficit = 0.0
                in_cycle = False
    rate = (100.0 * recovered / cycles) if cycles else 100.0
    return {'cycles': cycles, 'recovered': recovered, 'recovery_rate': rate,
            'unrecovered_deficit': max(0.0, deficit)}


def _rating(*, decisive: int, net: float, pf: float, win_rate: float, recovery_rate: float, streak: int) -> str:
    if decisive < 6:
        return 'UNRATED'
    score = 0
    score += 2 if net > 0 else -2
    score += 2 if (math.isinf(pf) or pf >= 1.20) else (1 if pf >= 1.0 else (-1 if pf >= 0.80 else -2))
    score += 1 if win_rate >= 55 else (-1 if win_rate < 40 else 0)
    score += 1 if recovery_rate >= 60 else (-1 if recovery_rate < 30 else 0)
    score -= 2 if streak >= 4 else (1 if streak == 0 else 0)
    if score >= 5: return 'A'
    if score >= 2: return 'B'
    if score >= 0: return 'C'
    if score >= -3: return 'D'
    return 'E'


def _write_channel_report(bot_tag: str, chat_id: int, channel_name: str, payload: dict[str, Any]):
    path = Path(f'channel_performance_{_safe_tag(bot_tag)}.json')
    with _LOCK:
        data = _read_json(path, {})
        data[str(int(chat_id))] = {'channel': channel_name, 'channel_id': int(chat_id),
                                  'updated_at': datetime.now().isoformat(timespec='seconds'), **payload}
        _write_json(path, data)


def _format_stats(*, n: int, decisive: int, wins: int, losses: int, bes: int,
                  net: float, pf: float, win_rate: float, streak: int,
                  days: int, max_trades: int) -> str:
    pf_text = '∞' if math.isinf(pf) else f'{pf:.2f}'
    return (
        f'window={days}d/last{max_trades} | n={n} decisive={decisive} '
        f'W={wins} BE={bes} L={losses} | Net={net:+.2f} PF={pf_text} '
        f'WR={win_rate:.1f}% CurrentLossStreak={streak}'
    )


def evaluate_channel(mt5, bot_tag: str, chat_id: int, channel_name: str, comment: str,
                     min_trades: int = MIN_DECISIVE_TRADES,
                     min_win_rate: float | None = None,  # informational only; retained for compatibility
                     min_profit_factor: float = STAT_MAX_PROFIT_FACTOR,
                     pause_hours: int = PAUSE_HOURS,
                     max_consecutive_losses: int = MAX_CURRENT_LOSS_STREAK,
                     logger=None,
                     evaluation_days: int = EVAL_DAYS,
                     max_recent_trades: int = MAX_RECENT_TRADES,
                     stat_min_trades: int = STAT_MIN_DECISIVE_TRADES,
                     be_tolerance: float = BE_TOLERANCE_USD):
    """
    Improved performance gate:
      • Reviews the last N days, capped to the most recent M closed trades.
      • BE (within ±tolerance) is neutral and breaks a loss streak.
      • Immediate pause only on CURRENT consecutive losses >= threshold.
      • Statistical pause requires BOTH Net < 0 AND PF < threshold,
        and only after stat_min_trades decisive (WIN/LOSS) trades.
      • Win rate is informational and never pauses a channel by itself.
    """
    key = (_safe_tag(bot_tag), int(chat_id))
    now = time.time()
    cached = _CACHE.get(key)
    if cached and now - cached[0] < CACHE_SECONDS:
        return cached[1]

    pause_path = _pause_file(bot_tag)
    with _LOCK:
        pauses = _read_json(pause_path, {})
        pkey = str(int(chat_id))
        p = pauses.get(pkey)
        if p and float(p.get('until', 0)) > now:
            until = datetime.fromtimestamp(float(p['until'])).isoformat(timespec='seconds')
            reason = p.get('reason', 'performance rule')
            result = (False, f'paused_until={until} | {reason}')
            _CACHE[key] = (now, result)
            return result
        if p:
            pauses.pop(pkey, None)
            _write_json(pause_path, pauses)

    start = datetime.now() - timedelta(days=max(1, int(evaluation_days)))
    end = datetime.now() + timedelta(minutes=1)
    deals = mt5.history_deals_get(start, end) or []

    by_position: dict[int, list[Any]] = {}
    for d in deals:
        if getattr(d, 'type', None) not in (0, 1):
            continue
        position_id = int(getattr(d, 'position_id', 0) or 0)
        if position_id <= 0:
            continue
        by_position.setdefault(position_id, []).append(d)

    rows: list[tuple[float, float]] = []
    for _, ds in by_position.items():
        ds = sorted(ds, key=lambda x: float(getattr(x, 'time', 0) or 0))
        open_deal = ds[0]
        if (getattr(open_deal, 'comment', '') or '') != comment:
            continue
        if not any(getattr(x, 'entry', None) in (1, 2, 3) for x in ds):
            continue
        net = sum(
            float(getattr(x, 'profit', 0) or 0)
            + float(getattr(x, 'swap', 0) or 0)
            + float(getattr(x, 'commission', 0) or 0)
            for x in ds
        )
        close_time = max(float(getattr(x, 'time', 0) or 0) for x in ds)
        rows.append((close_time, net))

    rows.sort(key=lambda x: x[0])
    if max_recent_trades > 0:
        rows = rows[-int(max_recent_trades):]

    classified = [(t, pnl, _classify_pnl(pnl, be_tolerance)) for t, pnl in rows]
    wins = [pnl for _, pnl, outcome in classified if outcome == 'WIN']
    losses = [pnl for _, pnl, outcome in classified if outcome == 'LOSS']
    bes = [pnl for _, pnl, outcome in classified if outcome == 'BE']
    n = len(classified)
    decisive = len(wins) + len(losses)
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = gross_win / gross_loss if gross_loss > 0 else math.inf
    win_rate = 100.0 * len(wins) / decisive if decisive else 0.0
    net = sum(pnl for _, pnl, _ in classified)
    current_streak = _current_loss_streak(classified)
    recovery = _recovery_stats(classified)
    rating = _rating(decisive=decisive, net=net, pf=pf, win_rate=win_rate,
                     recovery_rate=float(recovery['recovery_rate']), streak=current_streak)
    stats = _format_stats(
        n=n, decisive=decisive, wins=len(wins), losses=len(losses), bes=len(bes),
        net=net, pf=pf, win_rate=win_rate, streak=current_streak,
        days=evaluation_days, max_trades=max_recent_trades,
    )

    _write_channel_report(bot_tag, chat_id, channel_name, {
        'rating': rating, 'sample_n': n, 'decisive': decisive, 'wins': len(wins),
        'losses': len(losses), 'breakeven': len(bes), 'net': round(net, 2),
        'profit_factor': None if math.isinf(pf) else round(pf, 3),
        'win_rate': round(win_rate, 1), 'current_loss_streak': current_streak,
        'recovery_cycles': int(recovery['cycles']), 'recovered_cycles': int(recovery['recovered']),
        'recovery_rate': round(float(recovery['recovery_rate']), 1),
        'unrecovered_deficit': round(float(recovery['unrecovered_deficit']), 2),
        'window_days': evaluation_days, 'max_recent_trades': max_recent_trades,
    })

    failures: list[str] = []
    if current_streak >= max_consecutive_losses:
        failures.append(f'CurrentLossStreak={current_streak}>={max_consecutive_losses}')

    severe_no_recovery = (
        decisive >= RECOVERY_MIN_DECISIVE and len(losses) >= RECOVERY_MIN_LOSSES and
        net < 0 and pf < RECOVERY_BAD_PF and
        float(recovery['recovery_rate']) < RECOVERY_BAD_RATE and
        float(recovery['unrecovered_deficit']) >= RECOVERY_MIN_DEFICIT
    )
    if severe_no_recovery:
        failures.append(
            f'NoRecoveryRule(rating={rating}, losses={len(losses)}, PF={pf:.2f}<{RECOVERY_BAD_PF:.2f}, '
            f'Recovery={float(recovery["recovery_rate"]):.1f}%<{RECOVERY_BAD_RATE:.1f}%, '
            f'Unrecovered=${float(recovery["unrecovered_deficit"]):.2f})'
        )

    # Statistical pause is deliberately strict: BOTH conditions must be bad.
    if decisive >= stat_min_trades and net < 0 and pf < min_profit_factor:
        failures.append(
            f'StatRule(decisive={decisive}>={stat_min_trades} AND '
            f'Net={net:+.2f}<0 AND PF={pf:.2f}<{min_profit_factor:.2f})'
        )

    if not failures:
        if decisive < min_trades:
            reason = f'sample={decisive}/{min_trades} decisive — execution continues | {stats}'
        elif decisive < stat_min_trades:
            reason = f'stat_sample={decisive}/{stat_min_trades} — execution continues | {stats}'
        else:
            reason = (
                f'execution continues | Rating={rating} '
                f'Recovery={float(recovery["recovery_rate"]):.1f}% '
                f'Unrecovered=${float(recovery["unrecovered_deficit"]):.2f} | {stats}'
            )
        result = (True, reason)
        _CACHE[key] = (now, result)
        return result

    reason = f'{channel_name} [ID:{chat_id}] | {stats} | ' + ' | '.join(failures)
    until_ts = now + pause_hours * 3600
    until_text = datetime.fromtimestamp(until_ts).isoformat(timespec='seconds')
    with _LOCK:
        pauses = _read_json(pause_path, {})
        pauses[str(int(chat_id))] = {
            'bot_tag': _safe_tag(bot_tag),
            'channel': channel_name,
            'channel_id': int(chat_id),
            'created': now,
            'until': until_ts,
            'resume_at': until_text,
            'reason': reason,
            'settings': {
                'evaluation_days': evaluation_days,
                'max_recent_trades': max_recent_trades,
                'min_decisive_trades': min_trades,
                'stat_min_decisive_trades': stat_min_trades,
                'bad_profit_factor': min_profit_factor,
                'max_current_loss_streak': max_consecutive_losses,
                'be_tolerance_usd': be_tolerance,
                'pause_hours': pause_hours,
            },
        }
        _write_json(pause_path, pauses)

    if logger:
        logger.warning(
            f'⛔ CHANNEL AUTO-PAUSED {pause_hours}h | Channel:{channel_name} | ID:{chat_id} | '
            f'Reason:{"; ".join(failures)} | Resume:{until_text} | {stats}'
        )
    result = (False, f'{reason} | Resume:{until_text}')
    _CACHE[key] = (now, result)
    return result


def register_trade_audit(ticket: int, chat_id: int, channel_name: str, symbol: str,
                         action: str, entry: float, entry_type: str, sig: dict,
                         logger=None):
    with _LOCK:
        data = _read_json(_AUDIT_FILE, {})
        data[str(int(ticket))] = {
            'ticket': int(ticket), 'channel': channel_name, 'channel_id': int(chat_id),
            'symbol': symbol, 'action': action, 'entry': float(entry),
            'entry_type': entry_type, 'opened_at': time.time(),
            'sent_utc': sig.get('_sent_utc'), 'received_utc': sig.get('_received_utc'),
            'telegram_lag_ms': sig.get('_telegram_lag_ms'),
            'market_on_arrival': sig.get('_market_on_arrival'),
            'message_id': sig.get('_msg_id'),
            'signal_group_id': sig.get('_signal_group_id'),
            'risk_budget': sig.get('_executed_risk_usd'),
            'signal_group_total_budget': sig.get('_signal_total_risk_budget'),
            'mfe': 0.0, 'mae': 0.0, 'moved_favorable_first': None,
            'reason_hint': None,
        }
        _write_json(_AUDIT_FILE, data)



def ensure_trade_audit(ticket: int, chat_id: int, channel_name: str, symbol: str,
                       action: str, entry: float, entry_type: str, sig: dict,
                       opened_at: float | None = None, logger=None):
    """Create missing audit state for an already-open/restored position.

    Existing rows are never overwritten, so MFE/MAE survives normal restarts.
    This is primarily used when migrating from the old shared audit file to the
    per-bot file layout.
    """
    key = str(int(ticket))
    with _LOCK:
        data = _read_json(_AUDIT_FILE, {})
        if key in data:
            return False
        data[key] = {
            'ticket': int(ticket), 'channel': channel_name, 'channel_id': int(chat_id),
            'symbol': symbol, 'action': action, 'entry': float(entry),
            'entry_type': entry_type, 'opened_at': float(opened_at or time.time()),
            'sent_utc': sig.get('_sent_utc'), 'received_utc': sig.get('_received_utc'),
            'telegram_lag_ms': sig.get('_telegram_lag_ms'),
            'market_on_arrival': sig.get('_market_on_arrival'),
            'message_id': sig.get('_msg_id'),
            'signal_group_id': sig.get('_signal_group_id'),
            'risk_budget': sig.get('_executed_risk_usd'),
            'signal_group_total_budget': sig.get('_signal_total_risk_budget'),
            'mfe': 0.0, 'mae': 0.0, 'moved_favorable_first': None,
            'reason_hint': None,
        }
        _write_json(_AUDIT_FILE, data)
    if logger:
        logger.info(f"🔎 AUDIT RESTORED | Ticket:{ticket} | Channel:{channel_name} | File:{_AUDIT_FILE.name}")
    return True

def migrate_trade_audit(old_ticket: int, new_ticket: int, *, actual_entry: float | None = None,
                        entry_type: str | None = None, logger=None):
    """Move pending-order audit state to the triggered position ticket.

    MT5 brokers may assign a position ticket different from the pending order
    ticket.  The migration is atomic inside this bot process and preserves all
    Telegram metadata plus any already-collected MFE/MAE fields.
    """
    old_key = str(int(old_ticket))
    new_key = str(int(new_ticket))
    with _LOCK:
        data = _read_json(_AUDIT_FILE, {})
        row = data.pop(old_key, None)
        if row is None:
            return False
        if new_key in data and new_key != old_key:
            # A live/restored row is more authoritative; only fill missing fields.
            current = data[new_key]
            for key, value in row.items():
                current.setdefault(key, value)
            row = current
        row['ticket'] = int(new_ticket)
        if actual_entry is not None:
            row['entry'] = float(actual_entry)
        if entry_type:
            row['entry_type'] = str(entry_type)
        row['triggered_at'] = time.time()
        data[new_key] = row
        _write_json(_AUDIT_FILE, data)
    if logger:
        logger.info(
            f"🔎 AUDIT MIGRATED | Pending:{old_ticket} → Position:{new_ticket} | "
            f"File:{_AUDIT_FILE.name}"
        )
    return True


def discard_trade_audit(ticket: int):
    """Remove audit state for a pending order cancelled before activation."""
    with _LOCK:
        data = _read_json(_AUDIT_FILE, {})
        removed = data.pop(str(int(ticket)), None)
        if removed is not None:
            _write_json(_AUDIT_FILE, data)
    return removed


def open_signal_group_risk_usage(live_tickets=None):
    """Return aggregate risk already committed by still-open audited tickets."""
    with _LOCK:
        data = _read_json(_AUDIT_FILE, {})
    live = None
    if live_tickets is not None:
        try:
            live = {int(ticket) for ticket in live_tickets}
        except (TypeError, ValueError):
            live = set()
    usage: dict[str, dict[str, float]] = {}
    for key, row in data.items():
        if live is not None:
            try:
                ticket = int((row or {}).get('ticket') or key)
            except (AttributeError, TypeError, ValueError):
                continue
            if ticket not in live:
                continue
        group_id = str((row or {}).get('signal_group_id') or '')
        if not group_id:
            continue
        try:
            risk = max(0.0, float(row.get('risk_budget') or 0.0))
            total = max(
                risk,
                float(row.get('signal_group_total_budget') or risk or 0.0),
            )
        except (TypeError, ValueError):
            continue
        if risk <= 0 or total <= 0:
            continue
        state = usage.setdefault(group_id, {'used': 0.0, 'total': total})
        state['used'] += risk
        state['total'] = min(float(state['total']), total)
    return usage


def mark_close_reason(ticket: int, reason: str):
    with _LOCK:
        data = _read_json(_AUDIT_FILE, {})
        row = data.get(str(int(ticket)))
        if row:
            row['reason_hint'] = reason
            _write_json(_AUDIT_FILE, data)


def update_open_trade_excursions(mt5, logger=None):
    positions = mt5.positions_get() or []
    if not positions:
        return
    with _LOCK:
        data = _read_json(_AUDIT_FILE, {})
        changed = False
        for p in positions:
            row = data.get(str(int(p.ticket)))
            if not row:
                continue
            tick = mt5.symbol_info_tick(p.symbol)
            if not tick:
                continue
            current = float(tick.bid if int(p.type) == 0 else tick.ask)
            entry = float(row.get('entry') or p.price_open)
            favorable = current - entry if row.get('action') == 'BUY' else entry - current
            adverse = entry - current if row.get('action') == 'BUY' else current - entry
            if favorable > float(row.get('mfe', 0)):
                row['mfe'] = favorable; changed = True
            if adverse > float(row.get('mae', 0)):
                row['mae'] = adverse; changed = True
            if row.get('moved_favorable_first') is None:
                eps = max(float(getattr(mt5.symbol_info(p.symbol), 'point', 0.01) or 0.01) * 5, 0.01)
                if favorable >= eps:
                    row['moved_favorable_first'] = True; changed = True
                elif adverse >= eps:
                    row['moved_favorable_first'] = False; changed = True
        if changed:
            _write_json(_AUDIT_FILE, data)


def _infer_close_reason(close_deals, row):
    comments = ' '.join((getattr(d, 'comment', '') or '').lower() for d in close_deals)
    hint = (row or {}).get('reason_hint')
    if hint:
        return hint
    if 'active_stop' in comments or 'auto_sl' in comments:
        return 'Auto SL'
    if '[sl' in comments or comments.strip() == 'sl':
        return 'SL hit (Auto/Trailing inferred)'
    if 'profit_lock' in comments:
        return 'Profit Lock'
    if 'trail' in comments:
        return 'Trailing'
    if 'manual' in comments or 'client' in comments:
        return 'Manual close'
    if '[tp' in comments or comments.strip() == 'tp':
        return 'Broker TP'
    return 'Manual/External/Unknown'


def close_trade_audit(ticket: int, pnl: float, close_deals, logger=None):
    with _LOCK:
        data = _read_json(_AUDIT_FILE, {})
        row = data.pop(str(int(ticket)), None)
        _write_json(_AUDIT_FILE, data)
    reason = _infer_close_reason(close_deals, row)
    if row:
        first = row.get('moved_favorable_first')
        first_text = 'YES' if first is True else ('NO' if first is False else 'UNKNOWN')
        reversed_after_profit = bool(float(row.get('mfe', 0) or 0) > 0 and pnl < 0)
        if logger:
            logger.info(
                f"🔎 CLOSE_AUDIT | Channel:{row.get('channel')} | ID:{row.get('channel_id')} | "
                f"Ticket:{ticket} | PnL:{pnl:+.2f} | Reason:{reason} | "
                f"MFE:{float(row.get('mfe',0)):.2f} | MAE:{float(row.get('mae',0)):.2f} | "
                f"FavorableFirst:{first_text} | ProfitThenReversal:{'YES' if reversed_after_profit else 'NO'} | "
                f"EntryType:{row.get('entry_type')} | TG_Lag:{row.get('telegram_lag_ms')}ms"
            )
    elif logger:
        logger.info(f"🔎 CLOSE_AUDIT | Ticket:{ticket} | PnL:{pnl:+.2f} | Reason:{reason} | historical trade (no live audit state)")
    return {'row': row or {}, 'reason': reason}
