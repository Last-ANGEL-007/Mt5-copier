import os
from dotenv import load_dotenv
load_dotenv()

"""Bot - Valetax | V85.14 channel reinforcement + independent $7 risk"""
from core_bot import run_bot

CHANNELS = {
    # Add your own Telegram channel IDs here, for example:
    # -1001234567890: "Example Channel",
}

CONFIG = {
    "name"    : "Valetax",
    "tag"     : "VALETAX",
    "login"   : int(os.getenv("VALETAX_LOGIN", "0") or 0),
    "password": os.getenv("VALETAX_PASSWORD"),
    "server"  : os.getenv("VALETAX_SERVER", ""),
    "mt5_paths": [
        r"C:\Program Files\Valetax Global MT5 Terminal\terminal64.exe",
    ],
    "session"            : "session_valetax",
    "log_file"           : "log_valetax.txt",
    "lot_size"           : 0.01,
    # The daily entry COUNT stays unlimited. The independent
    # $50 daily-loss kill switch for both channels.
    "max_trades"         : 0,
    "max_daily_loss"     : 50.0,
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
    "counter_trend_lot_factor": 1.0,
    "counter_trend_risk_factor": 1.0,
    "channel_loss_streak_limit": 4,
    "channel_loss_pause_hours": 2.0,
    "trend_confirm_sec": 20,
    # V62: قناة التعزيز يُنفّذ توصيات MARKET حتى لو M1/M5 عكس الاتجاه.
    # باقي الحمايات تظل فعالة: حد الخسارة، Active Stop، late-entry، وحدود الحساب.
    "trend_filter_bypass_channels": set(),
    "late_entry_market_max_distance": 1.5,
    "late_entry_retest_max_distance": 3.0,
    "auto_cascade_enabled": False,
    "strong_channels": set(),
    # V60 Cascade Channel profile: wider catastrophe SL for staged entries.
    # V85.12 treats $7 as an independent ceiling for every admitted ticket.
    # Active Stop still cuts a persistently bad entry before the full stop.
    "channel_max_trade_loss": {},
    "channel_active_stop_profiles": {},
    "vip_channels"       : set(),
    "bypass_daily_loss"  : set(),
    # V54: قناة التعزيز بدون cooldown، وباقي القنوات تستخدم 200 ثانية من core_bot
    "gold_symbol"        : "XAUUSD.vnw",
    "channel_cooldown_sec": 200,
    "no_cooldown_channels": set(),
    "contextual_short_price_channels": set(),
}

if __name__ == "__main__":
    run_bot(CONFIG, CHANNELS)
