# -*- coding: utf-8 -*-
"""Per-bot SQLite ledger for weekly channel evaluation.

The trading path must never depend on this file.  Every public method is
best-effort and returns without raising so an unavailable/corrupt reporting
database cannot open or block a trade.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


_LOCK = threading.RLock()
_BOT_TAG = ""
_DB_PATH: Path | None = None
_CHANNELS: dict[int, str] = {}


def _safe_tag(value: str) -> str:
    return "".join(
        char if char.isalnum() or char in ("-", "_") else "_"
        for char in str(value or "").upper()
    )


def _week_key(timestamp: float) -> str:
    dt = datetime.fromtimestamp(float(timestamp), timezone.utc)
    iso_year, iso_week, _ = dt.isocalendar()
    return f"{iso_year:04d}-W{iso_week:02d}"


def _connect() -> sqlite3.Connection:
    if _DB_PATH is None:
        raise RuntimeError("weekly ledger is not configured")
    conn = sqlite3.connect(str(_DB_PATH), timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def configure(bot_tag: str, channels: dict[int, str] | None = None) -> Path | None:
    """Select the isolated database for one bot and create its schema."""
    global _BOT_TAG, _DB_PATH, _CHANNELS
    try:
        _BOT_TAG = _safe_tag(bot_tag)
        _CHANNELS = {
            int(channel_id): str(name)
            for channel_id, name in dict(channels or {}).items()
            if isinstance(channel_id, int)
        }
        _DB_PATH = Path(f"channel_weekly_ledger_{_BOT_TAG}.sqlite3")
        with _LOCK, _connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts                  REAL NOT NULL,
                    week_key            TEXT NOT NULL,
                    bot_tag             TEXT NOT NULL,
                    channel_id          INTEGER,
                    channel_name        TEXT,
                    message_id          TEXT,
                    signal_group_id     TEXT,
                    event_type          TEXT NOT NULL,
                    reason_category     TEXT,
                    reason              TEXT,
                    action              TEXT,
                    symbol              TEXT,
                    entry               REAL,
                    sl                  REAL,
                    tp1                 REAL,
                    risk_budget         REAL,
                    ticket              INTEGER,
                    pnl                 REAL,
                    r_multiple          REAL,
                    mfe                 REAL,
                    mae                 REAL,
                    telegram_lag_ms     INTEGER,
                    receive_to_mt5_ms   INTEGER,
                    details_json        TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_events_week_channel
                    ON events(week_key, channel_id, event_type);
                CREATE INDEX IF NOT EXISTS idx_events_group
                    ON events(signal_group_id, event_type);
                CREATE INDEX IF NOT EXISTS idx_events_ticket
                    ON events(ticket, event_type);
                """
            )
        return _DB_PATH
    except Exception:
        _DB_PATH = None
        return None


