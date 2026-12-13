import os
from dotenv import load_dotenv
load_dotenv()

"""Bot - JustMarkets"""
from core_bot import run_bot

CHANNELS = {
    # Add your own Telegram channel IDs here, for example:
    # -1001234567890: "Example Channel",
}

CONFIG = {
    "name"    : "JustMarkets",
    "tag"     : "JUSTMARKETS",
    "login"   : int(os.getenv("JUSTMARKETS_LOGIN", "0") or 0),
    "password": os.getenv("JUSTMARKETS_PASSWORD"),
    "server"  : os.getenv("JUSTMARKETS_SERVER", ""),
    "mt5_paths": [
        r"C:\Program Files\JustMarkets MetaTrader 5\terminal64.exe",
    ],
    "session"            : "session_justmarkets",
    "log_file"           : "log_justmarkets.txt",
    "lot_size"           : 0.01,
    "max_trades"         : 25,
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
    "late_entry_market_max_distance": 1.5,
    "late_entry_retest_max_distance": 3.0,
    "auto_cascade_enabled": False,
    "strong_channels": set(),
    "channel_cooldown_sec": 200,
}

if __name__ == "__main__":
    run_bot(CONFIG, CHANNELS)
