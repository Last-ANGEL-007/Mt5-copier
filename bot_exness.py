import os
from dotenv import load_dotenv
load_dotenv()

"""Bot - Exness | V85.17 channel evidence + Shadow re-evaluation"""
from core_bot import run_bot

CHANNELS = {
    # Add your own Telegram channel IDs here, for example:
    # -1001234567890: "Example Channel",
}

CONFIG = {
    "name"    : "Exness",
    "channel_labels": {},
    "tag"     : "EXNESS",
    "login"   : int(os.getenv("EXNESS_LOGIN", "0") or 0),
    "password": os.getenv("EXNESS_PASSWORD"),
    # قنوات بتنشر الإشارة بتعديل رسالة قديمة — الـ Edit Poller بيسألها كل 20ث
    "edit_poll_ids": [],
    # V73: Split-Signal sends action → entry → SL as separate Telegram messages.
    # Assembly is channel-scoped, expires after 180s and still passes trend/risk gates.
    "split_signal_channels": set(),
    # V74: EXAMPLE may reactivate its last explicit MARKET idea using phrases
    # such as "على الدخول من جديد" / "متاحة من جديد" without repeating BUY/SELL.
    # The context is same-channel only, expires after 30 minutes and every fresh
    # re-entry still passes trend, risk, margin, daily and channel-limit guards.
    "contextual_reentry_channels": set(),
    "contextual_reentry_ttl_sec": 1800,

    # V79/V82: this channel publishes daily SMART SELL/BUY zones or single
    # SMART Buy/Sell Level prices, then sends
    # a screenshot of the CURRENT OPEN MT5 position after entry.
    # The bulletin only stores zones; it never opens a trade.
    # A screenshot opens/copies only when Vision extracts a live direction
    # and open price that belongs to today's matching zone.
    "zone_screenshot_channels": set(),
    "zone_screenshot_context_ttl_sec": 86400,
    "zone_screenshot_match_tolerance": 0.75,
    "zone_screenshot_timezone_offset_hours": 3,

    # V85.6: Channel 10 chooses direction discretionarily around the
    # published liquidity level (the live audit showed BUY first, then a SELL
    # flip). Daily levels remain context only. Execution requires either an
    # explicit BUY/SELL command or a verified CURRENT OPEN MT5 screenshot.
    "zone_confirmation_only_channels": set(),
    "zone_auto_watch_channels": (),
    "zone_auto_watch_interval_sec": 1.0,
    "zone_auto_min_penetration": 0.20,
    "zone_auto_min_body": 0.25,
    "zone_auto_max_candle_range": 6.0,
    "zone_auto_max_entry_distance": 1.50,
    "zone_auto_breakout_buffer": 0.20,
    "zone_auto_retry_sec": 1800,

    "server"  : os.getenv("EXNESS_SERVER", ""),
    "mt5_paths": [
        r"C:\Program Files\MetaTrader 5 EXNESS\terminal64.exe",
        r"C:\Program Files\MetaTrader 5\terminal64.exe",
    ],
    "session"            : "session_exness",
    "log_file"           : "log_exness.txt",
    "lot_size"           : 0.01,
    # V83: 0 means unlimited DAILY entries. Per-channel exposure, daily-loss,
    # risk, trend measurement, margin and duplicate guards remain enforced.
    "max_trades"         : 0,
    # V85: every EXNESS pending order expires after five minutes. This pins the
    # Extended retest lifetime instead of relying on an inherited environment.
    "pending_order_ttl_min": 5.0,
    "max_daily_loss"     : 100.0,
    "max_trades_per_channel": 3,
    "risk_pct"            : 1.0,
    "max_trade_loss"      : 7.0,
    "normal_max_trade_loss": 7.0,
    "strong_max_trade_loss": 7.0,
    "active_stop_channel_sl_ratio": 0.75,
    "active_stop_confirm_ratio": 0.90,
    "active_stop_hard_ratio": 0.97,
    "active_stop_confirm_sec": 60,
    "active_stop_fallback_usd": 7.0,
    # Pin full risk in CONFIG so an old .env containing 0.50 cannot silently
    # halve shorthand or fully-opposed M1/M5 entries.
    "counter_trend_lot_factor": 1.0,
    "counter_trend_risk_factor": 1.0,
    # V85.17 — clean 7-day analytics-only re-evaluation using the current +$1
    # adaptive Profit Lock / ATR trailing model. A trade closed by Profit Lock
    # with 0 < PnL < $1 arms one hypothetical retry for five minutes. It
    # triggers only after a $0.35 reclaim + a CLOSED M1 candle in the original
    # direction, and is then simulated with the normal full $7 risk/trailing.
    # NO MT5 order is sent by this feature.
    "shadow_reentry_enabled": True,
    # Changing the policy id resets the old V85.13/V85.14 observation state so
    # old sub-dollar exit results cannot contaminate this new trial.
    "shadow_reentry_policy_id": "V85_17_PROFIT_TRAIL_REEVAL",
    "shadow_reentry_trial_days": 7.0,
    "shadow_reentry_min_profit_usd": 0.0,
    "shadow_reentry_max_profit_usd": 1.0,
    "shadow_reentry_reclaim_usd": 0.35,
    "shadow_reentry_arm_ttl_sec": 300,
    "shadow_reentry_eval_sec": 1800,
    "shadow_reentry_risk_usd": 7.0,
    "channel_loss_streak_limit": 4,
    "channel_loss_pause_hours": 2.0,
    # EXAMPLE-CHANNEL is still parsed and measured in the weekly ledger, but it
    # cannot reach MT5 while its live edge is re-evaluated.
    "shadow_channels": set(),
    # The Saturday audit showed the same invite/source campaign across these
    # feeds.  Treat them as one exposure family: at most one live/pending trade
    # across the whole cluster, regardless of which member posts first.
    "source_exposure_clusters": [],
    "trend_confirm_sec": 20,
    "late_entry_market_max_distance": 0.5,
    "late_entry_retest_max_distance": 3.0,
    # V85 — Channel 52: لو MARKET وصلت بعد ما السعر سبق الدخول،
    # لا نطارد السعر. نضع LIMIT على سعر الدخول لمدة 5 دقائق بحد أقصى 20$،
    # بشرط أن TP1 لم يتحقق. SL القناة يُقرب إلى ميزانية المجموعة لهذا المسار.
    "channel_late_retest_profiles": {},
    "auto_cascade_enabled": False,
    # Historical tiers remain for reporting compatibility. V85.12 uses a full
    # independent $7 ceiling for every admitted order, including opposed trend.
    "strong_channels": set(),  # EXAMPLE, EXAMPLE
    "channel_max_trade_loss": {},
    # Legacy key retained for config compatibility. In V85.8 these channels are
    # a trend-observation watchlist; their explicit side is not vetoed.
    "strict_trend_channels": set(),
    "performance_policy_version": "V85_17_CHANNEL_EVIDENCE_REEVAL",
    "channel_cooldown_sec": 200,
    "gold_only"          : True,
    # ── Vision: قنوات مسموح لها بتنفيذ إشارات من الصور ─────────────────
    # فاضي = كل القنوات مسموح (السلوك القديم)
    # مملوء = بس القنوات دي
    "vision_channels": [],
}

if __name__ == "__main__":
    run_bot(CONFIG, CHANNELS)