def record(
    event_type: str,
    *,
    chat_id: int | None = None,
    channel_name: str | None = None,
    message_id: Any = None,
    signal_group_id: str | None = None,
    reason_category: str | None = None,
    reason: str | None = None,
    sig: dict[str, Any] | None = None,
    risk_budget: float | None = None,
    ticket: int | None = None,
    pnl: float | None = None,
    r_multiple: float | None = None,
    mfe: float | None = None,
    mae: float | None = None,
    telegram_lag_ms: int | None = None,
    receive_to_mt5_ms: int | None = None,
    details: dict[str, Any] | None = None,
    ts: float | None = None,
) -> bool:
    """Append one normalized event.  Failures are intentionally non-fatal."""
    if _DB_PATH is None:
        return False
    try:
        timestamp = float(ts if ts is not None else time.time())
        channel_id = int(chat_id) if chat_id is not None else None
        signal = dict(sig or {})
        name = channel_name
        if not name and channel_id is not None:
            name = _CHANNELS.get(channel_id, str(channel_id))
        if risk_budget is None:
            risk_budget = signal.get("_signal_total_risk_budget")
        if telegram_lag_ms is None:
            telegram_lag_ms = signal.get("_telegram_lag_ms")
        payload = json.dumps(details or {}, ensure_ascii=False, default=str)
        values = (
            timestamp,
            _week_key(timestamp),
            _BOT_TAG,
            channel_id,
            str(name) if name is not None else None,
            str(message_id) if message_id is not None else None,
            str(signal_group_id or signal.get("_signal_group_id") or "") or None,
            str(event_type),
            str(reason_category) if reason_category else None,
            str(reason)[:1000] if reason else None,
            str(signal.get("action") or "") or None,
            str(signal.get("symbol") or "") or None,
            float(signal["entry"]) if signal.get("entry") is not None else None,
            float(signal["sl"]) if signal.get("sl") is not None else None,
            float(signal["tp1"]) if signal.get("tp1") is not None else None,
            float(risk_budget) if risk_budget is not None else None,
            int(ticket) if ticket else None,
            float(pnl) if pnl is not None else None,
            float(r_multiple) if r_multiple is not None else None,
            float(mfe) if mfe is not None else None,
            float(mae) if mae is not None else None,
            int(telegram_lag_ms) if telegram_lag_ms is not None else None,
            int(receive_to_mt5_ms) if receive_to_mt5_ms is not None else None,
            payload,
        )
        with _LOCK, _connect() as conn:
            conn.execute(
                """
                INSERT INTO events (
                    ts, week_key, bot_tag, channel_id, channel_name,
                    message_id, signal_group_id, event_type,
                    reason_category, reason, action, symbol, entry, sl, tp1,
                    risk_budget, ticket, pnl, r_multiple, mfe, mae,
                    telegram_lag_ms, receive_to_mt5_ms, details_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                values,
            )
        return True
    except Exception:
        return False


def _channel_recommendation(item: dict[str, Any]) -> tuple[str, str]:
    """Return an evidence label only; this never blocks or removes a channel.

    A channel becomes a removal candidate only when *both* its realised
    signal-group results and its counter-trend subset are statistically bad.
    This prevents a profitable contrarian provider from being punished merely
    because M1/M5 were opposed at entry.
    """
    closed = int(item.get("closed_groups") or 0)
    net = float(item.get("net_pnl") or 0.0)
    profit_factor = item.get("profit_factor")
    loss_rate = float(item.get("loss_rate") or 0.0)
    trend_total = int(item.get("trend_total") or 0)
    opposed = int(item.get("trend_opposed") or 0)
    opposed_pct = float(item.get("trend_opposed_pct") or 0.0)
    opposed_closed = int(item.get("opposed_closed_groups") or 0)
    opposed_loss_rate = float(item.get("opposed_loss_rate") or 0.0)
    opposed_net = float(item.get("opposed_net_pnl") or 0.0)

    pf_bad = profit_factor is not None and float(profit_factor) < 0.80
    overall_bad = bool(
        closed >= 12 and net < 0 and pf_bad and loss_rate >= 55.0
    )
    opposed_bad = bool(
        opposed >= 6
        and opposed_pct >= 50.0
        and opposed_closed >= 3
        and opposed_loss_rate >= 60.0
        and opposed_net < 0
    )
    repeatedly_opposed = bool(
        trend_total >= 12 and opposed >= 8 and opposed_pct >= 60.0
    )

    if overall_bad and opposed_bad:
        return (
            "REMOVE_CANDIDATE",
            "negative_edge_and_losing_countertrend_subset",
        )
    if overall_bad:
        return "SHADOW_CANDIDATE", "negative_edge_over_12_closed_groups"
    if opposed_bad or (repeatedly_opposed and opposed_net < 0):
        return "COUNTERTREND_REVIEW", "repeatedly_opposed_with_negative_result"
    if (
        closed >= 12
        and net > 0
        and (profit_factor is None or float(profit_factor) >= 1.20)
        and float(item.get("win_rate") or 0.0) >= 50.0
    ):
        if repeatedly_opposed:
            return "PROFITABLE_CONTRARIAN", "opposed_but_realised_edge_positive"
        return "KEEP", "positive_edge_over_12_closed_groups"
    if closed < 8 and trend_total < 12:
        return "DATA_BUILDING", "sample_below_decision_threshold"
    return "WATCH", "no_filter_threshold_reached"


def build_report(days: int = 7) -> list[dict[str, Any]]:
    """Return signal-group-aware channel totals for the requested window."""
    if _DB_PATH is None:
        return []
    try:
        since = time.time() - max(1, int(days)) * 86400
        with _LOCK, _connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT
                    channel_id,
                    MAX(channel_name) AS channel_name,
                    SUM(CASE WHEN event_type='message_received' THEN 1 ELSE 0 END) AS messages,
                    SUM(CASE WHEN event_type='promo_filtered' THEN 1 ELSE 0 END) AS promos,
                    COUNT(DISTINCT CASE WHEN event_type='actionable_signal'
                        THEN COALESCE(signal_group_id, message_id) END) AS signal_groups,
                    COUNT(DISTINCT CASE WHEN event_type='trend_observed'
                        AND reason='aligned'
                        THEN COALESCE(signal_group_id, message_id) END) AS trend_aligned,
                    COUNT(DISTINCT CASE WHEN event_type='trend_observed'
                        AND reason='mixed'
                        THEN COALESCE(signal_group_id, message_id) END) AS trend_mixed,
                    COUNT(DISTINCT CASE WHEN event_type='trend_observed'
                        AND reason='opposed'
                        THEN COALESCE(signal_group_id, message_id) END) AS trend_opposed,
                    COUNT(DISTINCT CASE WHEN event_type='trend_observed'
                        AND reason='neutral'
                        THEN COALESCE(signal_group_id, message_id) END) AS trend_neutral,
                    SUM(CASE WHEN event_type='order_placed' THEN 1 ELSE 0 END) AS orders,
                    COUNT(DISTINCT CASE WHEN event_type='order_placed'
                        THEN COALESCE(signal_group_id, CAST(ticket AS TEXT)) END) AS executed_groups,
                    SUM(CASE WHEN event_type='entry_rejected' THEN 1 ELSE 0 END) AS rejects,
                    SUM(CASE WHEN event_type='trade_closed' THEN 1 ELSE 0 END) AS closed_orders,
                    COALESCE(SUM(CASE WHEN event_type='trade_closed' THEN pnl ELSE 0 END), 0) AS net_pnl,
                    SUM(CASE WHEN event_type='shadow_reentry_armed' THEN 1 ELSE 0 END) AS shadow_armed,
                    SUM(CASE WHEN event_type='shadow_reentry_triggered' THEN 1 ELSE 0 END) AS shadow_triggered,
                    SUM(CASE WHEN event_type='shadow_reentry_result' THEN 1 ELSE 0 END) AS shadow_results,
                    COALESCE(SUM(CASE WHEN event_type='shadow_reentry_result' THEN pnl ELSE 0 END), 0) AS shadow_net_pnl,
                    COALESCE(AVG(CASE WHEN event_type='order_placed'
                        THEN receive_to_mt5_ms END), 0) AS avg_execution_ms
                FROM events
                WHERE ts >= ? AND channel_id IS NOT NULL
                GROUP BY channel_id
                ORDER BY net_pnl DESC, executed_groups DESC, messages DESC
                """,
                (since,),
            ).fetchall()
            group_rows = conn.execute(
                """
                SELECT
                    channel_id,
                    COALESCE(
                        signal_group_id,
                        'ticket:' || COALESCE(CAST(ticket AS TEXT), CAST(id AS TEXT))
                    ) AS outcome_group,
                    MAX(signal_group_id) AS signal_group_id,
                    COALESCE(SUM(pnl), 0) AS group_pnl,
                    COALESCE(SUM(risk_budget), 0) AS group_risk,
                    COALESCE(MAX(mfe), 0) AS group_mfe,
                    COALESCE(MAX(mae), 0) AS group_mae
                FROM events
                WHERE ts >= ? AND channel_id IS NOT NULL
                    AND event_type='trade_closed'
                GROUP BY channel_id, outcome_group
                """,
                (since,),
            ).fetchall()
            trend_group_rows = conn.execute(
                """
                SELECT
                    channel_id,
                    signal_group_id,
                    CASE
                        WHEN SUM(CASE WHEN LOWER(reason)='opposed' THEN 1 ELSE 0 END) > 0
                            THEN 'opposed'
                        WHEN SUM(CASE WHEN LOWER(reason)='mixed' THEN 1 ELSE 0 END) > 0
                            THEN 'mixed'
                        WHEN SUM(CASE WHEN LOWER(reason)='aligned' THEN 1 ELSE 0 END) > 0
                            THEN 'aligned'
                        ELSE 'neutral'
                    END AS alignment
                FROM events
                WHERE ts >= ? AND channel_id IS NOT NULL
                    AND event_type='trend_observed'
                    AND signal_group_id IS NOT NULL
                GROUP BY channel_id, signal_group_id
                """,
                (since,),
            ).fetchall()
            reject_rows = conn.execute(
                """
                SELECT
                    channel_id,
                    COALESCE(reason_category, 'unknown') AS category,
                    COUNT(*) AS count
                FROM events
                WHERE ts >= ? AND channel_id IS NOT NULL
                    AND event_type='entry_rejected'
                GROUP BY channel_id, category
                ORDER BY count DESC
                """,
                (since,),
            ).fetchall()
        outcomes: dict[int, list[dict[str, float]]] = {}
        for row in group_rows:
            outcomes.setdefault(int(row["channel_id"]), []).append(dict(row))
        reject_breakdown: dict[int, dict[str, int]] = {}
        for row in reject_rows:
            reject_breakdown.setdefault(int(row["channel_id"]), {})[
                str(row["category"])
            ] = int(row["count"])
        trend_by_group = {
            (int(row["channel_id"]), str(row["signal_group_id"])): str(
                row["alignment"] or "neutral"
            )
            for row in trend_group_rows
        }
        report = []
        for row in rows:
            item = dict(row)
            grouped = outcomes.get(int(item["channel_id"]), [])
            wins = [g for g in grouped if float(g.get("group_pnl") or 0) > 0.10]
            losses = [g for g in grouped if float(g.get("group_pnl") or 0) < -0.10]
            breakeven = len(grouped) - len(wins) - len(losses)
            gross_win = sum(float(g.get("group_pnl") or 0) for g in wins)
            gross_loss = sum(float(g.get("group_pnl") or 0) for g in losses)
            group_rs = [
                float(group["group_pnl"]) / float(group["group_risk"])
                for group in grouped
                if float(group.get("group_risk") or 0) > 0
            ]
            item["closed_groups"] = len(grouped)
            item["wins"] = len(wins)
            item["losses"] = len(losses)
            item["breakeven"] = breakeven
            decided = len(wins) + len(losses)
            item["win_rate"] = 100.0 * len(wins) / decided if decided else 0.0
            item["loss_rate"] = 100.0 * len(losses) / decided if decided else 0.0
            item["gross_win"] = gross_win
            item["gross_loss"] = gross_loss
            item["profit_factor"] = (
                gross_win / abs(gross_loss) if gross_loss < 0 else None
            )
            item["avg_r"] = (
                sum(group_rs) / len(group_rs) if group_rs else 0.0
            )
            item["avg_mfe"] = (
                sum(float(group.get("group_mfe") or 0) for group in grouped)
                / len(grouped) if grouped else 0.0
            )
            item["avg_mae"] = (
                sum(float(group.get("group_mae") or 0) for group in grouped)
                / len(grouped) if grouped else 0.0
            )
            item["reject_breakdown"] = reject_breakdown.get(
                int(item["channel_id"]), {}
            )
            trend_total = sum(
                int(item.get(key) or 0)
                for key in (
                    "trend_aligned",
                    "trend_mixed",
                    "trend_opposed",
                    "trend_neutral",
                )
            )
            item["trend_total"] = trend_total
            item["trend_opposed_pct"] = (
                round(
                    100.0 * int(item.get("trend_opposed") or 0)
                    / trend_total,
                    1,
                )
                if trend_total
                else 0.0
            )
            alignment_outcomes: dict[str, list[dict[str, Any]]] = {
                "aligned": [], "mixed": [], "opposed": [], "neutral": []
            }
            for group in grouped:
                signal_group_id = group.get("signal_group_id")
                alignment = trend_by_group.get(
                    (int(item["channel_id"]), str(signal_group_id)),
                    "neutral",
                ) if signal_group_id else "neutral"
                alignment_outcomes.setdefault(alignment, []).append(group)
            opposed_groups = alignment_outcomes.get("opposed", [])
            opposed_losses = [
                group for group in opposed_groups
                if float(group.get("group_pnl") or 0) < -0.10
            ]
            opposed_wins = [
                group for group in opposed_groups
                if float(group.get("group_pnl") or 0) > 0.10
            ]
            opposed_decided = len(opposed_losses) + len(opposed_wins)
            item["opposed_closed_groups"] = len(opposed_groups)
            item["opposed_wins"] = len(opposed_wins)
            item["opposed_losses"] = len(opposed_losses)
            item["opposed_loss_rate"] = (
                100.0 * len(opposed_losses) / opposed_decided
                if opposed_decided else 0.0
            )
            item["opposed_net_pnl"] = sum(
                float(group.get("group_pnl") or 0) for group in opposed_groups
            )
            item["aligned_net_pnl"] = sum(
                float(group.get("group_pnl") or 0)
                for group in alignment_outcomes.get("aligned", [])
            )
            item["mixed_net_pnl"] = sum(
                float(group.get("group_pnl") or 0)
                for group in alignment_outcomes.get("mixed", [])
            )
            decision, decision_reason = _channel_recommendation(item)
            item["decision"] = decision
            item["decision_reason"] = decision_reason
            for key in (
                "net_pnl", "avg_r", "avg_mfe", "avg_mae",
                "avg_execution_ms", "win_rate", "loss_rate",
                "gross_win", "gross_loss", "opposed_loss_rate",
                "opposed_net_pnl", "aligned_net_pnl", "mixed_net_pnl",
                "shadow_net_pnl",
            ):
                value = float(item.get(key) or 0.0)
                item[key] = round(value, 3 if key != "net_pnl" else 2)
            if item.get("profit_factor") is not None:
                item["profit_factor"] = round(
                    float(item["profit_factor"]), 3
                )
            report.append(item)
        return report
    except Exception:
        return []


