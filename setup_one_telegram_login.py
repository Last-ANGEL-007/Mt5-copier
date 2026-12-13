# -*- coding: utf-8 -*-
"""
يسجل دخول Telegram مرة واحدة في master.session ثم ينسخها إلى 7 ملفات مستقلة.
شغّل stop_all.bat أولاً، ثم: python setup_one_telegram_login.py
"""
import os
import shutil
from pathlib import Path
from dotenv import load_dotenv
from telethon.sync import TelegramClient

BASE = Path(__file__).resolve().parent
SESSIONS = BASE / "sessions"
SESSIONS.mkdir(exist_ok=True)
load_dotenv(BASE / ".env")

api_id = int(os.getenv("TELEGRAM_API_ID") or os.getenv("API_ID") or "0")
api_hash = os.getenv("TELEGRAM_API_HASH") or os.getenv("API_HASH") or ""
phone = os.getenv("TELEGRAM_PHONE") or os.getenv("PHONE") or ""
if not api_id or not api_hash:
    raise SystemExit("❌ ضع TELEGRAM_API_ID و TELEGRAM_API_HASH داخل ملف .env")

names = [
    "session_exness", "session_valetax", "session_vantage",
    "session_xlence", "session_supremefx", "session_weltrade",
    "session_justmarkets",
]
master_stem = SESSIONS / "telegram_master"
master_file = master_stem.with_suffix(".session")

print("🔐 تسجيل دخول Telegram مرة واحدة...")
with TelegramClient(str(master_stem), api_id, api_hash) as client:
    if phone:
        # start يتم تلقائياً بواسطة context manager؛ phone هنا للتوضيح فقط
        pass
    me = client.get_me()
    print(f"✅ تم الدخول: {getattr(me, 'first_name', '')} | id={getattr(me, 'id', '')}")

# تأكد أن SQLite اتقفل قبل النسخ
for ext in ("-journal", "-wal", "-shm"):
    tmp = Path(str(master_file) + ext)
    if tmp.exists():
        try: tmp.unlink()
        except OSError: pass

for name in names:
    dst = SESSIONS / f"{name}.session"
    shutil.copy2(master_file, dst)
    print(f"✅ {dst.name}")

print("\n✅ تم إنشاء 7 جلسات مستقلة من تسجيل دخول واحد.")
print("شغّل START.bat أو watchdog.py الآن.")
