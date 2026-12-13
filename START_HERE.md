# MYBOT — طريقة التشغيل الكاملة
ابدأ من جذر المشروع بالأمر `python tools/demo.py` لمعاينة اللوحة ببيانات افتراضية، أو `python tools/check.py` لتشغيل الاختبارات. الأوامر دي لا تحتاج حسابات. قبل تشغيل أي بوت راجع الحساب التجريبي ومسار المنصة واضبط `DASHBOARD_HOST=127.0.0.1`. شغّل `python setup_one_telegram_login.py` مرة واحدة والبوتات متوقفة. راجع [دليل التشغيل](README.md) قبل تشغيل عدة حسابات.

## الخطوة 1: تثبيت المتطلبات

```powershell
cd C:\MYBOT
python -m pip install -r requirements.txt
```

## الخطوة 2: إعداد .env

```powershell
copy .env.template .env
notepad .env
```

اكتب:
```
TELEGRAM_API_ID=your_api_id
TELEGRAM_API_HASH=your_api_hash
ANTHROPIC_API_KEY=sk-ant-...
NOTIFY_CHAT_ID=your_chat_id
```

وكمان لكل بروكر هتستخدمه: `<BROKER>_LOGIN` و`<BROKER>_PASSWORD` و`<BROKER>_SERVER` (مثال: `EXNESS_LOGIN` / `EXNESS_PASSWORD` / `EXNESS_SERVER`).

وضيف قنوات التيليجرام بتاعتك في `CHANNELS` جوه ملف `bot_*.py` المناسب (رقم القناة : اسم للعرض). النسخة دي جاية من غير أي قنوات أو حسابات جاهزة.

## الخطوة 3: Redis اختياري للتشغيل الموزع فقط

ثبّت الحزم الإضافية بالأمر `python -m pip install -r requirements-optional.txt` لو هتستخدم الخدمات دي.

```powershell
net start Redis
redis-cli ping     # يرجع PONG ✅
```

## الخطوة 4: تشغيل البوتات

```powershell
# Terminal 1 — البوتات الرئيسية
cd C:\MYBOT
python watchdog.py
```

## الخطوة 5 (اختياري): Supervisor

```powershell
# Terminal 2
python mt5_supervisor.py
```

## الخطوة 6 (اختياري): Dashboard

```powershell
python -m pip install -r requirements-optional.txt
uvicorn dashboard_api:app --host 127.0.0.1 --port 8080
# افتح: http://localhost:8080
```

## الخطوة 7 (اختياري): Prometheus

```
http://localhost:9090   ← EXNESS
http://localhost:9091   ← VALETAX
...
http://localhost:9096   ← JUSTMARKETS
```

## Redis Persistence (مرة واحدة)

```powershell
.\setup_redis.bat
```

## Logs

```powershell
type C:\MYBOT\log_exness.txt | Select-Object -Last 50
type C:\MYBOT\log_weltrade.txt | Select-Object -Last 50
```

## إيقاف البوتات

```powershell
Ctrl+C   # في terminal الـ watchdog
```
