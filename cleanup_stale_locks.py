"""One-time safe cleanup of stale/wrong MYBOT PID locks."""
from pathlib import Path
from process_lock import remove_stale_lock, find_valid_owner

BASE = Path(__file__).resolve().parent
BOTS = {
    "EXNESS": "bot_exness.py",
    "VALETAX": "bot_valetax.py",
    "VANTAGE": "bot_vantage.py",
    "XLENCE": "bot_xlence.py",
    "SUPREMEFX": "bot_supremefx.py",
    "WELTRADE": "bot_weltrade.py",
    "JUSTMARKETS": "bot_justmarkets.py",
}

for tag, script_name in BOTS.items():
    lock = BASE / "run" / f"bot_{tag}.pid"
    script = BASE / script_name
    proc = find_valid_owner(lock, str(script))
    if proc:
        print(f"KEEP   {tag:<12} PID {proc.pid} (valid live bot)")
    elif lock.exists():
        remove_stale_lock(lock, str(script))
        print(f"REMOVE {tag:<12} stale/wrong lock")
    else:
        print(f"OK     {tag:<12} no lock")