def format_report(days: int = 7) -> str:
    rows = build_report(days=days)
    if not rows:
        return ""
    lines = [f"📚 Channel ledger [{_BOT_TAG}] — last {max(1, int(days))}d"]
    for row in rows:
        reject_text = ",".join(
            f"{name}:{count}"
            for name, count in list(
                (row.get("reject_breakdown") or {}).items()
            )[:4]
        ) or "-"
        profit_factor = row.get("profit_factor")
        pf_text = (
            "∞"
            if profit_factor is None and row.get("wins", 0)
            else f"{float(profit_factor or 0):.2f}"
        )
        lines.append(
            f"{row.get('channel_name')} [{row.get('channel_id')}] | "
            f"msg={row.get('messages', 0)} promo={row.get('promos', 0)} "
            f"signals={row.get('signal_groups', 0)} "
            f"trend=A{row.get('trend_aligned', 0)}/"
            f"M{row.get('trend_mixed', 0)}/"
            f"O{row.get('trend_opposed', 0)}/"
            f"N{row.get('trend_neutral', 0)} "
            f"opp={float(row.get('trend_opposed_pct') or 0):.1f}% "
            f"exec={row.get('executed_groups', 0)}grp/{row.get('orders', 0)}ord "
            f"reject={row.get('rejects', 0)} "
            f"closed={row.get('closed_groups', 0)}grp/{row.get('closed_orders', 0)}ord "
            f"net=${float(row.get('net_pnl') or 0):+.2f} "
            f"WR={float(row.get('win_rate') or 0):.0f}% "
            f"PF={pf_text} "
            f"oppResult={row.get('opposed_losses', 0)}L/"
            f"{row.get('opposed_wins', 0)}W "
            f"decision={row.get('decision')} "
            f"avgR={float(row.get('avg_r') or 0):+.2f} "
            f"rejects[{reject_text}]"
        )
    return "\n".join(lines)


