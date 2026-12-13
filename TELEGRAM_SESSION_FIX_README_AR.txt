إصلاح Telegram Session للـ 7 بوتات
===================================

المهم:
لا يمكن تشغيل 7 عمليات Telethon على نفس ملف .session حرفياً؛ لأنه SQLite
وسيظهر database is locked. الحل هنا يعطيك تسجيل دخول واحد وحساب Telegram واحد،
لكن ينشئ 7 نسخ مستقلة من ملف الجلسة، نسخة لكل بوت.

الخطوات:
1) شغّل stop_all.bat وانتظر حتى تختفي كل عمليات python.exe الخاصة بالبوت.
2) احذف ملفات run\\*.pid القديمة فقط لو تأكدت أن البوتات متوقفة.
3) شغّل:
   python setup_one_telegram_login.py
4) أدخل رقم الهاتف والكود وكلمة مرور التحقق بخطوتين عند الطلب.
5) شغّل START.bat.

الجلسات ستوجد داخل مجلد sessions:
- session_exness.session
- session_valetax.session
- session_vantage.session
- session_xlence.session
- session_supremefx.session
- session_weltrade.session
- session_justmarkets.session

التعديلات:
- مسار session مطلق ومستقل لكل بوت.
- منع تشغيل نسختين من نفس البوت بواسطة PID lock.
- تعطيل telegram_catchup الدوري الذي كان يعمل كل 25 ثانية.
- الإبقاء على auto_reconnect الطبيعي في Telethon.
