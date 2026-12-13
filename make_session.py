# -*- coding: utf-8 -*-
"""
make_session.py — إنشاء جلسة تيليجرام جديدة نضيفة (9/7)
الاستخدام: python make_session.py session_exness
هيطلب رقم التليفون (بصيغة دولية +20xxx أو +966xxx) وكود التحقق اللي هيوصل
على تيليجرام، ويحفظ الجلسة بالاسم المطلوب — جاهزة للبوت.
⚠️ شغّله والبوتات مقفولة (taskkill الأول) عشان مايحصلش تعارض جلسات.
"""
import sys, os
from dotenv import load_dotenv
load_dotenv()

if len(sys.argv) < 2:
    print("الاستخدام: python make_session.py <اسم_الجلسة>")
    print("مثال:     python make_session.py session_exness")
    sys.exit(1)

name = sys.argv[1]
api_id = int(os.getenv("TELEGRAM_API_ID", "0"))
api_hash = os.getenv("TELEGRAM_API_HASH", "")
if not api_id or not api_hash:
    print("⛔ TELEGRAM_API_ID / TELEGRAM_API_HASH مش موجودين في .env")
    sys.exit(1)

# لو فيه جلسة قديمة بنفس الاسم — ناخد نسخة احتياطية بدل المسح
for ext in (".session", ".session-journal"):
    p = name + ext
    if os.path.exists(p):
        bak = p + ".old"
        try:
            if os.path.exists(bak):
                os.remove(bak)
            os.rename(p, bak)
            print(f"📦 الجلسة القديمة اتنقلت لـ {bak}")
        except Exception as e:
            print(f"⚠️ مقدرتش أنقل {p}: {e} — اقفل أي بايثون شغّال الأول")
            sys.exit(1)

from telethon.sync import TelegramClient
print(f"🔑 إنشاء جلسة جديدة: {name}")
print("   هيُطلب منك رقم التليفون بصيغة دولية، وبعدها كود هيوصلك على تيليجرام.")
with TelegramClient(name, api_id, api_hash) as client:
    me = client.get_me()
    print(f"✅ تم تسجيل الدخول: {me.first_name} ({me.phone})")
    dialogs = client.get_dialogs(limit=200)
    print(f"✅ الجلسة شايفة {len(dialogs)} محادثة/قناة — جاهزة للبوت")
print("🏁 خلصنا — شغّل البوتات: schtasks /run /tn \"MYBOT_AutoStart\"")