def format_filter_report(days: int = 7) -> str:
    """Compact human review list; no automatic channel mutation is performed."""
    rows = build_report(days=days)
    if not rows:
        return ""
    priorities = {
        "REMOVE_CANDIDATE": 0,
        "SHADOW_CANDIDATE": 1,
        "COUNTERTREND_REVIEW": 2,
    }
    candidates = [row for row in rows if row.get("decision") in priorities]
    candidates.sort(
        key=lambda row: (
            priorities.get(str(row.get("decision")), 9),
            float(row.get("net_pnl") or 0.0),
        )
    )
    lines = [
        f"🎯 Channel filter review [{_BOT_TAG}] — last {max(1, int(days))}d",
        "ℹ️ Review only: no channel is removed or paused by this report.",
    ]
    if not candidates:
        lines.append("✅ No channel reached the evidence threshold for filtering.")
        return "\n".join(lines)
    labels = {
        "REMOVE_CANDIDATE": "🔴 REMOVE CANDIDATE",
        "SHADOW_CANDIDATE": "🟠 SHADOW CANDIDATE",
        "COUNTERTREND_REVIEW": "🟡 COUNTER-TREND REVIEW",
    }
    for row in candidates:
        pf = row.get("profit_factor")
        pf_text = "∞" if pf is None and row.get("wins", 0) else f"{float(pf or 0):.2f}"
        lines.append(
            f"{labels.get(str(row.get('decision')), row.get('decision'))} | "
            f"{row.get('channel_name')} [{row.get('channel_id')}] | "
            f"closed={row.get('closed_groups', 0)} "
            f"net=${float(row.get('net_pnl') or 0):+.2f} "
            f"WR={float(row.get('win_rate') or 0):.0f}% PF={pf_text} "
            f"opposed={float(row.get('trend_opposed_pct') or 0):.0f}% "
            f"oppPnL=${float(row.get('opposed_net_pnl') or 0):+.2f}"
        )
    return "\n".join(lines)


def prune(keep_days: int = 90) -> int:
    """Remove old reporting rows only; never touches trading state."""
    if _DB_PATH is None:
        return 0
    try:
        cutoff = time.time() - max(7, int(keep_days)) * 86400
        with _LOCK, _connect() as conn:
            cursor = conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            return max(0, int(cursor.rowcount or 0))
    except Exception:
        return 0
