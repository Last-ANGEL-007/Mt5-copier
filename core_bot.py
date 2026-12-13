# -*- coding: utf-8 -*-
# ─── MYBOT core_bot.py — FINAL175 / V85.17 Channel Evidence Re-evaluation ───
__version__ = "FINAL175-V85.18-CASCADE-LIFECYCLE"
"""
============================================================
  core_bot.py — Logic مشترك لكل البوتات السبعة
  كل بوت يستدعي: run_bot(CONFIG, CHANNELS)
============================================================
"""

import asyncio, re, os, logging, traceback, unicodedata, hashlib, shutil

# Disable Windows QuickEdit before any console logging. A failed/missing guard
# never blocks startup; run_bot() falls back to file-only logging on Windows.
try:
    from console_guard import disable_quick_edit as _disable_quick_edit
    _CONSOLE_GUARD = _disable_quick_edit()
except Exception:
    _CONSOLE_GUARD = None

# Reporting is deliberately optional.  A damaged/unavailable ledger must never
# influence the trading decision itself.
try:
    import channel_weekly_ledger as _weekly_ledger
except ImportError:
    _weekly_ledger = None

# ── Health Metrics (module-level, always available) ──────────────────────────
try:
    from health_metrics import get_metrics, metrics_reporter
except ImportError:
    class _MetricsStub:
        def record_reconnect(self): pass
        def record_order(self, **k): pass
        def record_order_latency(self, latency_ms=0): pass
        def record_signal(self, **k): pass
        def record_execution(self): pass
        def record_sl_update(self, **k): pass
        def record_worker_crash(self, **k): pass
    def get_metrics(tag=""): return _MetricsStub()
    async def metrics_reporter(tag="", interval=300):
        await asyncio.sleep(interval)

# safe_sleep defined here AND importable from async_utils
try:
    from async_utils import safe_sleep, sync_sleep
except ImportError:
    async def safe_sleep(seconds: float):
        await asyncio.sleep(seconds)
    def sync_sleep(seconds: float):
        import time; time.sleep(seconds)

# Reconciliation engine — فحص drift عند الإقلاع (اختياري، مع fallback)
try:
    from reconciliation import reconcile_positions as _reconcile_positions
except ImportError:
    _reconcile_positions = None

# Graceful shutdown — إغلاق نظيف عند Ctrl+C / إيقاف (اختياري، مع fallback)
try:
    from graceful_shutdown import graceful_shutdown as _graceful_shutdown
except ImportError:
    _graceful_shutdown = None

import json, urllib.request
import pathlib
from asyncio import Lock
from threading import Lock as ThreadLock

_state_lock = ThreadLock()  # حماية المتغيرات المشتركة من run_in_executor
from datetime import datetime, timezone
from dotenv import load_dotenv
from telethon import TelegramClient, events
from telethon.tl.functions import PingRequest
from telethon.tl.types import MessageMediaPhoto, MessageMediaDocument
import MetaTrader5 as mt5
from PIL import Image, ImageEnhance
import pytesseract, io
import time as _time_module
import threading as _threading_mod

# ── MT5 Thread-Safety Lock (نقطة 14) ─────────────────────────────────────────
# الـ MetaTrader5 Python bridge مش مضمون إنه thread-safe. place() بيشتغل في
# executor thread بينما المونيتر بيعدّل SL/TP في الـ event loop. النتيجة كانت
# أحياناً "trade context busy" أو retcode غريب أو تعديل SL/TP بيفشل. الحل:
# قفل عام حوالين أوامر الكتابة (order_send). دالة wrapper واحدة بتاخد القفل
# فينفّذ أمر واحد في كل مرة. القراءة (positions_get) مش محتاجة قفل.
_mt5_write_lock = _threading_mod.RLock()

def _mt5_order_send(req):
    """نداء order_send آمن مع القفل — يمنع تضارب الـ threads على MT5."""
    with _mt5_write_lock:
        return mt5.order_send(req)

load_dotenv()

# Tesseract path — resolve safely and disable OCR cleanly when the native binary
# is missing.  pytesseract alone is not enough; Windows needs tesseract.exe.
def _resolve_tesseract_cmd() -> str:
    candidates = []
    env_path = (os.getenv("TESSERACT_PATH", "") or "").strip().strip('"')
    if env_path:
        candidates.append(env_path)
    auto = shutil.which("tesseract")
    if auto:
        candidates.append(auto)
    if os.name == "nt":
        candidates.extend([
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            str(pathlib.Path(os.getenv("LOCALAPPDATA", "")) / "Programs" / "Tesseract-OCR" / "tesseract.exe"),
        ])
    else:
        candidates.extend(["/usr/bin/tesseract", "/usr/local/bin/tesseract"])
    seen = set()
    for item in candidates:
        if not item:
            continue
        norm = os.path.abspath(os.path.expandvars(os.path.expanduser(item)))
        if norm in seen:
            continue
        seen.add(norm)
        if os.path.isfile(norm):
            return norm
    return ""

TESSERACT_CMD = _resolve_tesseract_cmd()
TESSERACT_AVAILABLE = bool(TESSERACT_CMD)
_ocr_missing_warned = False
if TESSERACT_AVAILABLE:
    pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD

_api_id_raw = os.getenv("TELEGRAM_API_ID","")
if not _api_id_raw or not _api_id_raw.strip().isdigit():
    raise SystemExit("❌ TELEGRAM_API_ID مش موجود في .env أو مش رقم")
API_ID   = int(_api_id_raw)
API_HASH = os.getenv("TELEGRAM_API_HASH","")
if not API_HASH:
    raise SystemExit("❌ TELEGRAM_API_HASH مش موجود في .env")
PHONE    = os.getenv("TELEGRAM_PHONE")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
OPENAI_API_KEY    = os.getenv("OPENAI_API_KEY", "")
AI_PARSER_PROVIDER = os.getenv("AI_PARSER_PROVIDER", "auto").strip().lower()
OPENAI_PARSER_MODEL = os.getenv("OPENAI_PARSER_MODEL", "gpt-5-mini").strip() or "gpt-5-mini"
ANTHROPIC_PARSER_MODEL = os.getenv("ANTHROPIC_PARSER_MODEL", "claude-haiku-4-5").strip() or "claude-haiku-4-5"
AI_PARSER_FAILOVER = os.getenv("AI_PARSER_FAILOVER", "true").strip().lower() in ("1", "true", "yes", "on")
try:
    OPENAI_429_COOLDOWN_SEC = max(300, int(float(os.getenv("OPENAI_429_COOLDOWN_SEC", "1800"))))
except Exception:
    OPENAI_429_COOLDOWN_SEC = 1800
NOTIFY_CHAT_ID    = os.getenv("NOTIFY_CHAT_ID", "")

# ── Globals — تتحدد عند استدعاء run_bot() ──────────────────────────────────
BOT_TAG              = ""
MT5_LOGIN            = 0
MT5_PASSWORD         = ""
MT5_SERVER           = ""
MT5_PATHS            = []
_mt5_authenticated   = False
LOT_SIZE             = 0.01
MAX_TRADES           = 25
MAX_TRADE_LOSS       = 7.0    # V85.18: سقف مستقل لكل أمر (لا يوجد سقف مجمع)
# ── وضع التنفيذ ──────────────────────────────────────────────────────────
# النسخة دي LOCAL-ONLY: البوت بينفّذ الصفقات بنفسه. وضع "publish" (نشر على
# Redis والتنفيذ بالـ workers) مش متطبّق في الكود ده — مفيش نشر فعلي ولا guard.
# لو حطيت EXECUTION_MODE=publish في .env، البوت هيحذّرك بصوت عالي ويفضل يشتغل
# local (مايسكتش على وضع مكسور). publish محتاج patch منفصل لو احتجته مستقبلاً.
EXECUTION_MODE       = os.getenv("EXECUTION_MODE", "local").strip().lower()
if EXECUTION_MODE != "local":
    print(f"⚠️ EXECUTION_MODE={EXECUTION_MODE} مش متطبّق (النسخة local-only) — "
          f"البوت هيشتغل local. متشغّلش worker_parser/worker_executor لوحدهم.")
    EXECUTION_MODE   = "local"
# سلوك فشل فحص حد الخسارة (أمان الحساب الحقيقي):
#   true  = لو الفحص نفسه فشل، البوت يوقف التداول احتياطياً (الافتراضي) — مش
#           يكمّل وهو مش متأكد إنه تحت الحد اليومي.
#   false = يكمّل التداول لو الفحص فشل (يتجنّب التوقف بخطأ عابر).
# قابل للتغيير من .env لو احتجت تجرب.
DAILY_LOSS_FAIL_CLOSED = os.getenv("DAILY_LOSS_FAIL_CLOSED", "true").strip().lower() in ("1", "true", "yes", "on")

def _env_float(name, default):
    try:
        return float(os.getenv(name, str(default)).strip())
    except Exception:
        return float(default)

def _env_int(name, default):
    try:
        return int(float(os.getenv(name, str(default)).strip()))
    except Exception:
        return int(default)

MAX_RISK_PCT         = 1.0    # FIX: قيمة افتراضية — كانت بتتعرف بس جوا run_bot()
MARGIN_RETRY_COOLDOWN_SEC = _env_float("MARGIN_RETRY_COOLDOWN_SEC", 300.0)
BLEED_BLOCK_USD      = 10.0   # 🛡️ فلتر النزيف: لو المفتوحين بنفس الاتجاه خسرانين
                              # مجتمعين أكتر من كده → مفيش دخول جديد بنفس الاتجاه
                              # → NameError لو place()/update اتندوا قبلها (worker_executor)
MAX_DAILY_LOSS       = 50.0
# ── Active Stop: قفل مبكر للصفقة الخاسرة ──────────────────────────────────
# لو خسارة الصفقة الحالية عدّت الحد ده → اقفلها فوراً بدل ما تستنى الستوب
# الكامل ($12). الفرضية (مدعومة بتحليل اللوج): الصفقات اللي بتعدّي -$6 في
# السكالب نادراً بترجع للربح. 0 = مُعطّل. قابل للإعداد per-bot.
ACTIVE_STOP_USD      = _env_float("ACTIVE_STOP_USD", 5.0)    # حد الخسارة الداخلي المستهدف — 0 = إيقاف
ACTIVE_STOP_TRIGGER_USD = _env_float("ACTIVE_STOP_TRIGGER_USD", 4.5)  # ابدأ الإغلاق قبل -$5 لتقليل الانزلاق
# V47: حد أدنى إلزامي 8 دقائق. النسخ القديمة من .env فيها ACTIVE_STOP_MIN_AGE=5.0،
# وكانت تتغلب على القيمة الافتراضية الجديدة وتغلق الصفقات بعد ثوانٍ.
ACTIVE_STOP_MIN_AGE_FLOOR = 480.0
_ACTIVE_STOP_MIN_AGE_REQUESTED = _env_float("ACTIVE_STOP_MIN_AGE", ACTIVE_STOP_MIN_AGE_FLOOR)
ACTIVE_STOP_MIN_AGE = max(ACTIVE_STOP_MIN_AGE_FLOOR, _ACTIVE_STOP_MIN_AGE_REQUESTED)
ACTIVE_STOP_CHANNEL_SL_RATIO = _env_float("ACTIVE_STOP_CHANNEL_SL_RATIO", 0.75)  # إنذار فقط عند 75% من مخاطرة الدخول الأصلية
ACTIVE_STOP_CONFIRM_RATIO = _env_float("ACTIVE_STOP_CONFIRM_RATIO", 0.90)  # إغلاق برمجي بعد تأكيد عند 90%
ACTIVE_STOP_HARD_RATIO = _env_float("ACTIVE_STOP_HARD_RATIO", 0.97)  # حزام MT5 قريب من SL القناة، من غير خنق التذبذب
ACTIVE_STOP_CONFIRM_SEC = _env_float("ACTIVE_STOP_CONFIRM_SEC", 60.0)  # استمرار الخسارة الشديدة دقيقة كاملة
ACTIVE_STOP_FALLBACK_USD = _env_float("ACTIVE_STOP_FALLBACK_USD", 7.00)  # لو مفيش SL صالح: نفس سقف التذكرة
COUNTER_TREND_LOT_FACTOR = _env_float("COUNTER_TREND_LOT_FACTOR", 1.00)
# V85.12: trend remains an observation, never a side/risk override.  Explicit
# channel BUY/SELL keeps the full configured risk even when M1 and M5 oppose it.
COUNTER_TREND_RISK_FACTOR = _env_float(
    "COUNTER_TREND_RISK_FACTOR", 1.00
)
ACTIVE_STOP_DEVIATION = _env_int("ACTIVE_STOP_DEVIATION", 300)    # deviation أوسع للذهب وقت الإغلاق الطارئ
# عدّادات الـ Active Stop (للتقرير اليومي — نقيس فعالية الميزة)
_active_stop_stats   = {"total": 0, "saved_usd": 0.0,
                        "was_profit": 0,   # كانت في ربح قبل القفل (مراجعة)
                        "pure_loss": 0}    # خسارة خالصة (القفل صح)
# V85.16: تأكيد زمني + مرجع مخاطرة ثابت + SL فعلي احتياطي. لمسة 75%
# لا تغلق الصفقة، وتحريك الحزام لا يعيد تصغير المرجع في الدورة التالية.
_active_stop_breach_since = {}
_active_stop_hard_set = set()
_position_age_clock_warned = set()
MAX_TRADES_PER_CHANNEL = 3
PENDING_ORDER_TTL_MIN = _env_float("PENDING_ORDER_TTL_MIN", 5.0)  # configurable; default preserves scalp policy
CHANNELS             = {}
COMMENT_TO_CHANNEL   = {}
log                  = logging.getLogger("bot")
client               = None   # TelegramClient — يتحدد في main()

# ── Symbols ────────────────────────────────────────────────────────────────
GOLD_SYMBOLS    = ["XAUUSD", "XAUUSDm", "XAUUSD.m", "XAUUSD.vnw", "XAUUSD.gc", "GOLD"]
PREFERRED_GOLD_SYMBOL = None   # per-bot override; VALETAX uses XAUUSD.vnw
ALLOWED_SYMBOLS     = None   # يُعيَّن من run_bot() ← None = كل الرموز مسموحة
GOLD_ONLY           = False  # لو True → XAU فقط (تجاهل GBPUSD/CHFJPY/etc)
BYPASS_DAILY_LOSS   = set()  # channels تفتح حتى بعد daily loss limit
VIP_CHANNELS        = set()  # explicit channel-exposure bypass, configured per bot
_reverse_on_sl      = {}     # {chat_id: {"action":"BUY/SELL","expires":timestamp}}
_placing_lock   = set()
# FIX (نقطة 6): أهداف TP للأوامر LIMIT لحد ما تتفعّل وتبقى صفقة.
# {order_ticket: {chat_id, symbol, action, entry, sl, tps, ts}}
_pending_limit_tps: dict = {}
# (الـ locks والـ queues بتتعرّف في main() — انظر تحت)
# ── Symbol Aliases — أسماء القنوات → أسماء الـ MT5 ──────────────────────────
SYMBOL_ALIASES = {
    "GOLD": None,   # يتعبأ في run_bot() من gold_sym
    "XAU" : None,
    "XAUUSD": None,
    "NAS100" : "USTEC",
    "SPX500" : "SP500",
    "US500"  : "SP500",
    "US30"   : "DJ30",
    "DOW"    : "DJ30",
    "OIL"    : "USOIL",
    "SILVER" : "XAGUSD",
}

VALID_SYMBOLS = ["XAUUSD","XAUUSDm","XAUUSD.m","XAUUSD.gc","EURUSD","GBPUSD",
                 "USDJPY","GBPJPY","AUDUSD","USDCAD","USDCHF","NZDUSD","EURJPY",
                 "US30","NAS100","US500","BTCUSD","BTCUSD.m","ETHUSD","XAGUSD"]

# ── DEPRECATED: BUY_KEYWORDS/SELL_KEYWORDS ─────────────────────────────────
# هذه القوائم كانت تُستخدم في parse() لكن تم استبدالها بـ Context-Aware Detection
# الكود الجديد في parse() يستخدم _EN_STRONG_BUY/_AR_STRONG_BUY/WEAK_BUY وغيرها
# مُحتفظ بها فقط كمرجع — لا تستخدمها في كود جديد
BUY_KEYWORDS  = ["BUY NOW","BUY GOLD NOW","GOLD BUY NOW","GOLD BUY","BUY XAU",
                 "XAU BUY","BUY XAUUSD","BUY","LONG","شراء الان","شراء الآن",
                 "شراء الأن","خد شراء","خذ شراء","ادخل شراء","ادخلها","شراء من منطقة",
                 "شرا","شِرا","شتري","اشتري","اشترى","نشتري","نشترى","دخول شراء","دخول شرا","شتري الذهب"]
SELL_KEYWORDS = ["SELL NOW","SELL GOLD NOW","GOLD SELL NOW","GOLD SELL","SELL XAU",
                 "XAU SELL","SELL XAUUSD","SELL","SHORT","بيع الان","بيع الآن","بيع الأن","خد بيع",
                 "خذ بيع","ادخل بيع","دخول بيع","دخول بيع الان","دخول بيع الآن","بيع","بيع من منطقة",
                 "ابيع","نقفل شراء","اغلق شراء"]
# ملاحظة: "نبيع"/"نبع" أُزيلوا — false positive في الإعلانات
BUY_LIMIT_KEYWORDS  = ["BUY LIMIT","شراء معلق","طلب معلق","نعلق طلب","ونعلق طلب","شراء معلق وليست شراء الان"]
SELL_LIMIT_KEYWORDS = ["SELL LIMIT","بيع معلق","عرض معلق","نعلق عرض","نعلق العرض","ونعلق عرض","بيع معلق وليست بيع الان"]

# ── State ───────────────────────────────────────────────────────────────────
_trailing_state = {}
_recent_signals = {}  # {chat_id: {action:str, entry:float, ts:float}}
_ch_quality:      dict = {}    # {chat_id: {"total":0,"exec":0,"ts":0}} — جودة القنوات
_silenced_channels: set = set()
CHANNEL_LABELS = {}  # active + retired names keyed by actual Telegram channel ID  # قنوات منخفضة الجودة → تُكتفى بـ spam filter
_ch_exec_cooldown: dict = {}     # {(ch_id, action): last_exec_ts} — منع إعادة الدخول بعد صفقة مباشرة
_redis_bus = None                # يتحدد في main() بعد اتصال Redis
CH_EXEC_COOLDOWN_SEC = 200       # قناة التعزيز يمكن إعفاؤه؛ باقي القنوات 200 ثانية
NO_COOLDOWN_CHANNELS: set = set()
CONTEXTUAL_SHORT_PRICE_CHANNELS: set = set()  # قنوات تستخدم 87/82/84/92 كسعر مختصر
SPLIT_SIGNAL_CHANNELS: set = set()  # قنوات ترسل الاتجاه ثم الدخول/SL في رسائل منفصلة
CONTEXTUAL_REENTRY_CHANNELS: set = set()  # قنوات تسمح بعبارات إعادة دخول بدون تكرار الاتجاه
REENTRY_CONTEXT_TTL_SEC = _env_float("REENTRY_CONTEXT_TTL_SEC", 1800.0)

# V79: channels that publish daily BUY/SELL zones, then confirm a live entry
# with an MT4/MT5 screenshot.  Zone text is stored per channel/day and a
# screenshot is accepted only when its detected open price belongs to today's
# matching zone.  Other channels never enter this branch.
ZONE_SCREENSHOT_CHANNELS: set = set()
ZONE_SCREENSHOT_CONTEXT_TTL_SEC = _env_float("ZONE_SCREENSHOT_CONTEXT_TTL_SEC", 86400.0)
ZONE_SCREENSHOT_MATCH_TOLERANCE = _env_float("ZONE_SCREENSHOT_MATCH_TOLERANCE", 0.75)
ZONE_SCREENSHOT_TZ_OFFSET_HOURS = _env_float("ZONE_SCREENSHOT_TZ_OFFSET_HOURS", 3.0)
# No shared fallback filename is allowed. run_bot() assigns the exact per-bot
# path before any context is loaded: zone_screenshot_context_{BOT_TAG}.json.
_ZONE_SCREENSHOT_CONTEXT_FILE = None
_zone_screenshot_context: dict = {}
_zone_screenshot_seen: dict = {}

# V80: optional automatic fallback when the zone channel does not publish a
# terminal screenshot.  A trade is queued only after a CLOSED M1 candle enters
# a zone and closes back outside it in the rejection direction.  The normal
# parser/trend/late/risk/margin/guard pipeline remains authoritative.
ZONE_AUTO_WATCH_CHANNELS: set = set()
# V85.6: channels whose daily levels are context only.  They may execute from
# an explicit BUY/SELL command or a verified CURRENT OPEN position screenshot,
# but a candle-only watcher event can never open a trade for them.
ZONE_CONFIRMATION_ONLY_CHANNELS: set = set()
ZONE_AUTO_WATCH_INTERVAL_SEC = _env_float("ZONE_AUTO_WATCH_INTERVAL_SEC", 1.0)
ZONE_AUTO_MIN_PENETRATION = _env_float("ZONE_AUTO_MIN_PENETRATION", 0.20)
ZONE_AUTO_MIN_BODY = _env_float("ZONE_AUTO_MIN_BODY", 0.25)
ZONE_AUTO_MAX_CANDLE_RANGE = _env_float("ZONE_AUTO_MAX_CANDLE_RANGE", 6.0)
ZONE_AUTO_MAX_ENTRY_DISTANCE = _env_float("ZONE_AUTO_MAX_ENTRY_DISTANCE", 1.50)
ZONE_AUTO_BREAKOUT_BUFFER = _env_float("ZONE_AUTO_BREAKOUT_BUFFER", 0.20)
ZONE_AUTO_RETRY_SEC = _env_float("ZONE_AUTO_RETRY_SEC", 1800.0)
_zone_auto_last_bar: dict = {}
_zone_auto_warning_ts: dict = {}

AGAIN_ENTRY_CHANNELS: set = set()  # قنوات تستخدم BUY/SELL NOW AGAIN كسجل جديد
PIVOT_CHANNELS: set = set()        # قنوات تستخدم صيغة الخلاصة فوق/تحت pivot
TREND_FILTER_BYPASS_CHANNELS: set = set()  # V62: قنوات موثوقة تنفذ MARKET بدون فلتر M1/M5
STRICT_TREND_CHANNELS: set = set()       # legacy config key; V85.8 reporting watchlist
SHADOW_CHANNELS: set = set()             # تُحلل وتُقاس، لكن لا ترسل أوامر MT5
SOURCE_EXPOSURE_CLUSTERS: list = []      # عائلات مصادر مترابطة بسقف تعرض مشترك
_SOURCE_CLUSTER_BY_CHANNEL: dict = {}
EXPLICIT_ADDITIONAL_BYPASS_COOLDOWN = False
PIVOT_CONFIRM_SEC = 120.0

# ── V57/V85.8 Capital Protection ─────────────────────────────────────────
# كل أمر منفرد يظل 0.01. ابتداءً من V85.8، $7 هي ميزانية
# مجموعة الإشارة كاملة لا ميزانية كل Ticket داخل نفس رسالة Telegram.
# لا يوجد إيقاف للبوت؛ القناة فقط تتوقف ساعتين بعد 4 خسائر متتالية حقيقية.
STRONG_CHANNELS: set = set()
# V60: اختيارات مخاطرة خاصة لقنوات لها أسلوب دخول متدرج (مثل قناة التعزيز).
# القيم دي لا تغيّر بقية القنوات؛ كل أمر يظل بحد أقصى 0.01 lot.
CHANNEL_MAX_TRADE_LOSS: dict = {}       # {chat_id: max_loss_usd}
CHANNEL_ACTIVE_STOP_PROFILES: dict = {} # {chat_id: {min_age,warn_ratio,confirm_ratio,hard_ratio,confirm_sec,fallback_usd}}
NORMAL_MAX_TRADE_LOSS = 7.0
STRONG_MAX_TRADE_LOSS = 7.0
CHANNEL_LOSS_STREAK_LIMIT = 4
CHANNEL_LOSS_PAUSE_HOURS = 2.0
CHANNEL_LOSS_TOLERANCE_USD = 0.10
_channel_loss_pause_until: dict = {}  # {chat_id: unix_ts}
_channel_loss_streak: dict = {}       # {chat_id: consecutive_real_losses}
_CHANNEL_PAUSE_FILE = pathlib.Path("channel_loss_pause.json")
TREND_CONFIRM_SEC = 20.0
LATE_ENTRY_MARKET_MAX_DISTANCE = 1.50
LATE_ENTRY_RETEST_MAX_DISTANCE = 3.00
# Optional channel-scoped continuation profiles. A profiled MARKET signal that
# has moved favourably beyond the normal chase distance may become a LIMIT at
# the stated entry, never a chased MARKET order. Profiles are loaded per bot.
CHANNEL_LATE_RETEST_PROFILES: dict = {}
AUTO_CASCADE_ENABLED = False  # التعزيز لا يبدأ من الصفقة تلقائياً؛ فقط بأمر صريح من القناة

# Kept as a compatibility placeholder for older audit/state files.  V85.12
# deliberately has no shared risk reservation between tickets: every admitted
# order receives its own channel ceiling.
_signal_group_risk_state: dict = {}
_signal_group_risk_lock = _threading_mod.RLock()
_source_cluster_admission_lock = _threading_mod.RLock()
_ledger_last_warning_ts = 0.0
_periodic_hb_active = False

# ── V85.17: guarded Shadow Re-entry re-evaluation ──────────────────────────
# A Profit-Lock exit below $1 may have been normal gold noise rather than the
# end of the provider's idea.  EXNESS can observe one hypothetical retry after
# a $0.35 directional reclaim plus a CLOSED M1 candle in the original side.
# This trial is deliberately analytics-only: it never calls place/order_send.
SHADOW_REENTRY_ENABLED = False
SHADOW_REENTRY_TRIAL_DAYS = 3.0
SHADOW_REENTRY_POLICY_ID = "LEGACY"
SHADOW_REENTRY_MIN_PROFIT_USD = 0.0
SHADOW_REENTRY_MAX_PROFIT_USD = 1.0
SHADOW_REENTRY_RECLAIM_USD = 0.35
SHADOW_REENTRY_ARM_TTL_SEC = 300.0
SHADOW_REENTRY_EVAL_SEC = 1800.0
SHADOW_REENTRY_RISK_USD = 7.0
SHADOW_REENTRY_MAX_RESULTS = 500
_SHADOW_REENTRY_FILE = pathlib.Path("shadow_reentry_state.json")
_shadow_reentry_lock = _threading_mod.RLock()
_shadow_reentry_state = {
    "policy_id": "",
    "trial_started_at": 0.0,
    "trial_complete_logged": False,
    "items": {},
    "results": [],
}

_TELEGRAM_FRESHNESS_LEASE_FILE = pathlib.Path(
    "telegram_freshness_recovery.lock"
)
_telegram_freshness = {
    "state": "STARTING",
    "reason": "client_starting",
    "changed_ts": _time_module.time(),
    "last_update_ts": 0.0,
    "last_good_update_ts": 0.0,
    "last_recovery_ts": 0.0,
    "last_lag_sec": 0.0,
    "max_lag_sec": 0.0,
    "recoveries": 0,
}

_channel_trade_context: dict = {}  # {chat_id: {action,symbol,reference,ts,last_ticket}}
_CHANNEL_CONTEXT_FILE = pathlib.Path("channel_context.json")  # becomes per-bot in run_bot()

# Central daily entry quota — enforced inside place() so every entry path counts
# (normal signals, pivot, reverse, cascade and contextual reinforcements).
_DAILY_TRADE_QUOTA_FILE = pathlib.Path("daily_trade_quota.json")
_daily_trade_quota_day = -1
_daily_trade_quota_count = 0


def _write_daily_trade_quota_unlocked():
    try:
        payload = {
            "day": int(_daily_trade_quota_day),
            "count": int(_daily_trade_quota_count),
            "max": int(MAX_TRADES),
        }
        tmp = _DAILY_TRADE_QUOTA_FILE.with_suffix(_DAILY_TRADE_QUOTA_FILE.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _DAILY_TRADE_QUOTA_FILE)
    except Exception as exc:
        log.warning(f"⚠️ Daily trade quota save failed: {exc}")


def _reset_daily_trade_quota_unlocked():
    global _daily_trade_quota_day, _daily_trade_quota_count
    today = datetime.now().toordinal()
    if _daily_trade_quota_day != today:
        _daily_trade_quota_day = today
        _daily_trade_quota_count = 0
        _write_daily_trade_quota_unlocked()


def _load_daily_trade_quota():
    global _daily_trade_quota_day, _daily_trade_quota_count
    with _state_lock:
        today = datetime.now().toordinal()
        try:
            if _DAILY_TRADE_QUOTA_FILE.exists():
                raw = json.loads(_DAILY_TRADE_QUOTA_FILE.read_text(encoding="utf-8") or "{}")
                if int(raw.get("day", -1)) == today:
                    _daily_trade_quota_day = today
                    _daily_trade_quota_count = max(0, int(raw.get("count", 0) or 0))
                else:
                    _daily_trade_quota_day = today
                    _daily_trade_quota_count = 0
                    _write_daily_trade_quota_unlocked()
            else:
                _daily_trade_quota_day = today
                _daily_trade_quota_count = 0
        except Exception as exc:
            _daily_trade_quota_day = today
            _daily_trade_quota_count = 0
            log.warning(f"⚠️ Daily trade quota load failed: {exc}")


def _reserve_daily_trade_slot() -> bool:
    """Atomically reserve one successful-order slot before MT5 order_send."""
    global _daily_trade_quota_count
    if int(MAX_TRADES or 0) <= 0:
        return True
    with _state_lock:
        _reset_daily_trade_quota_unlocked()
        if _daily_trade_quota_count >= int(MAX_TRADES):
            return False
        _daily_trade_quota_count += 1
        _write_daily_trade_quota_unlocked()
        return True


def _release_daily_trade_slot():
    """Release a reservation when all broker execution attempts fail."""
    global _daily_trade_quota_count
    if int(MAX_TRADES or 0) <= 0:
        return
    with _state_lock:
        _reset_daily_trade_quota_unlocked()
        _daily_trade_quota_count = max(0, _daily_trade_quota_count - 1)
        _write_daily_trade_quota_unlocked()


def _daily_trade_quota_status():
    with _state_lock:
        _reset_daily_trade_quota_unlocked()
        return int(_daily_trade_quota_count), int(MAX_TRADES)


def _reconcile_daily_trade_quota():
    """Best-effort startup reconciliation from today's opening deals/orders."""
    global _daily_trade_quota_count
    if int(MAX_TRADES or 0) <= 0:
        return
    try:
        srv_now = _mt5_server_now()
        start_epoch = (int(srv_now) // 86400) * 86400
        start = _server_epoch_to_dt(start_epoch)
        end = _server_epoch_to_dt(srv_now + 60)
        deals = mt5.history_deals_get(start, end) or []
        opened_ids = set()
        for d in deals:
            if getattr(d, "entry", None) != 0 or not _is_our_position(d):
                continue
            key = int(getattr(d, "position_id", 0) or getattr(d, "order", 0) or getattr(d, "ticket", 0) or 0)
            if key:
                opened_ids.add(key)
        pending_ids = set()
        for o in (mt5.orders_get() or []):
            if not _is_our_position(o):
                continue
            if float(getattr(o, "time_setup", 0) or 0) >= float(start_epoch):
                pending_ids.add(int(getattr(o, "ticket", 0) or 0))
        observed = len(opened_ids) + len({x for x in pending_ids if x and x not in opened_ids})
        with _state_lock:
            _reset_daily_trade_quota_unlocked()
            if observed > _daily_trade_quota_count:
                _daily_trade_quota_count = observed
                _write_daily_trade_quota_unlocked()
        log.info(f"🔢 Daily entry quota [{BOT_TAG}] | {_daily_trade_quota_count}/{MAX_TRADES} reconciled")
    except Exception as exc:
        log.warning(f"⚠️ Daily entry quota reconcile failed: {exc}")
_trail_activated_global = {}  # {ticket: True} — persistent across sessions
_atr_cache: dict = {}         # {symbol: (value, ts)} — cache 30s


def _max_loss_for_channel(chat_id) -> float:
    """Independent risk ceiling for one admitted MT5 order."""
    try:
        if chat_id is not None and int(chat_id) in CHANNEL_MAX_TRADE_LOSS:
            return max(0.10, float(CHANNEL_MAX_TRADE_LOSS[int(chat_id)]))
        return float(STRONG_MAX_TRADE_LOSS if chat_id in STRONG_CHANNELS
                     else NORMAL_MAX_TRADE_LOSS)
    except Exception:
        return float(MAX_TRADE_LOSS)


def _signal_group_id(chat_id, message_id=None, text="") -> str:
    """Build one stable id for all tickets originating from one message."""
    if message_id is not None:
        seed = f"{BOT_TAG}:{int(chat_id)}:{message_id}"
    else:
        # Synthetic/legacy triggers do not always have a Telegram id.  A fresh
        # nonce avoids incorrectly sharing risk with a later identical event.
        seed = f"{BOT_TAG}:{int(chat_id)}:{_time_module.time_ns()}:{text}"
    return hashlib.sha1(seed.encode("utf-8", errors="replace")).hexdigest()[:24]


def _stamp_signal_group_budget(sigs, chat_id, group_id):
    """Attach audit metadata without sharing risk between the message legs."""
    entries = [
        sig for sig in list(sigs or [])
        if str((sig or {}).get("action") or "").upper() in ("BUY", "SELL")
    ]
    if not entries:
        return list(sigs or [])
    channel_ceiling = max(0.10, float(_max_loss_for_channel(chat_id)))
    size = len(entries)
    # V85.12 user policy: no aggregate cap.  A two-leg message therefore has
    # a theoretical $14 allowance when the per-order ceiling is $7.
    leg_budget = channel_ceiling
    total = channel_ceiling * size
    token = hashlib.sha1(
        f"{BOT_TAG}:{chat_id}:{group_id}:{size}:{total:.8f}".encode("utf-8")
    ).hexdigest()
    for index, sig in enumerate(entries, 1):
        sig["_signal_group_id"] = str(group_id)
        sig["_signal_group_size"] = int(size)
        sig["_signal_group_seq"] = int(index)
        sig["_signal_total_risk_budget"] = float(total)
        sig["_signal_leg_risk_budget"] = float(leg_budget)
        sig["_channel_risk_ceiling"] = float(channel_ceiling)
        sig["_signal_group_verified"] = token
    return list(sigs or [])


def _signal_risk_budget(sig, chat_id) -> float:
    """Return the full independent per-order ceiling."""
    return max(0.10, float(_max_loss_for_channel(chat_id)))


def _signal_group_remaining(sig, chat_id) -> float:
    """Compatibility helper: each order always has a fresh full ceiling."""
    return max(0.10, float(_max_loss_for_channel(chat_id)))


def _reserve_signal_group_risk(sig, chat_id, amount):
    """Validate one order independently; no cross-ticket reservation exists."""
    try:
        requested = max(0.0, float(amount))
        ceiling = max(0.10, float(_max_loss_for_channel(chat_id)))
    except (TypeError, ValueError):
        return False, None, 0.0
    allowed = requested > 0 and requested <= ceiling + 0.01
    return allowed, None, max(0.0, ceiling - requested)


def _release_signal_group_risk(reservation):
    """Compatibility no-op: V85.12 does not reserve shared group risk."""
    return None


def _restore_open_signal_group_risk(live_tickets=None):
    """Clear obsolete shared reservations from versions before V85.12."""
    with _signal_group_risk_lock:
        _signal_group_risk_state.clear()
    log.info(
        f"🧮 Per-order risk mode [{BOT_TAG}] | shared_group_cap=OFF"
    )
    return True


def _ledger_event(event_type, **kwargs):
    """Best-effort reporting hook; never participates in a trade decision."""
    global _ledger_last_warning_ts
    if _weekly_ledger is None:
        return False
    try:
        recorded = bool(_weekly_ledger.record(event_type, **kwargs))
        if recorded:
            return True
        now = _time_module.time()
        if now - _ledger_last_warning_ts >= 300:
            _ledger_last_warning_ts = now
            log.warning(
                f"⚠️ Weekly ledger write unavailable [{BOT_TAG}] | "
                f"event={event_type}; trading continues"
            )
    except Exception as exc:
        now = _time_module.time()
        if now - _ledger_last_warning_ts >= 300:
            _ledger_last_warning_ts = now
            log.warning(
                f"⚠️ Weekly ledger write failed [{BOT_TAG}] | "
                f"event={event_type} error={exc}; trading continues"
            )
        return False
    return False


def _configure_source_exposure_clusters(raw_clusters):
    """Normalize configured related-source families and reject overlaps."""
    clusters = []
    by_channel = {}
    for index, raw in enumerate(list(raw_clusters or []), 1):
        try:
            item = dict(raw or {})
            channels = {int(value) for value in item.get("channels", set())}
            if len(channels) < 2:
                continue
            name = str(item.get("name") or f"cluster_{index}")
            max_open = max(1, int(item.get("max_open", 1)))
        except (TypeError, ValueError):
            continue
        for channel_id in channels:
            if channel_id in by_channel:
                raise RuntimeError(
                    f"source exposure channel {channel_id} appears in both "
                    f"{by_channel[channel_id]['name']} and {name}"
                )
        cluster = {"name": name, "channels": channels, "max_open": max_open}
        clusters.append(cluster)
        for channel_id in channels:
            by_channel[channel_id] = cluster
    return clusters, by_channel


def _source_cluster_exposure(chat_id):
    """Return (blocked, reason, details) for a related-source exposure cap.

    MT5 read failure is fail-closed because an unknown existing exposure is
    exactly the condition this guard is intended to prevent.
    """
    try:
        cluster = _SOURCE_CLUSTER_BY_CHANNEL.get(int(chat_id))
    except (TypeError, ValueError):
        cluster = None
    if not cluster:
        return False, "not_clustered", {}
    try:
        positions = mt5.positions_get()
        orders = mt5.orders_get()
        if positions is None or orders is None:
            return True, "mt5_exposure_read_failed", {
                "cluster": cluster["name"], "count": None,
                "max_open": cluster["max_open"],
            }
        matches = []
        for obj in list(positions) + list(orders):
            owner = next(
                (
                    channel_id
                    for channel_id in cluster["channels"]
                    if is_position_for_channel(obj, channel_id)
                ),
                None,
            )
            if owner in cluster["channels"]:
                matches.append({
                    "ticket": int(getattr(obj, "ticket", 0) or 0),
                    "channel_id": int(owner),
                })
        # The cluster prevents copied exposure from a *different* feed.  It
        # must not turn into a same-channel re-entry ban: a second call from
        # the original provider may be an intentional reinforcement.
        other_source_matches = [
            item for item in matches
            if int(item["channel_id"]) != int(chat_id)
        ]
        same_source_matches = [
            item for item in matches
            if int(item["channel_id"]) == int(chat_id)
        ]
        blocked = len(other_source_matches) >= int(cluster["max_open"])
        return blocked, (
            "cluster_exposure_limit" if blocked else "cluster_capacity_available"
        ), {
            "cluster": cluster["name"],
            "count": len(other_source_matches),
            "max_open": int(cluster["max_open"]),
            "open": matches,
            "same_channel_open": same_source_matches,
            "other_channel_open": other_source_matches,
        }
    except Exception as exc:
        return True, f"cluster_exposure_error:{exc}", {
            "cluster": cluster["name"], "count": None,
            "max_open": cluster["max_open"],
        }


def _channel_exposure_verdict(chat_id):
    """Return (blocked, reason, details) for the per-channel open cap."""
    if chat_id is None or chat_id in VIP_CHANNELS:
        return False, "bypassed", {}
    try:
        positions = mt5.positions_get()
        orders = mt5.orders_get()
        if positions is None or orders is None:
            return True, "mt5_exposure_read_failed", {
                "count": None,
                "max_open": int(MAX_TRADES_PER_CHANNEL),
            }
        count = sum(
            1 for obj in list(positions) + list(orders)
            if is_position_for_channel(obj, chat_id)
        )
        details = {
            "count": int(count),
            "max_open": int(MAX_TRADES_PER_CHANNEL),
        }
        if count >= int(MAX_TRADES_PER_CHANNEL):
            return True, "channel_max_open", details
        return False, "below_cap", details
    except Exception as exc:
        return True, f"exposure_check_error:{exc}", {
            "count": None,
            "max_open": int(MAX_TRADES_PER_CHANNEL),
        }


def _risk_budget_price_distance(max_loss, lot_size, tick_value, tick_size):
    """Price distance whose loss equals ``max_loss`` for a fixed lot."""
    try:
        budget = max(0.0, float(max_loss))
        lot = max(0.0, float(lot_size))
        tick_value = float(tick_value)
        tick_size = float(tick_size)
        if tick_value > 0 and tick_size > 0 and lot > 0:
            value_per_price_unit = (tick_value / tick_size) * lot
            if value_per_price_unit > 0:
                return budget / value_per_price_unit
    except (TypeError, ValueError):
        return 0.0
    # Preserve the legacy generic fallback when a broker omits tick metadata.
    return budget / max(lot, 0.01)


def _risk_capped_sl_candidate(
    action, reference_price, digits, max_loss, lot_size, tick_value, tick_size
):
    """Build and independently price-check a budget-capped SL candidate."""
    try:
        action = str(action or "").upper()
        reference = float(reference_price)
        budget = max(0.0, float(max_loss))
        lot = max(0.0, float(lot_size))
        tick_value = float(tick_value)
        tick_size = float(tick_size)
        if action not in ("BUY", "SELL") or budget <= 0 or lot <= 0:
            return None
        if tick_value <= 0 or tick_size <= 0:
            return None
        distance = _risk_budget_price_distance(
            budget, lot, tick_value, tick_size
        )
        if distance <= 0:
            return None
        sl = round(
            reference - distance if action == "BUY" else reference + distance,
            int(digits),
        )
        side_ok = bool(
            (action == "BUY" and sl < reference)
            or (action == "SELL" and sl > reference)
        )
        risk = (abs(sl - reference) / tick_size) * tick_value * lot
        if not side_ok or risk > budget + 0.01:
            return None
        return {"sl": sl, "risk": risk, "distance": distance}
    except (TypeError, ValueError, OverflowError):
        return None


def _post_fill_risk_cap_plan(
    action, actual_entry, current_sl, digits, max_loss,
    lot_size, tick_value, tick_size,
):
    """Pure plan: never loosen an SL, but cap it from the actual fill."""
    candidate = _risk_capped_sl_candidate(
        action,
        actual_entry,
        digits,
        max_loss,
        lot_size,
        tick_value,
        tick_size,
    )
    if not candidate:
        return None
    action = str(action or "").upper()
    entry = float(actual_entry)
    old_sl = float(current_sl or 0)
    desired = float(candidate["sl"])
    if old_sl > 0:
        old_valid = (
            (action == "BUY" and old_sl < entry)
            or (action == "SELL" and old_sl > entry)
        )
        if old_valid:
            desired = (
                max(old_sl, desired)
                if action == "BUY"
                else min(old_sl, desired)
            )
    desired = round(desired, int(digits))
    risk = (
        abs(desired - entry) / float(tick_size)
    ) * float(tick_value) * float(lot_size)
    return {
        "sl": desired,
        "risk": risk,
        "changed": abs(desired - old_sl) > 10 ** (-int(digits)),
        "actual_entry": entry,
    }


def _enforce_post_fill_risk_cap(position, action, max_loss, chat_id=None):
    """Re-anchor the broker SL after fill so slippage cannot exceed $7.

    The pre-send SL is priced from the quote.  The broker can fill a market or
    triggered pending order at a different price; this second pass uses the
    actual ``price_open``.  If the hard cap can no longer be placed because the
    market already crossed it, the new position is closed fail-closed.
    """
    try:
        info = mt5.symbol_info(position.symbol)
        tick = mt5.symbol_info_tick(position.symbol)
        if not info or not tick:
            return {"ok": False, "reason": "market_data_unavailable"}
        plan = _post_fill_risk_cap_plan(
            action,
            float(position.price_open),
            float(getattr(position, "sl", 0) or 0),
            int(getattr(info, "digits", 2) or 2),
            float(max_loss),
            float(position.volume),
            float(getattr(info, "trade_tick_value", 0) or 0),
            float(getattr(info, "trade_tick_size", 0) or getattr(info, "point", 0) or 0),
        )
        if not plan:
            return {"ok": False, "reason": "candidate_unavailable"}

        order_type = (
            mt5.ORDER_TYPE_BUY if str(action).upper() == "BUY"
            else mt5.ORDER_TYPE_SELL
        )
        exact_risk = mt5.order_calc_profit(
            order_type,
            position.symbol,
            float(position.volume),
            float(position.price_open),
            float(plan["sl"]),
        )
        exact_risk = (
            abs(float(exact_risk)) if exact_risk is not None
            else float(plan["risk"])
        )
        point = float(getattr(info, "point", 0.01) or 0.01)
        # Rounding/tick-value asymmetry can leave a few cents above the cap.
        # Tighten one price point at a time until exact broker pricing fits.
        attempts = 0
        while exact_risk > float(max_loss) + 0.01 and attempts < 200:
            plan["sl"] = round(
                float(plan["sl"]) + point
                if str(action).upper() == "BUY"
                else float(plan["sl"]) - point,
                int(getattr(info, "digits", 2) or 2),
            )
            exact_risk = mt5.order_calc_profit(
                order_type,
                position.symbol,
                float(position.volume),
                float(position.price_open),
                float(plan["sl"]),
            )
            exact_risk = (
                abs(float(exact_risk)) if exact_risk is not None
                else (
                    abs(float(plan["sl"]) - float(position.price_open))
                    / float(getattr(info, "trade_tick_size", 0) or point)
                    * float(getattr(info, "trade_tick_value", 0) or 0)
                    * float(position.volume)
                )
            )
            attempts += 1

        current_exit = float(
            tick.bid if str(action).upper() == "BUY" else tick.ask
        )
        broker_gap = (
            float(getattr(info, "trade_stops_level", 0) or 0) + 2.0
        ) * point
        can_place = (
            float(plan["sl"]) <= current_exit - broker_gap
            if str(action).upper() == "BUY"
            else float(plan["sl"]) >= current_exit + broker_gap
        )
        if exact_risk > float(max_loss) + 0.01 or not can_place:
            _, closed = _close_position_now(
                position,
                chat_id=chat_id,
                comment="RISKCAP",
            )
            log.error(
                f"🛑 Post-fill risk cap could not be placed #{position.ticket} | "
                f"entry={position.price_open} candidate={plan['sl']} "
                f"risk=${exact_risk:.2f} cap=${float(max_loss):.2f} "
                f"closed={'YES' if closed else 'NO'}"
            )
            return {
                "ok": False,
                "closed": bool(closed),
                "reason": "cap_not_placeable",
                "sl": float(plan["sl"]),
                "risk": float(exact_risk),
            }

        old_sl = float(getattr(position, "sl", 0) or 0)
        if abs(old_sl - float(plan["sl"])) <= point / 2.0:
            return {
                "ok": True,
                "changed": False,
                "sl": old_sl,
                "risk": float(exact_risk),
            }
        result = safe_sltp(
            position.symbol,
            int(position.ticket),
            float(plan["sl"]),
            float(getattr(position, "tp", 0) or 0),
        )
        ok = bool(
            result and result.retcode in (
                mt5.TRADE_RETCODE_DONE,
                1,
                10008,
                getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025),
            )
        )
        if not ok:
            _, closed = _close_position_now(
                position,
                chat_id=chat_id,
                comment="RISKCAP",
            )
            log.error(
                f"🛑 Post-fill SL update failed #{position.ticket}; "
                f"hard cap=${float(max_loss):.2f} closed="
                f"{'YES' if closed else 'NO'}"
            )
            return {
                "ok": False,
                "closed": bool(closed),
                "reason": "sltp_failed",
                "sl": float(plan["sl"]),
                "risk": float(exact_risk),
            }
        log.info(
            f"🛡️ Post-fill risk anchored #{position.ticket} | "
            f"actual_entry={float(position.price_open):.2f} "
            f"SL {old_sl:.2f}→{float(plan['sl']):.2f} "
            f"risk=${exact_risk:.2f}/${float(max_loss):.2f}"
        )
        return {
            "ok": True,
            "changed": True,
            "sl": float(plan["sl"]),
            "risk": float(exact_risk),
        }
    except Exception as exc:
        log.error(f"⚠️ Post-fill risk cap failed #{getattr(position, 'ticket', '?')}: {exc}")
        return {"ok": False, "reason": f"exception:{exc}"}


def _late_entry_plan(sig: dict, chat_id, current):
    """Pure decision for MARKET arrival distance.

    Ordinary channels preserve the global 1.5/3.0 policy. A configured channel
    may extend only the safe LIMIT-retest distance; it can never chase with a
    MARKET order. ``TP1 reached`` fails closed for profiled channels.
    """
    result = {"decision": "UNCHANGED", "reason": "not_applicable"}
    if not isinstance(sig, dict) or sig.get("order_type") != "MARKET":
        return result
    try:
        action = str(sig.get("action") or "").upper()
        if action not in ("BUY", "SELL") or sig.get("entry") is None:
            return result
        cur = float(current)
        entry = float(sig.get("entry"))
        other = float(sig.get("entry_zone_max", entry))
    except (TypeError, ValueError):
        return result

    zone_min, zone_max = sorted((entry, other))
    distance = (
        0.0 if zone_min <= cur <= zone_max
        else min(abs(cur - zone_min), abs(cur - zone_max))
    )
    try:
        profile = dict(CHANNEL_LATE_RETEST_PROFILES.get(int(chat_id), {}) or {})
    except (TypeError, ValueError):
        profile = {}
    profiled = bool(profile)
    base = {
        "current": cur,
        "zone_min": zone_min,
        "zone_max": zone_max,
        "distance": distance,
        "profiled": profiled,
    }

    if profiled and bool(profile.get("require_tp1_not_reached", True)):
        try:
            tp1 = float(sig.get("tp1"))
        except (TypeError, ValueError):
            tp1 = None
        target_valid = bool(
            tp1 is not None and (
                (action == "BUY" and tp1 > zone_max)
                or (action == "SELL" and tp1 < zone_min)
            )
        )
        target_reached = bool(
            target_valid and (
                (action == "BUY" and cur >= tp1)
                or (action == "SELL" and cur <= tp1)
            )
        )
        if target_reached:
            return {**base, "decision": "SKIP", "reason": "tp1_reached", "tp1": tp1}

    if distance <= max(0.0, float(LATE_ENTRY_MARKET_MAX_DISTANCE)):
        return {**base, "decision": "MARKET", "reason": "within_market_distance"}

    max_retest = max(0.0, float(LATE_ENTRY_RETEST_MAX_DISTANCE))
    if profiled:
        try:
            max_retest = max(max_retest, float(profile.get("max_distance", max_retest)))
        except (TypeError, ValueError):
            pass
    if distance > max_retest:
        return {
            **base, "decision": "SKIP", "reason": "distance_exceeded",
            "max_retest_distance": max_retest,
        }

    retest_entry = None
    if action == "BUY" and zone_max < cur:
        retest_entry = zone_max
    elif action == "SELL" and zone_min > cur:
        retest_entry = zone_min
    if retest_entry is None:
        return {
            **base, "decision": "SKIP", "reason": "unsafe_limit_direction",
            "max_retest_distance": max_retest,
        }
    return {
        **base,
        "decision": "LIMIT",
        "reason": "profile_retest" if profiled else "standard_retest",
        "entry": round(float(retest_entry), 5),
        "max_retest_distance": max_retest,
        "cap_sl_to_budget": bool(profile.get("cap_sl_to_budget", False)),
    }


def _late_retest_sl_cap_enabled(sig: dict, chat_id) -> bool:
    """Authorize SL capping only for an internally profiled LIMIT retest."""
    try:
        profile = dict(CHANNEL_LATE_RETEST_PROFILES.get(int(chat_id), {}) or {})
        return bool(
            isinstance(sig, dict)
            and sig.get("_channel_late_retest")
            and sig.get("_cap_sl_to_risk_budget")
            and sig.get("order_type") == "LIMIT"
            and profile.get("cap_sl_to_budget")
        )
    except (TypeError, ValueError):
        return False


def _save_channel_loss_pauses():
    """Persist V58 pause timers and consecutive-loss counters per bot."""
    try:
        now = _time_module.time()
        payload = {
            "version": 2,
            "pauses": {
                str(int(k)): float(v) for k, v in _channel_loss_pause_until.items()
                if float(v or 0) > now
            },
            "streaks": {
                str(int(k)): int(v) for k, v in _channel_loss_streak.items()
                if int(v or 0) > 0
            },
        }
        tmp = _CHANNEL_PAUSE_FILE.with_suffix('.tmp')
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, _CHANNEL_PAUSE_FILE)
    except Exception as exc:
        log.debug(f"channel loss state save: {exc}")


def _load_channel_loss_pauses():
    """Load V58 state; discard legacy V57 one-loss pauses during migration."""
    global _channel_loss_pause_until, _channel_loss_streak
    try:
        if not _CHANNEL_PAUSE_FILE.exists():
            _channel_loss_pause_until = {}
            _channel_loss_streak = {}
            return
        raw = json.loads(_CHANNEL_PAUSE_FILE.read_text(encoding='utf-8') or '{}')
        now = _time_module.time()
        if isinstance(raw, dict) and int(raw.get("version", 0) or 0) >= 2:
            pauses = raw.get("pauses", {}) or {}
            streaks = raw.get("streaks", {}) or {}
            _channel_loss_pause_until = {
                int(k): float(v) for k, v in pauses.items() if float(v or 0) > now
            }
            _channel_loss_streak = {
                int(k): min(max(0, int(v)), max(0, CHANNEL_LOSS_STREAK_LIMIT - 1))
                for k, v in streaks.items() if int(v or 0) > 0
            }
            if _channel_loss_pause_until or _channel_loss_streak:
                log.info(
                    f"💾 Restored channel loss state | pauses={len(_channel_loss_pause_until)} "
                    f"streaks={len(_channel_loss_streak)}"
                )
        else:
            # V57 stored a flat {channel_id: pause_until} map after only one loss.
            # That pause is invalid under V58's four-loss rule, so do not carry it over.
            _channel_loss_pause_until = {}
            _channel_loss_streak = {}
            log.warning("♻️ Discarded legacy one-loss channel pause state; V58 starts fresh at 0/4")
            _save_channel_loss_pauses()
    except Exception as exc:
        _channel_loss_pause_until = {}
        _channel_loss_streak = {}
        log.warning(f"⚠️ channel loss state load failed: {exc}")


def _channel_loss_pause_remaining(chat_id) -> float:
    if chat_id is None:
        return 0.0
    try:
        cid = int(chat_id)
        until = float(_channel_loss_pause_until.get(cid, 0.0) or 0.0)
    except Exception:
        return 0.0
    rem = until - _time_module.time()
    if rem <= 0:
        if cid in _channel_loss_pause_until:
            _channel_loss_pause_until.pop(cid, None)
            _channel_loss_streak[cid] = 0
            _save_channel_loss_pauses()
            name = CHANNEL_LABELS.get(cid, CHANNELS.get(cid, str(cid)))
            log.info(f"▶️ CHANNEL PAUSE ENDED [{name}] — loss streak reset to 0/{CHANNEL_LOSS_STREAK_LIMIT}")
        return 0.0
    return rem


def _pause_channel_after_loss(chat_id, pnl: float, ticket=None):
    """Count a real loss; pause only after four consecutive real losses."""
    if chat_id is None or float(pnl or 0.0) >= -abs(CHANNEL_LOSS_TOLERANCE_USD):
        return False
    cid = int(chat_id)
    streak = int(_channel_loss_streak.get(cid, 0) or 0) + 1
    _channel_loss_streak[cid] = streak
    name = CHANNEL_LABELS.get(cid, CHANNELS.get(cid, str(cid)))

    if streak < CHANNEL_LOSS_STREAK_LIMIT:
        _save_channel_loss_pauses()
        log.warning(
            f"⚠️ CHANNEL LOSS STREAK [{name}] | {streak}/{CHANNEL_LOSS_STREAK_LIMIT} "
            f"| loss=${pnl:.2f} ticket={ticket} — channel remains active for compensation"
        )
        return False

    until = _time_module.time() + max(0.0, CHANNEL_LOSS_PAUSE_HOURS) * 3600.0
    _channel_loss_pause_until[cid] = until
    _channel_loss_streak[cid] = 0  # fresh streak after the fixed two-hour pause
    _save_channel_loss_pauses()
    log.warning(
        f"⏸️ CHANNEL LOSS PAUSE [{name}] | {CHANNEL_LOSS_STREAK_LIMIT} consecutive losses "
        f"| last_loss=${pnl:.2f} ticket={ticket} → no new entries for "
        f"{CHANNEL_LOSS_PAUSE_HOURS:g}h; bot/other channels remain active"
    )
    return True


def _clear_channel_loss_pause_on_win(chat_id, pnl: float):
    """A real win resets the streak, but an already-started two-hour pause stays fixed."""
    if chat_id is None or float(pnl or 0.0) <= abs(CHANNEL_LOSS_TOLERANCE_USD):
        return
    cid = int(chat_id)
    previous = int(_channel_loss_streak.get(cid, 0) or 0)
    if previous:
        _channel_loss_streak[cid] = 0
        _save_channel_loss_pauses()
        name = CHANNEL_LABELS.get(cid, CHANNELS.get(cid, str(cid)))
        log.info(f"▶️ Channel loss streak reset after WIN [{name}] | {previous}/4→0/4")

def _detect_entry_count(message_text: str) -> int:
    """Parse an explicit number of independent 0.01 entries (1..5).

    Supports compact Arabic forms such as ``3مرات`` and ``5 عقود`` plus
    English ``x3``/``3 entries``.  The per-channel open-trade ceiling remains
    authoritative later in the execution path.
    """
    clean = str(message_text or '')
    clean = clean.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    if re.search(r"(?:عقدين|صفقتين|دخولين|مرتين)\b", clean, re.IGNORECASE):
        return 2
    word_counts = (
        (5, r"(?:خمس|خمسة)\s*(?:مرات|مره|مرة|عقود|صفقات|دخولات)"),
        (4, r"(?:اربع|أربع|اربعة|أربعة)\s*(?:مرات|مره|مرة|عقود|صفقات|دخولات)"),
        (3, r"(?:ثلاث|ثلاثة|تلات|تلاتة)\s*(?:مرات|مره|مرة|عقود|صفقات|دخولات)"),
    )
    for count, pat in word_counts:
        if re.search(pat, clean, re.IGNORECASE):
            return count
    m = re.search(
        r"(?:^|\D)([2-5])\s*(?:مرات|مره|مرة|عقد|عقود|صفق(?:ة|ات)|دخول(?:ات)?|entries|contracts?)\b",
        clean, re.IGNORECASE)
    if not m:
        m = re.search(r"(?:^|\W)x\s*([2-5])\b", clean, re.IGNORECASE)
    return int(m.group(1)) if m else 1


def _is_explicit_reinforce_command(message_text: str) -> bool:
    """Accept reinforcement only when the Telegram line is an actual command.

    A bare occurrence of ``تعزيز`` is not enough.  Providers also discuss their
    entry/reinforcement scheme in prose, and that used to open a real trade from
    sentences such as ``اول دخول في اي تعزيز``.  Keep the accepted forms short,
    line-leading and imperative while preserving established commands.
    """
    clean = str(message_text or "")
    clean = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", " ", clean)
    clean = re.sub(r"^[^A-Za-z0-9\u0600-\u06FF]+", "", clean).strip()
    clean = re.sub(r"\s+", " ", clean)
    if not clean or len(clean) > 140:
        return False

    # A cascade plan is configuration, not an immediate extra entry.
    if re.search(
        r"(?:ال)?تعزيز\s+كل\s+\d|كل\s+\d+\s*(?:بيب|pips?)",
        clean,
        re.IGNORECASE,
    ):
        return False

    timing = r"(?:الان|الآن|دلوقتي|حالا|حالاً|فورا|فوراً|خفيف)"
    direction = r"(?:شراء|بيع|BUY|SELL)"
    quantity = (
        r"(?:عقدين|صفقتين|دخولين|مرتين|"
        r"[1-3]\s*(?:مرات|مره|مرة|عقد|عقود|صفق(?:ة|ات)|دخول(?:ات)?))"
    )
    tail = rf"(?:\s+(?:{timing}|{direction}|{quantity}))*"
    punctuation = r"[\s!؟?.,،:؛;…🔥✅👍💪]*"
    patterns = (
        # "عزز" / "يلا عزز شراء الآن"
        rf"(?:(?:يلا|هيا)\s+)?(?:عز[ّز]+|عززلي|عززلى){tail}{punctuation}",
        # "خد تعزيز" / "ادخل تعزيز بيع"
        rf"(?:(?:يلا|هيا)\s+)?"
        rf"(?:خد|خذ|ادخل|أدخل|اذخل|نفذ|فعل)\s+"
        rf"(?:(?:اول|أول|ثاني|ثانى|تاني)\s+)?"
        rf"(?:{direction}\s+)?(?:تعزيز|صفق(?:ة|ه)\s+كمان|دخول\s+كمان)"
        rf"{tail}{punctuation}",
        # "تعزيز" / "تعزيز الآن" / "تعزيز شراء عقدين"
        rf"تعزيز{tail}{punctuation}",
        # Established concise additional-entry forms.
        rf"{direction}\s+(?:كمان|جديد|جديدة|تاني|تانيه|تانية|ثاني|ثانيه|ثانية)"
        rf"{tail}{punctuation}",
        rf"(?:صفق(?:ة|ه)|دخول)\s+"
        rf"(?:كمان|جديد|جديدة|تاني|تانيه|تانية|ثاني|ثانيه|ثانية)"
        rf"(?:\s+{direction})?{tail}{punctuation}",
        rf"(?:مرة|مره)\s+(?:تاني|تانيه|تانية|ثاني|ثانيه|ثانية)"
        rf"(?:\s+{direction})?{tail}{punctuation}",
    )
    return any(re.fullmatch(pattern, clean, re.IGNORECASE) for pattern in patterns)


def _trend_relation(action: str, m1: str, m5: str) -> dict:
    wanted = 'BULLISH' if str(action).upper() == 'BUY' else 'BEARISH'
    opposite = 'BEARISH' if wanted == 'BULLISH' else 'BULLISH'
    values = [str(m1 or 'UNKNOWN').upper(), str(m5 or 'UNKNOWN').upper()]
    return {
        'aligned': sum(v == wanted for v in values),
        'opposed': sum(v == opposite for v in values),
        'sideways': sum(v == 'SIDEWAYS' for v in values),
        'unknown': sum(v == 'UNKNOWN' for v in values),
        'wanted': wanted,
    }


def _trend_observation(action: str, m1: str, m5: str) -> dict:
    """Classify trend alignment while preserving the channel's trade side."""
    relation = _trend_relation(action, m1, m5)
    if relation["opposed"] == 2:
        alignment = "opposed"
        risk_factor = min(
            1.0, max(0.05, float(COUNTER_TREND_RISK_FACTOR))
        )
    elif relation["aligned"] and relation["opposed"]:
        alignment = "mixed"
        risk_factor = 1.0
    elif relation["aligned"]:
        alignment = "aligned"
        risk_factor = 1.0
    elif relation["opposed"]:
        alignment = "mixed"
        risk_factor = 1.0
    else:
        alignment = "neutral"
        risk_factor = 1.0
    return {
        **relation,
        "alignment": alignment,
        "risk_factor": risk_factor,
        "m1": str(m1 or "UNKNOWN").upper(),
        "m5": str(m5 or "UNKNOWN").upper(),
    }


def _annotate_trend_observation(sig: dict, m1: str, m5: str) -> dict:
    observation = _trend_observation(sig.get("action"), m1, m5)
    sig["_trend_alignment"] = observation["alignment"]
    sig["_trend_risk_factor"] = observation["risk_factor"]
    sig["_trend_m1"] = observation["m1"]
    sig["_trend_m5"] = observation["m5"]
    sig["_trend_confirmed"] = True
    sig["_trend_gate_reason"] = "channel_priority"
    return observation


# ── State المفقود — تعريف مركزي واحد ──────────────────────────────────────
_sig_fingerprints: dict = {}  # {sha1_hash: timestamp} — dedup 15 دقيقة
_partial_signals:  dict = {}  # {chat_id: {sig, ts, text}} — إشارات ناقصة
_signal_registry:  dict = {}  # {msg_id: {ticket, symbol, action, chat_id}}
_split_signal_state: dict = {}  # {chat_id: {action,symbol,entry,ts,msg_id,text}}
_reentry_signal_context: dict = {}  # {chat_id: {action,symbol,source_entry,source_sl,tps,ts,msg_id}}
_margin_blocked_until: dict = {}  # {BOT_TAG: unix_ts} after insufficient-margin rejection
def _write_hb_atomic(tag: str, payload: str):
    """كتابة نبضة ذرّية (v24.1): temp ثم os.replace — القارئ عمره ما يشوف
    ملف مبتور في نص الكتابة (كان بيسبب 🛑 'لا توجد نبضة' كاذبة بالترفرف)."""
    try:
        _p = pathlib.Path(f"heartbeat_{tag}.json")
        _t = _p.with_suffix(".tmp")
        _t.write_text(payload)
        os.replace(_t, _p)
    except Exception:
        pass


def _set_telegram_freshness(
    state: str,
    reason: str,
    *,
    lag_sec=None,
    now=None,
):
    """Update the process-local Telegram freshness health dimension."""
    timestamp = float(now if now is not None else _time_module.time())
    state_name = str(state or "UNKNOWN").upper()
    previous = str(_telegram_freshness.get("state") or "UNKNOWN").upper()
    _telegram_freshness["state"] = state_name
    _telegram_freshness["reason"] = str(reason or "")
    if previous != state_name:
        _telegram_freshness["changed_ts"] = timestamp
    if lag_sec is not None:
        lag = max(0.0, float(lag_sec))
        _telegram_freshness["last_lag_sec"] = lag
        _telegram_freshness["max_lag_sec"] = max(
            lag,
            float(_telegram_freshness.get("max_lag_sec", 0.0) or 0.0),
        )
    return previous != state_name


def _telegram_freshness_snapshot(now=None):
    timestamp = float(now if now is not None else _time_module.time())
    last_update = float(
        _telegram_freshness.get("last_update_ts", 0.0) or 0.0
    )
    return {
        **dict(_telegram_freshness),
        "update_age_sec": (
            max(0.0, timestamp - last_update)
            if last_update > 0
            else None
        ),
    }


def _acquire_telegram_recovery_lease(
    *,
    now=None,
    stale_after=90.0,
    lease_file=None,
):
    """Serialize catch_up across the seven bot processes on one host."""
    timestamp = float(now if now is not None else _time_module.time())
    path = pathlib.Path(
        lease_file
        if lease_file is not None
        else _TELEGRAM_FRESHNESS_LEASE_FILE
    )
    token = f"{os.getpid()}:{BOT_TAG}:{_time_module.time_ns()}"
    payload = json.dumps(
        {
            "token": token,
            "pid": os.getpid(),
            "bot": BOT_TAG,
            "ts": timestamp,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    for _ in range(2):
        try:
            fd = os.open(
                str(path),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            )
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            return token
        except FileExistsError:
            try:
                existing = json.loads(
                    path.read_text(encoding="utf-8")
                )
                existing_ts = float(existing.get("ts", 0.0) or 0.0)
            except Exception:
                try:
                    existing_ts = float(path.stat().st_mtime)
                except Exception:
                    return None
            if timestamp - existing_ts <= max(
                15.0, float(stale_after)
            ):
                return None
            try:
                path.unlink()
            except (FileNotFoundError, PermissionError, OSError):
                return None
        except OSError:
            return None
    return None


def _release_telegram_recovery_lease(token, *, lease_file=None):
    path = pathlib.Path(
        lease_file
        if lease_file is not None
        else _TELEGRAM_FRESHNESS_LEASE_FILE
    )
    if not token:
        return False
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
        if str(existing.get("token") or "") != str(token):
            return False
        path.unlink()
        return True
    except (FileNotFoundError, OSError, ValueError, TypeError):
        return False


EDIT_POLL_IDS: list = []   # قنوات بتنشر الإشارة بتعديل رسالة قديمة — بنسألها بنفسنا
_edit_poll_cache: dict = {}  # {(chat_id, msg_id): content_hash}
_seen_messages:    dict = {}  # {(chat_id, msg_id): (content_hash, ts)} — dedup نفس الرسالة (NewMessage+Edit/redelivery)
_content_hashes:   dict = {}  # {hash: (chat_id, ts)} — cross-channel dedup

# ── Lock وحيد — asyncio (event loop single-threaded) ──────────────────────
_content_hashes_lock   = asyncio.Lock()  # compound read-write على _content_hashes
_partial_signals_lock  = asyncio.Lock()  # حماية القراءة+الحذف (double-check pattern)

PARTIAL_SIGNAL_TTL = 60   # ثانية انتظار لإكمال الإشارة
SIG_DEDUP_TTL      = 900  # 15 دقيقة dedup

def _sig_hash(symbol, action, entry, sl, tp1=None):
    """SHA256 fingerprint للإشارة — tp1 جزء من الـ hash لتمييز أهداف مختلفة"""
    # normalize: 4477 → 4477.0 و 4477.0 → 4477.0 (نفس الـ hash)
    def _n(v): return f"{float(v):.2f}" if v is not None else "None"
    raw = f"{symbol}:{action}:{_n(entry)}:{_n(sl)}:{_n(tp1)}"
    return hashlib.sha256(raw.encode()).hexdigest()[:20]

def _is_duplicate_message(chat_id, msg_id, raw_text) -> bool:
    """
    True = نفس الرسالة (chat_id+msg_id) بنفس المحتوى اتشافت قبل كده → تكرار.
    False = رسالة جديدة أو تعديل حقيقي (محتوى اتغيّر) → تتعالج.
    بيمنع المعالجة المزدوجة من NewMessage + MessageEdited لنفس البوست.
    """
    import hashlib as _mdh, time as _mdt
    mkey  = (chat_id, msg_id)
    mhash = _mdh.md5((raw_text or "").encode('utf-8', errors='replace')).hexdigest()[:12]
    seen  = _seen_messages.get(mkey)
    if seen and seen[0] == mhash:
        return True
    now = _mdt.time()
    _seen_messages[mkey] = (mhash, now)
    if len(_seen_messages) > 2000:
        for k in [k for k, v in list(_seen_messages.items()) if now - v[1] > 3600]:
            _seen_messages.pop(k, None)
    return False


def _is_duplicate_sig(symbol, action, entry, sl, tp1):
    """
    True لو الإشارة دي اتنفذت خلال آخر 15 دقيقة
    Quick Entry (entry=None, sl=None) → مش بنعمل dedup بالـ hash
    لأن كل Quick Entry SELL هيبقى نفس الـ hash
    """
    import time as _tt
    # Quick Entry بدون entry/sl → check active position بدل hash
    if entry is None and sl is None:
        import MetaTrader5 as _mt5_chk
        positions = _mt5_chk.positions_get(symbol=symbol) or []
        same_side = [p for p in positions if
                     (action == "BUY" and p.type == 0) or
                     (action == "SELL" and p.type == 1)]
        if same_side:
            log.info(f"⏭️ إشارة مكررة — صفقة {action} {symbol} مفتوحة بالفعل")
            return True
        return False  # مفيش صفقة → اسمح بالتنفيذ

    h = _sig_hash(symbol, action, entry, sl, tp1)
    now = _tt.time()
    stale = [k for k,v in _sig_fingerprints.items() if now - v > SIG_DEDUP_TTL]
    for k in stale: _sig_fingerprints.pop(k, None)
    if h in _sig_fingerprints:
        age = int(now - _sig_fingerprints[h])
        log.info(f"⏭️ Duplicate signal (hash={h}, age={age}s) ← تجاهل")
        return True
    _sig_fingerprints[h] = now
    return False

# ══════════════════════════════════════════════════════
# Channel Isolation — ChannelContext per channel
# ══════════════════════════════════════════════════════
class ChannelContext:
    """سياق مستقل لكل قناة: parser type, rate limit, stats, last latency"""
    __slots__ = ('ch_id','name','signals_total','signals_exec',
                 'signals_spam','last_signal_ts','last_latency_ms','rate_window')
    def __init__(self, ch_id, name):
        self.ch_id          = ch_id
        self.name           = name
        self.signals_total  = 0
        self.signals_exec   = 0
        self.signals_spam   = 0
        self.last_signal_ts = 0.0
        self.last_latency_ms= 0
        self.rate_window    = []  # timestamps for rate limiting

    def record_latency(self, ms):
        self.last_latency_ms = ms

    def stats(self):
        return (f"ch={self.name} total={self.signals_total} "
                f"exec={self.signals_exec} spam={self.signals_spam} "
                f"latency={self.last_latency_ms}ms")

_ch_contexts: dict = {}   # {chat_id: ChannelContext}

def get_ch_ctx(ch_id, ch_name="?") -> ChannelContext:
    if ch_id not in _ch_contexts:
        _ch_contexts[ch_id] = ChannelContext(ch_id, ch_name)
    return _ch_contexts[ch_id]

# ══════════════════════════════════════════════════════
# Signal Queue System
# ══════════════════════════════════════════════════════
# QueueItem: (arrival_sequence, priority_hint, event, is_edited)
# Arrival sequence is the first sort key intentionally. A later MessageEdited event
# must never overtake the original/continuation message from the same channel.
_signal_queue: asyncio.PriorityQueue = None   # dispatcher input; initialized per asyncio.run()
QUEUE_MAX_SIZE  = 100    # maximum outstanding signals (queued + processing)
import itertools as _itertools
_queue_seq = _itertools.count()  # monotonic arrival order; event objects are never compared
QUEUE_ENTRY_TIMEOUT_SEC = max(5.0, _env_float("QUEUE_ENTRY_TIMEOUT_SEC", 30.0))
# Backward-compatible name retained for metrics/log references. The timeout now
# applies only to NEW ENTRY intent. Management and SL/TP continuation messages
# remain actionable (subject to Telegram's separate 10-minute message-age gate).
QUEUE_TIMEOUT = QUEUE_ENTRY_TIMEOUT_SEC

# V68 ordered-concurrency scheduler:
# - Different channels may process concurrently.
# - One channel is strictly serialized from the start of parsing through MT5 execution.
# - The total outstanding backlog remains bounded even though the dispatcher is fast.
_signal_processing_limit = None       # asyncio.Semaphore, created inside main()
_channel_processing_locks: dict = {}  # {chat_id: asyncio.Lock}
_signal_processing_tasks: set = set()
_signal_backlog_count = 0
_signal_concurrency = 1


def _signal_backlog_size() -> int:
    return max(0, int(_signal_backlog_count))


def _enqueue_signal(priority: int, event, is_edited: bool):
    """Bounded enqueue shared by NewMessage, MessageEdited, albums and edit poller."""
    global _signal_backlog_count
    if _signal_queue is None or _signal_backlog_count >= QUEUE_MAX_SIZE:
        raise asyncio.QueueFull
    # Sequence first = strict arrival order. ``priority`` is retained as a
    # diagnostic hint only; it cannot reorder a later edit ahead of its parent.
    _signal_queue.put_nowait((next(_queue_seq), int(priority), event, bool(is_edited)))
    _signal_backlog_count += 1

# ── Persistent duplicate cache (JSON) — per BOT_TAG ─────────────────────────
# يتحدث في run_bot() بعد ما يتحدد BOT_TAG
_DEDUP_FILE    = pathlib.Path("signal_cache.json")
_STATE_FILE    = pathlib.Path("trailing_state.json")

def _save_trailing_state():
    """Persist trailing state atomically and durably. Returns True on success."""
    try:
        with _state_lock:
            data = {
                "trailing":  {str(k): v for k, v in _trailing_state.items()},
                "peak":      {str(k): v for k, v in _peak.items()},
                "activated": {str(k): v for k, v in _trail_activated_global.items()},
            }
        _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _tmp = _STATE_FILE.with_name(_STATE_FILE.name + ".tmp")
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        with _tmp.open("w", encoding="utf-8", newline="") as _fh:
            _fh.write(payload)
            _fh.flush()
            os.fsync(_fh.fileno())
        os.replace(_tmp, _STATE_FILE)
        return True
    except Exception as _e:
        # This must never be silent: a failed save causes closed tickets to reappear
        # after every restart.
        log.warning(f"⚠️ Failed to save trailing state {_STATE_FILE}: {_e}")
        try:
            if '_tmp' in locals() and _tmp.exists():
                _tmp.unlink()
        except Exception:
            pass
        return False

def _load_trailing_state():
    """Load per-bot trailing state, resetting all in-memory maps first."""
    global _trailing_state, _peak
    _trailing_state = {}
    _peak = {}
    _trail_activated_global.clear()
    try:
        if not _STATE_FILE.exists():
            return
        data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("state root must be an object")
        trailing = data.get("trailing", {}) or {}
        peak = data.get("peak", {}) or {}
        activated = data.get("activated", {}) or {}
        if not all(isinstance(x, dict) for x in (trailing, peak, activated)):
            raise ValueError("invalid trailing state sections")
        _trailing_state = {int(k): (v if isinstance(v, dict) else {}) for k, v in trailing.items()}
        _peak = {int(k): v for k, v in peak.items()}
        _trail_activated_global.update({int(k): bool(v) for k, v in activated.items()})
        if not globals().get("USE_VIRTUAL_TP_TRAILING", True):
            for _st in _trailing_state.values():
                _st.pop("tps", None)
                _st.pop("idx", None)
    except Exception as e:
        log.warning(f"⚠️ Invalid trailing state {_STATE_FILE}: {e} — starting clean")
        _trailing_state = {}
        _peak = {}
        _trail_activated_global.clear()

def _load_dedup_cache():
    """تحميل الـ cache من الملف عند البداية"""
    global _recent_signals
    try:
        if _DEDUP_FILE.exists():
            import time
            data = json.loads(_DEDUP_FILE.read_text(encoding="utf-8"))
            now  = time.time()
            _recent_signals = {}
            for k_str, v in data.items():
                # value = float timestamp (بنحفظه as-is)
                ts = float(v) if isinstance(v, (int, float)) else v.get("ts", 0) if isinstance(v, dict) else 0
                if now - ts > 600:
                    continue  # قديم — تجاهل
                # restore tuple key from "chat_id|action|symbol"
                parts = k_str.split("|")
                if len(parts) == 3:
                    try:
                        restored_key = (int(parts[0]), parts[1], parts[2])
                        _recent_signals[restored_key] = ts
                    except (ValueError, IndexError):
                        pass  # key format مش متوقع → تجاهل
    except Exception as _e:
        log.debug(f"⚠️ _load_dedup_cache: {_e}")
        _recent_signals = {}

# PARTIAL_SIGNAL_TTL + SIG_DEDUP_TTL already defined above ↑
PARTIAL_SIGNAL_TTL = 60   # ثانية انتظار لإكمال الإشارة
SIG_DEDUP_TTL      = 900  # 15 دقيقة dedup



def _save_dedup_cache():
    """حفظ الـ cache في الملف مع file locking"""
    try:
        # key = tuple (chat_id, action, symbol) → pipe-joined string
        # value = float timestamp
        data = {
            "|".join(str(x) for x in k): v
            for k, v in _recent_signals.items()
            if isinstance(k, tuple)
        }
        tmp = _DEDUP_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(_DEDUP_FILE)
    except Exception as _e:
        log.debug(f"⚠️ suppressed: {_e}")
_pending_close  = {}
_cascade_tasks  = {}
# Explicit Cascade Channel cascade lifecycle.  This is deliberately memory-only:
# after a restart the channel must send a fresh plan/command, so stale plans
# can never open trades automatically.  A live plan survives a stopped base
# long enough to obey later, explicit reinforcement/close/re-entry commands.
_explicit_cascade_context = {}
_EXPLICIT_CASCADE_TTL_SEC = 6 * 60 * 60
# Main asyncio loop.  Context-management commands execute in a worker thread,
# so explicit cascade plans use this loop with run_coroutine_threadsafe().
_runtime_loop    = None
# SupremeFX legacy pivot state, keyed by Telegram channel id.
_pivot_pending: dict = {}
_pivot_confirm: dict = {}
_be_done        = set()
_peak           = {}
# Quick Entry: {chat_id: {"ticket":int, "action":str, "time":float, "sym":str}}
_quick_entry    = {}
# ── الصفقات اللي دخلت بدون أهداف، بتستنى أهداف متأخرة من نفس القناة ──────
# {chat_id: {"ticket","action","symbol","entry","ts"}} — نافذة 5 دقايق
_awaiting_tps   = {}
TP_ATTACH_WINDOW_SEC = 180   # ربط تفاصيل/أهداف الرسائل المتتابعة من نفس القناة لمدة 3 دقائق
LABELED_UPDATE_MAX_AGE_SEC = _env_float("LABELED_UPDATE_MAX_AGE_SEC", 2700.0)  # bare SL/TP updates: 45m default
# Broker TP stays disabled: a channel target must never close the position.
# V85.16 keeps the target prices as *virtual markers* so crossing TP1 arms the
# +$1 Profit Lock / ATR trail, then the trade stays open until price reverses
# into the moving SL.  Later targets only raise the trailing floor.
USE_CHANNEL_TP_LADDER = False
USE_VIRTUAL_TP_TRAILING = True
ATTACH_LATE_CHANNEL_TPS = True
ENABLE_SAFETY_TP = False
_ch_rate        = {}  # {chat_id: [(timestamp, signal_group_id)]} — rate limiting
CH_RATE_MAX     = 5   # max signals per minute per channel
CH_RATE_WINDOW  = 60  # ثانية

def _check_rate_limit(chat_id, signal_group_id=None):
    """Count Telegram signal groups, not the generated order legs.

    Repeated calls for the same message/group are idempotent inside the rate
    window. Legacy float-only entries are accepted during hot upgrades.
    """
    import time as _rt
    now = _rt.time()
    _ch_rate.setdefault(chat_id, [])
    recent = []
    for item in _ch_rate[chat_id]:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            ts, group_id = float(item[0]), str(item[1] or "")
        else:
            ts, group_id = float(item), ""
        if now - ts < CH_RATE_WINDOW:
            recent.append((ts, group_id))
    _ch_rate[chat_id] = recent
    group_key = str(signal_group_id or "")
    if group_key and any(existing == group_key for _, existing in recent):
        return True
    if len(recent) >= CH_RATE_MAX:
        log.warning(
            f"🚦 Rate limit: ch={chat_id} → {len(recent)} signal groups/min "
            f">= {CH_RATE_MAX} ← تجاهل المجموعة الجديدة"
        )
        return False
    if not group_key:
        group_key = f"legacy:{_rt.time_ns()}"
    _ch_rate[chat_id].append((now, group_key))
    return True

ATR_PERIOD     = 14
ATR_MULTIPLIER = 2.0
SWING_TF       = mt5.TIMEFRAME_M15
SWING_LOOKBACK = 3


# ════════════════════════════════════════════════════════════════════════════
# MT5 Helpers
# ════════════════════════════════════════════════════════════════════════════

_daily_loss_hard_stop    = False   # hard stop flag — reset عند يوم جديد
_daily_loss_last_day     = -1      # اليوم الأخير اللي reset فيه
_daily_loss_override     = False   # True = bypass check بعد manual reset
_DAILY_LOSS_FILE = pathlib.Path("daily_loss_state.json")  # ملف الحفظ

# ── Channel Cooldown — نفس القناة + نفس الاتجاه خلال 15 دقيقة → skip ──────
_ch_last_exec: dict = {}  # {ch_id: {"action": str, "ts": float}}

# ── FIX (server time): وقت سيرفر البروكر ─────────────────────────────────
# deal.time و order.time_setup بييجوا بتوقيت سيرفر البروكر (غالباً UTC+2/+3)
# مقارنتهم بـ time.time() المحلي كانت بتغلّط الحسابات بساعات
_server_time_cache = {"offset": None, "ts": 0.0}

def _mt5_server_now() -> float:
    """epoch بتوقيت سيرفر البروكر — من tick.time (cache 60 ثانية للـ offset)"""
    import time as _svt
    _local = _svt.time()
    if (_server_time_cache["offset"] is not None
            and _local - _server_time_cache["ts"] < 60):
        return _local + _server_time_cache["offset"]
    try:
        _gs = get_gold_symbol()
        _tk = mt5.symbol_info_tick(_gs) if _gs else None
        _tk_time = getattr(_tk, "time", 0) if _tk else 0
        if _tk_time and _tk_time > 1_000_000_000:   # epoch معقول
            _server_time_cache["offset"] = _tk_time - _local
            _server_time_cache["ts"]     = _local
            return float(_tk_time)
    except Exception:
        pass
    # fallback: الوقت المحلي (سلوك قديم) لو مفيش tick — مثلاً السوق مقفول
    if _server_time_cache["offset"] is not None:
        return _local + _server_time_cache["offset"]
    return _local


def _position_age_for_protection(server_now, position_time, max_age=86400.0):
    """Return a conservative position age for loss-protection gates.

    MT5 can briefly report a position opening time a few seconds ahead of the
    latest tick. A negative/unknown age means "new", never "old enough". Old
    positions are capped only to keep diagnostics bounded; they remain eligible.
    """
    try:
        now = float(server_now)
        opened = float(position_time)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if now <= 0 or opened <= 0:
        return 0.0
    age = now - opened
    if age <= 0:
        return 0.0
    try:
        cap = max(0.0, float(max_age))
    except (TypeError, ValueError, OverflowError):
        cap = 86400.0
    return min(age, cap) if cap > 0 else age

def _server_epoch_to_dt(ts: float):
    """يحوّل server-epoch لـ datetime بالشكل اللي mt5.history_deals_get بيتوقعه"""
    from datetime import timedelta as _td
    return datetime(1970, 1, 1) + _td(seconds=ts)

def _save_daily_loss_state():
    """يحفظ حالة الـ daily loss على الـ disk"""
    try:
        data = {"hard_stop": _daily_loss_hard_stop, "day": _daily_loss_last_day}
        _tmp = _DAILY_LOSS_FILE.with_suffix(".tmp")
        _tmp.write_text(json.dumps(data), encoding="utf-8")
        _tmp.replace(_DAILY_LOSS_FILE)
    except Exception as _e:
        pass  # مش مشكلة لو مفيش صلاحيات

def _load_daily_loss_state():
    """يحمل حالة الـ daily loss من الـ disk عند الـ startup"""
    global _daily_loss_hard_stop, _daily_loss_last_day, _daily_loss_override
    try:
        if _DAILY_LOSS_FILE.exists():
            data = json.loads(_DAILY_LOSS_FILE.read_text(encoding="utf-8"))
            today = datetime.now().toordinal()
            saved_day = data.get("day", -1)
            if saved_day == today:  # نفس اليوم → نحمل الـ state
                _daily_loss_hard_stop = data.get("hard_stop", False)
                _daily_loss_last_day  = today
                if _daily_loss_hard_stop:
                    log.warning(f"🛑 Daily loss state restored — HARD STOP active (from disk)")
    except Exception:
        pass

# ── Daily realized P&L accumulator (FIX: باج خسارة ضرب الوقف) ─────────────────
# الإجمالي المحقّق اليومي بيتجمّع من monitor_closed_trades — اللي بيمسك كل إغلاق
# صح حتى لما البروكر هو اللي قفل الصفقة بضرب الوقف. كل صفقة بتتحسب مرة واحدة بس
# (dedup بالـ position_id)، وبيتخزّن على القرص (مع قائمة الصفقات المحسوبة) عشان
# إعادة التشغيل ماتضيّعش الحساب ولا تكرّر صفقة. وعند الإقلاع بيعمل reconcile
# للصفقات اللي قفلت والبوت كان متوقف.
_daily_realized_pnl  = 0.0
_daily_realized_day  = -1
_daily_counted_ids   = set()    # position_ids اتحسبت اليوم (منع التكرار)
_DAILY_REALIZED_FILE = pathlib.Path("daily_realized_state.json")

def _save_daily_realized():
    try:
        _data = {"realized": _daily_realized_pnl, "day": _daily_realized_day,
                 "counted": list(_daily_counted_ids)}
        _tmp  = _DAILY_REALIZED_FILE.with_suffix(".tmp")
        _tmp.write_text(json.dumps(_data), encoding="utf-8")
        _tmp.replace(_DAILY_REALIZED_FILE)
    except Exception:
        pass

def _load_daily_realized():
    global _daily_realized_pnl, _daily_realized_day, _daily_counted_ids
    try:
        if _DAILY_REALIZED_FILE.exists():
            _data  = json.loads(_DAILY_REALIZED_FILE.read_text(encoding="utf-8"))
            _today = datetime.now().toordinal()
            if _data.get("day", -1) == _today:
                _daily_realized_pnl = float(_data.get("realized", 0.0))
                _daily_realized_day = _today
                _daily_counted_ids  = set(_data.get("counted", []))
                log.info(f"💾 Daily realized restored: ${_daily_realized_pnl:.2f} "
                         f"({len(_daily_counted_ids)} صفقة) (from disk)")
    except Exception:
        pass

def add_daily_realized(pnl, position_id=None):
    """يضيف صافي صفقة مقفولة للإجمالي المحقّق اليومي.
    - يصفّر تلقائياً عند يوم جديد.
    - dedup: لو الـ position_id اتحسب قبل كده يتجاهل (منع التكرار عبر restart)."""
    global _daily_realized_pnl, _daily_realized_day, _daily_counted_ids
    with _state_lock:
        _today = datetime.now().toordinal()
        if _today != _daily_realized_day:
            _daily_realized_pnl = 0.0
            _daily_realized_day = _today
            _daily_counted_ids  = set()
        if position_id is not None:
            _pid = int(position_id)
            if _pid in _daily_counted_ids:
                return _daily_realized_pnl    # اتحسبت قبل كده → تجاهل
            _daily_counted_ids.add(_pid)
        _daily_realized_pnl += float(pnl)
        _save_daily_realized()
        return _daily_realized_pnl

def get_daily_realized() -> float:
    """يرجّع الإجمالي المحقّق اليومي (يصفّر تلقائياً لو اليوم اتغيّر)."""
    global _daily_realized_pnl, _daily_realized_day, _daily_counted_ids
    with _state_lock:
        _today = datetime.now().toordinal()
        if _today != _daily_realized_day:
            _daily_realized_pnl = 0.0
            _daily_realized_day = _today
            _daily_counted_ids  = set()
            _save_daily_realized()
        return _daily_realized_pnl

def _reconcile_daily_realized():
    """عند الإقلاع: يضيف إغلاقات صفقات البوت اللي حصلت اليوم والبوت كان متوقف.
    بيستخدم استعلام مباشر بالـ position (يتخطّى الحقول الممسوحة في إغلاق البروكر)،
    ويعتمد على dedup فمايكرّرش اللي اتحسب live. آمن لو اتنادى أكتر من مرة."""
    try:
        import time as _t
        from datetime import timedelta as _td
        _from = datetime.now() - _td(hours=72)
        _to   = datetime.now() + _td(days=1)     # buffer لفرق توقيت السيرفر
        deals = mt5.history_deals_get(_from, _to) or []
        # position_ids لفتحات البوت (الفتح دايماً فيه comment/magic البوت)
        _bot_pids = set()
        for d in deals:
            if getattr(d, "entry", 0) == 0 and _is_our_position(d):
                _pid = getattr(d, "position_id", 0) or getattr(d, "ticket", 0)
                if _pid: _bot_pids.add(int(_pid))
        # حدود "النهاردة" بتوقيت محلي (نحوّل وقت السيرفر للمحلي عبر الـ offset)
        _offset = 0.0
        try: _offset = _mt5_server_now() - _t.time()
        except Exception: pass
        _midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        _added = 0
        for _pid in _bot_pids:
            if _pid in _daily_counted_ids:        # اتحسبت live قبل الـ restart
                continue
            _pd = mt5.history_deals_get(position=_pid) or []
            if not any(getattr(x, "entry", 0) in (1, 2, 3) for x in _pd):
                continue                          # لسه مفتوحة → سيبها للـ live
            _close_t = max((getattr(x, "time", 0) for x in _pd), default=0)
            if (_close_t - _offset) < _midnight:  # قفلت قبل النهاردة → تجاهل
                continue
            _pnl = sum(_deal_net(x) for x in _pd) # الفتح profit=0 فآمن
            add_daily_realized(_pnl, position_id=_pid)
            _added += 1
        if _added:
            log.info(f"🔄 Reconcile: ضفت {_added} صفقة قفلت والبوت متوقف "
                     f"→ المحقّق اليومي = ${get_daily_realized():.2f}")
    except Exception as _re:
        log.warning(f"⚠️ reconcile_daily_realized فشل (ممكن يفوّت إغلاقات حصلت والبوت متوقف): {_re}")


def check_daily_loss():
    """
    Hard stop مع hysteresis:
    - لما total_pnl < -MAX_DAILY_LOSS → hard stop حتى اليوم الجديد
    - مش بيتذبذب لأن الـ flag بيفضل True حتى reset اليوم الجديد
    - لو ملف daily_loss_reset_BOTAG.txt موجود → reset فوري
    """
    import time as _dl_t
    global _daily_loss_hard_stop, _daily_loss_last_day, _daily_loss_override
    try:
        today = datetime.now().toordinal()
        # ── Reset File: لو الملف موجود → reset فوري + override حتى اليوم الجديد
        _reset_file = pathlib.Path(f"daily_loss_reset_{BOT_TAG}.txt")
        if _reset_file.exists():
            try: _reset_file.unlink()
            except Exception: pass
            _daily_loss_hard_stop = False
            _daily_loss_override  = True   # ← bypass إعادة الحساب
            _daily_loss_last_day  = today
            _save_daily_loss_state()
            log.warning(f"♻️ [{BOT_TAG}] Daily loss RESET — trading resumed!")
            return True
        # ── Override نشط → تجاوز الحسابات (بعد manual reset) ────────────
        if _daily_loss_override:
            return True
        # Reset عند يوم جديد
        if today != _daily_loss_last_day:
            _daily_loss_hard_stop = False
            _daily_loss_override  = False  # ← reset override في اليوم الجديد
            _daily_loss_last_day  = today
            try: _DAILY_LOSS_FILE.unlink(missing_ok=True)
            except Exception: pass

        # لو الـ hard stop شغال → ارفض مباشرة بدون حسابات
        if _daily_loss_hard_stop:
            # FIX: نطبع السبب بوضوح (info مش debug) عشان يبان في اللوج ليه وقف.
            # لو محتاج تشغّله تاني فوراً: اعمل ملف daily_loss_reset_BOTAG.txt
            log.info(f"🛑 [{BOT_TAG}] Daily loss hard stop شغّال (من حساب سابق اليوم) — "
                     f"لإعادة التشغيل اعمل ملف daily_loss_reset_{BOT_TAG}.txt")
            return False

        # ── Closed P&L (الإجمالي المحقّق اليومي) ───────────────────────────
        # FIX (باج خسارة ضرب الوقف): بناخد الإجمالي المحقّق من المتتبّع
        # monitor_closed_trades — اللي بيمسك كل إغلاق صح حتى لما البروكر هو
        # اللي قفل الصفقة بضرب الوقف. الفلتر القديم (history_deals_get + magic/
        # comment) كان بيفوّت إغلاق البروكر (بدون comment وبـ magic صفر) فالخسارة
        # ماكانتش بتدخل الإجمالي اليومي — وده كان بيخلّي حد الخسارة اليومي ناقص.
        closed_pnl = get_daily_realized()

        # ── Floating P&L (صفقات البوت ده المفتوحة بس) ──────────────────────
        # فلتر الملكية الموحّد (_is_our_position): comment فيه BOT_TAG أو magic
        # داخل نطاق البوت — فالصفقات اليدوية ماتدخلش حد الخسارة.
        positions    = mt5.positions_get() or []
        floating_pnl = sum(p.profit for p in positions if _is_our_position(p))

        total_pnl = closed_pnl + floating_pnl

        if total_pnl < -MAX_DAILY_LOSS:
            _daily_loss_hard_stop = True   # hard stop حتى اليوم الجديد
            _daily_loss_last_day  = today
            _save_daily_loss_state()       # ← احفظ على الـ disk فوراً
            log.warning(
                f"🛑 Daily loss HARD STOP: closed=${closed_pnl:.2f} + floating=${floating_pnl:.2f} "
                f"= ${total_pnl:.2f} < -${MAX_DAILY_LOSS} — STOPPED UNTIL TOMORROW"
            )
            # Immediate alert — بس لو فيه event loop شغّال (نتفادى coroutine معلّقة)
            try:
                _loop = asyncio.get_running_loop()
            except RuntimeError:
                _loop = None
            if _loop is not None:
                _loop.create_task(notify(
                    f"🛑 <b>[{BOT_TAG}]</b> Daily Loss Limit!\n"
                    f"${total_pnl:.2f} / -${MAX_DAILY_LOSS}\n"
                    f"التداول موقوف حتى اليوم القادم"))
            else:
                log.warning("Daily loss alert skipped: مفيش event loop شغّال")
            return False

        log.info(f"📊 [{BOT_TAG}] Daily P&L: closed=${closed_pnl:.2f} floating=${floating_pnl:.2f} total=${total_pnl:.2f} (حد -${MAX_DAILY_LOSS})")
        return True
    except Exception as e:
        # سلوك الفشل قابل للإعداد عبر DAILY_LOSS_FAIL_CLOSED في .env
        if DAILY_LOSS_FAIL_CLOSED:
            log.warning(f"⚠️ check_daily_loss error (fail-CLOSED → التداول موقوف): {e}")
            return False
        log.warning(f"⚠️ check_daily_loss error (fail-open → التداول مستمر): {e}")
        return True


def _save_channel_trade_context():
    """Persist only the small, channel-scoped shorthand context atomically."""
    try:
        payload = {}
        now = _time_module.time()
        for ch_id, ctx in _channel_trade_context.items():
            if ch_id not in CONTEXTUAL_SHORT_PRICE_CHANNELS:
                continue
            ts = float(ctx.get("ts", 0) or 0)
            if ts and now - ts > 172800:  # 48h is enough for a trading context
                continue
            payload[str(int(ch_id))] = {
                "action": ctx.get("action"),
                "symbol": ctx.get("symbol"),
                "reference": ctx.get("reference"),
                "ts": ts,
                "last_ticket": ctx.get("last_ticket"),
            }
        tmp = _CHANNEL_CONTEXT_FILE.with_suffix(_CHANNEL_CONTEXT_FILE.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(_CHANNEL_CONTEXT_FILE)
    except Exception as exc:
        log.debug(f"channel context save: {exc}")


def _load_channel_trade_context():
    """Restore Cascade Channel direction/reference after a bot/watchdog restart."""
    _channel_trade_context.clear()
    try:
        if not _CHANNEL_CONTEXT_FILE.exists():
            return
        data = json.loads(_CHANNEL_CONTEXT_FILE.read_text(encoding="utf-8") or "{}")
        now = _time_module.time()
        for raw_id, raw_ctx in (data or {}).items():
            ch_id = int(raw_id)
            if ch_id not in CONTEXTUAL_SHORT_PRICE_CHANNELS or not isinstance(raw_ctx, dict):
                continue
            ts = float(raw_ctx.get("ts", 0) or 0)
            if ts and now - ts > 172800:
                continue
            action = str(raw_ctx.get("action") or "").upper()
            if action not in ("BUY", "SELL"):
                continue
            _channel_trade_context[ch_id] = {
                "action": action,
                "symbol": raw_ctx.get("symbol"),
                "reference": float(raw_ctx.get("reference", 0) or 0),
                "ts": ts,
                "last_ticket": raw_ctx.get("last_ticket"),
            }
    except Exception as exc:
        log.debug(f"channel context load: {exc}")


def _remember_channel_context(chat_id, action=None, symbol=None,
                              reference=None, last_ticket=None):
    """Update and persist a channel's last explicit trade direction safely."""
    if chat_id not in CONTEXTUAL_SHORT_PRICE_CHANNELS:
        return _channel_trade_context.get(chat_id, {})
    ctx = _channel_trade_context.setdefault(chat_id, {})
    if action in ("BUY", "SELL"):
        ctx["action"] = action
    if symbol:
        ctx["symbol"] = symbol
    try:
        if reference is not None and float(reference) > 0:
            ctx["reference"] = float(reference)
    except Exception:
        pass
    if last_ticket:
        ctx["last_ticket"] = int(last_ticket)
    ctx["ts"] = _time_module.time()
    _save_channel_trade_context()
    return ctx


def get_gold_symbol():
    """Return the broker's real, tradable gold symbol.

    V54: some brokers expose a placeholder ``XAUUSD`` while the live symbol is
    suffixed (for example ``XAUUSD.vnw``).  Prefer the per-bot configured symbol,
    then a symbol that has a live tick, then fall back to any known XAU symbol.
    """
    candidates = []
    if PREFERRED_GOLD_SYMBOL:
        candidates.append(str(PREFERRED_GOLD_SYMBOL))
    candidates.extend(GOLD_SYMBOLS)

    seen = set()
    for sym in candidates:
        if not sym or sym in seen:
            continue
        seen.add(sym)
        try:
            info = mt5.symbol_info(sym)
            tick = mt5.symbol_info_tick(sym) if info else None
            if info and tick and (float(getattr(tick, "bid", 0) or 0) > 0 or
                                  float(getattr(tick, "ask", 0) or 0) > 0):
                return sym
        except Exception:
            pass

    # Discover broker suffixes dynamically (XAUUSD.vnw, XAUUSDm, ...).
    try:
        discovered = []
        for item in (mt5.symbols_get() or []):
            name = str(getattr(item, "name", "") or "")
            up = name.upper()
            if up.startswith("XAUUSD") or up == "GOLD":
                tick = mt5.symbol_info_tick(name)
                live = bool(tick and (float(getattr(tick, "bid", 0) or 0) > 0 or
                                      float(getattr(tick, "ask", 0) or 0) > 0))
                discovered.append((0 if live else 1, len(name), name))
        if discovered:
            discovered.sort()
            return discovered[0][2]
    except Exception:
        pass

    for sym in candidates:
        try:
            if sym and mt5.symbol_info(sym):
                return sym
        except Exception:
            pass
    return str(PREFERRED_GOLD_SYMBOL or "XAUUSD")


def _normalize_signal_symbol(sig: dict, gold_sym: str) -> dict:
    """Normalize GOLD/XAU aliases to the exact broker symbol before audit/dedup."""
    raw = str(sig.get("symbol") or "").strip()
    up = raw.upper()
    if (not raw or up in {"GOLD", "XAU", "XAUUSD", "XAUUSDM", "XAUUSD.M"}
            or up.startswith("XAUUSD")):
        sig["symbol"] = gold_sym
    return sig


def _gold_reference_price(gold_sym: str, action: str = None) -> float:
    """Best live reference price for short-price completion."""
    try:
        tick = mt5.symbol_info_tick(gold_sym)
        if tick:
            if action == "BUY":
                px = float(getattr(tick, "ask", 0) or 0)
            elif action == "SELL":
                px = float(getattr(tick, "bid", 0) or 0)
            else:
                bid = float(getattr(tick, "bid", 0) or 0)
                ask = float(getattr(tick, "ask", 0) or 0)
                px = (bid + ask) / 2 if bid and ask else (bid or ask)
            if px > 0:
                return px
    except Exception:
        pass
    return 0.0


def _mt5_session_verdict(expected_login, account, terminal):
    """Validate that MT5 is connected to the configured trading account.

    ``initialize()`` can succeed while a terminal is sitting at the Login to
    Trade Account screen, or while it is attached to a previously used account.
    Trading must remain fail-closed until the exact configured account is both
    present and connected.
    """
    try:
        expected = int(expected_login)
    except (TypeError, ValueError):
        return False, "configured_login_invalid"
    if expected <= 0:
        return False, "configured_login_invalid"
    if not account:
        return False, "account_info_missing"
    try:
        actual = int(getattr(account, "login", 0) or 0)
    except (TypeError, ValueError):
        return False, "account_login_invalid"
    if actual != expected:
        return False, f"account_mismatch:{actual}"
    if not terminal:
        return False, "terminal_info_missing"
    if getattr(terminal, "connected", True) is False:
        return False, "terminal_disconnected"
    return True, "ready"


def _mt5_trade_ready_verdict(expected_login, account, terminal):
    """Stricter live-trading readiness layered on account ownership."""
    session_ok, reason = _mt5_session_verdict(expected_login, account, terminal)
    if not session_ok:
        return False, reason
    if getattr(terminal, "tradeapi_disabled", False):
        return False, "terminal_tradeapi_disabled"
    if getattr(terminal, "trade_allowed", True) is False:
        return False, "terminal_autotrading_disabled"
    if getattr(account, "trade_allowed", True) is False:
        return False, "account_trading_disabled"
    if getattr(account, "trade_expert", True) is False:
        return False, "account_expert_trading_disabled"
    return True, "trade_ready"


def _mt5_trade_readiness_snapshot():
    """Bounded-data snapshot used by heartbeat and the final execution gate."""
    if not _mt5_authenticated:
        return {
            "ready": False,
            "reason": "mt5_not_authenticated",
            "account_login": None,
            "terminal_connected": False,
            "autotrading": False,
        }
    try:
        account = mt5.account_info()
        terminal = mt5.terminal_info()
        ready, reason = _mt5_trade_ready_verdict(MT5_LOGIN, account, terminal)
        return {
            "ready": bool(ready),
            "reason": str(reason),
            "account_login": int(getattr(account, "login", 0) or 0) if account else None,
            "terminal_connected": bool(
                terminal and getattr(terminal, "connected", True)
            ),
            "autotrading": bool(
                terminal
                and getattr(terminal, "trade_allowed", True)
                and not getattr(terminal, "tradeapi_disabled", False)
            ),
        }
    except Exception as exc:
        return {
            "ready": False,
            "reason": f"trade_ready_probe_error:{exc}",
            "account_login": None,
            "terminal_connected": False,
            "autotrading": False,
        }


def _mt5_explicit_login(call_with_timeout, sleep_fn):
    """Login explicitly after terminal initialization, then verify ownership.

    The password is never logged.  Returning the account/terminal snapshots
    lets ``connect_mt5()`` report useful non-secret diagnostics without making
    another unguarded IPC call.
    """
    if not MT5_PASSWORD:
        return False, None, None, "password_missing"
    try:
        configured_login = int(MT5_LOGIN)
    except (TypeError, ValueError):
        return False, None, None, "configured_login_invalid"
    if configured_login <= 0 or not str(MT5_SERVER or "").strip():
        return False, None, None, "configured_account_invalid"

    login_fn = getattr(mt5, "login", None)
    if not callable(login_fn):
        return False, None, None, "mt5_login_unavailable"
    login_ok = call_with_timeout(
        login_fn, 75, "login",
        login=configured_login,
        password=MT5_PASSWORD,
        server=MT5_SERVER,
        timeout=60000,
    )
    if not login_ok:
        return False, None, None, "login_failed"

    account = terminal = None
    reason = "account_info_missing"
    # login() may return just before the terminal publishes its account state.
    # Give the IPC bridge a short bounded window, then fail closed.
    for poll in range(6):
        account = call_with_timeout(mt5.account_info, 10, "account_info")
        terminal = call_with_timeout(mt5.terminal_info, 10, "terminal_info")
        ready, reason = _mt5_session_verdict(configured_login, account, terminal)
        if ready:
            return True, account, terminal, "ready"
        if poll < 5:
            sleep_fn(1)
    return False, account, terminal, reason


def connect_mt5():
    global _mt5_authenticated
    import subprocess as _sp, time as _rt
    _mt5_authenticated = False
    # ── نداء MT5 بمهلة قصوى (فحص 6/7): على تيرمينال متجمد، أي نداء MT5
    # (initialize أو حتى shutdown) ممكن يتجمد للأبد في الـ IPC — ومع نبضة
    # الإقلاع (v21) الـ watchdog مش هيدبح البوت، فنتجمد بصمت. الحل: كل
    # نداء في thread بمهلة.
    def _mt5_tmo(_fn, _tmo, _label, **_kw):
        import concurrent.futures as _cf
        _ex = _cf.ThreadPoolExecutor(max_workers=1)
        try:
            _fu = _ex.submit(_fn, **_kw)
            try:
                return _fu.result(timeout=_tmo)
            except _cf.TimeoutError:
                log.warning(f"⏰ [{BOT_TAG}] {_label} معلّقة >{_tmo}ث "
                            f"(تيرمينال متجمد) — بنعتبرها فشل ونكمّل")
                return False
        except Exception as _te:
            log.debug(f"_mt5_tmo {_label}: {_te}")
            return False
        finally:
            _ex.shutdown(wait=False)
    for path in MT5_PATHS:
        if not os.path.exists(path): continue

        # shutdown أولاً لتجنب session leaks — بمهلة (ممكن تتجمد على IPC معطوب)
        _mt5_tmo(mt5.shutdown, 10, "shutdown")

        # لا تقتل الـ terminal — ممكن في بروكرات تانية عليه
        # فقط shutdown ثم initialize

        # ── retry داخلي (3/7): وقت إقلاع السيرفر البارد، التيرمينال بيبقى
        # شغّال بس لسه ماوصلش لسيرفر البروكر → initialize بيرجع
        # (-6 Authorization failed) أو (-10001 IPC) أو (-10004 No IPC) مؤقتاً
        # رغم إن البيانات صح. (شفناها في LOG 3/7: EXNESS فشل 5 مرات على مدى
        # 13 دقيقة وبعدين نجح بنفس البيانات). بنحاول 4 مرات بفاصل 15ث قبل
        # ما نستسلم — يلغي الحاجة لأي تدخل يدوي بعد الريستارت.
        # ── initialize بمهلة قصوى (6/7 — من لوج حلقة الـ6 بوتات) ────────
        # على سيرفر مخنوق (رام قليلة + 7 تيرمينالات) الـ initialize ممكن
        # تتجمد للأبد بدون رد — فالنبضة تقف والـ watchdog يدبح البوت في حلقة
        # لا نهائية (شفناها 6 ساعات: صفر دخول، صفر ⏳). الحل: نشغّلها في
        # thread بمهلة 90ث — لو ماردّتش نعتبرها فشل ونكمّل لمسار الـ retry
        # وقتل التيرمينال المتجمد.
        def _connect_once():
            # V85.4: initialize only launches/attaches the broker terminal.
            # Account authorization is a separate explicit mt5.login() call.
            # This avoids the cold-boot state where initialize waits behind the
            # GUI's "Login to Trade Account" dialog until a human clicks it.
            initialized = _mt5_tmo(
                mt5.initialize, 90, "initialize", path=path, timeout=60000)
            if not initialized:
                return False, None, None, "initialize_failed"
            return _mt5_explicit_login(_mt5_tmo, _rt.sleep)
        # نبضة قبل أول محاولة — الـ initialize نفسها ممكن تاخد دقيقة+
        try:
            import json as _hbj0, time as _hbt0
            _write_hb_atomic(BOT_TAG,
                _hbj0.dumps({
                    "ts": _hbt0.time(), "bot": BOT_TAG,
                    "process_alive": True, "ok": True,
                    "mt5_authenticated": False, "mt5_trade_ready": False,
                    "state": "connecting_mt5",
                    "trade_reason": "connecting_mt5", "attempt": 0,
                }))
        except Exception: pass
        _ok, _acc, _tinfo, _connect_reason = _connect_once()
        for _attempt in range(2, 5):        # محاولات 2..4 (الأولى فوق)
            if _ok: break
            _e_try = mt5.last_error()
            log.warning(f"⏳ [{BOT_TAG}] محاولة اتصال {_attempt-1}/4 فشلت "
                        f"| stage={_connect_reason} | mt5={_e_try} "
                        f"— إعادة بعد 15ث (إقلاع التيرمينال/الشبكة)")
            # ── نبضة أثناء المحاولات (4/7 مساءً — من LOG حلقة WELTRADE) ─────
            # الـ watchdog بيقتل البوت لو الـ heartbeat قديم >120ث — ومحاولات
            # الاتصال بتاخد أطول من كده (كل IPC timeout ≈ 60ث). النتيجة كانت:
            # البوت يتقتل قبل ما يوصل لخطوة قتل التيرمينال → حلقة لا نهائية.
            # الحل: نكتب النبضة يدوياً مع كل محاولة عشان الـ watchdog يستنّانا.
            try:
                import json as _hbj, time as _hbt
                _write_hb_atomic(BOT_TAG,
                    _hbj.dumps({
                        "ts": _hbt.time(), "bot": BOT_TAG,
                        "process_alive": True, "ok": True,
                        "mt5_authenticated": False, "mt5_trade_ready": False,
                        "state": "connecting_mt5",
                        "trade_reason": str(_connect_reason),
                        "attempt": _attempt - 1,
                    }))
            except Exception as _hbe:
                log.debug(f"⚠️ hb during connect: {_hbe}")
            # ── قتل التيرمينال المعلّق (4/7 — واتقدّم للمحاولة 2 بدل 3) ─────
            # -10005 مرتين ورا بعض = التيرمينال معلّق مش بطيء. كان بيتقتل قبل
            # المحاولة 3، بس عمليًا الدورة ماكانتش بتوصلها — دلوقتي من المحاولة 2.
            # لا نقتل التيرمينال عند -6 Authorization failed.
            # -6 غالباً معناه أن المنصة لسه بتعمل login/connect بالسيرفر؛ قتلها هنا
            # كان بيعيد دورة الإقلاع من الصفر ويخلّي نافذة Vantage تقفل وتفتح.
            try:
                _err_code = int(_e_try[0]) if isinstance(_e_try, (tuple, list)) and _e_try else None
            except Exception:
                _err_code = None

            _ipc_hang_codes = {-10005, -10004, -10001}
            if _attempt == 2 and _err_code in _ipc_hang_codes:
                try:
                    import psutil as _ps
                    _killed = 0
                    for _pr in _ps.process_iter(['exe']):
                        try:
                            if (_pr.info.get('exe') or '').lower() == path.lower():
                                _pr.kill(); _killed += 1
                        except Exception:
                            pass
                    if _killed:
                        log.warning(f"🔪 [{BOT_TAG}] قتلنا التيرمينال المعلّق ({_killed} عملية) "
                                    f"— initialize هيعيد تشغيله نضيف")
                        _rt.sleep(8)   # مهلة للعملية تموت وتحرر الملفات
                except Exception as _ke:
                    log.debug(f"⚠️ kill terminal: {_ke}")
            elif _err_code == -6:
                log.warning(
                    f"🔐 [{BOT_TAG}] Authorization لسه تحت التجهيز — "
                    f"هنسيب MT5 مفتوح ونحاول تاني بدون قتل أو إعادة فتح"
                )

            # Authorization يحتاج وقت أطول شوية من أخطاء IPC العادية. عند -6
            # نعيد login على نفس الطرفية بدل إغلاقها وإعادة دورة الإقلاع؛ أما
            # IPC/initialize failures فتحتاج detach + initialize نظيفين.
            if _err_code == -6 and _connect_reason == "login_failed":
                _rt.sleep(20)
                _ok, _acc, _tinfo, _connect_reason = _mt5_explicit_login(
                    _mt5_tmo, _rt.sleep)
            else:
                _rt.sleep(15)
                _mt5_tmo(mt5.shutdown, 10, "shutdown")
                _ok, _acc, _tinfo, _connect_reason = _connect_once()
        if _ok:
            acc = _acc
            if acc:
                _mt5_authenticated = True
                _actual_server = getattr(acc, "server", None) or MT5_SERVER
                log.info(
                    f"✅ {BOT_TAG} | Login:{acc.login} | Server:{_actual_server} "
                    f"| Balance:{acc.balance} | explicit_auth=OK"
                )
                # ── تحقق من AutoTrading ─────────────────────────────────────
                if _tinfo and not getattr(_tinfo, 'trade_allowed', True):
                    log.warning(
                        f"⚠️ [{BOT_TAG}] AutoTrading مُعطَّل في MT5!\n"
                        f"   → افتح MT5 وضغط زر 'AutoTrading' (Ctrl+E) لتفعيله\n"
                        f"   → البوت شغال لكن مش هينفذ صفقات لحد ما تفعّله"
                    )
                get_metrics(BOT_TAG).record_reconnect()
                if _prom:
                    try: _prom["mt5_reconnect"].labels(bot=BOT_TAG).inc()
                    except Exception as _e: log.debug(f"⚠️ exception: {_e}")
                return True
    # FIX (نقطة 13): الرسالة القديمة كانت بتقول "path not found" دايماً، حتى لو
    # المشكلة login/server/password — فبتضيّع وقت في فحص المسار بالغلط. دلوقتي
    # بنعرض الخطأ الفعلي من MT5 عشان نعرف السبب الحقيقي.
    _mt5_authenticated = False
    _err = mt5.last_error()
    log.error(f"❌ {BOT_TAG} فشل الاتصال بـ MT5 | stage={locals().get('_connect_reason', 'no_terminal')} "
              f"| mt5={_err}\n"
              f"   دليل الأكواد: -6 = التيرمينال لسه ماتصلش بالبروكر (أو بيانات غلط) | "
              f"-10005/-10004/-10001 = التيرمينال معلّق أو بطيء (بنقتله ونعيده تلقائياً) | "
              f"لو استمر الفشل: راجع الشبكة وقيمة الباسورد/السيرفر في .env؛ "
              f"البوت لن يتداول على حساب غير موثّق")
    return False


def get_sl_distance(symbol):
    """
    مسافة SL التلقائية بالنقاط (points) — بيتحول لسعر في place()
    الذهب: 30 point = 3.0$ تقريباً عند 0.01 lot
    """
    sym = symbol.upper()
    if "BTC"  in sym:              return 1500.0  # BTC تذبذب عالي
    if "ETH"  in sym:              return 50.0
    if "XAU"  in sym or "GOLD" in sym: return 15.0   # 15 points = $15 لـ 0.01 lot
    if "US30" in sym or "DJ" in sym:   return 100.0  # ← كان 50
    if "NAS"  in sym:              return 100.0   # ← كان 50
    if "JPY"  in sym:              return 1.0     # ← كان 0.5
    return 20.0                                   # ← كان 10


# Deprecated: اللوت ثابت حالياً من إعداد LOT_SIZE، فالدالة دي مش متنادية في
# مسار التشغيل. متسابة عمداً كـ fallback لحساب اللوت بالمخاطرة + للاختبارات.
# Kept for backward compatibility / tests.
def get_safe_lot(symbol, sl_distance, max_loss_usd=10.0):
    info = mt5.symbol_info(symbol)
    if info is None: return LOT_SIZE
    tick_size  = info.trade_tick_size
    tick_value = info.trade_tick_value
    if tick_size <= 0 or tick_value <= 0: return LOT_SIZE

    # ⚠️ حماية: SL distance لا تقل عن 10 نقاط (10 × tick_size)
    # لو السكالبر كتب SL قريب جداً (3-5 نقاط) نتجنب lot ضخم خطير
    _min_dist = max(sl_distance, tick_size * 10)
    loss_per_lot = (_min_dist / tick_size) * tick_value
    if loss_per_lot <= 0: return LOT_SIZE
    lot = max_loss_usd / loss_per_lot
    # تقريب لأقرب volume_step
    lot = max(info.volume_min, round(lot / info.volume_step) * info.volume_step)
    # Safety mode: لا نسمح بحجم أكبر من اللوت الأساسي في أي مسار
    _max_safe = min(LOT_SIZE, info.volume_max or LOT_SIZE)
    lot = min(lot, _max_safe)
    return round(lot, 5)


def pips_to_price(symbol, pips, action, base_price=None):
    """حساب TP من pips — يستخدم base_price (entry) لو موجود وإلا السعر الحالي"""
    info = mt5.symbol_info(symbol)
    if not info: return None
    if base_price:
        price = base_price
    else:
        tick = mt5.symbol_info_tick(symbol)
        if not tick: return None
        price = tick.ask if action == "BUY" else tick.bid
    pip_val = info.point * 100
    if pip_val < 0.5 or pip_val > 5.0: pip_val = 1.0
    return round(price + pips*pip_val if action == "BUY" else price - pips*pip_val, info.digits)


def get_atr(symbol, period=ATR_PERIOD):
    import time as _t
    _cached = _atr_cache.get(symbol)
    if _cached and (_t.time() - _cached[1]) < 30:  # cache 30 ثانية
        return _cached[0]
    try:
        rates = mt5.copy_rates_from_pos(symbol, SWING_TF, 0, period + 1)
        if rates is None or len(rates) < period + 1: return None
        trs = []
        for i in range(1, len(rates)):
            h = rates[i]['high']; l = rates[i]['low']; pc = rates[i-1]['close']
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        result = sum(trs[-period:]) / period
        # FIX (bug #2 — شوهد atr=4183 في الإنتاج): فجوات الشموع بعد عطلة/فتح
        # السوق بتنفخ TR لمئات الدولارات. نحجّم الـ ATR في نطاق منطقي للذهب
        # (٢٠ سنت → ٣٠ دولار) عشان مايسممش مسافات الـ trailing والـ safety TP.
        try:
            _tk_now = mt5.symbol_info_tick(symbol)
            _px = (_tk_now.bid if _tk_now else 0) or 0
            _hi_cap = max(30.0, _px * 0.01)   # أقصى ATR = 1% من السعر أو $30
            if result > _hi_cap or result <= 0:
                result = min(max(result if result > 0 else _hi_cap, 0.2), _hi_cap)
                # لو لسه مسموم، استخدم سقف آمن
                if result > _hi_cap: result = _hi_cap
        except Exception:
            pass
        _atr_cache[symbol] = (result, _t.time())   # save to cache
        return result
    except Exception as _ex:
        return None


def get_channel_magic(chat_id):
    return 20240000 + (abs(int(chat_id)) % 100000)

def build_channel_comment(chat_id):
    return f"{BOT_TAG}{abs(int(chat_id)) % 100000}"

def build_comment_to_channel_map():
    """Map MT5 compact comments to the REAL Telegram channel name + ID."""
    m = {}
    source = CHANNEL_LABELS or CHANNELS
    for ch_id, ch_name in source.items():
        if isinstance(ch_id, int):
            m[build_channel_comment(ch_id)] = f"{ch_name} [ID:{ch_id}]"
    return m


def _validate_channel_identity_map(channels=None):
    """Fail fast if two channels would share the same MT5 magic/comment tag."""
    source = CHANNELS if channels is None else channels
    by_magic = {}
    by_comment = {}
    collisions = []
    for cid, name in source.items():
        if not isinstance(cid, int):
            continue
        magic = get_channel_magic(cid)
        comment = build_channel_comment(cid)
        if magic in by_magic and by_magic[magic][0] != cid:
            collisions.append(("magic", magic, by_magic[magic], (cid, name)))
        else:
            by_magic[magic] = (cid, name)
        if comment in by_comment and by_comment[comment][0] != cid:
            collisions.append(("comment", comment, by_comment[comment], (cid, name)))
        else:
            by_comment[comment] = (cid, name)
    if collisions:
        details = "; ".join(
            f"{kind}={token}: {left[1]}[{left[0]}] <-> {right[1]}[{right[0]}]"
            for kind, token, left, right in collisions
        )
        raise RuntimeError(f"Unsafe channel identity collision: {details}")
    return True

def is_position_for_channel(position, chat_id):
    if chat_id is None: return False
    expected_magic   = get_channel_magic(chat_id)
    expected_comment = build_channel_comment(chat_id)
    pos_comment = (position.comment or "").strip()
    if position.magic == expected_magic: return True
    if pos_comment == expected_comment: return True
    if pos_comment == f"CH{abs(int(chat_id))}": return True
    return False


# ════════════════════════════════════════════════════════════════════════════
# OCR
# ════════════════════════════════════════════════════════════════════════════

async def ocr_image(client, message):
    """Download an image and OCR it when the native Tesseract binary exists."""
    global _ocr_missing_warned
    if not TESSERACT_AVAILABLE:
        if not _ocr_missing_warned:
            log.warning(
                "⚠️ OCR disabled: tesseract.exe غير مثبت. شغّل INSTALL_TESSERACT_OCR.ps1 مرة واحدة "
                "ثم أعد تشغيل البوت؛ captions النصية تظل تعمل بدون OCR.")
            _ocr_missing_warned = True
        return ""
    b = None
    for _attempt in range(3):
        try:
            b = await asyncio.wait_for(
                client.download_media(message, bytes), timeout=10)
            if b: break
        except asyncio.TimeoutError:
            log.warning(f"⚠️ OCR download timeout (attempt {_attempt+1}/3)")
            await asyncio.sleep(2)
        except Exception as _de:
            log.warning(f"⚠️ OCR download error (attempt {_attempt+1}/3): {_de}")
            await asyncio.sleep(2)

    if not b:
        log.warning("⚠️ OCR download failed after 3 attempts")
        return ""
    try:
        if len(b) > 5 * 1024 * 1024:
            log.info("📸 صورة كبيرة جداً - تم تجاهلها")
            return ""
        img = Image.open(io.BytesIO(b))
        w, h = img.size
        if w > 2000 or h > 2000:
            img = img.resize((w//2, h//2), Image.LANCZOS)
        img = img.convert("L")
        img = ImageEnhance.Contrast(img).enhance(2)
        loop = asyncio.get_running_loop()
        def _run_ocr():
            return pytesseract.image_to_string(img, lang="eng+ara", config="--psm 6")
        return await asyncio.wait_for(loop.run_in_executor(None, _run_ocr), timeout=15)
    except asyncio.TimeoutError:
        log.warning("⚠️ OCR timeout")
        return ""
    except Exception as _e:
        log.warning(f"⚠️ OCR error: {_e}")
        return ""


# ════════════════════════════════════════════════════════════════════════════
# Filters
# ════════════════════════════════════════════════════════════════════════════

def _extract_long_signal_window(text: str, limit: int = 2000) -> str:
    """Extract a bounded, order-preserving trade window from a long post.

    Long analyses are not executed wholesale. Only lines around explicit trade
    anchors (direction/symbol plus a price or SL/TP/entry label) are retained,
    then the normal deterministic/AI validation pipeline runs unchanged.
    """
    raw = str(text or "")
    if len(raw) <= int(limit):
        return raw
    lines = raw.splitlines()
    anchors = []
    for idx, line in enumerate(lines):
        action = bool(re.search(r"\b(?:BUY|SELL)\b|شراء|بيع|اشتري|ادخل", line, re.IGNORECASE))
        symbol = bool(re.search(r"\b(?:XAUUSD\w*|XAU|GOLD)\b|ذهب|دهب", line, re.IGNORECASE))
        labels = bool(re.search(r"\b(?:SL|TP\d*|ENTRY|STOP\s*LOSS|TAKE\s*PROFIT)\b|استوب|ستوب|هدف|دخول", line, re.IGNORECASE))
        price = bool(re.search(r"(?<!\d)\d{3,5}(?:\.\d+)?(?!\d)", line))
        if (action and (symbol or price or labels)) or (labels and price):
            anchors.append(idx)
    if not anchors:
        return ""
    keep = set()
    for idx in anchors:
        keep.update(range(max(0, idx - 2), min(len(lines), idx + 3)))
    selected = [lines[i] for i in sorted(keep)]
    result = "\n".join(selected).strip()
    if len(result) <= int(limit):
        return result
    # Preserve both the first setup and the last continuation/update.
    half = max(200, int(limit) // 2 - 8)
    return (result[:half].rstrip() + "\n...\n" + result[-half:].lstrip())[:int(limit)]


def is_chart_screenshot(text):
    lines = text.split("\n")
    price_lines = [l for l in lines if re.match(r"^\s*\d{4,5}\.\d{1,2}\s*$", l.strip())]
    if len(price_lines) >= 5: return True
    m = re.search(r"\b(buy|sell)\s+(\d+\.?\d*)\s*(?:[,،\n]|$)", text, re.IGNORECASE|re.MULTILINE)
    if m and float(m.group(2)) < 10: return True
    if re.search(r"XAUUSD[\w+]*[,\s]{0,3}(buy|sell)\s+[\d\.]+", text, re.IGNORECASE): return True
    if re.search(r"XAUUSD[\..\w]*,?\s*(buy|sell)[,\s]+(?:out|\d)", text, re.IGNORECASE): return True
    if re.search(r"(?:رصيد الحساب|رضيد الحساب|Balance:|Profit:|العمولة|الفائدة|الايداع)", text, re.IGNORECASE): return True
    price_count = len(re.findall(r"\b\d{4,5}\.\d{2}\b", text))
    has_signal_labels = bool(re.search(r"\b(TP1|TP2|TP3|TP4|Take Profit|Stop Loss|Entry Price|SL|Si:|S\.L|Long-term)\b", text, re.IGNORECASE))
    if price_count >= 4 and re.search(r"\b(BUY|SELL)\b", text, re.IGNORECASE) and not has_signal_labels: return True
    if re.search(r"XAUUSD[\w.]*,?\s*(buy|sell)\s+0\.\d+", text, re.IGNORECASE): return True
    if re.search(r"\d{4,5}\.\d+\s+[+=-]\s+\d{4,5}\.\d+\s+[\d.]+", text): return True
    if re.search(r"[+\-]\d+\s*pips?\s*[✅❌✓]", text, re.IGNORECASE): return True
    return False


def is_result_message(text):
    up = text.upper()
    result_kws = ["HIT TP","TP HIT","TP1 HIT","TP2 HIT","TP3 HIT","TP4 HIT","TARGET HIT",
                  "TARGET REACHED","PROFIT SECURED","CLOSED IN PROFIT","CLOSED IN LOSS",
                  "TRADE CLOSED","ALL TRADES CLOSED","CLOSED AT PROFIT","تحقق الهدف",
                  "وصل الهدف","الهدف تحقق","جابت الهدف","ضرب الهدف","+PIPS","+ PIPS",
                  "PIPS PROFIT","WIN ✅","LOSS ❌","BE ✅","FULL TP HIT","TP ACHIEVED",
                  # إضافات جديدة
                  "ALREADY HIT TP","HIT TP 1","HIT TP 2","HIT TP 3","SECURE PROFIT",
                  "SECURE SOME PROFIT","GO SECURE","TAKE PROFIT DONE","TP DONE",
                  "CLOSE HALF","CLOSE SOME","GUYSSS","GUYS CLOSE"]
    if any(kw.upper() in up for kw in result_kws): return True
    if re.search(r"TP\s*\d\s*(HIT|ACHIEVED|SMASHED|DONE|✅)", up): return True
    # V78: signed pip results are checked line-by-line. A relative level such as
    # ``TP - 50 PIPS`` / ``SL - 30 PIPS`` uses the hyphen as a label separator,
    # not as a negative result.  The old broad regex classified Example Channel's live
    # setup as a result and returned before parsing/trend evaluation.
    for _result_line in str(text or "").splitlines():
        _result_line_clean = re.sub(
            r"^[^\w+\-\u0600-\u06FF]+", "", _result_line
        ).strip()
        if re.match(
            r"^(?:TP\s*\d*|TARGET(?:\s*\d*)?|TAKE\s*PROFIT(?:\s*\d*)?|"
            r"SL|S\.?L\.?|STOP\s*LOSS)\s*[:=\-–—]?\s*\d{1,4}\s*PIPS?\b",
            _result_line_clean, re.IGNORECASE,
        ):
            continue
        if re.search(
            r"[+\-]\s*\d{1,4}\s*pips?\b",
            _result_line_clean, re.IGNORECASE,
        ):
            return True
    # عبارات الخروج العربية
    _exit_phrases = ['خرجنا من الشراء','خرجنا من البيع','خرجنا ستوب',
                     'طلعنا من الصفقة','رسيما طلعنا','خرجنا يشباب',
                     'طلعنا بالشراء','طلعنا بالبيع',
                     'ستوب دخول','ستوب ثابت ممنوع',
                     'امن دخولك','حجز ربح','احجز ارباح','امن جزء',
                     # إضافات (شوهدت في caption صورة Cascade Channel 15/6)
                     'وصلنا للهدف','وصلنا الهدف','وصلنا لهدف','حققنا الهدف',
                     'مبروك','صفقتنا كانت','الصفقة وصلت','جني ارباح','جني الارباح',
                     'انعكاس زيرو','زيرو انعكاس','زيرو ستوب','نقاط ربح','نقطة ربح',
                     'الحمد لله وصلنا','بفضل الله وصلنا',
                     'وصول قبل الاغلاق','وصول قبل الإغلاق','اغلاق علا','اغلاق على',
                     'إغلاق على','قبل الاغلاق']
    lo = text.lower()
    if any(p in lo for p in _exit_phrases): return True
    return False


def quick_filter(text: str) -> bool:
    if not text: return False
    clean = text.strip()
    no_emoji = re.sub(r'[\U00010000-\U0010ffff]', '', clean)
    no_emoji = re.sub(r'[\u2600-\u27ff\u2300-\u23ff]', '', no_emoji)
    no_emoji = re.sub(r'[^\w\s./+\-]', '', no_emoji).strip()
    if len(no_emoji) < 8: return False
    has_trade = bool(re.search(
        r'buy|sell|xau|gold|btc|entry|sl|tp|stop|target'
        r'|بيع|دخول|هدف|اقفل|خروج|تأمين|breakeven'
        r'|[0-9]{4}[.,][0-9]{1,3}',
        clean, re.IGNORECASE))
    if not has_trade: return False

    spam = ['PUT (SELL)','PUT (BUY)','CALL (BUY)','binary option','for 3 minutes','for 5 minutes','expiry','OTC market',
            'deep pullback','waterfall',"let's go",'can close','hold with me','be careful',
            'spikes','sideways','free trial','join now','limited slots','t.me/','just be careful','today a lot',
            'sniper hit','real trade','and this one ran','clean hit','profit secured','pips secured',
            'nice trade','well done','trade closed','position closed','target hit','tp hit','sl hit','stop loss got tagged','stop loss tagged','sl got tagged','sl tagged',
            # JUSTMARKETS channel result phrases
            'entry again','re-entry','fullmargin','full margin','داخل السوق بهدف','قناة سكالبينج','نتائج حقيقية','بعقلية صح','vt markets','توصيات هدية','فرصة دي ليك','الاشتراك الى اقوى','اقوى قناة خاصة','اقوى محلل','للاشتراك الى','رسميا انتهى العرض','ادارتك المالية معي','اليوم اخر يوم','انتهاء عرض','عرض العيد','احجز مقعدك','هل سرعة استاذ','حرق سوق','مصنع الكراسي','شعب ال kf','تسكر بيع','تسكر الصفقة','ما بتلاقيه الا','عند القناة','تفتح شراء وتسكر','وتفتح شراء ما','بتلاقيه الا عند','لا تجده الا','لن تجده الا','فرصة لن','اشتراك مجاني','ادخل قبل','قبل ان ترتفع','قبل فوات الاوان','انضم الان',
            'buy tonight','sell tonight','crazyy','wowwwww',
            'let\'s go collect','let\'s go close','alhamdulilah',
            '1st entry','2nd entry','rockett','enjoy ur weekend','fly 45pips','fly 70pips','fly 100pips','hit tp ✅','smashed the tp','waterfall 70','waterfall 45','slowly layer','here we go !','collect first okay','let\'s go collect','save your capital','gold drop','still hold not solid','momentum','if solid we cut','لوت في ','لوت بـ ','lot in ','شراء 0.','بيع 0.','0.01 لوت','0.02 لوت','0.05 لوت','0.1 لوت','زعيم الكرة','من ذيله','على الخفيف',
            # Example Channel & promotional spam
            'click here to claim','unlock all the trades','claim your spot','which direction?',
            'which direction','buy🔼','sell 🔽','buy🔼/ sell','🔼/ sell 🔽',
            'shared in the vip room','new trade on gold shared',
            'vip room','join the vip','access the vip','vip channel',
            'momentum still strong','pips in profit','no slowdown',
            'straight continuation','day of the x3','marathon',
            # تعليقات وإعجابات — مش إشارات
            'مش طبيعي','عاش','انجز','اقسم بالله','تسلم','مبدددع','يختاي','شررررر',
            'مبروك','الحمد لله','تسلم ايدك','حبيب القلب','اسطورة','كسبان','بارك الله',
            'ربح سريع','ارباح اليوم','احجزو نصف','نتائج شغلنا','لك سبع','تمت الاجابه',
            # آراء وتعليقات Channel 55 وأمثالها — مش إشارات
            'مصمم معا','رح يندم','معاند','عم يصدق','القنوات الفاشل',
            'بكل قوة','لهدفنا','رح يصعد','مش مشكلة','رح يجيب هدف',
            'باذن الله','ورح يجيب','والله لا انو',
            # Recap/results messages — مش إشارات جديدة
            'ولله الحمد كما ترون','تم الغاء اوامر','واللي طلع بدري',
            'الله يبارك لكم','دقة الاشارات','من حسن حظكم',
            'واللي استمر','مأمّن الصفقه','ليحقق اليوم',
            'تم الوصول لهدف','ليحقق اليوم','واللي صبر',
            'نتائج اليوم','نتيجة اليوم','ها نتيجة اليوم','ادخل الصفقة','باعلى لوت عندك','قناة السكالب','قناة اللوت العالي','400% من رأس مالها','200% و100%','صياغتها بشكل مؤثر','اشتراك شهر','اشتراك شهرين','بسعر رمزي','قيمة أكبر تحليلات','اول الشي السلام عليكم انا مشتركة','مشتركة للمره الثانيه','cash is nothing more than points','massive global game','This is expected','grind 100+ hours','virtual cars','من قلبي والله','الحمد لله قد','لو كان بسيط المهم الاستمرارية','شغلك رايق وقوي','شكرا للمعاملة المحترمة','أرباح ك الآن','ارباح الآن','أرباح الان','اثبت حضورك','دعاء دخول السوق','دعاء السوق','لا تنسو دعاء','اللهم إني أدخل','اللهم بارك','اللهم ارزقنا','يالله بسم الله الرزاق','نبدي الاسبوع','نسأل الله التوفيق','رزق حلال','الرزق الحلال','XAUUSDm \u061f M1,','M1, 445','M1, 449','M1, 450','Géld vs\\US','Gold vs\\US Dollar','taast.682','+18.25','Eigelee:','طكلاقة:',
            # Channel 24 / إعلانات النتائج بالـ PIP
            'gold buy 100pip','gold buy 170pip','gold buy 190pip','gold sell 100pip',
            'gold buy 130pip','gold buy 120pip','gold buy 160pip',
            'صافي 2650 نقطة','صافي 2500 نقطة','الحمدلله بفضل الله شغل قناتي',
            'شغل قناتي السكالب','شغل قناة السكالب',
            '50 نقطه ربح','80 نقطه ربح','100 نقطه ربح خاصه','100 نقطه ربح اسكالب',
            '50 نقطه ربح خاصه','50 نقطه ربح اسكالب',
            'nقطه ربح','نقطه ربح 🔥','زيرو ستوبات اهداف',
            'كل الصفقات زيرو ستوبات','اضرب و اهرب','اضرب وأهرب',
            'بوووووووم','بووووووم','بوووووم','بوووم',
            'ننتظر دخول اخر','نلحق نقط الدخول','شلال دم ذهب',
            'الحمدلله مع هالصفقة','ربح ٥٥ دولار','ربح 55 دولار',
            '280 نقطه','130 نقطه','100 نقطه ربح',
            'الخاصه بتعمل','الخاصه بتضرب','الخاصه في حته',
            'روقاان الخاصه','متع عينك','الصياد عمها',
            'دقائق ونكون معاكم لايف','معاكم لايف',
            'ملك الذهب','ملك السوق','عم الدهب',
            'حضووووور','حضوووور','تفاعلك و حماسك',
            'يلا بسرعه نلحق','بسرعه نلحق',
            'موسم الأرباح','تداول بذكاء وليس بجهد',
            # Split-Signal testimonials
            'الحمدلله مع هالصفقة بكون طبقت',
            'بكون طبقت','من اصل دخولي','ترفع لك القبعة',
            # ── جمل إعلانية تحتوي على "بيع" لكنها مش إشارات ─────────────────
            'لا نبيع الأوهام','لا نبيع','نحن لا نبيع','لنبيع ال','لا لنبيع',
            'المصداقية هي رأس مالك','رأس مالك الحقيقي','المصداقية تظهر',
            'قد تخدعك بعض القنوات','بصفقات خيالية','نكسب معاً بوضوح',
            'لنكسب معاً','لكسب معاً','نكسب معا',
            'شركة justmarkets','شركة fbs','شركة xm','شركة exness',
            'شركة alpari','شركة tickmill','شركة icmarkets',
            'شركة للتداول','تُعد من أقوى شركات الفوركس',
            'أقوى شركات الفوركس','من أقوى شركات الفوركس',
            'سبريد منخفض جداً على الذهب','raw spread','standard – pro',
            'سحب وإيداع فوري وبطرق','أنواع حسابات متنوعة',
            'حسابات متنوعة (standard','بيئة تداول احترافية',
            'مناسبة للمبتدئين والمحترفين','تنفيذ فوري وسريع بدون إعادة تسعير',
            ]
    lo = clean.lower()
    for s in spam:
        if s in lo: return False
    return True


def _normalize_trade_command_typos(text: str) -> str:
    """Normalize common channel spelling variants before any entry parsing.

    Only command tokens are normalized; prices and free text are preserved.
    """
    value = str(text or "")
    value = re.sub(r"\bXAU\s*/\s*USD\b", "XAUUSD", value, flags=re.IGNORECASE)
    # V85.5: established channels sometimes glue the action to NOW
    # (``BUYNOW 4120`` / ``SELLNOW 4091``).  Without this normalization the
    # leading-entry guard cannot see BUY/SELL as a complete token and the
    # labelled SL/TP router can consume the new signal as an orphan update.
    # The authoritative leading-command gate still prevents prose containing
    # these words from becoming executable.
    value = re.sub(
        r"\b(BUY|SELL)NOW\b",
        lambda match: f"{match.group(1)} NOW",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(r"\bNAW\b", "NOW", value, flags=re.IGNORECASE)
    # Cascade Channel live typo: ``وخد ببع الان`` means ``وخد بيع الان``.
    # Keep the replacement token-bounded so ordinary Arabic prose is untouched.
    value = re.sub(r"(?<![\u0600-\u06FF])ببع(?![\u0600-\u06FF])", "بيع", value)
    # Live Cascade Channel typo: ``يلا اذخل اول تعزيز`` means ``يلا ادخل...``.
    # Keep it token-bounded; this normalizer must not rewrite arbitrary prose.
    value = re.sub(r"(?<![\u0600-\u06FF])اذخل(?![\u0600-\u06FF])", "ادخل", value)
    value = re.sub(
        r"\b(?:LEMET|LEMEET|LIMET|LMIT|LIMT|LIMMIT|LIMMITED)\b",
        "LIMIT",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(r"(?<![\u0600-\u06FF])ليمت(?![\u0600-\u06FF])", " LIMIT ", value, flags=re.IGNORECASE)
    return value


def _strip_trade_command_prefix(line: str):
    """Strip only explicit signal labels at the start of a Telegram line."""
    value = str(line or "").strip()
    prefixed = False
    patterns = (
        r"^(?:SIGNAL|TRADE|ENTRY|CALL|TYPE|ACTION|SETUP)\s*[:=\-–—|]+\s*",
        r"^(?:إشارة|اشارة|توصية|الصفقة|صفقة)\s*[:=\-–—|]+\s*",
    )
    for pattern in patterns:
        updated = re.sub(pattern, "", value, count=1, flags=re.IGNORECASE)
        if updated != value:
            value, prefixed = updated.strip(), True
            break
    return value, prefixed


def _line_trade_command_action(text: str, *, allow_details: bool = True):
    """Return BUY/SELL only when an executable command starts a message line.

    This deliberately rejects commentary such as ``the word BUY NOW`` and
    two-sided analysis such as ``continue buy or sell breakout``.  It is used
    as the authoritative intent gate for deterministic, fallback and AI output.

    V75 also accepts two established channel formats without relaxing the
    leading-command boundary:
      • Arabic symbol-first: ``الذهب شراء الان`` / ``ذهب بيع الان``.
      • Vertical details: ``BUY\n4030\nSL 4017``.
    """
    value = _normalize_trade_command_typos(text)
    symbol = r"(?:XAUUSD(?:M|\.M|\.VNW|\.GC)?|XAU|GOLD)"
    _message_prices = re.findall(r"(?<!\d)\d{3,5}(?:\.\d+)?(?!\d)", value)
    _message_has_label = bool(re.search(
        r"(?<![A-Za-z])(?:SL|S\.?L\.?|STOP(?:\s*LOSS)?|TP\s*\d*|TARGET|TAKE\s*PROFIT|ENTRY)|"
        r"(?:ستوب|استوب|وقف\s*الخساره|هدف|دخول)",
        value, re.IGNORECASE,
    ))
    # A bare command line is executable only when later lines contain genuine
    # trade structure: two prices, or a price plus an SL/TP/entry label.
    _message_has_vertical_details = bool(
        len(_message_prices) >= 2 or (_message_prices and _message_has_label)
    )
    for raw_line in value.splitlines() or [value]:
        line = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", " ", raw_line)
        line = re.sub(r"^[^A-Za-z0-9\u0600-\u06FF]+", "", line).strip()
        if not line:
            continue
        line = re.sub(r"\s+", " ", line)
        line, prefixed = _strip_trade_command_prefix(line)
        if not line:
            continue
        up = line.upper()

        # V85.8: some providers put the executable side after the entry:
        # ``XAUUSD 4035 sell / SL 4042 / TP ...``. Requiring the symbol at
        # the start and a price immediately before BUY/SELL keeps explanatory
        # prose outside the executable-command boundary.
        trailing_action = re.match(
            rf"^{symbol}\s*[-:|,/]*\s*"
            rf"\d{{3,5}}(?:\.\d+)?\s*[-:|,/]*\s*"
            r"(BUY|SELL|LONG|SHORT)\b",
            up,
            re.IGNORECASE,
        )
        if trailing_action and allow_details:
            token = trailing_action.group(1).upper()
            return "BUY" if token in ("BUY", "LONG") else "SELL"

        # English command must begin with symbol/action or action itself.
        m = re.match(
            rf"^(?:{symbol}\s*[-:|,/]*\s*)?(BUY|SELL|LONG|SHORT)\b(.*)$",
            up, re.IGNORECASE,
        )
        if m:
            token = m.group(1).upper()
            action = "BUY" if token in ("BUY", "LONG") else "SELL"
            tail = m.group(2).strip()
            has_symbol = bool(re.match(rf"^{symbol}\b", up, re.IGNORECASE) or
                              re.search(rf"\b{symbol}\b", tail, re.IGNORECASE))
            has_marker = bool(re.search(r"\b(?:NOW|MARKET|ENTRY|ENTER|OPEN|LIMIT)\b", tail, re.IGNORECASE))
            has_details = bool(re.search(
                r"\b\d{3,5}(?:\.\d+)?\b|\b(?:SL|TP\d*|STOP|TARGET|TAKE\s*PROFIT)\b",
                tail, re.IGNORECASE))
            if allow_details:
                _bare_action_line = bool(re.fullmatch(r"(?:BUY|SELL|LONG|SHORT)", up, re.IGNORECASE))
                if (prefixed or has_symbol or has_marker or has_details or
                        (_bare_action_line and _message_has_vertical_details)):
                    return action
            else:
                compact = re.sub(r"[^A-Z0-9._]+", " ", up).strip()
                if prefixed and compact in ("BUY", "SELL", "LONG", "SHORT"):
                    return action
                if re.fullmatch(
                    rf"(?:(?:BUY|SELL|LONG|SHORT)(?:\s+{symbol})?\s+(?:NOW|MARKET)|"
                    rf"{symbol}\s+(?:BUY|SELL|LONG|SHORT)(?:\s+(?:NOW|MARKET))?|"
                    rf"(?:BUY|SELL|LONG|SHORT)\s+{symbol})",
                    compact, re.IGNORECASE):
                    return action

        # Arabic executable command must also begin the line.  V75 permits
        # the common symbol-first form while keeping the action at the start of
        # the executable clause (not buried inside commentary).
        am = re.match(
            r"^(?:(?:ال)?(?:ذهب|دهب)\s*[-:|,/]*\s*)?"
            r"(شراء|بيع|اشتري|اشتر|ابيع|أبيع|ادخل\s+شراء|ادخل\s+بيع|"
            r"أدخل\s+شراء|أدخل\s+بيع|دخول\s+شراء|دخول\s+بيع|"
            r"خد\s+شراء|خد\s+بيع|خذ\s+شراء|خذ\s+بيع)\b(.*)$",
            line, re.IGNORECASE)
        if am:
            first = am.group(1)
            action = "SELL" if re.search(r"بيع", first) else "BUY"
            tail = am.group(2)
            prefix_has_gold = bool(re.match(r"^(?:ال)?(?:ذهب|دهب)\b", line, re.IGNORECASE))
            has_gold = prefix_has_gold or bool(re.search(r"(?:ال)?(?:ذهب|دهب)|XAU|GOLD", tail, re.IGNORECASE))
            has_now = bool(re.search(r"(?:الان|الآن|دلوقتي|حالا|حالاً|فورا|فوراً)", tail, re.IGNORECASE))
            has_details = bool(re.search(r"\b\d{3,5}(?:\.\d+)?\b|(?:ستوب|استوب|هدف|SL|TP)", tail, re.IGNORECASE))
            bare_arabic_action = bool(re.fullmatch(r"(?:شراء|بيع|اشتري|اشتر|ابيع|أبيع)", line, re.IGNORECASE))
            if allow_details:
                if (prefixed or has_gold or has_now or has_details or
                        (bare_arabic_action and _message_has_vertical_details)):
                    return action
            elif prefixed or (has_now and (has_gold or len(tail.strip()) < 35)):
                return action
    return None


def _extract_leading_limit_entry(text: str, action: str):
    """Extract LIMIT entry from a leading command, including LEMET/LIMET typos."""
    if action not in ("BUY", "SELL"):
        return None
    value = _normalize_trade_command_typos(text)
    symbol = r"(?:XAUUSD(?:M|\.M|\.VNW|\.GC)?|XAU|GOLD)"
    for raw_line in value.splitlines():
        line = re.sub(r"^[^A-Za-z0-9\u0600-\u06FF]+", "", raw_line).strip()
        line, _ = _strip_trade_command_prefix(line)
        up = re.sub(r"\s+", " ", line.upper()).strip()
        m = re.match(rf"^(?:{symbol}\s*[-:|,/]*\s*)?{action}\b(.*)$", up, re.IGNORECASE)
        if not m:
            continue
        tail = m.group(1)
        lm = re.search(r"\bLIMIT\b(?:\s+" + symbol + r")?\s*[@:=\-]?\s*(\d{3,5}(?:\.\d+)?)", tail, re.IGNORECASE)
        if lm:
            return float(lm.group(1))
    return None


def _has_conflicting_trade_directions(text: str) -> bool:
    """Reject unresolved BUY/SELL alternatives and two-sided analysis."""
    raw = _normalize_trade_command_typos(text)
    buy = bool(re.search(r"\b(?:BUY|LONG)\b|شراء|اشتري|هنشتري|هشتري", raw, re.IGNORECASE))
    sell = bool(re.search(r"\b(?:SELL|SHORT)\b|بيع|هنبيع|هبيع", raw, re.IGNORECASE))
    if not (buy and sell):
        return False
    alternative = bool(re.search(
        r"(?:\b(?:BUY|LONG)\b|شراء).{0,80}(?:\b(?:OR|VS)\b|/|أو|او|ولا|أم|ام).{0,80}"
        r"(?:\b(?:SELL|SHORT)\b|بيع)|"
        r"(?:\b(?:SELL|SHORT)\b|بيع).{0,80}(?:\b(?:OR|VS)\b|/|أو|او|ولا|أم|ام).{0,80}"
        r"(?:\b(?:BUY|LONG)\b|شراء)", raw, re.IGNORECASE | re.DOTALL))
    if alternative:
        return True
    return not bool(_line_trade_command_action(raw, allow_details=True))


def _entry_intent_guard(sig: dict, text: str):
    """Return ``(allowed, reason)`` for a parsed new-entry candidate.

    Normal parsers must match a leading command line.  State-bound assemblers
    are trusted only when they carry an explicit internal marker created by the
    channel-scoped continuation logic.
    """
    action = str((sig or {}).get("action") or "").upper()
    order_type = str((sig or {}).get("order_type") or "").upper()
    if action not in ("BUY", "SELL") or order_type not in ("MARKET", "LIMIT"):
        return True, "not_new_entry"
    # V76: apply the two-sided direction conflict barrier to every parsed
    # entry candidate, including AI output and trusted continuation paths.
    # A question such as "الذهب شراء ولا بيع" must never become a live order.
    if _has_conflicting_trade_directions(text):
        return False, "conflicting_trade_directions"
    trusted = bool(
        sig.get("_contextual_entry") or
        sig.get("_contextual_reentry") or
        sig.get("_split_assembled") or
        sig.get("_partial_assembled") or
        sig.get("_legacy_reason") in ("VANTAGE_AGAIN",)
    )
    if trusted:
        return True, "trusted_channel_state"
    leading = _line_trade_command_action(text, allow_details=True)
    if leading != action:
        return False, "leading_command_missing"
    no_details_market = (
        order_type == "MARKET" and not sig.get("entry") and not sig.get("sl")
        and not any(sig.get(k) for k in ("tp1", "tp2", "tp3", "tp4"))
    )
    if no_details_market and is_quick_entry_signal(text) != action:
        return False, "quick_command_not_complete"
    return True, "explicit_command"


def is_quick_entry_signal(text: str):
    """Detect a no-details entry only from a complete command line.

    V73 centralizes the command boundary: parser/AI output cannot turn prose,
    quoted words, results or two-sided market analysis into a live order.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    typo_normalizer = globals().get("_normalize_trade_command_typos")
    clean = typo_normalizer(text) if typo_normalizer is not None else text
    if re.search(r"t\.me/|telegram\.me/|https?://|www\.", clean, re.IGNORECASE):
        return None
    if is_result_message(clean):
        return None
    if re.search(r"\b(?:SL|TP\d*|STOP|TARGET|TAKE\s*PROFIT)\b|\b\d{3,5}(?:\.\d+)?\b",
                 clean, re.IGNORECASE):
        return None
    if _has_conflicting_trade_directions(clean):
        return None
    return _line_trade_command_action(clean, allow_details=False)


def _is_high_confidence_promo(
    text: str,
    chat_id=None,
    has_media: bool = False,
    vision_allowed: bool = False,
) -> bool:
    """Identify invite-link promotions before OCR/AI without eating signals.

    The filter intentionally requires a Telegram invite plus promotional shape.
    A leading executable BUY/SELL command or labelled price plan always wins.
    Dedicated zone screenshots are never classified here.
    """
    raw = str(text or "").strip()
    if not raw:
        return False
    if chat_id in ZONE_SCREENSHOT_CHANNELS:
        return False
    invite = bool(re.search(
        r"(?:https?://)?(?:t|telegram)\.me/(?:\+|joinchat/|addlist/|[A-Za-z0-9_]{4,})|"
        r"tg://join",
        raw,
        re.IGNORECASE,
    ))
    if not invite:
        return False

    leading_action = _line_trade_command_action(raw, allow_details=True)
    labelled_plan = bool(
        leading_action
        and re.search(
            r"(?:\b(?:SL|S\.?L\.?|TP\d*|STOP(?:\s+LOSS)?|TARGET|"
            r"TAKE\s+PROFIT|ENTRY|LIMIT)\b|ستوب|استوب|وقف\s*الخسارة|هدف|"
            r"(?<!\d)\d{3,5}(?:\.\d+)?(?!\d))",
            raw,
            re.IGNORECASE,
        )
    )
    if labelled_plan or is_quick_entry_signal(raw) in ("BUY", "SELL"):
        return False

    promo_markers = re.findall(
        r"(?:"
        r"\b(?:JOIN|SUBSCRIBE|VIP|FREE|GROUP|CHANNEL|LINK|CLICK|MEMBERS?|"
        r"REGISTER|OFFER|BONUS|GIVEAWAY)\b|"
        r"انضم|اشترك|القناة\s+الخاصة|قناه\s+الخاصة|قناة\s+صديقي|"
        r"جروب|مجموعة|الرابط|لينك|احجز\s+مكانك|العدد\s+محدود|"
        r"مجانا|مجانية|هدية|توصيات\s+مجانية|الربط\s+هيقفل"
        r")",
        raw,
        re.IGNORECASE,
    )
    has_signal_labels = bool(re.search(
        r"\b(?:SL|S\.?L\.?|TP\d*|STOP(?:\s+LOSS)?|TARGET|"
        r"TAKE\s+PROFIT|ENTRY)\b|ستوب|استوب|وقف\s*الخسارة|هدف",
        raw,
        re.IGNORECASE,
    ))
    has_action_price = bool(
        re.search(r"\b(?:BUY|SELL|LONG|SHORT)\b|شراء|بيع", raw, re.IGNORECASE)
        and re.search(r"(?<!\d)\d{3,5}(?:\.\d+)?(?!\d)", raw)
    )

    # Media on a configured Vision channel gets a slightly stricter threshold:
    # only an unmistakable promotion may suppress the expensive image read.
    if has_media and vision_allowed:
        return bool(
            len(promo_markers) >= 2
            and not leading_action
            and not has_signal_labels
            and not has_action_price
        )
    return bool(
        promo_markers
        and not leading_action
        and not has_signal_labels
        and not has_action_price
    )


def _pending_kind_for_trigger(
    action: str, trigger_price: float, current_price: float
) -> str:
    """Return STOP for breakout-side triggers, otherwise LIMIT for a retest."""
    side = str(action or "").upper()
    trigger = float(trigger_price or 0)
    current = float(current_price or 0)
    if side == "BUY":
        return "STOP" if trigger >= current else "LIMIT"
    if side == "SELL":
        return "STOP" if trigger <= current else "LIMIT"
    return "LIMIT"


def parse_conditional_order(text: str, current_price: float):
    """
    يحلل جمل شرطية ("لو وصل 60 بيع") ويرجع pending order أو None
    - price مرونة: "60" → 4560 بناءً على السعر الحالي
    """
    # ── استبعاد رسائل التسويق التي تبدأ بـ "لو" ────────────────────────
    _marketing = [
        'لو إنت داخل السوق', 'لو انت داخل السوق',
        'لو كنت تبحث', 'لو عاوز', 'لو حابب',
        'لو إنت من الناس', 'لو بتسأل', 'لو رأيت',
        'if you are', 'if you want', 'if you need',
    ]
    if any(m in text for m in _marketing):
        return None
    # ── استبعاد رسائل الرغوة/التعليق (مش إشارات) ──────────────────────
    # مثال حقيقي: "البيع بتاعنا كان صح 100٪ ولو مكنش صح..." → كانت بتعمل أمر وهمي
    _venting = [
        'اقسم بالله', 'عشوائية', 'كسم', '😡', '😤', '🤬',
        'كان صح', 'مكنش صح', 'مكنش', 'للأسف', 'للاسف',
    ]
    if any(v in text for v in _venting):
        return None
    # ── استبعاد رسائل التحليل (بدون فعل أمر صريح) ──────────────────────
    _analysis_only = [
        'نراقب', 'نتابع', 'ننتظر', 'هابط شويه', 'صاعد شويه',
        'watch', 'waiting', 'monitoring', 'هدفك', 'المنطقة',
        'تحليل', 'سيناريو', 'قد ينزل', 'قد يصعد', 'من المتوقع',
    ]
    # لو الرسالة تحليل بدون فعل أمر مباشر → تجاهل
    _has_direct_cmd = bool(re.search(
        r'\b(بيع|اشتري|شتري|sell now|buy now|ادخل|دخول الآن)\b',
        text, re.IGNORECASE))
    if not _has_direct_cmd and any(a in text for a in _analysis_only):
        return None
    # MT5 position screenshot: "شراء 0.02 لوت في"
    if 'لوت في' in text or 'لوت بـ' in text:
        return None
    if re.search(r'(?:شراء|بيع)\s+0\.\d+\s+لوت', text):
        return None
    if not re.search(
        r'(^|\s)(لو|إذا|اذا|متى|عندما|عند\s|لما\s|في حال|if\b|when\b|wait for|انتظر|انتظري)',
        text, re.IGNORECASE | re.MULTILINE):
        return None

    lo = text.lower()
    action = None
    # ⚠️ FIX (bug #12): "بع" بدون حدود كلمة كانت بتطابق "تبعنا/بياكلو/طبعاً"
    # → رسالة تفاخر من Channel 24 ("الستوب تبعنا ١٥٠ نقطة... عند الباقي")
    # فتحت SELL LIMIT حقيقي يوم 9/6. دلوقتي "بع" لازم كلمة مستقلة.
    if re.search(r'(sell|بيع|(?:^|[\s،,.!؟:])بع(?:$|[\s،,.!؟:])|خد\s*بيع|خذ\s*بيع)', lo):  action = "SELL"
    elif re.search(r'(buy|شراء|اشتري|شتري|خد\s*شراء|خذ\s*شراء)', lo): action = "BUY"
    if not action: return None

    price = None
    for _m in re.finditer(r'\b(\d{4,5}\.?\d*|\d{2,3}\.?\d*)\b', text):
        if text[_m.end():_m.end()+1] in ('٪', '%'):   # نسبة مئوية مش سعر
            continue
        # FIX (bug #12): الرقم اللي بعده "نقطة/نقاط/pip" ده عدد نقاط مش سعر
        # ("الستوب تبعنا 150 نقطة" كان بيتحول لسعر 4350 ويفتح أمر!)
        _after = text[_m.end():_m.end()+12]
        if re.match(r'\s*(نقطه|نقطة|نقاط|نقط|pips?|points?|بيب)', _after, re.IGNORECASE):
            continue
        val = float(_m.group(1))
        if val > 1000:
            # FIX (bug #12): سعر صريح لازم يكون قريب من السعر الحالي —
            # كان أي رقم ضخم (ID قناة في رسالة محوّلة مثلاً) بيتقبل كسعر
            # (شوهد في اللوج: "Conditional بعيد جداً 1204039990355463680$")
            if current_price and not (0.5 * current_price <= val <= 1.5 * current_price):
                continue
            price = val; break
        elif 10 < val < 1000:
            base = int(current_price / 100) * 100
            candidate = base + val
            if abs(candidate - current_price) > 200:
                candidate = base - 100 + val
            price = round(candidate, 2); break
    if not price: return None

    # ── SL لازم يكون بعيد كافي (> 5 points) عن الـ entry ──────────────
    _sl_m  = re.search(r'\b(?:SL|Stop\s*Loss|استوب|وقف)\s*[:=\-]?\s*(\d{4,5}\.?\d*)', text, re.IGNORECASE)
    _tp_d  = find_tps(text) if find_tps else {}
    _sl_v  = float(_sl_m.group(1)) if _sl_m else None

    # لو SL موجود ومسافته < 5 points → حساب خاطئ، تجاهل
    if _sl_v and abs(_sl_v - price) < 5.0:
        return None
    # مثال: target=4560 → أمر عند 4559.6 (نطاق 4559.35~4559.85)
    flex = 0.4
    pending_kind = _pending_kind_for_trigger(action, price, current_price)
    if action == "SELL":
        order_type = (
            mt5.ORDER_TYPE_SELL_STOP
            if pending_kind == "STOP"
            else mt5.ORDER_TYPE_SELL_LIMIT
        )
        adj_price = price - flex
    else:
        order_type = (
            mt5.ORDER_TYPE_BUY_STOP
            if pending_kind == "STOP"
            else mt5.ORDER_TYPE_BUY_LIMIT
        )
        adj_price = price + flex

    # ── استخرج SL و TPs من النص ──────────────────────────────────────────

    return {
        "action": action, "order_type": order_type,
        "price": round(adj_price, 2), "raw_price": price,
        "sl": _sl_v,
        "tp1": _tp_d.get("tp1"), "tp2": _tp_d.get("tp2"),
        "tp3": _tp_d.get("tp3"), "tp4": _tp_d.get("tp4"),
    }


# ════════════════════════════════════════════════════════════════════════════
# V61 Hybrid AI Parser — deterministic first, GPT structured-output fallback,
# Claude failover. AI output is always validated before it can reach execution.
# ════════════════════════════════════════════════════════════════════════════

_AI_PARSER_SYSTEM_PROMPT = """أنت محلل إشارات تداول فوركس متخصص في ربط رسائل قنوات تيليجرام المتتابعة.

قواعد عامة:
1. الرسالة المستقلة تحتاج BUY/SELL/شراء/بيع + رمز أو دلالة ذهب واضحة.
2. تجاهل الإعلانات والروابط والتهاني والنتائج القديمة.
3. لا تستنتج اتجاهاً من سياق قناة عادية.
4. لا تنفذ شيئاً؛ أنت فقط تستخرج بنية الرسالة. الكود سيتحقق منها لاحقاً.

قواعد القنوات السياقية فقط عندما contextual=true والسياق أحدث من 45 دقيقة:
- يجوز استخدام last_action للرسائل المكملة التي لا تكتب الاتجاه مرة ثانية.
- "دخولنا من 3987" = context_update فقط، لا تفتح صفقة جديدة.
- "عند 84 خد شراء" = trade BUY LIMIT؛ أكمل 84 إلى السعر الكامل الأقرب للـ reference.
- "واخر دخول من 80" = trade LIMIT إضافي بنفس last_action.
- "صفقه 3980 هدفها 3986" = management attach_tp_by_entry، entry=3980، mgmt_price=3986.
- "استوبك عند الدخول" = management breakeven.
- "اقفلها ع 50 او 60 بيب" = management close_pips واستخدم 50.
- "عند 3988 اقفل 83" = management close_entry_at؛ trigger=3988 وentry=3983.
- "وصل 89 يلا اقفل 83" = management close_entry_now؛ entry=3983.
- "شراء الان" أو "بيع الان" = MARKET واضح حتى بدون رقم.
- كلمة عقدين تعني دخولين منفصلين، والتعزيز لا يكون إلا بأمر صريح من القناة.

مهم: لا تجعل قاعدة BUY/SELL الصريح تلغي أوامر الإدارة أو الاستكمال في contextual=true.
اختر نوعاً واحداً فقط: trade أو management أو context_update أو ignore.
"""

_AI_PARSER_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "is_signal": {"type": "boolean"},
        "type": {"type": "string", "enum": ["trade", "management", "context_update", "ignore"]},
        "action": {"anyOf": [{"type": "string", "enum": ["BUY", "SELL"]}, {"type": "null"}]},
        "symbol": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "order_type": {"anyOf": [{"type": "string", "enum": ["MARKET", "LIMIT"]}, {"type": "null"}]},
        "entry": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "sl": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "tp1": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "tp2": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "tp3": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "tp4": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "mgmt_type": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "mgmt_price": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "mgmt_entry": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "mgmt_pips": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "mgmt_levels": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "mgmt_count": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string"}
    },
    "required": [
        "is_signal", "type", "action", "symbol", "order_type", "entry", "sl",
        "tp1", "tp2", "tp3", "tp4", "mgmt_type", "mgmt_price", "mgmt_entry",
        "mgmt_pips", "mgmt_levels", "mgmt_count", "confidence", "reason"
    ]
}

_AI_ALLOWED_MGMT = {
    "breakeven", "close_all", "close_pips", "close_at", "exit_at", "modify_tp",
    "modify_sl", "move_sl_all", "lock_profit", "attach_tp_by_entry",
    "close_entry_at", "close_entry_now", "reinforce",
    "entry_at_price", "execute_pending_market", "pending_close", "close_first"
}
# Cascade is intentionally absent from AI management.  Only the deterministic,
# channel-scoped parser may arm reinforcement automation from a complete plan.
_ai_provider_failures = {"openai": 0, "anthropic": 0}
_ai_provider_disabled_until = {"openai": 0.0, "anthropic": 0.0}
_ai_provider_last_ok = {"openai": False, "anthropic": False}


def _sanitize_ai_parser_text(value, limit=900):
    _invisible = {0x200F, 0x200E, 0x200B, 0x200C, 0x200D,
                  0xFEFF, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E}
    result = []
    for ch in str(value or ""):
        if ord(ch) in _invisible:
            continue
        cat = unicodedata.category(ch)
        if cat.startswith(("L", "N", "P", "Z", "M")) or ch in "+-./\\@#%$":
            result.append(ch)
        elif ch == "\n":
            result.append(ch)
    return "".join(result).strip()[:limit]


def _prepare_ai_parser_input(text, channel_name, channel_context):
    """Return sanitized provider-neutral input or None when paid parsing is unnecessary."""
    channel_context = dict(channel_context or {})
    ctx_action = str(channel_context.get("action") or "").upper()
    ctx_recent = bool(channel_context.get("contextual") and ctx_action in ("BUY", "SELL") and
                      (channel_context.get("age_sec") is None or
                       float(channel_context.get("age_sec") or 0) <= 2700))
    context_words = bool(re.search(
        r"شراء|بيع|buy|sell|دخول|هدف|استوب|ستوب|اقفل|اغلق|خروج|تأمين|عند\s*\d|"
        r"صفق(?:ة|ه)|وصل\s*\d|بيب|pip|تعزيز", text, re.IGNORECASE))
    if not quick_filter(text) and not (ctx_recent and context_words):
        return None

    result_kw = (
        "tp hit", "tp done", "target hit", "sl hit", "trade closed", "position closed",
        "hit tp", "tp1 hit", "tp2 hit", "tp3 hit", "+pips", "pips profit", "pips hit",
        "closed in profit", "هدف وصل", "الهدف وصل", "وصل الهدف", "وصلنا الهدف", "تم الهدف", "ربحنا", "أُغلقت بربح"
    )
    if any(p in text.lower() for p in result_kw):
        return None
    if not re.search(r"\b\d{4,5}(?:\.\d+)?\b", text) and not (ctx_recent and context_words):
        return None

    safe_ctx = {
        "contextual": bool(channel_context.get("contextual")),
        "last_action": ctx_action if ctx_action in ("BUY", "SELL") else None,
        "reference": channel_context.get("reference"),
        "market_price": channel_context.get("market_price"),
        "age_sec": channel_context.get("age_sec"),
        "open_positions": channel_context.get("open_positions", [])[:5],
        "pending_orders": channel_context.get("pending_orders", [])[:5],
    }
    user_input = (
        f"القناة: {_sanitize_ai_parser_text(channel_name, 160)}\n"
        f"السياق: {json.dumps(safe_ctx, ensure_ascii=False)}\n"
        f"الرسالة:\n{_sanitize_ai_parser_text(text, 1000)}"
    )
    return user_input, safe_ctx, ctx_recent


def _ai_complete_price(value, safe_ctx):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    ref = safe_ctx.get("reference") or safe_ctx.get("market_price") or 0
    try:
        ref = float(ref or 0)
    except (TypeError, ValueError):
        ref = 0
    if 0 < number < 100 and ref > 0:
        try:
            return float(_complete_short_price(number, ref))
        except Exception:
            return number
    return number


def _normalize_ai_parser_result(parsed, provider, gold_sym, safe_ctx, ctx_recent, original_text):
    """Strict post-model validation. No provider response reaches execution unvalidated."""
    if not isinstance(parsed, dict):
        return None
    reason = _sanitize_ai_parser_text(parsed.get("reason", ""), 220)
    confidence = parsed.get("confidence", 0)
    try:
        confidence = max(0.0, min(float(confidence), 1.0))
    except (TypeError, ValueError):
        confidence = 0.0
    sig_type = str(parsed.get("type") or "ignore").lower()
    prefix = "GPT" if provider == "openai" else "Claude"

    if sig_type == "context_update":
        entry = _ai_complete_price(parsed.get("entry"), safe_ctx)
        action = str(parsed.get("action") or "").upper()
        if action not in ("BUY", "SELL"):
            action = safe_ctx.get("last_action") if ctx_recent else None
        if not ctx_recent and action not in ("BUY", "SELL"):
            return None
        log.info(f"🤖 {prefix}: تحديث سياق فقط conf={confidence:.2f} — {reason}")
        return {"_context_update": True, "action": action, "entry": entry,
                "_ai_provider": provider, "_ai_confidence": confidence}

    if sig_type == "management":
        mgmt_type = str(parsed.get("mgmt_type") or "").strip().lower()
        # Providers occasionally return the natural alias ``move_sl`` while
        # the executable allow-list uses ``modify_sl``.  Normalize the alias
        # before validation; deterministic parsing still has first priority.
        if mgmt_type == "move_sl":
            mgmt_type = "modify_sl"
        if mgmt_type not in _AI_ALLOWED_MGMT:
            log.warning(f"⚠️ {prefix} management rejected: unsupported type={mgmt_type!r}")
            return None
        if (
            mgmt_type == "reinforce"
            and not _is_explicit_reinforce_command(original_text)
        ):
            log.warning(
                f"⚠️ {prefix} reinforcement rejected: "
                "explicit imperative command missing"
            )
            return None
        if not ctx_recent and not re.search(r"اقفل|اغلق|خروج|استوب|ستوب|هدف|tp|sl|تعزيز|cascade", original_text, re.IGNORECASE):
            return None
        mgmt = {"type": mgmt_type}
        price = _ai_complete_price(parsed.get("mgmt_price"), safe_ctx)
        entry = _ai_complete_price(parsed.get("mgmt_entry"), safe_ctx)
        if price is not None:
            mgmt["price"] = price
        if entry is not None:
            mgmt["entry"] = entry
        if parsed.get("mgmt_pips") is not None:
            try: mgmt["pips"] = max(0.0, float(parsed["mgmt_pips"]))
            except (TypeError, ValueError): pass
        if parsed.get("mgmt_levels") is not None:
            try: mgmt["levels"] = max(1, min(int(parsed["mgmt_levels"]), 10))
            except (TypeError, ValueError): pass
        if parsed.get("mgmt_count") is not None:
            try: mgmt["count"] = max(1, min(int(parsed["mgmt_count"]), 3))
            except (TypeError, ValueError): pass
        action = str(parsed.get("action") or "").upper()
        if action in ("BUY", "SELL"):
            mgmt["action"] = action
        log.info(f"🤖 {prefix}: أمر إدارة {mgmt} conf={confidence:.2f} — {reason}")
        result = {"_mgmt": mgmt, "_ai_provider": provider, "_ai_confidence": confidence}
        for key in ("tp1", "tp2", "tp3", "tp4"):
            val = _ai_complete_price(parsed.get(key), safe_ctx)
            if val is not None:
                result[key] = val
        return result

    if sig_type == "ignore" or not bool(parsed.get("is_signal")):
        log.info(f"🤖 {prefix}: مش إشارة conf={confidence:.2f} — {reason}")
        return None

    if sig_type != "trade":
        return None
    action = str(parsed.get("action") or "").upper()
    if action not in ("BUY", "SELL") and ctx_recent:
        action = safe_ctx.get("last_action")
    if action not in ("BUY", "SELL"):
        return None
    # A normal channel may not borrow a direction that was never written in this message.
    if not safe_ctx.get("contextual") and not re.search(r"\b(?:buy|sell)\b|شراء|بيع", original_text, re.IGNORECASE):
        return None
    order_type = str(parsed.get("order_type") or "MARKET").upper()
    if order_type not in ("MARKET", "LIMIT"):
        return None
    entry = _ai_complete_price(parsed.get("entry"), safe_ctx)
    if order_type == "LIMIT" and entry is None:
        return None
    symbol = str(parsed.get("symbol") or gold_sym)
    if "XAU" in symbol.upper() or symbol.upper() == "GOLD":
        symbol = gold_sym
    sig = {
        "symbol": symbol, "action": action, "order_type": order_type, "entry": entry,
        "sl": _ai_complete_price(parsed.get("sl"), safe_ctx),
        "tp1": _ai_complete_price(parsed.get("tp1"), safe_ctx),
        "tp2": _ai_complete_price(parsed.get("tp2"), safe_ctx),
        "tp3": _ai_complete_price(parsed.get("tp3"), safe_ctx),
        "tp4": _ai_complete_price(parsed.get("tp4"), safe_ctx),
        "_ai_provider": provider, "_ai_confidence": confidence,
    }
    log.info(f"🤖 {prefix}: إشارة تداول {action} {order_type} conf={confidence:.2f} — {reason}")
    return sig


def _mark_ai_provider_success(provider):
    _ai_provider_last_ok[provider] = True
    _ai_provider_failures[provider] = 0
    _ai_provider_disabled_until[provider] = 0.0


def _mark_ai_provider_failure(provider, error):
    _ai_provider_last_ok[provider] = False
    code = getattr(error, "code", None)
    is_rate_limit = (code == 429 or "429" in str(error))
    if provider == "openai" and is_rate_limit:
        # A 429 is quota/rate pressure, not a transient JSON parse miss.  Stop
        # hammering OpenAI immediately and route deterministic misses to Claude.
        _ai_provider_failures[provider] = 0
        _ai_provider_disabled_until[provider] = _time_module.time() + OPENAI_429_COOLDOWN_SEC
        log.warning(
            f"⚠️ AI parser rate-limit [openai] → Claude مباشر لمدة "
            f"{OPENAI_429_COOLDOWN_SEC//60} دقيقة (HTTP 429)")
        return
    _ai_provider_failures[provider] = int(_ai_provider_failures.get(provider, 0)) + 1
    if _ai_provider_failures[provider] >= 3:
        _ai_provider_disabled_until[provider] = _time_module.time() + 300.0
        log.warning(f"⚠️ AI parser circuit open [{provider}] لمدة 5 دقائق بعد 3 أخطاء متتالية")
    log.warning(f"⚠️ AI parser error [{provider}]: {error}")


def gpt_parse_signal(text, gold_sym, channel_name="", channel_context=None):
    """OpenAI parser using strict JSON Schema output. Returns the legacy parser envelope."""
    if not OPENAI_API_KEY:
        return None
    prepared = _prepare_ai_parser_input(text, channel_name, channel_context)
    if not prepared:
        return None
    user_input, safe_ctx, ctx_recent = prepared
    body = json.dumps({
        "model": OPENAI_PARSER_MODEL,
        "messages": [
            {"role": "system", "content": _AI_PARSER_SYSTEM_PROMPT},
            {"role": "user", "content": user_input},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "telegram_trade_parser",
                "strict": True,
                "schema": _AI_PARSER_SCHEMA,
            },
        },
        "max_completion_tokens": 500,
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions", data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {OPENAI_API_KEY}"})
    try:
        with urllib.request.urlopen(req, timeout=7) as resp:
            result = json.loads(resp.read())
        content = result["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(str(x.get("text", "")) for x in content if isinstance(x, dict))
        parsed = json.loads(str(content).strip())
        normalized = _normalize_ai_parser_result(parsed, "openai", gold_sym, safe_ctx, ctx_recent, text)
        _mark_ai_provider_success("openai")
        return normalized
    except Exception as exc:
        _mark_ai_provider_failure("openai", exc)
        dlq_write("gpt_error", text, extra={"err": str(exc)}, ch_id=None, ch_name=channel_name or None)
        return None


def claude_parse_signal(text, gold_sym, channel_name="", channel_context=None):
    """Anthropic parser retained as secondary provider/fallback."""
    if not ANTHROPIC_API_KEY:
        return None
    prepared = _prepare_ai_parser_input(text, channel_name, channel_context)
    if not prepared:
        return None
    user_input, safe_ctx, ctx_recent = prepared
    body = json.dumps({
        "model": ANTHROPIC_PARSER_MODEL,
        "max_tokens": 500,
        "temperature": 0,
        "system": _AI_PARSER_SYSTEM_PROMPT + "\nأعد JSON فقط وبنفس الحقول المطلوبة دون Markdown.",
        "messages": [{"role": "user", "content": user_input +
            "\nالحقول المطلوبة: " + ", ".join(_AI_PARSER_SCHEMA["required"])}],
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body,
        headers={"Content-Type": "application/json", "x-api-key": ANTHROPIC_API_KEY,
                 "anthropic-version": "2023-06-01"})
    try:
        with urllib.request.urlopen(req, timeout=7) as resp:
            result = json.loads(resp.read())
        content = result["content"][0]["text"].strip()
        if content.startswith("```"):
            content = content.split("```", 2)[1]
            if content.startswith("json"):
                content = content[4:]
        parsed = json.loads(content.strip())
        # Older Claude responses may omit fields; fill neutral defaults before validation.
        defaults = {
            "is_signal": False, "type": "ignore", "action": None, "symbol": None,
            "order_type": None, "entry": None, "sl": None, "tp1": None, "tp2": None,
            "tp3": None, "tp4": None, "mgmt_type": None, "mgmt_price": None,
            "mgmt_entry": None, "mgmt_pips": None, "mgmt_levels": None,
            "mgmt_count": None, "confidence": 0.5, "reason": ""
        }
        defaults.update(parsed if isinstance(parsed, dict) else {})
        normalized = _normalize_ai_parser_result(defaults, "anthropic", gold_sym, safe_ctx, ctx_recent, text)
        _mark_ai_provider_success("anthropic")
        return normalized
    except Exception as exc:
        _mark_ai_provider_failure("anthropic", exc)
        dlq_write("claude_error", text, extra={"err": str(exc)}, ch_id=None, ch_name=channel_name or None)
        return None


def _ai_provider_order():
    provider = AI_PARSER_PROVIDER if AI_PARSER_PROVIDER in ("auto", "openai", "anthropic") else "auto"
    if provider == "openai":
        order = ["openai"]
        if AI_PARSER_FAILOVER: order.append("anthropic")
    elif provider == "anthropic":
        order = ["anthropic"]
        if AI_PARSER_FAILOVER: order.append("openai")
    else:
        # GPT is preferred for this narrow parser because strict JSON Schema output
        # removes a major failure class; Claude remains a live failover.
        order = ["openai", "anthropic"]
    return [p for p in order if (OPENAI_API_KEY if p == "openai" else ANTHROPIC_API_KEY)]


def hybrid_ai_parse_signal(text, gold_sym, channel_name="", channel_context=None):
    """Provider-neutral fallback parser. Deterministic parsing must run before this."""
    providers = _ai_provider_order()
    if not providers:
        return None
    for provider in providers:
        if _ai_provider_disabled_until.get(provider, 0) > _time_module.time():
            continue
        _ai_provider_last_ok[provider] = False
        result = (gpt_parse_signal(text, gold_sym, channel_name, channel_context)
                  if provider == "openai"
                  else claude_parse_signal(text, gold_sym, channel_name, channel_context))
        # A successful provider decision of "ignore" is final. Failover is only
        # for transport/API/JSON failures, never to shop for a different answer.
        if _ai_provider_last_ok.get(provider):
            return result
    return None

# ════════════════════════════════════════════════════════════════════════════
# Prometheus Exporter — metrics endpoint على port 9090+bot_index
# ════════════════════════════════════════════════════════════════════════════
_PROM_PORT_BASE = 9090   # Exness=9090, Valetax=9091, ...

def _init_prometheus(bot_tag: str):
    """
    يشغل HTTP server للـ metrics على port فريد لكل بوت.
    pip install prometheus_client
    """
    try:
        from prometheus_client import (
            start_http_server, Counter, Gauge,
            Histogram, Info, CollectorRegistry, REGISTRY
        )

        _BOT_TAGS = ['EXNESS','VALETAX','VANTAGE','XLENCE',
                     'SUPREMEFX','WELTRADE','JUSTMARKETS']
        port = _PROM_PORT_BASE + (_BOT_TAGS.index(bot_tag)
                                  if bot_tag in _BOT_TAGS else 7)

        labels = {"bot": bot_tag}

        # ── Counters ─────────────────────────────────────────────────────────
        c_signals_in    = Counter("mybot_signals_total",
            "إجمالي الإشارات الواردة", ["bot", "channel"])
        c_signals_exec  = Counter("mybot_executions_total",
            "إجمالي الصفقات المنفذة", ["bot", "result"])
        c_signals_spam  = Counter("mybot_spam_total",
            "إجمالي الرسايل المفلترة", ["bot"])
        c_cb_trips      = Counter("mybot_circuit_breaker_trips_total",
            "عدد مرات فتح الـ Circuit Breaker", ["bot"])
        c_dlq_writes    = Counter("mybot_dlq_writes_total",
            "عدد الرسايل في الـ Dead Letter Queue", ["bot", "reason"])
        c_mt5_reconnect = Counter("mybot_mt5_reconnects_total",
            "عدد مرات إعادة الاتصال بـ MT5", ["bot"])

        # ── Gauges ──────────────────────────────────────────────────────────
        g_queue_size    = Gauge("mybot_queue_size",
            "حجم الـ Signal Queue الحالي", ["bot"])
        g_cb_state      = Gauge("mybot_circuit_breaker_open",
            "1 = مفتوح / 0 = مغلق", ["bot"])
        g_daily_pnl     = Gauge("mybot_daily_pnl_usd",
            "P&L اليوم بالدولار", ["bot"])
        g_open_pos      = Gauge("mybot_open_positions",
            "عدد الصفقات المفتوحة", ["bot"])
        g_balance       = Gauge("mybot_balance_usd",
            "رصيد الحساب", ["bot"])

        # ── Histograms ───────────────────────────────────────────────────────
        h_parse_lat     = Histogram("mybot_parse_latency_ms",
            "زمن parsing الإشارة", ["bot"],
            buckets=[50, 100, 200, 500, 1000, 2000, 5000])
        h_exec_lat      = Histogram("mybot_execution_latency_ms",
            "زمن تنفيذ الصفقة", ["bot"],
            buckets=[50, 100, 200, 500, 1000, 3000, 10000])
        h_mt5_lat       = Histogram("mybot_mt5_latency_ms",
            "زمن استجابة MT5", ["bot"],
            buckets=[10, 50, 100, 200, 500, 1000, 5000])
        h_queue_wait    = Histogram("mybot_queue_wait_ms",
            "وقت انتظار الإشارة في الـ Queue", ["bot"],
            buckets=[10, 50, 100, 500, 1000, 5000])

        # ── Info ─────────────────────────────────────────────────────────────
        i_bot = Info("mybot_info", "معلومات البوت", ["bot"])
        i_bot.labels(bot=bot_tag).info({
            "version": __version__,
            "bot_tag": bot_tag,
        })

        # FIX (16/6): اربط على localhost فقط — كان على 0.0.0.0 (كل الإنترنت)
        # فسكانرز خارجية (45.33.x, 204.76.x) بتفحص البورت وتطلّع Tracebacks
        # وتلوّث اللوج + مخاطرة أمنية. الـ metrics محلية مش محتاجة تكون مكشوفة.
        try:
            start_http_server(port, addr="127.0.0.1")
        except TypeError:
            start_http_server(port)   # نسخة prometheus_client قديمة
        log.info(f"📊 Prometheus metrics على port {port} — http://localhost:{port}/metrics")

        return {
            "signals_in":    c_signals_in,
            "signals_exec":  c_signals_exec,
            "signals_spam":  c_signals_spam,
            "cb_trips":      c_cb_trips,
            "dlq_writes":    c_dlq_writes,
            "mt5_reconnect": c_mt5_reconnect,
            "queue_size":    g_queue_size,
            "cb_state":      g_cb_state,
            "daily_pnl":     g_daily_pnl,
            "open_pos":      g_open_pos,
            "balance":       g_balance,
            "parse_lat":     h_parse_lat,
            "exec_lat":      h_exec_lat,
            "mt5_lat":       h_mt5_lat,
            "queue_wait":    h_queue_wait,
        }
    except ImportError:
        log.warning("⚠️ prometheus_client مش موجود — pip install prometheus_client")
        return {}
    except Exception as _e:
        log.warning(f"⚠️ Prometheus init error: {_e}")
        return {}

_prom: dict = {}   # يتحدد في main()


async def _mt5_health_watchdog():
    """يراقب اتصال MT5 كل 5 ثواني مع Exponential Backoff عند Recovery"""
    global _mt5_authenticated
    _rec_delays = [10, 30, 120, 300]
    _rec_attempt = 0
    while True:
        try:
            info = mt5.terminal_info()
            acc  = mt5.account_info()
            _auth_ok, _auth_reason = _mt5_session_verdict(MT5_LOGIN, acc, info)
            if _auth_ok:
                _mt5_authenticated = True
                _mt5_recovery.heartbeat()
                _rec_attempt = 0   # reset after success
            else:
                _mt5_authenticated = False
            _never_healthy = getattr(_mt5_recovery, "last_heartbeat", 0.0) == 0.0
            if not _auth_ok and (_never_healthy or _mt5_recovery.is_dead()):
                delay = _rec_delays[min(_rec_attempt, len(_rec_delays)-1)]
                log.warning(
                    f"⚠️ MT5 auth/session unhealthy ({_auth_reason}) — "
                    f"recover attempt #{_rec_attempt+1} (backoff={delay}s)"
                )
                await _mt5_recovery.recover()
                _rec_attempt += 1
                await safe_sleep(delay)
                continue
            elif not _auth_ok:
                log.debug(f"⚠️ MT5 check: {_auth_reason}")
        except Exception as _mhwe:
            log.debug(f"mt5_health: {_mhwe}", exc_info=True)
        await safe_sleep(5)

async def _update_prometheus_gauges():
    """
    يحدث الـ Gauges كل 15 ثانية — البيانات المتغيرة
    """
    while True:
        try:
            if not _prom: pass
            else:
                # Queue size
                if _signal_queue:
                    _prom["queue_size"].labels(bot=BOT_TAG).set(_signal_backlog_size())

                # Circuit Breaker state
                _prom["cb_state"].labels(bot=BOT_TAG).set(
                    1 if _circuit_breaker.state == "OPEN" else 0)

                # Open positions + Balance
                _acc = mt5.account_info()
                if _acc:
                    _prom["balance"].labels(bot=BOT_TAG).set(_acc.balance)
                _pos = mt5.positions_get() or []
                _prom["open_pos"].labels(bot=BOT_TAG).set(len(_pos))

                # Daily P&L — بتوقيت سيرفر البروكر (نفس منطق check_daily_loss)
                _srv_now_g  = _mt5_server_now()
                _from  = _server_epoch_to_dt((int(_srv_now_g) // 86400) * 86400)
                _to_g  = _server_epoch_to_dt(_srv_now_g + 60)
                _deals = await asyncio.to_thread(mt5.history_deals_get, _from, _to_g) or []
                _closed_pnl = sum(d.profit for d in _deals if getattr(d, "entry", 0) in (1, 2, 3))
                _float_pnl  = sum(p.profit for p in _pos)
                _prom["daily_pnl"].labels(bot=BOT_TAG).set(_closed_pnl + _float_pnl)

        except Exception as _upe:
            log.debug(f"prom_gauges: {_upe}")
        await asyncio.sleep(15)

# ════════════════════════════════════════════════════════════════════════════
# Dead Letter Queue — يحفظ كل الرسايل اللي فشل parsing فيها
# ════════════════════════════════════════════════════════════════════════════
_DLQ_DIR = pathlib.Path("failed_signals")

def dlq_write(reason: str, text: str, ch_id=None, ch_name=None, extra: dict = None):
    """
    يحفظ الرسالة في failed_signals/{BOT_TAG}/YYYY-MM-DD.jsonl
    - reason:   سبب الفشل (claude_error / no_signal / parse_fail / ...)
    - text:     نص الرسالة الأصلي
    - extra:    أي بيانات إضافية
    """
    import time as _dlqt, json as _dlqj
    if _prom:
        try: _prom["dlq_writes"].labels(bot=BOT_TAG, reason=reason).inc()
        except Exception as _e: log.debug(f"⚠️ exception: {_e}")
    try:
        _dir = _DLQ_DIR / BOT_TAG
        _dir.mkdir(parents=True, exist_ok=True)
        _day = __import__('datetime').date.today().isoformat()
        _file = _dir / f"{_day}.jsonl"
        record = {
            "ts":      _dlqt.time(),
            "bot":     BOT_TAG,
            "ch_id":   ch_id,
            "ch_name": ch_name,
            "reason":  reason,
            "text":    text[:500],
        }
        if extra: record.update(extra)
        with open(_file, "a", encoding="utf-8") as f:
            f.write(_dlqj.dumps(record, ensure_ascii=False) + "\n")
    except Exception as _e:
        log.debug(f"DLQ write error: {_e}")


# ════════════════════════════════════════════════════════════════════════════
# Circuit Breaker — حماية حساب التداول من MT5 failures
# ════════════════════════════════════════════════════════════════════════════
class CircuitBreaker:
    """
    CLOSED  → تنفيذ طبيعي
    OPEN    → مفيش تنفيذ (بعد X failures في Y ثانية)
    HALF    → تجربة واحدة — لو نجحت ترجع CLOSED
    """
    FAILURE_THRESHOLD = 5    # عدد الفشل قبل الفتح
    WINDOW_SECONDS    = 30   # نافذة الفشل
    RECOVERY_SECONDS  = 60   # وقت الانتظار قبل HALF-OPEN

    def __init__(self):
        self.state        = "CLOSED"
        self.failures     = []    # timestamps
        self.opened_at    = 0.0
        self.total_trips  = 0

    def record_failure(self, reason=""):
        import time as _cbt
        now = _cbt.time()
        self.failures = [t for t in self.failures if now - t < self.WINDOW_SECONDS]
        self.failures.append(now)
        if len(self.failures) >= self.FAILURE_THRESHOLD and self.state == "CLOSED":
            self.state     = "OPEN"
            self.opened_at = now
            self.total_trips += 1
            if _prom:
                try: _prom["cb_trips"].labels(bot=BOT_TAG).inc()
                except Exception as _e: log.debug(f"⚠️ exception: {_e}")
            log.error(
                f"🔴 Circuit Breaker OPEN — {len(self.failures)} failures in {self.WINDOW_SECONDS}s"
                f" (trip #{self.total_trips}) | reason: {reason}")
            # Alert يتبعت من _monitor_alerts كل 30 ثانية
            return True   # tripped
        return False

    def record_success(self):
        if self.state in ("OPEN", "HALF"):
            log.info("🟢 Circuit Breaker CLOSED — MT5 execution recovered")
        self.state    = "CLOSED"
        self.failures = []

    def allow(self) -> bool:
        import time as _cbt
        if self.state == "CLOSED":
            return True
        if self.state == "OPEN":
            if _cbt.time() - self.opened_at > self.RECOVERY_SECONDS:
                self.state = "HALF"
                log.info("🟡 Circuit Breaker HALF-OPEN — trying one execution")
                return True
            wait = int(self.RECOVERY_SECONDS - (_cbt.time() - self.opened_at))
            log.warning(f"🔴 Circuit Breaker OPEN — skipping execution (retry in {wait}s)")
            return False
        # HALF
        return True

_circuit_breaker = CircuitBreaker()


# ════════════════════════════════════════════════════════════════════════════
# Metrics — قياس أداء البوت في الوقت الفعلي
# ════════════════════════════════════════════════════════════════════════════
class BotMetrics:
    """يحفظ إحصاءات أداء البوت — queue_wait / parse / exec / mt5"""
    __slots__ = ('queue_wait_ms','parse_ms','exec_ms','mt5_ms',
                 'signals_in','signals_exec','signals_spam',
                 'cb_trips','_n')
    def __init__(self):
        self.queue_wait_ms  = 0.0
        self.parse_ms       = 0.0
        self.exec_ms        = 0.0
        self.mt5_ms         = 0.0
        self.signals_in     = 0
        self.signals_exec   = 0
        self.signals_spam   = 0
        self.cb_trips       = 0
        self._n             = 0   # sample count for averages

    def record(self, queue_wait=0, parse=0, exec_t=0, mt5=0,
               executed=False, spam=False):
        self._n             += 1
        self.signals_in     += 1
        # rolling average
        a = min(self._n, 100)
        self.queue_wait_ms  = (self.queue_wait_ms * (a-1) + queue_wait) / a
        self.parse_ms       = (self.parse_ms       * (a-1) + parse)      / a
        self.exec_ms        = (self.exec_ms        * (a-1) + exec_t)     / a
        self.mt5_ms         = (self.mt5_ms         * (a-1) + mt5)        / a
        if executed: self.signals_exec += 1
        if spam:     self.signals_spam += 1

    def summary(self):
        return (
            f"📊 Metrics | in={self.signals_in} exec={self.signals_exec} "
            f"spam={self.signals_spam} | "
            f"q={self.queue_wait_ms:.0f}ms "
            f"parse={self.parse_ms:.0f}ms "
            f"exec={self.exec_ms:.0f}ms "
            f"mt5={self.mt5_ms:.0f}ms | "
            f"cb_trips={self.cb_trips}"
        )

_metrics = BotMetrics()


# ════════════════════════════════════════════════════════════════════════════
# Persistent Queue — SQLite WAL
# ════════════════════════════════════════════════════════════════════════════
import sqlite3 as _sq3

class PersistentQueue:
    """
    Queue مستمر على SQLite — الإشارات لا تضيع لو السيرفر وقع.

    Lifecycle:
        incoming → persist (PENDING)
        dequeue  → mark IN_PROGRESS
        execute  → mark DONE / FAILED
        restart  → استعد PENDING + IN_PROGRESS القديمة
    """
    DB_FILE  = None   # يتحدد في init()
    MAX_AGE  = 3600   # تجاهل إشارات أقدم من ساعة عند الاسترداد

    def __init__(self, bot_tag: str):
        self.DB_FILE = pathlib.Path(f"signal_store_{bot_tag}.db")
        self._conn: _sq3.Connection = None
        self._init_db()

    def _init_db(self):
        self._conn = _sq3.connect(str(self.DB_FILE), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS signals (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                exec_id     TEXT UNIQUE NOT NULL,
                bot         TEXT,
                ch_id       INTEGER,
                ch_name     TEXT,
                action      TEXT,
                symbol      TEXT,
                entry       REAL,
                sl          REAL,
                tp1         REAL,
                priority    INTEGER DEFAULT 5,
                status      TEXT DEFAULT 'PENDING',
                recv_ts     REAL,
                exec_ts     REAL,
                raw_text    TEXT,
                created_at  REAL DEFAULT (unixepoch())
            )""")
        self._conn.commit()

    def persist(self, exec_id: str, ch_id: int, ch_name: str, sig: dict,
                raw_text: str, priority: int = 5, recv_ts: float = 0) -> bool:
        """
        يرجع False (skip) فقط لو exec_id موجود وحالته DONE
        لو PENDING/FAILED/IN_PROGRESS → يسمح بإعادة التنفيذ
        """
        import time as _pqt
        try:
            # تحقق لو موجود بالفعل
            row = self._conn.execute(
                "SELECT status FROM signals WHERE exec_id=?", (exec_id,)).fetchone()
            if row:
                if row[0] == 'DONE':
                    return False   # تنفذ بالفعل ← skip
                else:
                    # PENDING/FAILED → أعد المحاولة، حدّث الوقت
                    self._conn.execute(
                        "UPDATE signals SET status='PENDING', recv_ts=? WHERE exec_id=?",
                        (_pqt.time(), exec_id))
                    self._conn.commit()
                    return True    # اسمح بإعادة التنفيذ
            # إشارة جديدة
            self._conn.execute("""
                INSERT INTO signals
                    (exec_id, bot, ch_id, ch_name, action, symbol,
                     entry, sl, tp1, priority, status, recv_ts, raw_text)
                VALUES (?,?,?,?,?,?,?,?,?,?,'PENDING',?,?)""",
                (exec_id, BOT_TAG, ch_id, ch_name,
                 sig.get("action"), sig.get("symbol"),
                 sig.get("entry"), sig.get("sl"), sig.get("tp1"),
                 priority, recv_ts or _pqt.time(), raw_text[:500]))
            self._conn.commit()
            return True
        except Exception as _e:
            log.debug(f"PQ persist error: {_e}")
            return True   # لو في error → اسمح بالتنفيذ (أحسن من ضياع الإشارة)

    def mark(self, exec_id: str, status: str):
        """تحديث حالة الإشارة: PENDING → IN_PROGRESS → DONE / FAILED"""
        import time as _mt
        try:
            self._conn.execute(
                "UPDATE signals SET status=?, exec_ts=? WHERE exec_id=?",
                (status, _mt.time(), exec_id))
            self._conn.commit()
        except Exception as _e:
            log.debug(f"PQ mark error: {_e}")

    def recover(self) -> list:
        """عند البداية: استرجاع الإشارات اللي لم تكتمل"""
        import time as _rt
        cutoff = _rt.time() - self.MAX_AGE
        try:
            rows = self._conn.execute("""
                SELECT exec_id, ch_id, ch_name, action, symbol,
                       entry, sl, tp1, priority, recv_ts, raw_text
                FROM signals
                WHERE status IN ('PENDING', 'IN_PROGRESS')
                  AND created_at > ?
                ORDER BY priority, recv_ts""", (cutoff,)).fetchall()
            return rows
        except Exception as _e:
            log.debug(f"PQ recover error: {_e}")
            return []

    def cleanup_old(self, days: int = 7):
        """حذف السجلات القديمة"""
        import time as _cl
        cutoff = _cl.time() - days * 86400
        try:
            self._conn.execute(
                "DELETE FROM signals WHERE created_at < ? AND status = 'DONE'",
                (cutoff,))
            self._conn.commit()
        except Exception as _e: log.debug(f"PQ cleanup: {_e}")

_pqueue: PersistentQueue = None   # يتحدد في main()


def make_exec_id(ch_id: int, action: str, symbol: str,
                 entry, sl, tp1, msg_id=None) -> str:
    """Build a delivery-safe execution id.

    V54: Telegram ``channel_id + msg_id`` is the primary identity.  Entry/SL/TP
    remain in the key so one Telegram message can intentionally contain several
    distinct levels (for example 3987 and 3982).  A redelivery of the same
    message is blocked; a new Telegram message with the same text is executable.
    """
    if msg_id is not None:
        raw = f"tg:{ch_id}:{msg_id}:{action}:{symbol}:{entry}:{sl}:{tp1}"
    else:
        # Recovery/non-Telegram fallback: preserve content-based idempotency.
        raw = f"fallback:{ch_id}:{action}:{symbol}:{entry}:{sl}:{tp1}"
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


# ════════════════════════════════════════════════════════════════════════════
# MT5 Recovery Manager
# ════════════════════════════════════════════════════════════════════════════
class MT5RecoveryManager:
    """
    يراقب MT5 ويعيد الاتصال تلقائياً لو مات
    - Heartbeat كل 5 ثواني
    - Recovery بعد 30 ثانية بدون heartbeat
    - Max 3 محاولات قبل alert
    """
    def __init__(self):
        self.last_heartbeat = 0.0
        self._fails          = 0
        self.DEAD_THRESHOLD  = 30.0   # ثانية بدون heartbeat → dead
        self.MAX_FAILS       = 3

    def heartbeat(self):
        import time as _hbt
        self.last_heartbeat = _hbt.time()
        self._fails = 0

    def is_dead(self) -> bool:
        import time as _hbt
        if self.last_heartbeat == 0: return False  # لسه مبدأتش
        return _hbt.time() - self.last_heartbeat > self.DEAD_THRESHOLD

    async def recover(self) -> bool:
        self._fails += 1
        log.warning(f"🔄 MT5 Recovery #{self._fails} — restarting...")
        try:
            mt5.shutdown()
            await safe_sleep(3)
            loop = asyncio.get_running_loop()
            ok = await loop.run_in_executor(None, connect_mt5)
            if ok:
                log.info("✅ MT5 recovered successfully")
                self.last_heartbeat = __import__('time').time()
                return True
            else:
                log.error(f"❌ MT5 recovery #{self._fails} failed")
                if self._fails >= self.MAX_FAILS:
                    await smart_alert("mt5_dead",
                        f"❌ <b>[{BOT_TAG}]</b> MT5 فشل {self._fails} مرات!\n"
                        f"محتاج تدخل يدوي",
                        cooldown_sec=60)
                return False
        except Exception as _re:
            log.error(f"❌ MT5 recovery exception: {_re}", exc_info=True)
            return False

_mt5_recovery = MT5RecoveryManager()

# ════════════════════════════════════════════════════════════════════════════
# Signal Parsing
# ════════════════════════════════════════════════════════════════════════════

def is_duplicate_signal(chat_id, action, symbol, entry, allow_additional=False):
    """Detect an already-open delivery for normal channels.

    V54: Cascade Channel/no-cooldown channels and explicit contextual levels are
    allowed to stack.  Their duplicate safety is Telegram msg-id idempotency,
    not the existence of another BUY/SELL position.
    """
    import time
    key = (chat_id, action, symbol)
    now = time.time()

    if allow_additional or chat_id in NO_COOLDOWN_CHANNELS:
        return False

    # تحقق أولاً من وجود صفقة/أمر مفتوح فعلياً من نفس القناة
    try:
        positions = mt5.positions_get() or []
        for p in positions:
            pos_action = "BUY" if p.type == 0 else "SELL"
            if pos_action == action and p.symbol.startswith(symbol[:6]):
                if is_position_for_channel(p, chat_id):
                    _recent_signals[key] = now
                    return True
        orders = mt5.orders_get() or []
        for o in orders:
            ord_action = "BUY" if o.type in (0, 2, 4, 6) else "SELL"
            if ord_action == action and o.symbol.startswith(symbol[:6]):
                if is_position_for_channel(o, chat_id):
                    _recent_signals[key] = now
                    return True
                if entry and abs(o.price_open - entry) < 0.5:
                    _recent_signals[key] = now
                    return True
    except Exception as e:
        log.warning(f"⚠️ duplicate check error: {e}")

    old_keys = [k for k, t in _recent_signals.items() if now - t > 600]
    for k in old_keys:
        del _recent_signals[k]
    _save_dedup_cache()
    return False


def _looks_like_explicit_trade_signal(text: str) -> bool:
    """True when a message is clearly a *new trade*, not management.

    Compact labels such as ``Sl4026`` and ``Tp4009`` intentionally count.  This
    guard runs before the management parser so a fresh Example/Channel 35 style
    signal can never be mistaken for a TP/SL update merely because labels are
    glued to their numbers.
    """
    # Keep this pre-classifier on the same normalized command vocabulary as
    # the actual parser.  In particular, BUYNOW/SELLNOW must be treated as a
    # fresh entry for queue-expiry policy, never as a management continuation.
    raw = _normalize_trade_command_typos(text)
    has_action = bool(re.search(r"(?<![\w])(?:BUY|SELL|شراء|بيع|شرا)(?![\w])", raw, re.IGNORECASE))
    has_price = bool(re.search(r"(?<!\d)\d{3,5}(?:\.\d+)?(?!\d)", raw))
    has_sl = bool(re.search(
        r"(?<![A-Za-z])(?:SL|S\.?L\.?|STOP(?:\s*LOSS)?|ستوب|استوب|وقف(?:\s*الخسارة)?)"
        r"\s*[:=\-–—]?\s*\d{2,5}(?:\.\d+)?", raw, re.IGNORECASE))
    has_tp = bool(re.search(
        r"(?<![A-Za-z])(?:TP\s*\d*|TAKE\s*PROFIT(?:\s*\d*)?|TARGET(?:\s*\d*)?|هدف(?:\s*\d*)?)"
        r"\s*[:=\-–—]?\s*\d{2,5}(?:\.\d+)?", raw, re.IGNORECASE))
    explicit_now = bool(re.search(
        r"(?:BUY|SELL|شراء|بيع|شرا)[^\n]{0,35}?(?:NOW|الان|الآن|دلوقتي)?[^\n]{0,15}?"
        r"\d{3,5}(?:\.\d+)?", raw, re.IGNORECASE))
    return bool(has_action and has_price and (has_sl or has_tp or explicit_now))


def _is_close_at_entry_breakeven_phrase(text: str) -> bool:
    """Recognize explicit close/protect-at-entry language, including live typos.

    ``قفل على الدخول`` means protect/exit at the position's opening price.  It
    must never fall through as a generic close-now command or an entry signal.
    ``عله`` is intentionally accepted because it appeared in the live feed.
    """
    raw = re.sub(r"\s+", " ", str(text or "").strip())
    if not raw:
        return False
    return bool(re.search(
        r"(?:قفل|اقفل|إقفل|اغلق|أغلق|سكر|اخرج|أخرج|خروج|close|exit)"
        r"(?:\s+(?:الصفق(?:ة|ه)|الصفقات|المركز|العقد))?\s*"
        r"(?:على|علي|عله|عند|ع|at)\s*"
        r"(?:سعر\s*)?(?:نقط(?:ة|ه)\s*)?"
        r"(?:الدخول|دخولك|الانتر[يى]|entry|break\s*even|breakeven)\b",
        raw,
        re.IGNORECASE,
    ))


def _is_queue_management_or_update_candidate(text: str) -> bool:
    """Conservative pre-classifier used only for queue-expiry policy.

    It never executes anything and deliberately does *not* classify fresh trade
    setups as management.  Its sole purpose is to keep urgent exits, SL/TP
    updates and split-message continuations alive after the 30-second entry
    freshness window.  The normal deterministic management parser still makes
    the final decision later in the pipeline.
    """
    raw = str(text or "").strip()
    if not raw:
        return False
    if _looks_like_explicit_trade_signal(raw):
        return False
    if is_result_message(raw):
        return False
    if _is_close_at_entry_breakeven_phrase(raw):
        return True

    # Explicit exit / protection / modification intent.
    explicit = re.search(
        r"(?:"
        r"\b(?:CLOSE|EXIT)\b|\bCLOSE\s+(?:ALL|HALF|SOME)\b|"
        r"\bGO\s+PARTIALS?\b|\bPARTIALS?\b|"
        r"\bBREAKEVEN\b|\bBREAK\s*EVEN\b|"
        r"\bMOVE\s+(?:THE\s+)?(?:SL|STOP(?:\s+LOSS)?)\b|"
        r"\b(?:SET|ADJUST|UPDATE)\s+(?:THE\s+)?SL\b|"
        r"\b(?:LOCK|SECURE|PROTECT)\s+(?:THE\s+)?PROFIT\b|"
        r"اقفل|إقفل|اغلق|أغلق|خروج|اخرج|اطلع|اهرب|سكر(?:وا)?|"
        r"تأمين|تامين|[اأإآ]مّ?ن(?:وا)?|حرك\s+(?:ال)?(?:ستوب|استوب)|"
        r"عدل\s+(?:ال)?(?:ستوب|استوب)|نقل\s+(?:ال)?(?:ستوب|استوب)|"
        r"ثبت\s+(?:الدخول|ستوب)|حجز\s+(?:الربح|ارباح)|"
        r"قفل\s+(?:نص|نصف|جزء)|اقفل\s+(?:نص|نصف|جزء)"
        r")",
        raw, re.IGNORECASE,
    )
    if explicit:
        return True

    # Detail-only continuation: e.g. "SL 4001 / TP 4012" after a Quick Entry.
    has_action = bool(re.search(r"\b(?:BUY|SELL)\b|شراء|بيع|اشتري|شرا", raw, re.IGNORECASE))
    has_label = bool(re.search(
        r"\b(?:SL|S\.?L\.?|TP\d*|STOP(?:\s*LOSS)?|TARGET|TAKE\s*PROFIT)\b|"
        r"استوب|ستوب|وقف\s*الخسارة|هدف",
        raw, re.IGNORECASE,
    ))
    has_price = bool(re.search(r"(?<!\d)\d{2,5}(?:\.\d+)?(?!\d)", raw))
    return bool((not has_action) and has_label and has_price)


# A channel may describe a spread-adjusted stop as ``استوبك بالاسبريد``
# instead of placing the number immediately after the SL label.  Keep this
# connector deliberately narrow: it is accepted only by the guarded labelled
# update route (same channel + recent/replied trade), never as a new signal.
_LABELED_SL_VALUE_LINK = (
    r"\s*(?:(?:عند|على|TO|AT|=|:|@|→|-|–|—|"
    r"بال\s*[اإآ]?سبريد|مع\s+(?:ال)?[اإآ]?سبريد|"
    r"WITH\s+(?:THE\s+)?SPREAD)\s*)?"
)



def _is_ambiguous_labeled_sl_update(text: str) -> bool:
    """Return True for compact SL-labelled continuations that require guarded routing.

    This is deliberately a *routing* classifier, not an execution parser.  A
    compact message such as ``SL 4001`` / ``الستوب عند 4001`` must go only
    through ``_select_labeled_update_target()`` (channel ownership + age/reply
    targeting).  It must never fall through to the legacy generic management
    regex, which can manage every position belonging to the channel.

    Explicit instructions (``move SL to 4001`` / ``حرك الستوب إلى 4001``)
    remain normal management commands and are not subject to the 45-minute
    shorthand window.
    """
    # V85.5: normalize fused entry commands before the SL/TP continuation
    # classifier.  This makes ``BUYNOW ... SL ... TP ...`` visibly contain a
    # BUY token, so it cannot be swallowed as an orphan labelled update.
    raw = _normalize_trade_command_typos(text).replace('،', ',').replace('۔', '.').strip()
    if not raw:
        return False
    if _looks_like_explicit_trade_signal(raw) or is_result_message(raw):
        return False
    if re.search(r"\b(?:BUY|SELL)\b|شراء|بيع|اشتري|شرا", raw, re.IGNORECASE):
        return False
    if re.search(r"\b(?:HIT|DONE|CLOSED|RESULT|REACHED|ACHIEVED)\b|ضرب|تحقق|وصل\s+الهدف", raw, re.IGNORECASE):
        return False

    # Explicit move verbs preserve the old unrestricted-management semantics.
    # Protection verbs are the exception: when they are immediately paired
    # with an SL label and a numeric level, V72 deliberately keeps them in the
    # guarded labelled-update path (ownership + age/reply targeting).
    protection_labeled = re.search(
        r"(?:تأمين|تامين|[اأإآ]مّ?ن(?:وا)?|SECURE|PROTECT|LOCK)"
        r"\s+(?:THE\s+)?(?:SL|S\.?L\.?|STOP\s*LOSS|الستوب|ستوبك?|"
        r"الاستوب|استوبك?|وقف\s*الخسارة|الوقف)",
        raw, re.IGNORECASE,
    )
    explicit_move = re.search(
        r"(?:\b(?:MOVE|SET|ADJUST|UPDATE|CHANGE|MODIFY|TRAIL|SHIFT)\b"
        r"|\b(?:SL|STOP\s*LOSS)\s+TO\b"
        r"|حرك|حرّك|عدل|عدّل|نقل|انقل|غير|غيّر|خلي|خلّي|اجعل|ثبت)",
        raw, re.IGNORECASE,
    )
    if explicit_move and not protection_labeled:
        return False

    return bool(re.search(
        r"(?:^|\n|\s)(?:SL|S\.?L\.?|STOP\s*LOSS|الستوب|ستوبك?|الاستوب|استوبك?|"
        r"وقف\s*الخسارة|الوقف)" + _LABELED_SL_VALUE_LINK +
        r"\d{2,5}(?:\.\d+)?",
        raw, re.IGNORECASE,
    ))


def _extract_labeled_sl_value(text: str):
    """Extract the numeric SL from a compact labelled continuation."""
    match = re.search(
        r"(?:^|\n|\s)(?:SL|S\.?L\.?|STOP\s*LOSS|الستوب|ستوبك?|الاستوب|استوبك?|"
        r"وقف\s*الخسارة|الوقف)" + _LABELED_SL_VALUE_LINK +
        r"(\d{2,5}(?:\.\d+)?)",
        str(text or ''), re.IGNORECASE,
    )
    return float(match.group(1)) if match else None


def _extract_labeled_sl_values(text: str):
    """Extract one SL value or the provider's compact ``4030/31`` zone."""
    match = re.search(
        r"(?:^|\n|\s)(?:SL|S\.?L\.?|STOP\s*LOSS|الستوب|ستوبك?|الاستوب|استوبك?|"
        r"وقف\s*الخسارة|الوقف)" + _LABELED_SL_VALUE_LINK +
        r"(\d{2,5}(?:\.\d+)?)"
        r"(?:\s*(?:/|،|,|او|أو|or)\s*(\d{1,5}(?:\.\d+)?))?",
        str(text or ""), re.IGNORECASE,
    )
    if not match:
        return []
    values = [float(match.group(1))]
    if match.group(2) is not None:
        values.append(float(match.group(2)))
    return values


def _parse_labeled_channel_update(text: str, reference_price: float = None):
    """Parse a guarded SL/TP continuation without opening a new trade.

    V72 keeps the routing invariant explicit: every ambiguous SL-labelled
    continuation is either parsed here and passed through ownership/age/reply
    targeting, or consumed fail-closed by the caller.  The legacy management
    parser is never allowed to execute the same shorthand.
    """
    raw = str(text or '').replace('،', ',').replace('۔', '.').strip()
    if not _is_ambiguous_labeled_sl_update(raw):
        return None

    # Direct reference keeps static reachability visible.  The NameError guard
    # deliberately preserves the older single-value fallback for isolated
    # parsers/tests that load this function without its newer helper.
    try:
        _extract_labeled_sl_values
    except NameError:
        legacy_value = _extract_labeled_sl_value(raw)
        sl_values = [legacy_value] if legacy_value is not None else []
    else:
        sl_values = _extract_labeled_sl_values(raw)
    if not sl_values:
        return None

    tp_label = bool(re.search(
        r"(?:^|\n|\s)(?:TP\s*\d*|TAKE\s*PROFIT(?:\s*\d*)?|TARGET(?:\s*\d*)?|هدف(?:\s*\d*)?)"
        r"\s*[:=\-–—]?\s*\d{3,5}(?:\.\d+)?",
        raw, re.IGNORECASE,
    ))
    # A bare SL update may contain only punctuation/emojis around the label.
    # Combined SL+TP messages are allowed to contain connector words such as
    # "مع" / "and" because both labels are explicit.
    # V72: protection verbs plus an explicit SL level are still a guarded
    # labelled update, not an unrestricted legacy breakeven command.  Keeping
    # them inside this strict parser preserves the 45-minute/reply targeting
    # invariant while no longer dropping genuine messages such as
    # ``تأمين SL 4001`` / ``SECURE THE SL AT 4001``.
    protection_prefix = (
        r"(?:(?:تأمين|تامين|[اأإآ]مّ?ن(?:وا)?|SECURE|PROTECT|LOCK)"
        r"\s+(?:THE\s+)?)?"
    )
    standalone_sl = bool(re.fullmatch(
        r"\s*" + protection_prefix +
        r"(?:SL|S\.?L\.?|STOP\s*LOSS|الستوب|ستوبك?|الاستوب|استوبك?|"
        r"وقف\s*الخسارة|الوقف)" + _LABELED_SL_VALUE_LINK +
        r"\d{2,5}(?:\.\d+)?"
        r"(?:\s*(?:/|،|,|او|أو|or)\s*\d{1,5}(?:\.\d+)?)?"
        r"\s*[.!،,✅🛡️🔒]*\s*",
        raw, re.IGNORECASE,
    ))
    if not standalone_sl and not tp_label:
        return None

    completed_values = []
    for sl_value in sl_values:
        sl_value = float(sl_value)
        if 0 < sl_value < 100:
            if not reference_price:
                return None
            sl_value = float(
                _complete_short_price(sl_value, float(reference_price))
            )
        if sl_value not in completed_values:
            completed_values.append(sl_value)
    sl_value = completed_values[0]

    tps = find_tps(raw) if tp_label else {
        "tp1": None, "tp2": None, "tp3": None, "tp4": None,
    }
    result = {
        "action": None,
        "entry": None,
        "sl": sl_value,
        "tp1": tps.get("tp1"),
        "tp2": tps.get("tp2"),
        "tp3": tps.get("tp3"),
        "tp4": tps.get("tp4"),
        "_labeled_update": True,
        "_update_kind": "sl_tp" if tp_label else "sl_only",
    }
    if len(completed_values) > 1:
        result["_sl_candidates"] = completed_values
    return result


def _record_channel_tp_metadata(sig: dict, chat_id: int) -> bool:
    """Record channel targets for audit without enabling broker-side TP.

    Production keeps broker TP disabled.  Targets remain visible under
    ``channel_tps_info`` and are also eligible to become virtual trailing
    markers; Profit Lock / moving SL remain the only automatic exit managers.
    """
    raw_tps = []
    for key in ("tp1", "tp2", "tp3", "tp4"):
        value = sig.get(key)
        if value is None:
            continue
        try:
            value = float(value)
        except (TypeError, ValueError):
            continue
        if value > 0 and value not in raw_tps:
            raw_tps.append(value)
    if not raw_tps:
        return False

    try:
        positions = [p for p in (mt5.positions_get() or []) if is_position_for_channel(p, chat_id)]
    except Exception:
        positions = []
    if not positions:
        return False

    action = str(sig.get("action") or "").upper()
    if action not in ("BUY", "SELL"):
        directions = {_mt5_obj_action(p) for p in positions}
        directions.discard(None)
        if len(directions) == 1:
            action = next(iter(directions))
        elif len(directions) > 1:
            try:
                tick = mt5.symbol_info_tick(positions[0].symbol)
                mid = ((float(tick.bid) + float(tick.ask)) / 2.0) if tick else 0.0
            except Exception:
                mid = 0.0
            if mid and raw_tps:
                action = "BUY" if raw_tps[0] > mid else "SELL"
            else:
                return False

    candidates = [p for p in positions if _mt5_obj_action(p) == action]
    entry_hint = sig.get("entry")
    if entry_hint and candidates:
        matched = _match_channel_items_by_entry(candidates, float(entry_hint), tolerance=2.0)
        if matched:
            candidates = matched
    changed = False
    for p in candidates:
        entry = float(getattr(p, "price_open", 0) or 0)
        valid = [tp for tp in raw_tps if ((action == "BUY" and tp > entry) or
                                          (action == "SELL" and tp < entry))]
        if not valid:
            continue
        state = _trailing_state.setdefault(int(p.ticket), {})
        state["channel_tps_info"] = valid
        state["channel_tps_updated_at"] = _time_module.time()
        log.info(
            f"🎯 Channel TP metadata #{p.ticket} | targets={valid} | "
            "broker TP disabled; virtual Profit Lock/trailing markers"
        )
        changed = True
    if changed:
        _save_trailing_state()
    return changed


def parse_management_cmd(text, reference_price: float = None):
    up = text.upper()
    if _looks_like_explicit_trade_signal(text):
        return None
    # V71 invariant: compact SL-labelled continuations are owned exclusively
    # by the guarded unified-update path.  Returning None here prevents every
    # direct/legacy caller from bypassing channel ownership, age and reply
    # targeting.  Explicit "move/adjust SL" commands are intentionally exempt.
    if _is_ambiguous_labeled_sl_update(text):
        return None
    # V85.12: live wording such as ``قفل عله الدخول`` is breakeven, not
    # close-now.  Keep this before every generic close/price pattern.
    _be_phrase_detector = globals().get(
        "_is_close_at_entry_breakeven_phrase"
    )
    if _be_phrase_detector and _be_phrase_detector(text):
        return {"type": "breakeven"}

    # V85.8: ``اقفل 22/23 ف 4030`` means attach a 4030 exit to the
    # positions/orders entered around 4022 and 4023. It is not an instruction
    # to close the whole channel immediately.
    _targeted_entries = re.search(
        r"(?:اقفل|اغلق|سكر|اطلع|خروج)\s*"
        r"(\d{2,5}(?:\.\d+)?(?:\s*(?:/|،|,|و)\s*\d{2,5}(?:\.\d+)?)+)"
        r"\s*(?:ف|في|عند|على|@)\s*(\d{2,5}(?:\.\d+)?)",
        text,
        re.IGNORECASE,
    )
    if _targeted_entries:
        _gs = get_gold_symbol() or "XAUUSDm"
        _tick = mt5.symbol_info_tick(_gs)
        _tick_ref = (
            (
                float(getattr(_tick, "bid", 0) or 0)
                + float(getattr(_tick, "ask", 0) or 0)
            )
            / 2.0
            if _tick
            else 0.0
        )
        _ref = float(reference_price or 0) or _tick_ref or 4550.0

        def _complete_targeted(raw):
            value = float(raw)
            return (
                round(_complete_short_price(value, _ref), 2)
                if value < 100
                else value
            )

        _entries = [
            _complete_targeted(raw)
            for raw in re.findall(
                r"\d{2,5}(?:\.\d+)?", _targeted_entries.group(1)
            )
        ]
        _target = _complete_targeted(_targeted_entries.group(2))
        return {
            "type": "close_entries_at",
            "entries": _entries,
            "price": _target,
        }

    # ── جمل "تتقفل/هتتقفل" → تعديل TP عند السعر المذكور ────────────────
    # "تتقفل في 47" = اضبط TP عند 4547
    # "صفقه 57 تتقفل ف 62 أو 63" = اضبط TP عند 4562 أو 4563
    _close_phrase = re.search(
        r'(?:'
        r'(تتقفل|هتتقفل|ستتقفل|بتتقفل|هنقفل|نقفل|تقدر\s*تقفل(?:ها)?|يمكن\s*تقفل(?:ها)?|اقفل(?:ها)?)'
        r'.{0,30}?(?:ف\s*|في\s*|عند\s*|@\s*|ل\s*)(\d{2,5}\.?\d*)(?:\s*(?:او|أو|or)\s*(\d{2,5}\.?\d*))?'
        r'|'
        r'(?:ف\s*|في\s*|عند\s*|@\s*|ل\s*)(\d{2,5}\.?\d*)\s*.{0,15}?(هنقفل|نقفل|اقفل(?:ها)?|نخرج|هنطلع)'
        r')',
        text, re.IGNORECASE)
    # ── لو ضرب استوب خد بيع/شراء ──────────────────────────────────────────
    _reverse_pat = re.search(
        r'(لو|إذا|اذا).{0,15}(ضرب|اتضرب|ضربنا).{0,15}(استوب|ستوب|stop).{0,20}(خد|دخل|اخد|نكون).{0,10}(بيع|sell|بيع|شراء|buy|شراء)',
        text, re.IGNORECASE)
    if _reverse_pat:
        _action = "SELL" if re.search(r'بيع|sell', _reverse_pat.group(5), re.IGNORECASE) else "BUY"
        return {"type": "reverse_on_sl", "action": _action}

    if _close_phrase:
        _explicit_cmd = re.search(r'\b(اقفل|اغلق|إغلاق|close all|exit all)\b', text, re.IGNORECASE)
        if not _explicit_cmd:
            def _complete(n_str, ref_price):
                v = float(n_str)
                if v >= 1000:
                    return v
                if v < 100:
                    return round(_complete_short_price(v, ref_price), 2)
                # Keep legacy 3-digit completion for rare shorthand such as 990.
                base = int(ref_price / 1000) * 1000
                candidates = (base + v, base - 1000 + v, base + 1000 + v)
                return round(min(candidates, key=lambda x: abs(x - ref_price)), 2)
            ref_nums = re.findall(r'\b(\d{4,5}\.?\d*)\b', text)
            _gs = get_gold_symbol() or 'XAUUSDm'
            _tick = mt5.symbol_info_tick(_gs)
            _tick_ref = ((float(getattr(_tick, "bid", 0) or 0) +
                          float(getattr(_tick, "ask", 0) or 0)) / 2.0) if _tick else 0.0
            ref = float(ref_nums[0]) if ref_nums else (float(reference_price or 0) or _tick_ref or 4550.0)
            # group(2) = normal pattern, group(4) = reverse pattern (price before verb)
            _price_str = _close_phrase.group(2) or _close_phrase.group(4)
            _p3_str    = _close_phrase.group(3)
            if not _price_str: return None
            p1 = _complete(_price_str, ref)
            p2 = _complete(_p3_str, ref) if _p3_str else None
            # اختار أفضل سعر: لو في اتنين خد الأبعد (TP أكبر ربح)
            tp_price = max(p1, p2) if p2 else p1
            return {"type": "modify_tp", "price": tp_price}

    text = text.replace("،", ",").replace("۔", ".")
    up = text.upper()

    # ── Close All Detection ───────────────────────────────────────────────────
    # النوع 1: "الكل" / "كله" بالألف واللام → تفيد كل شئ بدون ما يجي بعدها حاجة
    # ── ستوب الكل + رقم → حرّك SL (مش إغلاق) ─────────────────────────────
    _stopal_m = re.search(
        r'(?:ستوب|استوب|stop)\s+الكل\s+(\d{4,5}\.?\d*)',
        text, re.IGNORECASE)
    if _stopal_m:
        return {"type": "move_sl_all", "price": float(_stopal_m.group(1))}

    _close_definite = [
        # ⚠️ FIX: "الكل"/"كلها"/"الصفقات كلها" المنفردة اتشالت — كانت substring
        # بتطابق رسائل تهنئة زي "الكل كسبان"/"مبروك للكل" وتقفل صفقات القناة!
        # صيغ "فعل + كل" مغطاة تحت في _close_with_noun
        "خروج الكل", "خروج تام", "خروج يلا", "خروج كامل",
        "اخرجوا كامل", "اخرج كامل", "اطلعوا كامل",
        "اقفل الكل", "اقفل كله",
        "إقفل الكل", "إقفل كله",
        "اغلق الكل", "أغلق الكل",
        "اقفلوا الكل", "اغلقوا الكل", "سكر الكل", "سكروا الكل",
        # Explicit current-trade exits. These are channel-scoped by
        # execute_management_cmd(close_all), not account-wide manual closes.
        "اقفل الصفقة", "إقفل الصفقة", "اقفلوا الصفقة", "إقفلوا الصفقة",
        "اغلق الصفقة", "أغلق الصفقة", "اغلقوا الصفقة", "أغلقوا الصفقة",
        "سكر الصفقة", "سكروا الصفقة", "اخرج من الصفقة", "اخرجوا من الصفقة",
        "close all", "EXIT ALL", "CLOSE ALL TRADES", "CLOSE ALL",
        "close positions", "exit positions", "close position", "exit position",
        "close trade", "close the trade", "exit trade", "exit the trade",
    ]

    # النوع 2: "كل" بدون ألف ولام → لازم يجي بعدها كلمة صفقات/تريدز
    _close_with_noun = re.compile(
        r'(إقفل|اقفل|اغلق|أغلق|اخرج|CLOSE|EXIT)\s+كل\s+'
        r'(الصفقات|صفقة|الاوردر|الاوردرات|الاوردرز|التريدز|trades|positions|orders)',
        re.IGNORECASE)

    _is_close_all = (
        any(kw in text or kw.upper() in up for kw in _close_definite)
        or bool(_close_with_noun.search(text))
    )

    if _is_close_all:
        m = re.search(r"(?:خروج\s+(?:كامل\s+)?(?:عند|ف|في|from)\s*|EXIT\s+ALL\s*@\s*|close\s+(?:all\s+)?(?:at|@)\s*)([\d]{4,5}\.?\d*)", text, re.IGNORECASE)
        if m:
            prices = re.findall(r"\d+\.?\d*", text[m.start():])
            if prices: return {"type":"close_at","price":float(prices[0])}
        return {"type":"close_all"}
    m2p = re.search(
        r"(?:EXIT|CLOSE|خروج|اغلق|اقفل)[\w\s\u0600-\u06FF]{0,15}?(?:عند|ف|في|@|على)?\s*"
        r"(\d{3,5}\.?\d*)\s*(?:او|أو|or|OR)\s*(\d{2,5}\.?\d*)",
        text, re.IGNORECASE)
    if m2p:
        p1 = float(m2p.group(1))
        p2_raw = m2p.group(2)
        if len(p2_raw.replace(".", "")) <= 2:
            _range_ref = float(reference_price or 0) or p1
            p2 = _complete_short_price(float(p2_raw), _range_ref)
        else:
            p2 = float(p2_raw)
        return {"type":"close_at","price":min(p1,p2),"price2":max(p1,p2)}
    m_stop = re.search(r"(?:EXIT|CLOSE|خروج|اغلق|اقفل|🟥)[\w\s\u0600-\u06FF]*?(?:عند|ف|في|@|على)?\s*(\d{4,5}\.?\d*)", text, re.IGNORECASE)
    if m_stop: return {"type":"close_at","price":float(m_stop.group(1))}
    _close_kws = ["اغلق","اقفل","إغلاق","إقفال","خروج","close","exit","اهرب","اطلع"]
    if "🟥" in text and any(kw in text.lower() for kw in _close_kws):
        m_red = re.search(r"\b(\d{4,5}\.?\d*)\b", text)
        if m_red: return {"type":"close_at","price":float(m_red.group(1))}
    m_cpips = re.search(r"(\d+)\s*(?:بيب|pip)[^\d]*(?:واقفل|اقفل|وقفل|تتقفل|هتقفل)", text, re.IGNORECASE)
    if not m_cpips:
        m_cpips = re.search(r"(?:واقفل|اقفل|وقفل|تتقفل|هتقفل)[^\d]*(\d+)\s*(?:بيب|pip)", text, re.IGNORECASE)
    if not m_cpips:
        m_cpips = re.search(r"(?:ع|عند|على)\s*(\d+)\s*(?:بيب|pip)", text, re.IGNORECASE)
    if m_cpips: return {"type":"close_pips","pips":int(m_cpips.group(1))}
    if re.search(r"لو\s*(?:الاستوب|استوبك?|انضرب|ضربك?)", text):
        if re.search(r"(?:بيع|شراء|buy|sell)\s*(?:جديد|تاني|بتعزيز)?", text, re.IGNORECASE):
            return {"type":"if_sl_hit"}
    m_pre = re.search(r"(\d{4,5}\.?\d*)[\s\S]{0,10}(?:اغلق|اقفل|خروج|close)", text, re.IGNORECASE)
    if m_pre: return {"type":"close_at","price":float(m_pre.group(1))}
    m = re.search(r"(?:بروفت|profit)\s*(\d+\.?\d*)\s*(بيب|pip)?", text, re.IGNORECASE)
    if m and float(m.group(1)) > 10:
        return {"type":"modify_tp","pips":float(m.group(1))} if m.group(2) else {"type":"modify_tp","price":float(m.group(1))}
    m_goal = re.search(r"(?:هدف|الهدف|هدفنا|هدف بروفت|take profit|tp)\s*(?:عند|ف|@|:|-|\s)?\s*(\d{4,5}\.?\d*)", text, re.IGNORECASE)
    if m_goal and float(m_goal.group(1)) > 100: return {"type":"modify_tp","price":float(m_goal.group(1))}
    m = re.search(
        r"(?:"
        # عربي
        r"ستوبك|حرك الستوب|حرك استوبك|حرّك استوبك|عدل الستوب|خلي الاستوب|اجعل الاستوب"
        r"|الوقف عند|استوبك|استوبكم|غير الاستوب|استوب"
        r"|حرك الاستوب|نقل الاستوب|عدل الاستوب"
        # إنجليزي
        r"|move\s+(?:the\s+)?stop(?:\s+loss)?"
        r"|move\s+sl|adjust\s+sl|set\s+sl|update\s+sl"
        r"|trail\s+(?:the\s+)?stop|shift\s+(?:the\s+)?sl"
        r"|stop\s+loss\s+to|sl\s+to\s+(?=\d)"
        r")"
        r"\s*(?:عند|على|ل|=|:|to|@|→|-|\s)?\s*(\d{2,5}\.?\d*)",
        text, re.IGNORECASE)
    if m:
        _sl_val = float(m.group(1))
        if _sl_val < 100 and reference_price:
            _sl_val = _complete_short_price(_sl_val, float(reference_price))
        return {"type":"modify_sl","price":_sl_val}
    _be_kw = ["تأمين الصفقه على سعر الدخول","تأمين الصفقة على سعر الدخول","تأمين على سعر الدخول",
              "move sl to be","move sl to entry","move sl on be","move stop to be","sl to be","move stop loss to be","move stop loss to breakeven","sl to breakeven","امنو دخول","امنوا دخول","امن دخول","ارجع للدخول","امن الدخول","امنو دخول","امنوا دخول","امن الدخول","أمن الدخول","تأمين الدخول","ثبت دخولك","ثبت الدخول",
              "امن وكمل","أمن وكمل","أمّن وكمّل","امنو وكملوا","امنوا وكملوا","امن وخلي","الرجاله الان تحرك ستوب","تحرك ستوب دخول","الذهب امن الان","امن الان",
              "خلينا نخرج على الدخول","نخرج على الدخول","خروج على الدخول","التأمين للمستمر","تأمين للمستمر","امن للمستمر","تأمين مع حجز",
              "خرجنا تامين","سكر دخول اساسي","سكر على الدخول","سكر دخولك","سكر عند الدخول",
              "قفل على الدخول","قفل عله الدخول","قفل علي الدخول","قفل عند الدخول",
              "اقفل على الدخول","اقفل عله الدخول","اقفل علي الدخول","اقفل عند الدخول",
              "sl on be","breakeven","تأمين","تأمين الصفقة","تأمين الصفقه"]
    if any(kw.lower() in text.lower() for kw in _be_kw): return {"type":"breakeven"}
    # "تسكر بيع وتفتح شراء" = رسالة نتيجة/إعلان → مش إشارة جديدة
    if re.search(r'تسكر\s*(?:ال)?(?:بيع|شراء)\s*و\s*تفتح', text): return {"type":"close_all"}
    _lp_kw = ["امنو الربح","امنوا الربح","امن الربح","تأمين الربح","أمن الربح",
              "lock profit","secure profit","lock the profit","protect profit",
              "احجز الربح","احجزو الربح","ااحجز ارباحك","احجز ارباحك","احجزوا ارباحكم"]
    if any(kw.lower() in text.lower() for kw in _lp_kw): return {"type":"lock_profit"}
    # "ضيف دخول من X" = دخول عند سعر محدد (conditional entry)
    _ped = re.search(r"(?:ضيف|ادخل|دخول)\s*(?:دخول\s*)?(?:من|عند|@)\s*(\d{4,5}\.?\d*)", text, re.IGNORECASE)
    if _ped: return {"type":"pending_entry","price":float(_ped.group(1))}
    if re.search(r"TARGET|TARGETS", text, re.IGNORECASE):
        prices = [float(p) for p in re.findall(r"\b(\d{4,5}\.?\d*)\b", text) if len(p.replace(".","")) >= 4]
        if prices: return {"type":"modify_tp","price":prices[0]}
    # V71: standalone/compact SL is handled exclusively by the guarded
    # unified labelled-update path above; no legacy fallback is permitted.

    tp_only = re.findall(r"(?:✅|🎯|💰)?\s*TP[¹²³⁴\d]?\s*[:\-]?\s*(\d{4,5}\.?\d*)", text, re.IGNORECASE)
    if tp_only and not re.search(r"\b(BUY|SELL|شراء|بيع)\b", text, re.IGNORECASE):
        return {"type":"modify_tp","price":float(tp_only[0])}
    return None


def find_entry_range(text):
    m = re.search(r"(?:ENTRY|E\.P\.?|EP)\s*[-–:]?\s*(\d{4,5}\.?\d*)\s*[-–]\s*(\d{4,5}\.?\d*)", text, re.IGNORECASE)
    if m: return min(float(m.group(1)), float(m.group(2)))
    # V53: Arabic compact zones used by Retest Channel:
    # "هنبيع الذهب 4073-4076" / "هيبيع الذهب 4073 - 4076"
    _ar_zone = re.search(
        r"(?:هنبيع|هبيع|هيبيع|بيع|نبيع|هنشتري|هشتري|هيشتري|شراء|نشتري)"
        r"[^\n]{0,35}?(?:الذهب|ذهب|دهب|GOLD|XAUUSD)?[^\n]{0,12}?"
        r"(\d{4,5}\.?\d*)\s*[-–—/]\s*(\d{4,5}\.?\d*)",
        text, re.IGNORECASE)
    if _ar_zone:
        return min(float(_ar_zone.group(1)), float(_ar_zone.group(2)))
    m2 = re.search(r"(?:ENTRY|E\.P\.?|EP)\s*[-–:]?\s*(\d{4,5}\.?\d*)", text, re.IGNORECASE)
    if m2: return float(m2.group(1))
    # From: 4565 / To: 4560 (Channel 34 format)
    mf = re.search(r"From\s*:\s*(\d{4,5}\.?\d*)\s*\n\s*To\s*:\s*(\d{4,5}\.?\d*)", text, re.IGNORECASE)
    if mf: return min(float(mf.group(1)), float(mf.group(2)))
    return None

def _normalize_numbers(text: str) -> str:
    """
    يصلح الأرقام المكسورة في النص:
    - "4504.1"  → تفضل كما هي (عشري حقيقي)
    - "4504, 1" → "4504.1"  فقط لو على نفس السطر وبعدها مسافة/نهاية
    - "4.504"   → "4504"    (نقطة في الآلاف)
    - "4,504"   → "4504"    (فاصلة في الآلاف)

    ⚠️ "4501 1" على سطرين أو بعدها كلمة → لا تلمسها (bug سابق)
    """
    # "4504, 1" → "4504.1" فقط لو الفاصلة موجودة صراحة (مش مسافة)
    text = re.sub(r'\b(\d{4,5}),\s*(\d{1,2})(?=\s|$|\n)', lambda m:
        f"{m.group(1)}.{m.group(2)}" if int(m.group(2)) < 10 else m.group(0),
        text)
    # "4,504" أو "4.504" (فاصلة/نقطة في الآلاف) → "4504"
    text = re.sub(r'\b(\d{1,2})[,.](\d{3})\b', r'\1\2', text)
    # "4504 .1" أو "4504. 1" (نقطة عشرية مع مسافة) → "4504.1"
    text = re.sub(r'\b(\d{4,5})\s*\.\s*(\d{1,2})\b', r'\1.\2', text)
    return text

def find_sl(text):
    text = _normalize_numbers(text)
    for pat in [
        r"(?:^|\n)\s*SL[❌✅🔴]?[\s\.:-]*?(\d+\.?\d*)",
        r"(?:Stop Loss|STOP LOSS|SL[❌✅🔴]?|Si|S\.L|الاستوب|الستوب|استوب|ستوب|السل|🚫)[\s\(\)\.\:\/:✅❌🔴🔻🛡▪■•\-\r\n]*(\d+\.?\d*)",
        r"(?:ستوب|وقف الخسارة|وقف|استوب)[\s\.:👉-]*(\d+\.?\d*)",
    ]:
        m = re.search(pat, text, re.IGNORECASE|re.MULTILINE)
        if m: return float(m.group(1))
    # fallback: لو سطر فيه كلمة SL بس مفيهوش رقم → شوف السطر اللي بعده
    _lines = text.split("\n")
    for _i, line in enumerate(_lines):
        if any(k in line.lower() for k in ["stop","sl","ستوب","وقف","خسار","استوب","الاستوب"]):
            ns = re.findall(r"\b(\d{3,6}\.?\d*)\b", line)
            if ns: return float(ns[0])
            # الرقم في السطر اللي بعده (Stop Loss\n4309)
            if _i+1 < len(_lines):
                ns2 = re.findall(r"\b(\d{3,6}\.?\d*)\b", _lines[_i+1])
                if ns2: return float(ns2[0])
    return None

def _complete_short_price(short_num: float, current_price: float) -> float:
    """يكمل سعر مختصر (2 رقم) لسعر كامل — مثال: 52 @ 4521 → 4552
    FIX: كانت بتفحص المئة الحالية والأعلى بس — 95 @ 4510 كانت بترجع 4595
    بدل 4495 الأقرب → دلوقتي بنفحص المئات التلاتة ونختار الأقرب"""
    n = int(short_num)
    base = (int(current_price) // 100) * 100
    candidates = [base - 100 + n, base + n, base + 100 + n]
    # FIX (تدقيق 20/7): لازم float — الـ int كان بيتسرب لـ order_send/safe_sltp
    # فيرفضه الـ MT5 bridge بـ (-2, Invalid "sl"/"price" argument) — 3 صفقات ضاعت
    return float(min(candidates, key=lambda c: abs(c - current_price)))


def _latest_channel_position(chat_id, action=None):
    """Newest open position for a channel, optionally filtered by direction."""
    try:
        positions = [p for p in (mt5.positions_get() or []) if is_position_for_channel(p, chat_id)]
        if action:
            want_buy = action == "BUY"
            positions = [p for p in positions if (p.type == 0) == want_buy]
        if positions:
            return max(positions, key=lambda p: (getattr(p, "time", 0), getattr(p, "ticket", 0)))
    except Exception:
        pass
    return None


def _mt5_obj_action(obj):
    typ = int(getattr(obj, "type", -1))
    if typ in (0, 2, 4, 6):
        return "BUY"
    if typ in (1, 3, 5, 7):
        return "SELL"
    return None



def _channel_id_for_mt5_object(obj):
    """Resolve an MT5 position/order back to its Telegram channel safely."""
    try:
        source = CHANNEL_LABELS or CHANNELS
        for _cid in source:
            if isinstance(_cid, int) and is_position_for_channel(obj, _cid):
                return int(_cid)
    except Exception:
        pass
    return None


def _ai_context_snapshot(chat_id: int, gold_sym: str) -> dict:
    """Small, bounded context passed to the selected AI fallback provider."""
    if chat_id not in CONTEXTUAL_SHORT_PRICE_CHANNELS:
        return {}
    ctx = dict(_channel_trade_context.get(chat_id, {}) or {})
    now = _time_module.time()
    ts = float(ctx.get("ts", 0) or 0)
    snapshot = {
        "contextual": True,
        "chat_id": int(chat_id),
        "action": ctx.get("action"),
        "reference": ctx.get("reference"),
        "age_sec": round(max(0.0, now - ts), 1) if ts else None,
        "symbol": ctx.get("symbol") or gold_sym,
        "market_price": _gold_reference_price(gold_sym, ctx.get("action")),
        "open_positions": [],
        "pending_orders": [],
    }
    try:
        for p in (mt5.positions_get() or []):
            if is_position_for_channel(p, chat_id):
                snapshot["open_positions"].append({
                    "ticket": int(getattr(p, "ticket", 0) or 0),
                    "action": _mt5_obj_action(p),
                    "entry": float(getattr(p, "price_open", 0) or 0),
                })
        for o in (mt5.orders_get() or []):
            if is_position_for_channel(o, chat_id):
                snapshot["pending_orders"].append({
                    "ticket": int(getattr(o, "ticket", 0) or 0),
                    "action": _mt5_obj_action(o),
                    "entry": float(getattr(o, "price_open", 0) or 0),
                })
    except Exception:
        pass
    snapshot["open_positions"] = snapshot["open_positions"][-5:]
    snapshot["pending_orders"] = snapshot["pending_orders"][-5:]
    return snapshot


# Backwards-compatible name for any external helper importing the old symbol.
_claude_context_snapshot = _ai_context_snapshot


def _gold_pip_size(symbol: str) -> float:
    """Cascade Channel uses 10 broker points as one pip on gold (3980→3986 = 60 pips)."""
    info = mt5.symbol_info(symbol)
    point = float(getattr(info, "point", 0.01) or 0.01) if info else 0.01
    return point * 10.0


def _match_channel_items_by_entry(items, entry: float, tolerance: float = 0.80):
    """Return all channel positions/orders whose open price matches the stated entry."""
    if not items or not entry:
        return []
    scored = []
    for obj in items:
        px = float(getattr(obj, "price_open", 0) or 0)
        if px <= 0:
            continue
        scored.append((abs(px - float(entry)), obj))
    if not scored:
        return []
    best = min(d for d, _ in scored)
    limit = max(float(tolerance), best + 1e-9 if best <= float(tolerance) else float(tolerance))
    return [obj for d, obj in scored if d <= limit] if best <= float(tolerance) else []


def _latest_channel_target(chat_id, action=None):
    """Newest open position or pending order for channel management."""
    items = []
    try:
        for p in (mt5.positions_get() or []):
            if is_position_for_channel(p, chat_id) and (not action or _mt5_obj_action(p) == action):
                items.append((float(getattr(p, "time", 0) or 0), int(getattr(p, "ticket", 0) or 0), p))
        for o in (mt5.orders_get() or []):
            if is_position_for_channel(o, chat_id) and (not action or _mt5_obj_action(o) == action):
                items.append((float(getattr(o, "time_setup", 0) or 0), int(getattr(o, "ticket", 0) or 0), o))
    except Exception:
        pass
    return max(items, key=lambda row: (row[0], row[1]))[2] if items else None


def _select_labeled_update_target(chat_id: int, reply_tickets=None):
    """Resolve a safe target for a bare labelled SL/TP continuation.

    A reply to a registered Telegram signal may target that exact active MT5
    object regardless of age. Otherwise the newest channel-owned position or
    order must be younger than ``LABELED_UPDATE_MAX_AGE_SEC``. Older trades can
    still be managed with an explicit command such as ``move SL to ...``.
    """
    try:
        positions = [p for p in (mt5.positions_get() or []) if is_position_for_channel(p, chat_id)]
        orders = [o for o in (mt5.orders_get() or []) if is_position_for_channel(o, chat_id)]
    except Exception as exc:
        log.debug(f"labeled update target lookup: {exc}")
        return None, "lookup_failed", None
    active = positions + orders
    if not active:
        return None, "no_active_target", None

    if reply_tickets:
        ids = set(reply_tickets) if isinstance(reply_tickets, (list, tuple, set)) else {reply_tickets}
        ids = {int(x) for x in ids if x is not None}
        matched = [obj for obj in active if int(getattr(obj, "ticket", 0) or 0) in ids]
        if not matched:
            return None, "reply_target_not_active", None
        target = max(
            matched,
            key=lambda obj: (
                float(getattr(obj, "time", 0) or getattr(obj, "time_setup", 0) or 0),
                int(getattr(obj, "ticket", 0) or 0),
            ),
        )
        return target, "reply_target", 0.0

    target = max(
        active,
        key=lambda obj: (
            float(getattr(obj, "time", 0) or getattr(obj, "time_setup", 0) or 0),
            int(getattr(obj, "ticket", 0) or 0),
        ),
    )
    opened = float(getattr(target, "time", 0) or getattr(target, "time_setup", 0) or 0)
    age = max(0.0, float(_mt5_server_now()) - opened) if opened > 0 else float("inf")
    if age > max(1.0, float(LABELED_UPDATE_MAX_AGE_SEC)):
        return None, "target_too_old", age
    return target, "recent_target", age



def _normalize_reentry_text(text: str) -> str:
    """Normalize Arabic/English re-entry prose without altering prices."""
    value = unicodedata.normalize("NFKC", str(text or ""))
    value = re.sub(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]", "", value)
    value = value.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ؤ": "و", "ئ": "ي", "ة": "ه"}))
    value = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", " ", value)
    value = re.sub(r"[^A-Za-z0-9\u0600-\u06FF\s\-]", " ", value)
    return re.sub(r"\s+", " ", value).strip().lower()


def _is_contextual_reentry_phrase(text: str) -> bool:
    """Recognize an explicit direction-less re-entry instruction.

    The phrase is intentionally conservative: it must be short, contain no URL,
    contain no fresh BUY/SELL command and must not carry a negation/cancellation.
    """
    raw = str(text or "")
    if not raw.strip() or len(raw) > 220:
        return False
    if re.search(r"https?://|t\.me/|telegram\.me/|www\.", raw, re.IGNORECASE):
        return False
    if _line_trade_command_action(raw, allow_details=True):
        return False
    # V75: a re-entry phrase is direction-less by contract.  Reject any fresh
    # direction token anywhere in the message, not only at the line start.
    # This prevents a SELL context from executing text such as
    # "ادخلوا تاني شراء من 4030" as SELL.
    if re.search(
        r"(?<![\w])(?:BUY|SELL|LONG|SHORT)(?![\w])|"
        r"(?<![\w])(?:[وف]?(?:ال|بال|لل|كال)|[وفبل]{1,2})?"
        r"(?:شراء|شرا|اشتري|اشتر|بيع|ابيع|أبيع|لونج|شورت)(?![\w])",
        raw, re.IGNORECASE,
    ):
        return False
    if is_result_message(raw):
        return False
    clean = _normalize_reentry_text(raw)
    if not clean or len(clean.split()) > 30:
        return False
    if re.search(
        r"(?:^|\s)(?:لا|مش|مو|ليس|ليست|غير|ممنوع|بلاش|"
        r"وقف(?:وا)?|اوقف(?:وا)?|ايقاف|الغ(?:وا)?|الغاء)"
        r"(?:\s+\S+){0,2}?\s+(?:تدخل|(?:ال|لل|ل)?دخول|متاح|متاحه|صالح|صالحه)|"
        r"\b(?:NO\s+REENTRY|NO\s+RE-ENTRY|DO\s+NOT\s+ENTER|"
        r"STOP\s+(?:THE\s+)?(?:RE[ -]?ENTRY|ENTRY)|NOT\s+VALID|CANCEL(?:LED)?)\b",
        clean, re.IGNORECASE,
    ):
        return False
    patterns = (
        r"(?:علي|على)?\s*(?:الدخول|دخول)\s*(?:من\s+جديد|تاني|ثاني|مره\s+(?:تانيه|ثانيه))",
        r"(?:متاح(?:ه)?|متوفر(?:ه)?|صالح(?:ه)?)\s*(?:للدخول\s*)?(?:من\s+جديد|تاني|ثاني|مره\s+(?:تانيه|ثانيه))",
        r"(?:لسه|لسا|ما\s*زالت|مازالت)\s+(?:متاح(?:ه)?|صالح(?:ه)?)",
        r"(?:ادخل|ادخلوا|ندخل|نكرر|كرروا)\s*(?:الدخول\s*)?(?:من\s+جديد|تاني|ثاني|كمان)",
        r"(?:اعاده|إعادة)\s+دخول",
        r"\b(?:RE[\s-]?ENTRY|ENTER\s+AGAIN|ENTRY\s+AGAIN|AVAILABLE\s+AGAIN|VALID\s+AGAIN|STILL\s+VALID)\b",
    )
    return any(re.search(p, clean, re.IGNORECASE) for p in patterns)


def _reentry_context_invalidation_reason(text: str):
    """Return a reason when a channel message definitively ends the old idea."""
    clean = _normalize_reentry_text(text)
    if not clean:
        return None
    patterns = (
        ("cancelled", r"(?:الغاء|الغي|الغيت|إلغاء)\s*(?:الصفقه|الصفقة|التوصيه|التوصية|الدخول)?|\b(?:CANCEL(?:LED)?|SIGNAL\s+CANCELLED)\b"),
        ("fully_closed", r"(?:اغلاق|إغلاق|اقفال|قفل)\s*(?:تام|كامل|الصفقه|الصفقة|كل\s+العقود)|\b(?:CLOSE\s+ALL|CLOSE\s+THE\s+TRADE|EXIT\s+NOW|FULLY\s+CLOSED)\b"),
        ("signal_finished", r"(?:انتهت|انتهي|انتهى)\s*(?:الصفقه|الصفقة|التوصيه|التوصية|الدخول)|(?:جميع|كل)\s+الاهداف\s*(?:تحققت|ضربت)|\b(?:ALL\s+TP(?:S)?\s+HIT|TP\s+ALL\s+DONE)\b"),
        ("stopped_out", r"(?:ضرب|جاب|حقق)\s*(?:الستوب|ستوب)|(?:الستوب|ستوب)\s*(?:ضرب|اتضرب)|\b(?:SL\s+HIT|STOP\s+LOSS\s+HIT|STOPPED\s+OUT)\b"),
    )
    for reason, pattern in patterns:
        if re.search(pattern, clean, re.IGNORECASE):
            return reason
    return None


def _invalidate_reentry_context_if_needed(text: str, chat_id: int):
    if chat_id not in CONTEXTUAL_REENTRY_CHANNELS:
        return None
    reason = _reentry_context_invalidation_reason(text)
    if reason and _reentry_signal_context.pop(chat_id, None) is not None:
        log.info(f"🧭 Re-entry context cleared [{CHANNELS.get(chat_id, chat_id)}] | reason={reason}")
    return reason


def _remember_reentry_signal_context(chat_id: int, sig: dict, msg_id=None):
    """Remember the latest explicit MARKET idea even if later filters skip it."""
    if chat_id not in CONTEXTUAL_REENTRY_CHANNELS or not isinstance(sig, dict):
        return None
    if sig.get("_contextual_reentry"):
        return _reentry_signal_context.get(chat_id)
    action = str(sig.get("action") or "").upper()
    order_type = str(sig.get("order_type") or "MARKET").upper()
    if action not in ("BUY", "SELL") or order_type != "MARKET":
        return None
    ctx = {
        "action": action,
        "symbol": sig.get("symbol"),
        "source_entry": sig.get("entry"),
        "source_sl": sig.get("sl"),
        "tps": [sig.get(k) for k in ("tp1", "tp2", "tp3", "tp4") if sig.get(k) is not None],
        "ts": _time_module.time(),
        "msg_id": msg_id,
    }
    _reentry_signal_context[chat_id] = ctx
    log.info(
        f"🧭 Re-entry context remembered [{CHANNELS.get(chat_id, chat_id)}] | "
        f"{action} source_entry={ctx.get('source_entry')} ttl={REENTRY_CONTEXT_TTL_SEC:.0f}s"
    )
    return ctx


def _contextual_reentry_step(text: str, chat_id: int, gold_sym: str, msg_id=None):
    """Turn an explicit re-entry phrase into a fresh MARKET intent safely."""
    if chat_id not in CONTEXTUAL_REENTRY_CHANNELS or not _is_contextual_reentry_phrase(text):
        return None
    now = _time_module.time()
    ctx = _reentry_signal_context.get(chat_id)
    if not ctx:
        log.info(f"⏭️ Contextual re-entry ignored [{CHANNELS.get(chat_id, chat_id)}] | reason=no_context")
        return {"kind": "handled", "reason": "no_context"}
    age = max(0.0, now - float(ctx.get("ts", 0) or 0))
    if age > max(60.0, float(REENTRY_CONTEXT_TTL_SEC)):
        _reentry_signal_context.pop(chat_id, None)
        log.info(
            f"⏭️ Contextual re-entry ignored [{CHANNELS.get(chat_id, chat_id)}] | "
            f"reason=context_expired age={age:.0f}s"
        )
        return {"kind": "handled", "reason": "context_expired"}
    action = str(ctx.get("action") or "").upper()
    if action not in ("BUY", "SELL"):
        _reentry_signal_context.pop(chat_id, None)
        return {"kind": "handled", "reason": "invalid_context"}
    sig = {
        "symbol": ctx.get("symbol") or gold_sym,
        "action": action,
        "order_type": "MARKET",
        "entry": None,
        "sl": None,
        "tp1": None,
        "tp2": None,
        "tp3": None,
        "tp4": None,
        "_contextual_reentry": True,
        "_explicit_entry_intent": True,
        "_explicit_additional": True,
        "_reentry_source_msg_id": ctx.get("msg_id"),
        "_reentry_context_age_sec": round(age, 3),
    }
    log.info(
        f"🔁 Contextual re-entry [{CHANNELS.get(chat_id, chat_id)}] | {action} MARKET "
        f"source_msg={ctx.get('msg_id')} age={age:.0f}s source_entry={ctx.get('source_entry')} "
        f"— fresh Auto SL/risk/trend gates remain active"
    )
    return {"kind": "signals", "signals": [sig]}



def _zone_context_day(ts=None):
    """Saudi/source trading day used by the zone channel."""
    try:
        value = float(ts if ts is not None else _time_module.time())
    except (TypeError, ValueError):
        value = _time_module.time()
    shifted = value + float(ZONE_SCREENSHOT_TZ_OFFSET_HOURS) * 3600.0
    return datetime.fromtimestamp(shifted, tz=timezone.utc).date().isoformat()


def _parse_zone_plan(text: str):
    """Parse a daily SMART SELL/BUY ZONE or LEVEL bulletin without trading it."""
    raw = unicodedata.normalize("NFKC", str(text or ""))
    raw = raw.replace("ـ", "")
    if not raw.strip():
        return None

    sell_header = re.search(
        r"(?:SMART\s*)?(?:SELL\s*(?:ZONE|LEVEL)|مناطق?\s*البيع|منطقة\s*البيع)",
        raw, re.IGNORECASE,
    )
    buy_header = re.search(
        r"(?:SMART\s*)?(?:BUY\s*(?:ZONE|LEVEL)|مناطق?\s*الشراء|منطقة\s*الشراء)",
        raw, re.IGNORECASE,
    )
    if not sell_header and not buy_header:
        return None

    def _section(header, other):
        if not header:
            return ""
        start = header.end()
        end = other.start() if other and other.start() > start else len(raw)
        return raw[start:end]

    range_rx = re.compile(
        r"(?<!\d)(\d{3,5}(?:\.\d+)?)\s*[_/\\\-–—]\s*"
        r"(\d{3,5}(?:\.\d+)?)(?!\d)"
    )
    level_rx = re.compile(r"(?<!\d)(\d{3,5}(?:\.\d+)?)(?!\d)")

    def _ranges(section, *, allow_single_level=False):
        out = []
        for a, b in range_rx.findall(section or ""):
            try:
                x, y = float(a), float(b)
            except (TypeError, ValueError):
                continue
            lo, hi = sorted((x, y))
            # Gold zone sanity: reject tiny values and absurdly wide ranges.
            if lo < 300 or hi > 100000 or (hi - lo) > 100:
                continue
            pair = [round(lo, 5), round(hi, 5)]
            if pair not in out:
                out.append(pair)
        if out:
            return out

        if not allow_single_level:
            return out

        # V82: the live Channel 10 bulletin uses one price after each
        # ``SMART Buy/Sell Level`` header rather than a two-price range. Keep
        # this deliberately conservative: only the first sane standalone gold
        # price in the section becomes a zero-width zone. Later numbers (targets,
        # dates, percentages or disclaimers) can never become extra zones.
        for value in level_rx.findall(section or ""):
            try:
                price = float(value)
            except (TypeError, ValueError):
                continue
            if 300 <= price <= 100000:
                rounded = round(price, 5)
                return [[rounded, rounded]]
        return out

    sell = _ranges(
        _section(sell_header, buy_header),
        allow_single_level=bool(
            sell_header and re.search(r"\bLEVEL\b", sell_header.group(0), re.IGNORECASE)
        ),
    )
    buy = _ranges(
        _section(buy_header, sell_header),
        allow_single_level=bool(
            buy_header and re.search(r"\bLEVEL\b", buy_header.group(0), re.IGNORECASE)
        ),
    )
    if not sell and not buy:
        return None
    return {"sell": sell, "buy": buy}


def _save_zone_screenshot_context():
    try:
        context_file = _ZONE_SCREENSHOT_CONTEXT_FILE
        if not isinstance(context_file, pathlib.Path):
            log.warning("zone screenshot context save blocked before per-bot path configuration")
            return False
        payload = {str(k): v for k, v in _zone_screenshot_context.items()}
        tmp = context_file.with_suffix(
            context_file.suffix + ".tmp"
        )
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, context_file)
        return True
    except Exception as exc:
        log.warning(f"zone screenshot context save failed: {exc}")
        return False


def _load_zone_screenshot_context():
    _zone_screenshot_context.clear()
    try:
        context_file = _ZONE_SCREENSHOT_CONTEXT_FILE
        if not isinstance(context_file, pathlib.Path):
            log.warning("zone screenshot context load blocked before per-bot path configuration")
            return
        if not context_file.exists():
            return
        raw = json.loads(
            context_file.read_text(encoding="utf-8") or "{}"
        )
        now = _time_module.time()
        today = _zone_context_day(now)
        for key, ctx in dict(raw or {}).items():
            try:
                cid = int(key)
            except (TypeError, ValueError):
                continue
            if cid not in ZONE_SCREENSHOT_CHANNELS or not isinstance(ctx, dict):
                continue
            age = now - float(ctx.get("ts", 0) or 0)
            if age > max(300.0, float(ZONE_SCREENSHOT_CONTEXT_TTL_SEC)):
                continue
            if ctx.get("day") != today:
                continue
            if not (ctx.get("sell") or ctx.get("buy")):
                continue
            _zone_screenshot_context[cid] = ctx
    except Exception as exc:
        log.warning(f"zone screenshot context load failed: {exc}")


def _remember_zone_plan(
    chat_id: int,
    plan: dict,
    *,
    source_ts=None,
    msg_id=None,
    source_kind="unknown",
    source_excerpt="",
):
    if chat_id not in ZONE_SCREENSHOT_CHANNELS or not isinstance(plan, dict):
        return None
    ts = float(source_ts if source_ts is not None else _time_module.time())
    source_kind = str(source_kind or "unknown").strip().lower()[:20]
    source_excerpt = " ".join(str(source_excerpt or "").split())[:120]
    ctx = {
        "day": _zone_context_day(ts),
        "ts": ts,
        "msg_id": msg_id,
        "source_kind": source_kind,
        "source_excerpt": source_excerpt,
        "sell": [list(z) for z in (plan.get("sell") or [])],
        "buy": [list(z) for z in (plan.get("buy") or [])],
        # Reset watcher state whenever a fresh daily plan arrives.
        "auto_attempts": {},
        "broken_zones": [],
    }
    _zone_screenshot_context[int(chat_id)] = ctx
    _zone_auto_last_bar.pop(int(chat_id), None)
    _save_zone_screenshot_context()
    source_utc = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    log.info(
        f"🗺️ Daily zones remembered [{CHANNELS.get(chat_id, chat_id)}] | "
        f"SELL={ctx['sell']} BUY={ctx['buy']} day={ctx['day']} | "
        f"source={source_kind} msg_id={msg_id} sent_utc={source_utc} "
        f"caption={source_excerpt!r}"
    )
    return ctx


def _effective_zone_auto_watch_channels(configured, confirmation_only):
    """Fail closed: confirmation-only channels can never reach candle watcher."""
    return set(configured or set()).difference(set(confirmation_only or set()))


def _active_zone_plan(chat_id: int, now=None):
    if chat_id not in ZONE_SCREENSHOT_CHANNELS:
        return None
    ts = float(now if now is not None else _time_module.time())
    ctx = _zone_screenshot_context.get(int(chat_id))
    if not ctx:
        return None
    age = ts - float(ctx.get("ts", 0) or 0)
    if (
        age > max(300.0, float(ZONE_SCREENSHOT_CONTEXT_TTL_SEC))
        or ctx.get("day") != _zone_context_day(ts)
    ):
        _zone_screenshot_context.pop(int(chat_id), None)
        _save_zone_screenshot_context()
        log.info(
            f"🧹 Daily zones expired [{CHANNELS.get(chat_id, chat_id)}] | "
            f"age={max(0.0, age):.0f}s"
        )
        return None
    return ctx


def _match_zone_screenshot_trade(
    chat_id: int,
    action: str,
    entry,
    *,
    include_source=False,
):
    ctx = _active_zone_plan(chat_id)
    if not ctx:
        return None
    action_side = "buy" if str(action or "").upper() == "BUY" else "sell"
    sides = [action_side]
    if chat_id in ZONE_CONFIRMATION_ONLY_CHANNELS:
        # This channel publishes liquidity levels, then chooses BUY or SELL
        # from live pressure/rejection.  The 23/7 audit proved a BUY from the
        # published SELL level 4104.44, followed later by a SELL from 4066.66.
        # For a verified still-open position, match the price to either family
        # while preserving which published level supplied the context.
        sides.append("sell" if action_side == "buy" else "buy")
    try:
        px = float(entry)
    except (TypeError, ValueError):
        return None
    tol = max(0.0, float(ZONE_SCREENSHOT_MATCH_TOLERANCE))
    for side in sides:
        for zone in ctx.get(side, []) or []:
            try:
                lo, hi = sorted((float(zone[0]), float(zone[1])))
            except (TypeError, ValueError, IndexError):
                continue
            if lo - tol <= px <= hi + tol:
                match = {
                    "zone": [lo, hi],
                    "published_side": side.upper(),
                    "direction_matched": side == action_side,
                }
                return match if include_source else match["zone"]
    return None


def _zone_screenshot_duplicate(chat_id: int, action: str, entry, now=None):
    """Suppress repeated screenshots/profit updates for the same confirmed entry."""
    ts = float(now if now is not None else _time_module.time())
    key = (int(chat_id), str(action or "").upper(), round(float(entry), 1))
    previous = float(_zone_screenshot_seen.get(key, 0.0) or 0.0)
    if ts - previous < 1800.0:
        return True
    _zone_screenshot_seen[key] = ts
    # Bounded cleanup.
    if len(_zone_screenshot_seen) > 200:
        for old_key, old_ts in list(_zone_screenshot_seen.items()):
            if ts - float(old_ts or 0.0) > 3600.0:
                _zone_screenshot_seen.pop(old_key, None)
    return False



def _zone_key(action: str, zone):
    try:
        lo, hi = sorted((float(zone[0]), float(zone[1])))
    except (TypeError, ValueError, IndexError):
        return None
    return f"{str(action or '').upper()}:{lo:.5f}:{hi:.5f}"


def _zone_is_zero_width(zone, threshold=0.01) -> bool:
    """True for a SMART LEVEL represented as ``[price, price]``.

    Range invalidation has a meaningful far edge; a single level does not.
    Treat sub-cent widths as levels so float rounding cannot revive the bug.
    """
    try:
        lo, hi = sorted((float(zone[0]), float(zone[1])))
        return (hi - lo) < max(0.0, float(threshold))
    except (TypeError, ValueError, IndexError):
        return False


def _zone_is_broken(ctx: dict, action: str, zone) -> bool:
    # V85: old V82/V84 runs may already have persisted these keys as broken.
    # Ignore that stale state for LEVELs; only true ranges can be invalidated.
    if _zone_is_zero_width(zone):
        return False
    key = _zone_key(action, zone)
    return bool(key and key in set(ctx.get("broken_zones") or []))


def _zone_mark_broken(chat_id: int, action: str, zone, *, close=None):
    ctx = _zone_screenshot_context.get(int(chat_id))
    if _zone_is_zero_width(zone):
        return False
    key = _zone_key(action, zone)
    if not ctx or not key:
        return False
    broken = list(ctx.get("broken_zones") or [])
    if key in broken:
        return False
    broken.append(key)
    ctx["broken_zones"] = broken
    _save_zone_screenshot_context()
    try:
        lo, hi = sorted((float(zone[0]), float(zone[1])))
        log.info(
            f"🧱 Zone broken [{CHANNELS.get(chat_id, chat_id)}] | "
            f"{str(action).upper()} zone={lo:.2f}-{hi:.2f} close={float(close):.2f} "
            "→ waiting for the next zone"
        )
    except Exception:
        pass
    return True


def _zone_auto_attempt_allowed(chat_id: int, action: str, zone, now=None):
    ctx = _active_zone_plan(chat_id, now)
    key = _zone_key(action, zone)
    if not ctx or not key:
        return False
    ts = float(now if now is not None else _time_module.time())
    attempts = dict(ctx.get("auto_attempts") or {})
    previous = float(attempts.get(key, 0.0) or 0.0)
    return ts - previous >= max(60.0, float(ZONE_AUTO_RETRY_SEC))


def _zone_auto_mark_attempt(chat_id: int, action: str, zone, now=None):
    ctx = _active_zone_plan(chat_id, now)
    key = _zone_key(action, zone)
    if not ctx or not key:
        return False
    ts = float(now if now is not None else _time_module.time())
    attempts = dict(ctx.get("auto_attempts") or {})
    attempts[key] = ts
    ctx["auto_attempts"] = attempts
    _save_zone_screenshot_context()
    return True


def _zone_watcher_warning(key: str, message: str, *, interval_sec: float = 60.0):
    """Emit operational watcher warnings without flooding a one-second loop."""
    now = _time_module.time()
    previous = float(_zone_auto_warning_ts.get(str(key), 0.0) or 0.0)
    if now - previous < max(1.0, float(interval_sec)):
        return False
    _zone_auto_warning_ts[str(key)] = now
    log.warning(message)
    return True


def _channel_has_zone_exposure(chat_id: int, action: str = None):
    """True when the zone channel already has an open position/pending order.

    MT5 lookup failures intentionally retain the V80 fail-open behaviour because
    place() still owns the final exposure/risk ceilings.  V81 makes that fallback
    operationally visible and rate-limits the warning to avoid log flooding.
    """
    wanted = str(action or "").upper()
    try:
        positions = mt5.positions_get()
        orders = mt5.orders_get()
    except Exception as exc:
        _zone_watcher_warning(
            "exposure_exception",
            f"⚠️ Zone exposure lookup failed-open [{CHANNELS.get(chat_id, chat_id)}] | {exc}",
        )
        return False
    if positions is None or orders is None:
        try:
            last_error = mt5.last_error()
        except Exception:
            last_error = None
        _zone_watcher_warning(
            "exposure_none",
            f"⚠️ Zone exposure lookup failed-open [{CHANNELS.get(chat_id, chat_id)}] | "
            f"positions={'None' if positions is None else 'ok'} "
            f"orders={'None' if orders is None else 'ok'} last_error={last_error}",
        )
        return False
    objects = list(positions) + list(orders)
    for obj in objects:
        try:
            if not is_position_for_channel(obj, chat_id):
                continue
            if not wanted or _mt5_obj_action(obj) == wanted:
                return True
        except Exception:
            continue
    return False


def _evaluate_zone_rejection(ctx: dict, bar, bid, ask):
    """Evaluate one CLOSED M1 bar.

    SELL rejection:
      candle penetrates a SELL zone, closes bearish below its lower edge, and
      current bid is still close enough to avoid chasing.

    BUY rejection:
      candle penetrates a BUY zone, closes bullish above its upper edge, and
      current ask is still close enough to avoid chasing.

    Returns ``{"candidate": ... , "breaks": [...]}``.
    """
    result = {"candidate": None, "breaks": []}
    if not isinstance(ctx, dict) or bar is None:
        return result
    try:
        o = float(bar["open"])
        h = float(bar["high"])
        l = float(bar["low"])
        c = float(bar["close"])
        bar_time = int(bar["time"])
        bid = float(bid)
        ask = float(ask)
    except (TypeError, ValueError, KeyError):
        return result

    candle_range = h - l
    body = abs(c - o)
    if candle_range <= 0:
        return result

    min_pen = max(0.0, float(ZONE_AUTO_MIN_PENETRATION))
    min_body = max(0.0, float(ZONE_AUTO_MIN_BODY))
    max_range = max(min_body, float(ZONE_AUTO_MAX_CANDLE_RANGE))
    max_distance = max(0.0, float(ZONE_AUTO_MAX_ENTRY_DISTANCE))
    breakout_buffer = max(0.0, float(ZONE_AUTO_BREAKOUT_BUFFER))

    # Closed breakout through the far side invalidates that zone for the day.
    for side, action in (("sell", "SELL"), ("buy", "BUY")):
        for zone in ctx.get(side, []) or []:
            # SMART LEVEL has no far edge. Applying range invalidation to
            # [price, price] marks opposite breakout levels broken merely
            # because price is between them, killing the plan immediately.
            if _zone_is_zero_width(zone):
                continue
            if _zone_is_broken(ctx, action, zone):
                continue
            try:
                lo, hi = sorted((float(zone[0]), float(zone[1])))
            except (TypeError, ValueError, IndexError):
                continue
            if action == "SELL" and h >= hi and c > hi + breakout_buffer:
                result["breaks"].append((action, [lo, hi], c))
            elif action == "BUY" and l <= lo and c < lo - breakout_buffer:
                result["breaks"].append((action, [lo, hi], c))

    # News-size candles are not used for automatic entries.
    if body < min_body or candle_range > max_range:
        return result

    candidates = []
    for zone in ctx.get("sell", []) or []:
        if _zone_is_broken(ctx, "SELL", zone):
            continue
        try:
            lo, hi = sorted((float(zone[0]), float(zone[1])))
        except (TypeError, ValueError, IndexError):
            continue
        penetrated = h >= lo + min_pen
        rejected = c < lo and c < o
        near = bid <= lo and (lo - bid) <= max_distance
        if penetrated and rejected and near:
            candidates.append({
                "action": "SELL",
                "zone": [lo, hi],
                "entry": bid,
                "bar_time": bar_time,
                "bar": {"open": o, "high": h, "low": l, "close": c},
            })

    for zone in ctx.get("buy", []) or []:
        if _zone_is_broken(ctx, "BUY", zone):
            continue
        try:
            lo, hi = sorted((float(zone[0]), float(zone[1])))
        except (TypeError, ValueError, IndexError):
            continue
        penetrated = l <= hi - min_pen
        rejected = c > hi and c > o
        near = ask >= hi and (ask - hi) <= max_distance
        if penetrated and rejected and near:
            candidates.append({
                "action": "BUY",
                "zone": [lo, hi],
                "entry": ask,
                "bar_time": bar_time,
                "bar": {"open": o, "high": h, "low": l, "close": c},
            })

    # A giant/ambiguous candle touching opposite families fails closed.
    actions = {x["action"] for x in candidates}
    if len(actions) != 1:
        return result

    # Prefer the candidate closest to the current execution price.
    if candidates:
        def _distance(item):
            lo, hi = item["zone"]
            px = item["entry"]
            return abs((lo if item["action"] == "SELL" else hi) - px)
        result["candidate"] = min(candidates, key=_distance)
    return result


async def monitor_zone_rejections():
    """Lightweight fallback watcher for channels that omit the trade screenshot.

    It checks only once per newly closed M1 bar.  All actual execution is sent
    through the normal ordered signal queue, so no safety gate is bypassed.
    """
    if not ZONE_AUTO_WATCH_CHANNELS:
        return
    log.info(
        f"👀 Zone Rejection Watcher active | channels={sorted(ZONE_AUTO_WATCH_CHANNELS)} "
        f"tf=M1 closed-candle interval={ZONE_AUTO_WATCH_INTERVAL_SEC:g}s "
        f"body>={ZONE_AUTO_MIN_BODY:g} penetration>={ZONE_AUTO_MIN_PENETRATION:g} "
        f"max_distance={ZONE_AUTO_MAX_ENTRY_DISTANCE:g}"
    )
    symbol = ""
    while True:
        await asyncio.sleep(max(0.5, float(ZONE_AUTO_WATCH_INTERVAL_SEC)))
        try:
            if not symbol:
                symbol = str(get_gold_symbol() or "").strip()
                if not symbol:
                    _zone_watcher_warning(
                        "symbol_unavailable",
                        "⚠️ Zone watcher gold symbol unavailable — cycle skipped fail-closed",
                    )
                    continue
                log.info(f"🔎 Zone watcher gold symbol resolved | symbol={symbol}")
            for chat_id in list(ZONE_AUTO_WATCH_CHANNELS):
                # Defense in depth. run_bot() already removes these channels,
                # but the monitor itself also refuses them if runtime state is
                # ever changed accidentally.
                if chat_id in ZONE_CONFIRMATION_ONLY_CHANNELS:
                    _zone_watcher_warning(
                        f"confirmation_only:{chat_id}",
                        f"🔒 [AUTO-ZONE] blocked [{CHANNELS.get(chat_id, chat_id)}] | "
                        "confirmation-only channel requires explicit command or "
                        "verified open-position screenshot",
                    )
                    continue
                ctx = _active_zone_plan(chat_id)
                if not ctx:
                    continue

                rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M1, 1, 2)
                if rates is None or len(rates) < 1:
                    # A terminal reconnect or broker-profile switch can change
                    # the tradable suffix. Re-resolve and retry this same plan
                    # once instead of pinning the watcher to a stale symbol.
                    refreshed_symbol = str(get_gold_symbol() or "").strip()
                    if refreshed_symbol and refreshed_symbol != symbol:
                        old_symbol = symbol
                        symbol = refreshed_symbol
                        log.warning(
                            f"🔄 Zone watcher gold symbol refreshed | "
                            f"old={old_symbol} new={symbol}"
                        )
                        rates = mt5.copy_rates_from_pos(
                            symbol, mt5.TIMEFRAME_M1, 1, 2
                        )
                if rates is None or len(rates) < 1:
                    _zone_watcher_warning(
                        "rates_unavailable",
                        f"⚠️ Zone watcher M1 rates unavailable | symbol={symbol} "
                        f"last_error={getattr(mt5, 'last_error', lambda: None)()}",
                    )
                    continue
                bar = rates[-1]
                try:
                    bar_time = int(bar["time"])
                except Exception as exc:
                    _zone_watcher_warning(
                        "invalid_bar",
                        f"⚠️ Zone watcher received an invalid M1 bar | symbol={symbol} error={exc}",
                    )
                    continue

                previous_bar = _zone_auto_last_bar.get(int(chat_id))
                _zone_auto_last_bar[int(chat_id)] = bar_time
                # First observation after startup/new plan only primes state.
                if previous_bar is None or previous_bar == bar_time:
                    continue

                # Exposure is checked only for a genuinely new closed bar. This
                # preserves the no-stacking gate while avoiding positions/orders
                # reads every second. Tracking the bar first also prevents a stale
                # rejection from firing immediately after an existing trade closes.
                if _channel_has_zone_exposure(chat_id):
                    continue

                tick = mt5.symbol_info_tick(symbol)
                if not tick:
                    _zone_watcher_warning(
                        "tick_unavailable",
                        f"⚠️ Zone watcher tick unavailable | symbol={symbol} "
                        f"last_error={getattr(mt5, 'last_error', lambda: None)()}",
                    )
                    continue
                evaluation = _evaluate_zone_rejection(
                    ctx, bar, float(tick.bid), float(tick.ask)
                )

                for action, zone, close in evaluation.get("breaks") or []:
                    _zone_mark_broken(chat_id, action, zone, close=close)

                candidate = evaluation.get("candidate")
                if not candidate:
                    continue
                action = candidate["action"]
                zone = candidate["zone"]
                if not _zone_auto_attempt_allowed(chat_id, action, zone):
                    log.debug(
                        f"⏭️ Zone auto retry cooldown [{CHANNELS.get(chat_id, chat_id)}] | "
                        f"{action} zone={zone[0]:.2f}-{zone[1]:.2f}"
                    )
                    continue

                entry = float(candidate["entry"])
                now_ts = _time_module.time()
                msg_id = -int(now_ts * 1000)
                now_dt = datetime.now(timezone.utc)
                signal_text = f"{action} GOLD NOW {entry:.2f}"

                # Build instances explicitly. ``class _ZoneAutoEvent:
                # chat_id = chat_id`` raises NameError in Python because the class
                # assignment shadows the enclosing local name; V80 consequently
                # failed before enqueueing its first real rejection event.
                class _ZoneAutoMsg:
                    pass

                zone_message = _ZoneAutoMsg()
                zone_message.message = signal_text
                zone_message.caption = None
                zone_message.photo = None
                zone_message.document = None
                zone_message.sticker = None
                zone_message.media = None
                zone_message.fwd_from = None
                zone_message.edit_date = None
                zone_message.date = now_dt
                zone_message.id = msg_id
                zone_message.reply_to_msg_id = None

                class _ZoneAutoEvent:
                    pass

                zone_event = _ZoneAutoEvent()
                zone_event.chat_id = int(chat_id)
                zone_event.message = zone_message
                zone_event.is_channel = True
                zone_event._recv_ts = now_ts
                zone_event._zone_auto_meta = {
                    "zone": zone,
                    "bar_time": candidate["bar_time"],
                    "bar": candidate["bar"],
                    "entry": entry,
                    "action": action,
                    "plan_msg_id": ctx.get("msg_id"),
                    "plan_source_kind": ctx.get("source_kind"),
                    "plan_sent_ts": ctx.get("ts"),
                }

                try:
                    _enqueue_signal(0, zone_event, False)
                except asyncio.QueueFull:
                    log.warning(
                        f"⚠️ Zone watcher queue full [{CHANNELS.get(chat_id, chat_id)}] "
                        "— rejection not queued"
                    )
                    continue

                _zone_auto_mark_attempt(chat_id, action, zone, now_ts)
                b = candidate["bar"]
                log.info(
                    f"🤖 [AUTO-ZONE] rejection confirmed "
                    f"[{CHANNELS.get(chat_id, chat_id)}] | "
                    f"{action} zone={zone[0]:.2f}-{zone[1]:.2f} "
                    f"M1 O={b['open']:.2f} H={b['high']:.2f} "
                    f"L={b['low']:.2f} C={b['close']:.2f} "
                    f"entry_now={entry:.2f} plan_msg_id={ctx.get('msg_id')} "
                    "→ queued through normal safety gates"
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _zone_watcher_warning(
                "monitor_cycle_exception",
                f"⚠️ Zone rejection watcher cycle failed: {exc}",
            )


def _parse_zone_vision_json(answer: str):
    """Parse the strict JSON returned by the dedicated zone/screenshot vision prompt."""
    raw = str(answer or "").strip()
    if not raw:
        return None
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except Exception:
        return None
    kind = str(data.get("kind") or "").lower()
    if kind == "zones":
        plan = {
            "sell": data.get("sell") or [],
            "buy": data.get("buy") or [],
        }
        # Reuse the deterministic sanitizer by rebuilding a compact plan string.
        lines = ["SMART SELL ZONE"]
        lines.extend(f"{z[0]}_{z[1]}" for z in plan["sell"] if isinstance(z, (list, tuple)) and len(z) >= 2)
        lines.append("SMART BUY ZONE")
        lines.extend(f"{z[0]}_{z[1]}" for z in plan["buy"] if isinstance(z, (list, tuple)) and len(z) >= 2)
        clean = _parse_zone_plan("\n".join(lines))
        return {"kind": "zones", **clean} if clean else None
    if kind == "trade":
        action = str(data.get("action") or "").upper()
        try:
            entry = float(data.get("entry"))
        except (TypeError, ValueError):
            return None
        if action not in ("BUY", "SELL") or entry < 300 or entry > 100000:
            return None
        return {"kind": "trade", "action": action, "entry": round(entry, 5)}
    return None


async def _read_zone_screenshot_channel_image(event, ch_name: str):
    """Dedicated non-blocking vision path for zone plans and live MT5 screenshots."""
    if not ANTHROPIC_API_KEY:
        log.warning(f"👁️ Zone screenshot [{ch_name}] ignored: ANTHROPIC_API_KEY missing")
        return None
    try:
        import base64, io as _io
        from PIL import Image as _PIL

        photo_bytes = await event.download_media(bytes)
        if not photo_bytes or len(photo_bytes) < 100:
            return None

        if len(photo_bytes) > 1_500_000:
            try:
                img = _PIL.open(_io.BytesIO(photo_bytes)).convert("RGB")
                img.thumbnail((1400, 1400))
                buf = _io.BytesIO()
                img.save(buf, format="JPEG", quality=82, optimize=True)
                photo_bytes = buf.getvalue()
            except Exception:
                pass

        b64 = base64.b64encode(photo_bytes).decode()
        body = json.dumps({
            "model": "claude-haiku-4-5-20251001",
            "max_tokens": 220,
            "messages": [{
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": b64,
                        },
                    },
                    {
                        "type": "text",
                        "text":
                            "This image comes from one specific Telegram gold channel. "
                            "Return exactly one compact JSON object and nothing else.\n\n"
                            "Case 1 — daily zone bulletin: if the image explicitly lists "
                            "SMART SELL ZONE / SELL ZONE and/or SMART BUY ZONE / BUY ZONE "
                            "with numeric ranges, return:\n"
                            '{"kind":"zones","sell":[[4039,4044]],"buy":[[3990,3983]]}\n'
                            "Preserve every clearly written range.\n\n"
                            "Case 2 — CURRENT OPEN MT4/MT5 position screenshot: accept only "
                            "when a live open position is visibly present on the chart or trade "
                            "screen. Ignore the red SELL and blue BUY one-click quote buttons at "
                            "the top. Read direction from the actual open-position label/row "
                            "(for example SELL 0.01, +7.30 USD) and read the horizontal OPEN "
                            "PRICE/entry label belonging to that position. Do not use current "
                            "Bid/Ask. Return:\n"
                            '{"kind":"trade","action":"SELL","entry":4038.85}\n\n'
                            "Reject closed/history screens, advertisements, analysis-only charts, "
                            "profit celebrations without a visible still-open position, or any "
                            "image where action or open price is uncertain. For rejection return:\n"
                            '{"kind":"none"}'
                    },
                ],
            }],
        }).encode()

        def _request():
            req = urllib.request.Request(
                "https://api.anthropic.com/v1/messages",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "x-api-key": ANTHROPIC_API_KEY,
                    "anthropic-version": "2023-06-01",
                },
            )
            with urllib.request.urlopen(req, timeout=8) as response:
                data = json.loads(response.read())
                return data["content"][0]["text"].strip()

        # Critical for reception speed: the blocking HTTPS request runs in a
        # worker thread, so Telegram reception and the other channels continue.
        answer = await asyncio.wait_for(asyncio.to_thread(_request), timeout=10.0)
        return _parse_zone_vision_json(answer)
    except asyncio.TimeoutError:
        log.warning(f"👁️ Zone screenshot vision timeout [{ch_name}] — no trade")
        return None
    except Exception as exc:
        log.debug(f"Zone screenshot vision [{ch_name}]: {exc}")
        return None


def _split_signal_channel_step(text: str, chat_id: int, gold_sym: str, msg_id=None):
    """Assemble configured action→entry→SL/TP Telegram message chains.

    It never borrows context across channels, expires after 180 seconds and
    never bypasses the normal trend/risk/late-entry gates.
    """
    if chat_id not in SPLIT_SIGNAL_CHANNELS:
        return None
    now = _time_module.time()
    state = _split_signal_state.get(chat_id)
    if state and now - float(state.get("ts", 0) or 0) > TP_ATTACH_WINDOW_SEC:
        _split_signal_state.pop(chat_id, None)
        state = None

    normalized = _normalize_trade_command_typos(text).strip()
    action_only = is_quick_entry_signal(normalized)
    has_price = bool(re.search(r"\b\d{3,5}(?:\.\d+)?\b", normalized))
    has_label = bool(re.search(r"\b(?:SL|TP\d*|STOP|TARGET)\b|ستوب|استوب|هدف", normalized, re.IGNORECASE))

    if action_only and not has_price and not has_label:
        _split_signal_state[chat_id] = {
            "action": action_only, "symbol": gold_sym, "entry": None,
            "ts": now, "msg_id": msg_id, "text": normalized,
        }
        log.info(f"🧩 Split intent cached [{CHANNELS.get(chat_id, chat_id)}] | {action_only} awaiting entry/SL")
        return {"kind": "cached"}

    if not state or _quick_entry.get(chat_id):
        return None

    price_only = re.fullmatch(r"[\s@]*(\d{3,5}(?:\.\d+)?)[\s]*", normalized)
    if price_only:
        state["entry"] = float(price_only.group(1))
        state["ts"] = now
        log.info(f"🧩 Split entry cached [{CHANNELS.get(chat_id, chat_id)}] | {state['action']} entry={state['entry']}")
        return {"kind": "handled"}

    # Continuation can be ``4030\nSL:4017`` or just labelled SL/TP after a
    # previously cached entry.
    if not re.search(r"\b(?:BUY|SELL)\b|شراء|بيع", normalized, re.IGNORECASE) and (has_label or state.get("entry")):
        unlabeled_price = None
        first_nonempty = next((ln.strip() for ln in normalized.splitlines() if ln.strip()), "")
        if re.fullmatch(r"\d{3,5}(?:\.\d+)?", first_nonempty):
            unlabeled_price = float(first_nonempty)
            state["entry"] = unlabeled_price
        if has_label:
            entry = state.get("entry")
            head = f"{gold_sym} {state['action']} NOW" + (f" {entry}" if entry else "")
            combined = head + "\n" + normalized
            sig = parse(combined, gold_sym)
            if sig and sig.get("action") == state.get("action"):
                sig["_split_assembled"] = True
                sig["_explicit_entry_intent"] = True
                _split_signal_state.pop(chat_id, None)
                log.info(
                    f"🧩 Split signal assembled [{CHANNELS.get(chat_id, chat_id)}] | "
                    f"{sig.get('action')} entry={sig.get('entry')} SL={sig.get('sl')}"
                )
                return {"kind": "signals", "signals": [sig]}
    return None


def _close_position_now(position, chat_id=None, comment="CTX_EXIT"):
    """Close one position immediately with broker-compatible filling fallback."""
    tick = mt5.symbol_info_tick(position.symbol)
    if not tick:
        return None, False
    price = tick.bid if position.type == 0 else tick.ask
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": position.symbol,
        "volume": position.volume,
        "type": mt5.ORDER_TYPE_SELL if position.type == 0 else mt5.ORDER_TYPE_BUY,
        "position": position.ticket,
        "price": price,
        "deviation": 30,
        "magic": get_channel_magic(chat_id) if chat_id else getattr(position, "magic", 20240101),
        "comment": f"{BOT_TAG}{comment}"[:31],
        "type_time": mt5.ORDER_TIME_GTC,
    }
    result = None
    for filling in (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN):
        req["type_filling"] = filling
        result = _mt5_order_send(req)
        if result and result.retcode == mt5.TRADE_RETCODE_DONE:
            return result, True
        if result and result.retcode != 10030:
            break
    return result, False


def _modify_pending_order(order, sl=None, tp=None):
    """Modify SL/TP of one MT5 pending order without changing its entry."""
    req = {
        "action": mt5.TRADE_ACTION_MODIFY,
        "order": int(order.ticket),
        "symbol": order.symbol,
        "price": float(order.price_open),
        "sl": float(sl if sl is not None else (getattr(order, "sl", 0) or 0)),
        "tp": float(tp if tp is not None else (getattr(order, "tp", 0) or 0)),
        "type_time": int(getattr(order, "type_time", mt5.ORDER_TIME_GTC) or mt5.ORDER_TIME_GTC),
    }
    expiration = int(getattr(order, "time_expiration", 0) or 0)
    if expiration:
        req["expiration"] = expiration
    result = _mt5_order_send(req)
    ok_codes = (mt5.TRADE_RETCODE_DONE, 1, 10008, getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025))
    return result, bool(result and result.retcode in ok_codes)


def _context_reference_price(chat_id: int, gold_sym: str, action=None) -> float:
    """Reference for 2-digit Cascade Channel prices (87→3987, 84→3984, ...)."""
    pos = _latest_channel_position(chat_id, action)
    live = _gold_reference_price(gold_sym, action)
    ctx = _channel_trade_context.get(chat_id, {})
    # Live price is preferred; context/position are fallbacks after disconnects.
    return float(live or (getattr(pos, "price_open", 0) if pos else 0) or
                 ctx.get("reference", 0) or 0)


def _parse_explicit_channel_cascade(text: str):
    """Parse only a fully stated channel reinforcement plan.

    Cascade Channel's convention in the observed message is:
      * 10 pips = $1.00 on gold;
      * ``4 مستويات`` means four *additional* trades;
      * the first/base trade is a runner;
      * every reinforcement has its own fixed-distance exit.

    Requiring direction, step, exit, level count and base-runner language keeps
    ordinary commentary about future reinforcements from arming automation.
    """
    if not text:
        return None
    normalized = str(text).translate(str.maketrans(
        "٠١٢٣٤٥٦٧٨٩", "0123456789"
    ))
    normalized = re.sub(r"[،,]", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()

    # A complete-looking plan quoted inside education, history, results or a
    # cancellation must never arm live automation.  Cascade is intentionally
    # fail-closed: the channel can resend the plan as a clean command.
    non_executable_context = re.search(
        r"(?:"
        r"مثال|للتوضيح|للشرح|تعليمي|للتعليم|اقتباس|منقول|"
        r"رسالة\s+قديمة|توصية\s+قديمة|خطة\s+قديمة|(?:ال)?[اأإ]?رشيف|"
        r"(?:لا|ما)\s*(?:تنفذ|تنفذش|تدخل|تدخلش|تاخد|تأخذ)|"
        r"[اإ]?لغاء|ملغ[ىي](?:ة)?|اتلغت|"
        r"نتيج(?:ة|ه)|النتائج|ربحنا|كسبنا|كلها\s+(?:كسبت|ربحت)|"
        r"انتهت\s+الخطة|تم\s+(?:ال)?[اإ]غلاق|"
        r"\bexample\b|for\s+illustration|educational|"
        r"do\s+not\s+(?:execute|enter)|don't\s+(?:execute|enter)|"
        r"\bcancel(?:led|ed)?\b|old\s+(?:message|signal|plan)|"
        r"\bresults?\b|\bwon\b|\bprofit(?:ed)?\b"
        r")",
        normalized,
        re.IGNORECASE,
    )
    if non_executable_context:
        return None

    direction_match = re.search(
        r"(شراء|بيع|buy|sell)\s+جديد"
        r"(?:ة)?\s*(?:ب|بال|مع)\s*(?:ال)?تعزيز",
        normalized,
        re.IGNORECASE,
    )
    step_match = re.search(
        r"كل\s+(نزول|هبوط|انخفاض|صعود|طلوع|ارتفاع)"
        r"(?:\s+(?:ف|في)\s*(?:الذهب|الدهب|ذهب|دهب|gold))?"
        r"[^\d]{0,30}(\d+(?:\.\d+)?)\s*(?:بيب|pip|pips|نقط(?:ة|ه)?)",
        normalized,
        re.IGNORECASE,
    )
    target_match = re.search(
        r"(?:تتقفل|تقفل|تغلق|اغلاقها|إغلاقها|هدفها)"
        r"[^\d]{0,25}(\d+(?:\.\d+)?)\s*(?:بيب|pip|pips|نقط(?:ة|ه)?)",
        normalized,
        re.IGNORECASE,
    )
    levels_match = re.search(
        r"(?:التعزيز|تعزيزات?)\s*(\d+)\s*"
        r"(?:مستو\w*|مرات|صفقات|مراحل)",
        normalized,
        re.IGNORECASE,
    )
    base_runner = bool(re.search(
        r"(?:هتسيب|تسيب|سيب|اترك|هنسيب)"
        r"[^\n]{0,35}(?:اول|أول)\s+صفق(?:ة|ه)"
        r"[^\n]{0,35}(?:مطول|مفتوح|شغال|معانا)",
        normalized,
        re.IGNORECASE,
    ))
    if not (
        direction_match
        and step_match
        and target_match
        and levels_match
        and base_runner
    ):
        return None

    action = (
        "BUY"
        if re.search(r"شراء|buy", direction_match.group(1), re.IGNORECASE)
        else "SELL"
    )
    movement = step_match.group(1)
    movement_action = (
        "SELL"
        if re.search(r"نزول|هبوط|انخفاض", movement, re.IGNORECASE)
        else "BUY"
    )
    # Contradictory wording is not safe to automate.
    if movement_action != action:
        return None

    step_pips = float(step_match.group(2))
    target_pips = float(target_match.group(1))
    reinforcements = int(levels_match.group(1))
    if not (
        1 <= step_pips <= 500
        and 1 <= target_pips <= 500
        and 1 <= reinforcements <= 10
    ):
        return None

    return {
        "type": "start_cascade",
        "action": action,
        "step_pips": step_pips,
        "step_price": round(step_pips / 10.0, 5),
        "target_pips": target_pips,
        "target_price": round(target_pips / 10.0, 5),
        "reinforcements": reinforcements,
        "open_base": True,
        "keep_base_runner": True,
        "_explicit_channel_plan": True,
    }


def parse_contextual_channel_message(text: str, chat_id: int, gold_sym: str):
    """Deterministic Cascade Channel parser.

    This parser intentionally runs before Claude. It binds short follow-up messages
    to the last explicit direction only for configured channels and only while the
    context is recent/open. It never borrows direction from another channel.
    """
    if chat_id not in CONTEXTUAL_SHORT_PRICE_CHANNELS:
        return None

    typo_normalizer = globals().get("_normalize_trade_command_typos")
    clean = typo_normalizer(text) if typo_normalizer is not None else text
    clean = re.sub(r"[،,]", " ", clean.strip())
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return None

    ctx = _channel_trade_context.setdefault(chat_id, {})
    latest_any = _latest_channel_target(chat_id, action=None)
    ctx_age = _time_module.time() - float(ctx.get("ts", 0) or 0) if ctx.get("ts") else 10**9
    action = ctx.get("action") if ctx_age <= 2700 or latest_any is not None else None
    if action not in ("BUY", "SELL") and latest_any is not None:
        action = _mt5_obj_action(latest_any)
        if action:
            _remember_channel_context(
                chat_id, action=action,
                symbol=getattr(latest_any, "symbol", gold_sym),
                reference=getattr(latest_any, "price_open", None),
                last_ticket=getattr(latest_any, "ticket", None))
    ref = _context_reference_price(chat_id, gold_sym, action)

    def _full(raw):
        value = float(raw)
        if value < 100 and ref > 0:
            return float(_complete_short_price(value, ref))
        return value

    def _touch(act=None, reference=None):
        return _remember_channel_context(
            chat_id, action=act if act in ("BUY", "SELL") else action,
            symbol=gold_sym, reference=reference)

    # A complete reinforcement plan must win before the generic
    # ``تتقفل عند 40 بيب`` management parser can mistake 40 for a gold price.
    explicit_cascade = _parse_explicit_channel_cascade(clean)
    if explicit_cascade:
        _touch(act=explicit_cascade["action"], reference=ref or None)
        return {"kind": "management", "cmd": explicit_cascade}

    # Plan-scoped lifecycle commands.  These are deterministic and deliberately
    # unavailable to AI: they can act only on this channel's remembered cascade.
    if re.search(
        r"الدخولات\s+اللي\s+اتقفلت[^\n]{0,45}"
        r"(?:التعزيزات)[^\n]{0,25}(?:تدخلها|ادخلها|دخولها)\s+تاني",
        clean,
        re.IGNORECASE,
    ):
        return {
            "kind": "management",
            "cmd": {"type": "reenter_closed_cascade_reinforcements"},
        }

    m_close_reinforcements_at = re.search(
        r"(?:تقفل|اقفل|اغلق|سكر)[^\n]{0,30}"
        r"(?:الدخولات|التعزيزات)[^\n]{0,20}"
        r"(?:ف|في|عند|على|@)\s*(\d{2,5}(?:\.\d+)?)"
        r"[^\n]{0,35}(?:تسيب|سيب|اترك)[^\n]{0,15}(?:الاساسي(?:ه|ة)|الأساسي(?:ه|ة))",
        clean,
        re.IGNORECASE,
    )
    if m_close_reinforcements_at and action in ("BUY", "SELL") and ref > 0:
        return {
            "kind": "management",
            "cmd": {
                "type": "close_cascade_reinforcements_at",
                "price": _full(m_close_reinforcements_at.group(1)),
            },
        }

    m_close_reinforcements = re.search(
        r"(?:اقفل|اغلق|سكر|تقفل)[^\n]{0,20}"
        r"(?:(?:كل|مل)\s+)?(?:التعزيزات|الدخولات)"
        r"[^\n]{0,35}(?:سيب|تسيب|اترك)\s*"
        r"(?:(?:الاساسي(?:ه|ة)|الأساسي(?:ه|ة))|(\d{2,5}(?:\.\d+)?))",
        clean,
        re.IGNORECASE,
    )
    if m_close_reinforcements:
        keep_entry = (
            _full(m_close_reinforcements.group(1))
            if m_close_reinforcements.group(1) and ref > 0
            else None
        )
        return {
            "kind": "management",
            "cmd": {
                "type": "close_cascade_reinforcements",
                "keep_entry": keep_entry,
            },
        }

    reinforce_detector = globals().get("_is_explicit_reinforce_command")
    if reinforce_detector and reinforce_detector(clean):
        cascade_getter = globals().get("_get_explicit_cascade_context")
        cascade_state = (
            cascade_getter(chat_id, touch=True) if cascade_getter else None
        )
        explicit_dir = re.search(r"(?:شراء|بيع|BUY|SELL)", clean, re.IGNORECASE)
        reinforce_action = (
            "BUY"
            if explicit_dir and re.search(r"شراء|BUY", explicit_dir.group(0), re.IGNORECASE)
            else "SELL"
            if explicit_dir
            else (cascade_state or {}).get("action") or action
        )
        return {
            "kind": "management",
            "cmd": {
                "type": "reinforce",
                "action": reinforce_action,
                "count": (
                    globals().get("_detect_entry_count", lambda _text: 1)(clean)
                ),
                "_cascade_manual": bool(cascade_state),
            },
        }

    # Two-step live command: ``يلا اجهز`` then a bare ``ادخل``.  The bare word
    # is executable only inside this short, channel-scoped preparation lease;
    # it can never borrow an old direction hours later.
    if re.fullmatch(
        r"(?:يلا|هيا)\s*(?:ا?جهز|اتجهز|استعد)"
        r"[\s!؟?.,،:؛;…🔥✅👍]*",
        clean,
        re.IGNORECASE,
    ):
        _touch()
        ctx["_entry_ready_until"] = _time_module.time() + 180.0
        log.info(
            f"🟡 Context entry prepared "
            f"[{CHANNELS.get(chat_id, chat_id)}] | ttl=180s"
        )
        return {"kind": "handled"}

    if re.fullmatch(
        r"(?:ادخل|ادخلو|نفذ|فعل)"
        r"(?:\s*(?:الان|الآن|دلوقتي|حالا|حالاً))?"
        r"[\s!؟?.,،:؛;…🔥✅👍]*",
        clean,
        re.IGNORECASE,
    ):
        ready_until = float(ctx.get("_entry_ready_until", 0) or 0)
        if action in ("BUY", "SELL") and _time_module.time() <= ready_until:
            ctx.pop("_entry_ready_until", None)
            _touch()
            return {
                "kind": "management",
                "cmd": {"type": "execute_pending_market"},
            }
        log.info(
            f"⏭️ Bare contextual entry ignored "
            f"[{CHANNELS.get(chat_id, chat_id)}] — no fresh prepare lease"
        )
        return {"kind": "handled"}

    # Source-first Arabic entry used live by Cascade Channel:
    # "شراء الذهب الان من 4000".  The explicit "now" makes this a MARKET
    # command; the stated price remains the signal reference for continuations.
    m_source_first_now = re.fullmatch(
        r"(شراء|بيع|buy|sell)\s*"
        r"(?:الذهب|ذهب|دهب|gold|xauusd)\s*"
        r"(?:الان|الآن|دلوقتي|now)\s*"
        r"(?:من|عند|@)\s*(\d{3,5}(?:\.\d+)?)"
        r"(?:\s*(?:خفيف|حالا|حالاً))?"
        r"[\s!؟?.,،:؛;…🔥✅👍]*",
        clean,
        re.IGNORECASE,
    )
    if m_source_first_now:
        act = (
            "BUY"
            if re.search(r"شراء|buy", m_source_first_now.group(1), re.IGNORECASE)
            else "SELL"
        )
        price = float(m_source_first_now.group(2))
        _touch(act=act, reference=price)
        return {"kind": "signals", "signals": [{
            "symbol": gold_sym, "action": act, "order_type": "MARKET",
            "entry": price, "sl": None, "tp1": None, "tp2": None,
            "tp3": None, "tp4": None, "_contextual_entry": True,
            "_explicit_entry_intent": True,
            "_legacy_reason": "CASCADE_SOURCE_FIRST_NOW",
        }]}

    # Exact breakeven language that used to be blocked before reaching Claude.
    if re.search(
        r"(?:استوبك|الاستوب|الستوب|ستوب)\s*(?:عند|على|ف|في)?\s*"
        r"(?:سعر\s*)?(?:الدخول|دخولك|الانتر[يى]|entry)\b",
        clean, re.IGNORECASE):
        _touch()
        return {"kind": "management", "cmd": {"type": "breakeven"}}

    # "صفقه 4021 تتقفل ف 27/28" -> target only that entry.  The first
    # executable edge of the target zone is used (4027 for BUY, 4028 for SELL).
    m_trade_close_zone = re.search(
        r"صفق(?:ة|ه)(?:ك)?\s*(\d{2,5}(?:\.\d+)?)\s*"
        r"(?:تتقفل|تقفل|تغلق|اغلاقها|إغلاقها)\s*"
        r"(?:ف|في|عند|على|@)?\s*(\d{1,5}(?:\.\d+)?)\s*"
        r"(?:/|او|أو|or|،|,)\s*(\d{1,5}(?:\.\d+)?)",
        clean,
        re.IGNORECASE,
    )
    if m_trade_close_zone and action in ("BUY", "SELL") and ref > 0:
        entry_px = _full(m_trade_close_zone.group(1))
        target_a = _full(m_trade_close_zone.group(2))
        target_b = _full(m_trade_close_zone.group(3))
        target_px = (
            min(target_a, target_b)
            if action == "BUY"
            else max(target_a, target_b)
        )
        _touch(reference=entry_px)
        return {"kind": "management", "cmd": {
            "type": "close_entry_at",
            "entry": entry_px,
            "price": target_px,
            "price2": max(target_a, target_b),
            "_target_zone": sorted((target_a, target_b)),
        }}

    # "صفقه 3980 هدفها 3986" -> attach TP to the matching entry, not every trade.
    m_trade_tp = re.search(
        r"صفق(?:ة|ه)(?:ك)?\s*(\d{2,5}(?:\.\d+)?)\s*"
        r"(?:هدفها|هدفه|هدف|tp)\s*(?:عند|ف|في|@)?\s*(\d{2,5}(?:\.\d+)?)",
        clean, re.IGNORECASE)
    if m_trade_tp and action in ("BUY", "SELL") and ref > 0:
        entry_px, tp_px = _full(m_trade_tp.group(1)), _full(m_trade_tp.group(2))
        _touch(reference=entry_px)
        return {"kind": "management", "cmd": {
            "type": "attach_tp_by_entry", "entry": entry_px, "price": tp_px}}

    # "عند 3988 اقفل 83" = set TP 3988 only on the 3983 entry.
    m_targeted_exit = re.search(
        r"(?:عند|على|@)\s*(\d{2,5}(?:\.\d+)?)"
        r"(?:\s*(?:او|أو|or)\s*\d{2,5}(?:\.\d+)?)?"
        r"[^\d]{0,25}(?:اقفل|اغلق|سكر|اطلع|خروج)\s*(\d{2,5}(?:\.\d+)?)",
        clean, re.IGNORECASE)
    if m_targeted_exit and action in ("BUY", "SELL") and ref > 0:
        trigger_px = _full(m_targeted_exit.group(1))
        entry_px = _full(m_targeted_exit.group(2))
        _touch(reference=entry_px)
        return {"kind": "management", "cmd": {
            "type": "close_entry_at", "entry": entry_px, "price": trigger_px}}

    # "وصل 89 يلا اقفل 83" = target was reached, close the 3983 entry now.
    m_targeted_now = re.search(
        r"(?:وصل|السعر\s*(?:الان|الآن)?|دلوقتي)\s*(\d{2,5}(?:\.\d+)?)"
        r"[^\d]{0,35}(?:اقفل|اغلق|سكر|اطلع|خروج)\s*(\d{2,5}(?:\.\d+)?)",
        clean, re.IGNORECASE)
    if m_targeted_now and action in ("BUY", "SELL") and ref > 0:
        entry_px = _full(m_targeted_now.group(2))
        _touch(reference=entry_px)
        return {"kind": "management", "cmd": {
            "type": "close_entry_now", "entry": entry_px}}

    # "اقفلها ع 50 او 60 بيب" -> first stated level is the conservative trigger.
    m_close_pips_range = re.search(
        r"(?:اقفل|اغلق|سكر|اطلع|خروج)[^\d]{0,20}(?:ع|عند|على)?\s*"
        r"(\d+)\s*(?:او|أو|or)\s*(\d+)\s*(?:بيب|pip|نقط)",
        clean, re.IGNORECASE)
    if m_close_pips_range:
        _touch()
        return {"kind": "management", "cmd": {
            "type": "close_pips", "pips": min(int(m_close_pips_range.group(1)), int(m_close_pips_range.group(2)))}}

    # "هدفنا 200 بيب" or a single close-pips instruction.
    m_target_pips = re.search(
        r"(?:هدفنا|الهدف|هدف|اقفلها?|اغلقها?|سكرها?|خروج)"
        r"[^\d]{0,18}(\d+)\s*(?:بيب|pip|نقط)", clean, re.IGNORECASE)
    if m_target_pips:
        _touch()
        return {"kind": "management", "cmd": {
            "type": "close_pips", "pips": int(m_target_pips.group(1))}}

    # "دخولنا من 3987" / "صفقتك اللي شغاله الان 3987" is a reference update,
    # not a fresh entry. It must still refresh the context used by later short prices.
    m_reference = re.search(
        r"(?:دخولنا|دخلنا|الدخول\s*(?:كان)?|صفقتك\s+اللي\s+شغاله(?:\s+الان|\s+الآن)?)"
        r"[^\d]{0,15}(\d{2,5}(?:\.\d+)?)",
        clean, re.IGNORECASE)
    if m_reference and action in ("BUY", "SELL") and ref > 0:
        reference_px = _full(m_reference.group(1))
        _touch(reference=reference_px)
        step_restated = re.search(
            r"كل\s*(\d+(?:\.\d+)?)\s*(?:بيب|pip|pips|نقط(?:ة|ه)?)",
            clean,
            re.IGNORECASE,
        )
        levels_restated = re.search(
            r"(?:هيبقا|هيبقى|عددها|و?يبقا|و?يبقى)?[^\d]{0,10}"
            r"(\d+)\s*(?:دخولات|تعزيزات|مستويات)",
            clean,
            re.IGNORECASE,
        )
        # This helper is defined later in the module.  Use a direct call so
        # static analysis sees the lifecycle edge, while retaining the old
        # no-op fallback when an isolated parser fixture omits the helper.
        try:
            _update_explicit_cascade_reference
        except NameError:
            cascade_updated = False
        else:
            cascade_updated = bool(
                _update_explicit_cascade_reference(
                    chat_id,
                    reference_px,
                    step_price=(float(step_restated.group(1)) / 10.0)
                    if step_restated else None,
                    additions_goal=int(levels_restated.group(1))
                    if levels_restated else None,
                )
            )
        log.info(
            f"🧠 Context reference updated [{CHANNELS.get(chat_id, chat_id)}] "
            f"→ {action} {reference_px}"
            + (" | explicit cascade geometry refreshed" if cascade_updated else "")
        )
        return {"kind": "handled"}

    # Explicit immediate no-price entry: "شراء الان", "خد بيع الان".
    m_market = re.fullmatch(
        r"(?:(?:خد|خذ|ادخل|دخول)\s*)?(شراء|بيع|buy|sell)"
        r"(?:\s*(?:الذهب|ذهب|دهب|gold|xauusd))?"
        r"(?:\s*(?:الان|الآن|دلوقتي|now))?[!؟.\s]*",
        clean, re.IGNORECASE)
    if m_market:
        act = "BUY" if re.search(r"شراء|buy", m_market.group(1), re.IGNORECASE) else "SELL"
        _touch(act=act, reference=ref or None)
        return {"kind": "signals", "signals": [{
            "symbol": gold_sym, "action": act, "order_type": "MARKET",
            "entry": None, "sl": None, "tp1": None, "tp2": None,
            "tp3": None, "tp4": None, "_contextual_entry": True,
            "_force": True,
        }]}

    # Live explicit reinforcement with trailing commentary:
    # ``وخد ببع الان استوبك انضرب او لا خد بيع``.  The first clause is an
    # executable MARKET command; the rest must not make the central leading
    # command guard discard it as analysis.
    m_market_reinforce = re.match(
        r"^(?:و\s*)?(?:خد|خذ|ادخل|أدخل)\s*"
        r"(شراء|بيع|buy|sell)\s*"
        r"(?:الان|الآن|دلوقتي|now)\b",
        clean,
        re.IGNORECASE,
    )
    if m_market_reinforce:
        act = (
            "BUY"
            if re.search(
                r"شراء|buy", m_market_reinforce.group(1), re.IGNORECASE
            )
            else "SELL"
        )
        _touch(act=act, reference=ref or None)
        return {"kind": "signals", "signals": [{
            "symbol": gold_sym,
            "action": act,
            "order_type": "MARKET",
            "entry": None,
            "sl": None,
            "tp1": None,
            "tp2": None,
            "tp3": None,
            "tp4": None,
            "_contextual_entry": True,
            "_explicit_additional": True,
            "_explicit_entry_intent": True,
            "_force": True,
            "_legacy_reason": "CASCADE_REINFORCE_NOW",
        }]}

    # Channel-scoped compact SL continuation. ``الاستوب 4083 يبطل`` is the
    # observed typo for ``الاستوب 4083 يا بطل``.  Require a live channel target
    # so a stale standalone number can never modify an unrelated trade.
    m_compact_sl = re.fullmatch(
        r"(?:الاستوب|الستوب|استوبك|ستوبك)\s*"
        r"(?:عند|على|ل|=|:)?\s*(\d{2,5}(?:\.\d+)?)"
        r"(?:\s*(?:فقط|يا\s*بطل|يبطل))?"
        r"[\s!؟?.,،:؛;…🔥✅👍]*",
        clean,
        re.IGNORECASE,
    )
    if m_compact_sl and latest_any is not None and ref > 0:
        sl_price = _full(m_compact_sl.group(1))
        _touch(reference=sl_price)
        return {
            "kind": "management",
            "cmd": {"type": "modify_sl", "price": sl_price},
            "target_ticket": getattr(latest_any, "ticket", None),
        }

    # V63 — Cascade Channel retest-zone language:
    # "يوصل 4009 تاني او 8 خد شراء" = one BUY LIMIT idea in the 4008-4009 zone.
    # This is deliberately ONE order, not two. For BUY we place at the upper edge
    # (first price touched while price falls); for SELL we use the lower edge.
    m_retest_zone = re.search(
        r"(?:لو\s*)?(?:السعر\s*)?"
        r"(?:لما\s+)?(?:يوصل|يرجع|رجع)\s*(?:ل|الى|إلى)?\s*"
        r"(\d{1,5}(?:\.\d+)?)\s*"
        r"(?:تاني|ثاني|مر(?:ة|ه)\s*(?:تاني(?:ة|ه)?|ثاني(?:ة|ه)?))?\s*"
        r"(?:او|أو|or|/)\s*(?:ال)?\s*(\d{1,5}(?:\.\d+)?)\s*"
        r"(?:خد|خذ|ادخل|دخول|نفذ|فعل)?\s*(?:صفق(?:ة|ه)|عقد)?\s*"
        r"(شراء|بيع|buy|sell)\b",
        clean, re.IGNORECASE)
    if m_retest_zone and ref > 0:
        first_px = _full(m_retest_zone.group(1))
        second_px = _full(m_retest_zone.group(2))
        act = "BUY" if re.search(r"شراء|buy", m_retest_zone.group(3), re.IGNORECASE) else "SELL"
        zone_low, zone_high = sorted((float(first_px), float(second_px)))
        entry_px = zone_high if act == "BUY" else zone_low
        _touch(act=act, reference=entry_px)
        log.info(
            f"🧭 Cascade retest zone [{CHANNELS.get(chat_id, chat_id)}] | "
            f"{act} LIMIT zone={zone_low:.2f}-{zone_high:.2f} entry={entry_px:.2f} one_order=True"
        )
        return {"kind": "signals", "signals": [{
            "symbol": gold_sym, "action": act, "order_type": "LIMIT",
            "entry": entry_px, "sl": None, "tp1": None, "tp2": None,
            "tp3": None, "tp4": None, "_contextual_entry": True,
            "_explicit_additional": True, "_legacy_reason": "CASCADE_RETEST_ZONE",
            "_entry_zone_low": zone_low, "_entry_zone_high": zone_high,
            "entry_zone_min": zone_low, "entry_zone_max": zone_high,
            "_entry_zone_one_order": True,
        }]}

    # "عند 84 خد شراء" / "عند 3984 شراء". Two-digit prices are completed
    # against the live/context reference before any generic 4000-range check.
    m_at = re.search(
        r"(?:عند|على|@)\s*(\d{2,5}(?:\.\d+)?)\s*"
        r"(?:فعل|نفذ|ادخل|خد|خذ|خُد)?\s*(?:صفقة|صفقه|عقد)?\s*"
        r"(شراء|بيع|buy|sell)", clean, re.IGNORECASE)
    if m_at and ref > 0:
        price = _full(m_at.group(1))
        act = "BUY" if re.search(r"شراء|buy", m_at.group(2), re.IGNORECASE) else "SELL"
        _live_tick = mt5.symbol_info_tick(gold_sym)
        _live_ref = (
            (
                float(getattr(_live_tick, "bid", 0) or 0)
                + float(getattr(_live_tick, "ask", 0) or 0)
            )
            / 2.0
            if _live_tick
            else float(ref)
        )
        # A trigger beyond the current market is a STOP. Let the guarded
        # conditional path build the native BUY_STOP/SELL_STOP request instead
        # of forcing every Arabic ``عند`` instruction into LIMIT.
        if _pending_kind_for_trigger(act, price, _live_ref) == "STOP":
            log.info(
                f"🧭 Trigger routed to conditional STOP "
                f"[{CHANNELS.get(chat_id, chat_id)}] | "
                f"{act} trigger={price:.2f} market={_live_ref:.2f}"
            )
            return None
        _touch(act=act, reference=price)
        return {"kind": "signals", "signals": [{
            "symbol": gold_sym, "action": act, "order_type": "LIMIT",
            "entry": price, "sl": None, "tp1": None, "tp2": None,
            "tp3": None, "tp4": None, "_contextual_entry": True,
            "_explicit_additional": True, "_legacy_reason": "CASCADE_TRIGGER_ENTRY",
        }]}

    # "واخر دخول من 80" -> another explicit staged entry using recent direction.
    m_last_entry = re.search(
        r"(?:و?اخر|و?آخر|الاخير|الأخير)\s*(?:دخول|دخوله)?"
        r"\s*(?:من|عند|ف|في|@)?\s*(\d{2,5}(?:\.\d+)?)"
        r"(?:\s*(?:/|او|أو|or|،|,)\s*(\d{1,5}(?:\.\d+)?))?",
        clean, re.IGNORECASE)
    if m_last_entry and action in ("BUY", "SELL") and ref > 0:
        first_price = _full(m_last_entry.group(1))
        second_price = (
            _full(m_last_entry.group(2))
            if m_last_entry.group(2) else first_price
        )
        zone_low, zone_high = sorted((first_price, second_price))
        price = zone_high if action == "BUY" else zone_low
        _touch(reference=price)
        return {"kind": "signals", "signals": [{
            "symbol": gold_sym, "action": action, "order_type": "LIMIT",
            "entry": price, "sl": None, "tp1": None, "tp2": None,
            "tp3": None, "tp4": None, "_contextual_entry": True,
            "_explicit_additional": True, "_legacy_reason": "CASCADE_LAST_ENTRY",
            "_entry_zone_low": zone_low, "_entry_zone_high": zone_high,
            "entry_zone_min": zone_low, "entry_zone_max": zone_high,
            "_entry_zone_one_order": True,
        }]}

    # Explicit price entry: keep the old behavior, with short-price support.
    m_now = re.search(
        r"(?:خد|خذ|ادخل|ادخلها)\s*(شراء|بيع|buy|sell)"
        r"(?:\s*(?:الذهب|ذهب|دهب|gold|xauusd))?"
        r"(?:\s*(?:أخير|اخير|جديد|تاني|ثاني|كمان|خفيف))?"
        r"\s*(?:من|عند|@)?\s*(\d{2,5}(?:\.\d+)?)",
        clean, re.IGNORECASE)
    if m_now and ref > 0:
        act = "BUY" if re.search(r"شراء|buy", m_now.group(1), re.IGNORECASE) else "SELL"
        price = _full(m_now.group(2))
        _touch(act=act, reference=price)
        return {"kind": "signals", "signals": [{
            "symbol": gold_sym, "action": act, "order_type": "MARKET",
            "entry": price, "sl": None, "tp1": None, "tp2": None,
            "tp3": None, "tp4": None, "_contextual_entry": True,
        }]}

    # Bare multi-level shorthand: "ال 87 و82".
    if action in ("BUY", "SELL") and ref > 0 and re.fullmatch(
            r"(?:ال|مناطق?|دخول)?\s*\d{2}(?:\.\d+)?"
            r"(?:\s*(?:و|او|أو|/|-|\s)\s*(?:ال)?\s*\d{2}(?:\.\d+)?)+",
            clean, re.IGNORECASE):
        raw_levels = [float(x) for x in re.findall(r"(?<!\d)(\d{2}(?:\.\d+)?)(?!\d)", clean)]
        levels = []
        for raw in raw_levels:
            full = _full(raw)
            if full not in levels:
                levels.append(full)
        if levels:
            _touch(reference=levels[0])
            return {"kind": "signals", "signals": [{
                "symbol": gold_sym, "action": action, "order_type": "LIMIT",
                "entry": price, "sl": None, "tp1": None, "tp2": None,
                "tp3": None, "tp4": None, "_contextual_entry": True,
                "_explicit_additional": True,
            } for price in levels]}

    # Remaining management shorthand; complete two-digit values against context.
    if ref > 0:
        cmd = parse_management_cmd(clean, reference_price=ref)
        if cmd:
            _touch()
            latest = _latest_channel_target(chat_id, action)
            singular = bool(re.search(
                r"(?:دي|ها\b|استوبك|الصفقه دي|الصفقة دي|اخر|آخر|الأخيرة|الاخيرة)", clean))
            return {"kind": "management", "cmd": cmd,
                    "target_ticket": getattr(latest, "ticket", None) if singular and latest else None}
    return None



def _parse_pivot_summary(text: str, chat_id: int, gold_sym: str):
    """Restore the old SupremeFX ``الخلاصة`` pivot parser safely.

    A summary is registration only.  The trade is opened by ``monitor_pivots``
    after price remains on the same side for the configured confirmation time.
    """
    if chat_id not in PIVOT_CHANNELS:
        return False
    if not re.search(r"الخلاصة|فوق|تحت", text, re.IGNORECASE):
        return False

    def _side(pattern):
        m = re.search(pattern, text, re.IGNORECASE)
        if not m:
            return None
        trigger = float(m.group(1).replace(",", ""))
        first = float(m.group(2).replace(",", ""))
        tail = m.group(3) or ""
        more = [float(x.replace(",", "")) for x in re.findall(r"(?:←|→|[-–—>])\s*([\d,.]+)", tail)]
        targets = [first]
        for x in more:
            if x not in targets:
                targets.append(x)
        return {"trigger": trigger, "tps": targets[:4]}

    buy = _side(r"فوق\s*([\d,.]+)\s*[:\-–—]?\s*شراء\s*(?:حتى|الى|إلى)?\s*([\d,.]+)([^\n]*)")
    sell = _side(r"تحت\s*([\d,.]+)\s*[:\-–—]?\s*بيع\s*(?:حتى|الى|إلى)?\s*([\d,.]+)([^\n]*)")
    if not buy and not sell:
        return False

    # If one side is missing, keep it unavailable instead of guessing it.
    _pivot_pending[int(chat_id)] = {
        "symbol": gold_sym,
        "buy": buy,
        "sell": sell,
        "triggered": None,
        "registered": _time_module.time(),
    }
    for key in list(_pivot_confirm):
        if isinstance(key, tuple) and key and key[0] == int(chat_id):
            _pivot_confirm.pop(key, None)
    log.info(
        f"📌 Pivot registered [{CHANNELS.get(chat_id, chat_id)}] | "
        f"BUY={buy} SELL={sell} confirm={PIVOT_CONFIRM_SEC:.0f}s"
    )
    return True


async def monitor_pivots():
    """Monitor all configured legacy pivot channels without blocking Telegram."""
    while True:
        try:
            now = _time_module.time()
            for chat_id, state in list(_pivot_pending.items()):
                if state.get("triggered"):
                    continue
                # A stale daily summary must not trigger on a future session.
                if now - float(state.get("registered", now)) > 86400:
                    _pivot_pending.pop(chat_id, None)
                    continue
                sym = str(state.get("symbol") or get_gold_symbol())
                tick = mt5.symbol_info_tick(sym)
                if not tick:
                    continue
                bid = float(getattr(tick, "bid", 0) or 0)
                ask = float(getattr(tick, "ask", 0) or 0)
                side = None
                side_state = None
                buy = state.get("buy")
                sell = state.get("sell")
                if buy and bid > float(buy.get("trigger", 0) or 0):
                    side, side_state = "BUY", buy
                elif sell and ask < float(sell.get("trigger", 0) or 0):
                    side, side_state = "SELL", sell

                # Reset the opposite confirmation if price returns to neutral.
                if not side:
                    _pivot_confirm.pop((chat_id, "BUY"), None)
                    _pivot_confirm.pop((chat_id, "SELL"), None)
                    continue
                other = "SELL" if side == "BUY" else "BUY"
                _pivot_confirm.pop((chat_id, other), None)
                key = (chat_id, side)
                since = _pivot_confirm.get(key)
                if since is None:
                    _pivot_confirm[key] = now
                    log.info(
                        f"⏳ Pivot {side} detected [{CHANNELS.get(chat_id, chat_id)}] "
                        f"@ {bid if side == 'BUY' else ask:.2f} — confirm {PIVOT_CONFIRM_SEC:.0f}s"
                    )
                    continue
                elapsed = now - float(since)
                if elapsed < PIVOT_CONFIRM_SEC:
                    continue

                tps = list(side_state.get("tps") or [])
                trigger = float(side_state.get("trigger") or 0)
                sig = {
                    "symbol": sym,
                    "action": side,
                    "order_type": "MARKET",
                    "entry": None,
                    "sl": round(trigger - 10, 2) if side == "BUY" else round(trigger + 10, 2),
                    "tp1": tps[0] if len(tps) > 0 else None,
                    "tp2": tps[1] if len(tps) > 1 else None,
                    "tp3": tps[2] if len(tps) > 2 else None,
                    "tp4": tps[3] if len(tps) > 3 else None,
                    "ch_comment": build_channel_comment(chat_id),
                    "_force": True,
                    "_explicit_additional": True,
                    "_legacy_reason": "SUPREME_PIVOT",
                }
                # Run legacy triggers through the same modern safety gates as Telegram signals.
                if chat_id not in BYPASS_DAILY_LOSS and not check_daily_loss():
                    last_log = float(state.get("last_block_log", 0) or 0)
                    if now - last_log >= 60:
                        log.warning(f"⏭️ Pivot blocked by daily-loss limit [{CHANNELS.get(chat_id, chat_id)}]")
                        state["last_block_log"] = now
                    continue
                channel_positions = [p for p in (mt5.positions_get() or []) if is_position_for_channel(p, chat_id)]
                if len(channel_positions) >= MAX_TRADES_PER_CHANNEL:
                    last_log = float(state.get("last_block_log", 0) or 0)
                    if now - last_log >= 60:
                        log.info(f"⏭️ Pivot blocked: channel limit {MAX_TRADES_PER_CHANNEL} [{CHANNELS.get(chat_id, chat_id)}]")
                        state["last_block_log"] = now
                    continue
                loop = asyncio.get_running_loop()
                gate_ok, gate_reason = await loop.run_in_executor(
                    None, _channel_performance_gate, chat_id, CHANNELS.get(chat_id, str(chat_id)))
                if not gate_ok:
                    log.warning(f"⏸️ Pivot blocked by channel guard [{CHANNELS.get(chat_id, chat_id)}]: {gate_reason}")
                    state["triggered"] = "BLOCKED_GUARD"
                    continue

                result = await loop.run_in_executor(None, place, sig, chat_id)
                if result:
                    state["triggered"] = side
                    _pivot_confirm.pop(key, None)
                    log.info(
                        f"🚀 Pivot {side} confirmed [{CHANNELS.get(chat_id, chat_id)}] "
                        f"after {int(elapsed)}s"
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning(f"⚠️ monitor_pivots: {exc}", exc_info=True)
        await safe_sleep(5)


def parse_legacy_profile_message(text: str, chat_id: int, gold_sym: str):
    """Restore per-bot logic that existed before the shared-core refactor.

    Returns the same envelope used by ``parse_contextual_channel_message``:
    ``signals``, ``management`` or ``handled``.
    """
    clean = re.sub(r"\s+", " ", text.strip())

    # SupremeFX: daily pivot summary registration.
    if _parse_pivot_summary(text, chat_id, gold_sym):
        return {"kind": "handled"}

    # Vantage: an explicit AGAIN is a distinct entry, not a duplicate update.
    if chat_id in AGAIN_ENTRY_CHANNELS:
        m_again = re.search(
            r"\b(BUY|SELL)\s+(?:GOLD\s+)?(?:NOW\s+)?AGAIN"
            r"(?:\s+(?:GOLD|XAUUSD))?\s*(?:@|AT)?\s*(\d{3,5}(?:\.\d+)?)",
            clean, re.IGNORECASE)
        if m_again:
            action = m_again.group(1).upper()
            price = float(m_again.group(2))
            return {"kind": "signals", "signals": [{
                "symbol": gold_sym, "action": action, "order_type": "LIMIT",
                "entry": price, "sl": None, "tp1": None, "tp2": None,
                "tp3": None, "tp4": None, "_explicit_additional": True,
                "_legacy_reason": "VANTAGE_AGAIN",
            }]}
        if re.search(r"\b(?:LET'?S|LET\s+US)\s+CLOSE\b|\bCLOSE\s+EVERYTHING\b", clean, re.IGNORECASE):
            return {"kind": "management", "cmd": {"type": "close_all"}}

    # Cascade Channel legacy management language that was present in the old bot.
    if chat_id in CONTEXTUAL_SHORT_PRICE_CHANNELS:
        ctx = _channel_trade_context.get(chat_id, {})
        action = ctx.get("action")
        ref = _context_reference_price(chat_id, gold_sym, action)

        explicit_cascade = _parse_explicit_channel_cascade(text)
        if explicit_cascade:
            _remember_channel_context(
                chat_id,
                action=explicit_cascade["action"],
                symbol=gold_sym,
                reference=ref or None,
            )
            return {"kind": "management", "cmd": explicit_cascade}

        # "ادخل من 68" / "خد شراء من 68" — never guess direction globally.
        m_short_entry = re.search(
            r"(?:ادخل|دخول|خد|خذ)\s*(?:(شراء|بيع|buy|sell)\s*)?"
            r"(?:الذهب|ذهب|دهب|gold|xauusd)?\s*(?:من|عند|ف|في|@)?\s*(\d{2})\b",
            clean, re.IGNORECASE)
        if m_short_entry and ref > 0:
            explicit_dir = m_short_entry.group(1)
            short_action = ("BUY" if explicit_dir and re.search(r"شراء|buy", explicit_dir, re.IGNORECASE)
                            else "SELL" if explicit_dir else action)
            if short_action in ("BUY", "SELL"):
                price = _complete_short_price(float(m_short_entry.group(2)), ref)
                _remember_channel_context(chat_id, action=short_action, symbol=gold_sym, reference=price)
                return {"kind": "signals", "signals": [{
                    "symbol": gold_sym, "action": short_action, "order_type": "LIMIT",
                    "entry": price, "sl": None, "tp1": None, "tp2": None,
                    "tp3": None, "tp4": None, "_contextual_entry": True,
                    "_explicit_additional": True, "_legacy_reason": "CASCADE_SHORT_ENTRY",
                }]}

        m_sl_pips = re.search(
            r"(?:نز[ّل]+|نزل|تنزل|حرك|اخفض|ارفع)[^\d]{0,20}(?:الاستوب|ستوب|sl)"
            r"[^\d]{0,15}(\d+)\s*(?:بيب|pip|نقطة|نقطه)", clean, re.IGNORECASE)
        if m_sl_pips:
            return {"kind": "management", "cmd": {
                "type": "modify_sl_pips", "pips": int(m_sl_pips.group(1))}}

        # "يلا خروج / يلا اقفل" — explicit close command from the legacy profile.
        if re.search(r"(?:يلا|هيا)[^\n]{0,20}(?:خرو+ج|اقفل|اغلق|اطلع)", clean, re.IGNORECASE):
            return {"kind": "management", "cmd": {"type": "close_all"}}

        # "يلا ادخل" — convert this channel's pending orders to market; if none,
        # add exactly one reinforcement (the old implementation accidentally added two).
        if re.search(r"(?:يلا|هيا)\s*(?:ادخل|ادخلو|نفذ|فعل|انزل)(?:\s*(?:الان|دلوقتي|الكل))?\s*$", clean, re.IGNORECASE):
            return {"kind": "management", "cmd": {"type": "execute_pending_market"}}

        # Explicit additional entries.  Direction written in the message has
        # priority over stored context, even when the first trade was blocked.
        # "عقدين" means two new 0.01 entries; otherwise reinforcement = one entry.
        _reinforce_intent = _is_explicit_reinforce_command(clean)
        if _reinforce_intent:
            _reinforce_dir = re.search(r"(?:شراء|بيع|BUY|SELL)", clean, re.IGNORECASE)
            _reinforce_action = None
            if _reinforce_dir:
                _reinforce_action = ("BUY" if re.search(r"شراء|BUY", _reinforce_dir.group(0), re.IGNORECASE)
                                     else "SELL")
            else:
                _reinforce_action = action
            return {"kind": "management", "cmd": {
                "type": "reinforce", "action": _reinforce_action,
                "count": _detect_entry_count(clean)}}

        # Cascade instructions from the legacy Cascade Channel parser.
        m_cascade_close = re.search(
            r"كل\s+(\d+)\s*(?:بيب|pip)[^\d]{0,60}(?:تعزيز|صفقة|صفقه)"
            r"[^\d]{0,60}(?:اغلاق|إغلاق|تقفل|تتقفل)[^\d]{0,20}(\d+)\s*(?:بيب|pip)",
            clean, re.IGNORECASE)
        if m_cascade_close:
            return {"kind": "management", "cmd": {
                "type": "start_cascade", "action": action,
                "pips": int(m_cascade_close.group(1)), "levels": 4,
                "tp_pips": int(m_cascade_close.group(2))}}
        m_cascade = re.search(
            r"(?:التعزيز|تعزيز)\s+كل\s+(\d+)\s*(?:بيب|pip)"
            r"(?:[^\d]{0,20}(\d+)\s*(?:مرات|مستويات|مراحل|صفقات))?",
            clean, re.IGNORECASE)
        if m_cascade:
            return {"kind": "management", "cmd": {
                "type": "start_cascade", "action": action,
                "pips": int(m_cascade.group(1)),
                "levels": int(m_cascade.group(2) or 4), "tp_pips": 35}}

        # "كل نزول 25 بيب 3 مرات" / "كل 25 بيب بيع 3 مستويات".
        m_cascade_dir = re.search(
            r"(?:كل|تعزيز\s+كل|التعزيز\s+كل)\s*"
            r"(?:(صعود|نزول|ارتفاع|انخفاض|شراء|بيع|buy|sell)\s*)?"
            r"(\d+)\s*(?:بيب|pip)"
            r"(?:[^\d]{0,25}(\d+)\s*(?:مرات|مستويات|صفقات|مراحل))?",
            clean, re.IGNORECASE)
        if not m_cascade_dir:
            m_cascade_dir = re.search(
                r"كل\s+(\d+)\s*(?:بيب|pip)\s*(شراء|بيع|buy|sell)"
                r"(?:[^\d]{0,25}(\d+)\s*(?:مرات|مستويات|مراحل))?",
                clean, re.IGNORECASE)
            if m_cascade_dir:
                pips = int(m_cascade_dir.group(1))
                word = m_cascade_dir.group(2)
                levels = int(m_cascade_dir.group(3) or 4)
            else:
                pips = word = levels = None
        else:
            word = m_cascade_dir.group(1)
            pips = int(m_cascade_dir.group(2))
            levels = int(m_cascade_dir.group(3) or 4)
        if pips:
            cascade_action = action
            if word:
                cascade_action = "SELL" if re.search(r"نزول|انخفاض|بيع|sell", word, re.IGNORECASE) else "BUY"
            return {"kind": "management", "cmd": {
                "type": "start_cascade", "action": cascade_action,
                "pips": pips, "levels": levels, "tp_pips": 35}}

        # Compact reverse instruction: "لو ضرب بيع" / "لو ضرب شراء".
        m_if_hit = re.search(r"لو\s+ضرب[^\n]{0,25}(بيع|شراء|buy|sell)", clean, re.IGNORECASE)
        if m_if_hit:
            next_action = "SELL" if re.search(r"بيع|sell", m_if_hit.group(1), re.IGNORECASE) else "BUY"
            return {"kind": "management", "cmd": {"type": "reverse_on_sl", "action": next_action}}

    return None

def find_entry(text):
    # FIX (Channel 34 vip): "Entry Zone" + رقم (نفس السطر أو اللي بعده) أول حاجة —
    # قبل الـ 🔻 emoji اللي بياخد رقم الـ Stop Loss بالغلط كـ entry.
    _ez = re.search(r"(?:Entry\s*Zone|منطقة\s*الدخول|نطاق\s*الدخول|سعر\s*الدخول)[\s\S]{0,15}?(\d{4,5}\.?\d*)",
                    text, re.IGNORECASE)
    if _ez:
        _v = float(_ez.group(1))
        if _v >= 1000: return _v
    # 🔻 = SELL entry | 🔼 = BUY entry (emoji price parsing)
    _em_sell = re.findall(r'[🔻🔽]\s*(\d{4,6}\.?\d*)', text)
    _em_buy  = re.findall(r'[🔼🔺]\s*(\d{4,6}\.?\d*)', text)
    if _em_sell: return min(float(x) for x in _em_sell)
    if _em_buy:  return min(float(x) for x in _em_buy)
    _er = find_entry_range(text)
    if _er: return _er
    # Zone notation: "4478.4448" (period as separator between two 4-digit prices)
    _zone_dot = re.search(r"\b(\d{4,5})\.(\d{4,5})\b", text)
    if _zone_dot:
        p1, p2 = float(_zone_dot.group(1)), float(_zone_dot.group(2))
        if 1000 < p1 < 99999 and 1000 < p2 < 99999:
            return min(p1, p2)
    _mp = re.search(r'\b(sell|buy)\b.*?\bat\s+(\d{3,5}\.?\d*)\s*,\s*(\d{3,5}\.?\d*)', text, re.IGNORECASE)
    if _mp: return min(float(_mp.group(2)), float(_mp.group(3)))
    patterns = [
        r"(?:Entry Price|Entry|ENTRY POINT)[\s\.:]*([\d]+\.?\d*)(?:[\s/]*\d+\.?\d*)?",
        r"(?:BUY|SELL)\s+LIMIT\s*@?\s*(\d+\.?\d*)",
        r"(?:now\s+at|@)\s*(\d{3,5}\.?\d*)",
        # ⚠️ مش يمسك "100PIP" → يشترط مسافة أو نهاية سطر بعد الرقم (مش PIP)
        r"(?:BUY|SELL|buy|sell)\s+(?:GOLD\s+)?(?:now\s+)?(?:at\s+)?(?:scalping\s+)?(\d{3,5}\.?\d*)(?!\s*PIPS?)",
        # V53: "بيع الذهب 4062" / "هنبيع الذهب 4079" / "جدد بيع عقدين 4079"
        r"(?:جدد\s+)?(?:هنبيع|هبيع|هيبيع|نبيع|بيع|هنشتري|هشتري|هيشتري|نشتري|شراء)"
        r"[^\n]{0,45}?(?:الذهب|ذهب|دهب|GOLD|XAUUSD)?[^\n]{0,30}?(\d{4,5}\.?\d*)",
        r"(?:من|from)\s+(\d+\.?\d*)\s*(?:الى|إلى|-|to)",
        # Arabic compact market signal: "شراء الذهب من 4009 استوب 4000 هدف 4070"
        # Capture standalone entry after من/from even when there is no range.
        r"(?:شراء|بيع|BUY|SELL)[^\n]{0,40}?(?:الذهب|الدهب|ذهب|GOLD|XAUUSD)?[^\n]{0,20}?(?:من|from)\s*(\d{3,5}\.?\d*)",
        r"\bat\s+(\d{4,5}\.?\d*)\b",
        r"(?:XAUUSD|GOLD)[\s|]+(\d{3,5}\.?\d*)(?!\s*PIPS?)",
    ]
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            val = float(m.group(1))
            # لو الرقم مختصر (2 رقم) → أكمله بالسعر الحالي
            if val < 100:
                try:
                    import MetaTrader5 as _mt5e
                    _t = _mt5e.symbol_info_tick("XAUUSDm") or _mt5e.symbol_info_tick("XAUUSD")
                    if _t: val = _complete_short_price(val, _t.ask)
                except Exception as _e:
                    log.debug(f"short price completion error: {_e}")
            if val >= 100: return val
    return None

def find_tps(text):
    tp1 = tp2 = tp3 = tp4 = None
    for key, pat in {
        "tp1": r"(?:Take\s*Profit\s*1|TP[¹1]|TP\s*1|الهدف الأول|Target\s*1)[^\n\d]{0,10}?(\d{4,5}\.?\d*)",
        "tp2": r"(?:Take\s*Profit\s*2|TP[²2]|TP\s*2|Target\s*2)[^\n\d]{0,10}?(\d{4,5}\.?\d*)",
        "tp3": r"(?:Take\s*Profit\s*3|TP[³3]|TP\s*3|Target\s*3)[^\n\d]{0,10}?(\d{4,5}\.?\d*)",
        "tp4": r"(?:Take\s*Profit\s*4|TP[⁴4]|TP\s*4|Target\s*4)[^\n\d]{0,10}?(\d{4,5}\.?\d*)",
    }.items():
        m2 = re.search(pat, text, re.IGNORECASE)
        if m2:
            v = float(m2.group(1))
            if v < 1000: continue
            if key == "tp1": tp1 = v
            elif key == "tp2": tp2 = v
            elif key == "tp3": tp3 = v
            elif key == "tp4": tp4 = v
    # ── TP lines + continuation prices ──────────────────────────────────
    # Supports compact labels (Tp4009) and layouts such as:
    #   TP 3994
    #   3989
    #   3980
    #   OPEN
    tp_lines = []
    _tp_section = False
    for raw_line in text.split('\n'):
        line = raw_line.strip()
        if not line:
            continue
        # Some channels put the TP heading on its own line, then list bare
        # prices below it.  The old parser activated continuation mode only
        # when a price shared the TP line, so every target in this format was
        # lost (live EXAMPLE-CHANNEL example: ``Tp\n4162\n4170\n4175``).
        if re.fullmatch(
                r'(?:TP(?:[¹²³⁴]|[1-4])?|TAKE\s*PROFIT(?:\s*[1-4])?|'
                r'TARGET(?:\s*[1-4])?|(?:الهدف|هدف)(?:\s*[1-4])?)'
                r'\s*[:=\-–—]?', line, re.IGNORECASE):
            _tp_section = True
            continue
        m_tp_line = re.search(
            r'(?:^|\s)(?:TP(?:[¹²³⁴]|[1-4](?=\s*[:=\-–—]))?|TAKE\s*PROFIT(?:\s*[1-4](?=\s*[:=\-–—]))?|TARGET(?:\s*[1-4](?=\s*[:=\-–—]))?)'
            r'\s*[:=\-–—]?\s*(\d{3,5}(?:\.\d+)?)',
            line, re.IGNORECASE)
        if m_tp_line:
            value = float(m_tp_line.group(1))
            if value >= 1000 and value not in tp_lines:
                tp_lines.append(value)
            _tp_section = True
            continue
        if _tp_section:
            m_bare = re.fullmatch(r'(\d{3,5}(?:\.\d+)?)', line)
            if m_bare:
                value = float(m_bare.group(1))
                if value >= 1000 and value not in tp_lines:
                    tp_lines.append(value)
                continue
            # OPEN means no fixed final target; it does not terminate the numeric
            # targets already listed above it.
            if re.fullmatch(r'(?:OPEN|مفتوح|هدف\s*مفتوح)', line, re.IGNORECASE):
                continue
            _tp_section = False
    if tp_lines:
        if not tp1 and len(tp_lines) > 0: tp1 = tp_lines[0]
        if not tp2 and len(tp_lines) > 1: tp2 = tp_lines[1]
        if not tp3 and len(tp_lines) > 2: tp3 = tp_lines[2]
        if not tp4 and len(tp_lines) > 3: tp4 = tp_lines[3]
    # ── fallback: multi TP lines ──────────────────────────────────────────
    if not tp1:
        multi = re.findall(r"(?:^|\n)[^\n]*?TP[¹²³⁴]?\s*[:\.\s]\s*(\d{3,5}\.?\d*)", text, re.MULTILINE)
        if multi:
            if not tp1 and len(multi) > 0: tp1 = float(multi[0])
            if not tp2 and len(multi) > 1: tp2 = float(multi[1])
            if not tp3 and len(multi) > 2: tp3 = float(multi[2])
            if not tp4 and len(multi) > 3: tp4 = float(multi[3])
    # ── "جني الربح" المتكررة (Channel 50: كل سطر هدف) ────────────────────
    if not tp1:
        _gani = []
        for line in text.split('\n'):
            if re.search(r"جني\s*(?:ال)?ربح|جني\s*الأرباح|اجني", line):
                nums = re.findall(r'\b(\d{4,5}\.?\d*)\b', line)
                if nums: _gani.append(float(nums[0]))
        if _gani:
            if len(_gani) > 0: tp1 = _gani[0]
            if len(_gani) > 1: tp2 = _gani[1]
            if len(_gani) > 2: tp3 = _gani[2]
            if len(_gani) > 3: tp4 = _gani[3]
    # ── هدف عربي مفرد في نفس السطر ─────────────────────────────────────
    # مثال: "شراء الذهب من 4009 استوب 4000 هدف 4070"
    if not tp1:
        _single_goal = re.search(
            r"(?:الهدف|هدف|تارجت|target)\s*[:=\-]?\s*(\d{3,5}\.?\d*)",
            text, re.IGNORECASE)
        if _single_goal:
            _gv = float(_single_goal.group(1))
            if _gv >= 1000:
                tp1 = _gv

    # ── الأهداف بالعربي (الاهداف / أهداف) بدون كلمة TP ──────────────────
    if not tp1:
        lines = text.split("\n"); goal_section = False; goals = []
        for line in lines:
            if re.search(r"اهداف|الأهداف|الاهداف|أهداف|target", line, re.IGNORECASE):
                goal_section = True; continue
            # توقف عند الاستوب
            if goal_section and re.search(r"استوب|الاستوب|ستوب|stop|sl\b", line, re.IGNORECASE):
                break
            if goal_section:
                ns = re.findall(r"\b(\d{3,5}\.?\d*)\b", line)
                if ns: goals.append(float(ns[0]))
        if goals:
            if len(goals) > 0: tp1 = goals[0]
            if len(goals) > 1: tp2 = goals[1]
            if len(goals) > 2: tp3 = goals[2]
    # Legacy SupremeFX format: each target is prefixed only by 💰/🎯.
    if not tp1:
        _emoji_targets = re.findall(r"(?:💰|🎯)\s*(\d{4,6}(?:\.\d+)?)", text)
        if _emoji_targets:
            _ev = [float(x) for x in _emoji_targets[:4]]
            if len(_ev) > 0: tp1 = _ev[0]
            if len(_ev) > 1: tp2 = _ev[1]
            if len(_ev) > 2: tp3 = _ev[2]
            if len(_ev) > 3: tp4 = _ev[3]
    return {"tp1": tp1, "tp2": tp2, "tp3": tp3, "tp4": tp4}

def parse_pip_tps(text, entry, action, gold_sym):
    if not entry or not action: return None, None, None, None
    pip_tps = [int(p) for p in re.findall(r'(\d+)\s*[Pp][Ii][Pp][Ss]?\b', text) if 10 <= int(p) <= 500]
    if not pip_tps: return None, None, None, None
    is_buy = action == "BUY"
    try:
        info = mt5.symbol_info(gold_sym)
        pt = info.point if info else 0.01
        if pt > 0.05: pt = 0.01   # safety guard
        pip_val = pt * 100         # 1 pip = 100 points للذهب (XAU pip = $1.00)
        if pip_val < 0.5 or pip_val > 5.0:
            pip_val = 1.0
    except Exception as _e:
        log.debug(f"pip_val fallback: {_e}")
        pip_val = 1.0
    def _tp(pips):
        val = round(entry + pips*pip_val if is_buy else entry - pips*pip_val, 2)
        if is_buy and val <= entry: return None
        if not is_buy and val >= entry: return None
        return val
    tp1 = _tp(pip_tps[0]) if len(pip_tps) > 0 else None
    tp2 = _tp(pip_tps[1]) if len(pip_tps) > 1 else None
    tp3 = _tp(pip_tps[2]) if len(pip_tps) > 2 else None
    tp4 = _tp(pip_tps[3]) if len(pip_tps) > 3 else None
    return tp1, tp2, tp3, tp4


def fix_sl_direction(action: str, entry: float, sl: float | None) -> float | None:
    """
    لو القناة عكست الـ SL → نصلحه تلقائياً بنفس المسافة
    BUY  @ 4495 + SL 4510 (غلط) → SL 4480 ✅
    SELL @ 4509 + SL 4495 (غلط) → SL 4523 ✅
    """
    if not sl or not entry: return sl
    # FIX 15ب: حارس — لو الـ SL أبعد من 10% من الدخول فده typo مش عكس اتجاه
    # (شوهد: "Sl 96.9" @ 4194 → مرآة 8291!). نشيله ونسيب Auto SL يتصرف.
    if abs(sl - entry) > entry * 0.10:
        log.warning(f"⚠️ SL={sl} بعيد بشكل غير منطقي عن الدخول {entry} ← إسقاطه (Auto SL)")
        return None
    if action == "BUY" and sl > entry:
        dist = sl - entry
        corrected = round(entry - dist, 2)
        # FIX (Edit-Poll Channel): لو المسافة المعكوسة كبيرة جداً للسكالب (>$40
        # للذهب) → السلوب أصلاً غلط، نسيب Auto SL بدل مرآة بعيدة ($95)
        if dist > 40 and entry > 1000:
            log.warning(f"⚠️ SL={sl} معكوس لكن مسافته ${dist:.0f} كبيرة للسكالب ← Auto SL")
            return None
        log.info(f"🔧 SL direction fix (BUY): {sl} → {corrected} (dist={dist:.2f})")
        return corrected
    if action == "SELL" and sl < entry:
        dist = entry - sl
        corrected = round(entry + dist, 2)
        if dist > 40 and entry > 1000:
            log.warning(f"⚠️ SL={sl} معكوس لكن مسافته ${dist:.0f} كبيرة للسكالب ← Auto SL")
            return None
        log.info(f"🔧 SL direction fix (SELL): {sl} → {corrected} (dist={dist:.2f})")
        return corrected
    return sl



def parse(text, gold_sym):
    text = _normalize_trade_command_typos(text)
    _explicit_command_action = _line_trade_command_action(text, allow_details=True)
    if _has_conflicting_trade_directions(text):
        log.info("⏭️ Entry parser rejected two-sided analysis without a leading command")
        return None
    # ── Guard: رسائل نتائج الـ PIP (مش إشارات حقيقية) ──────────────────
    # مثال: "GOLD BUY 100PIP✅ / GOLD BUY 170PIP✅" → ليست إشارة دخول
    _pip_result_pattern = re.search(
        r'(?:GOLD|XAUUSD)\s+(?:BUY|SELL)\s+\d+\s*PIPS?\s*[✅❌✓]',
        text, re.IGNORECASE)
    if _pip_result_pattern:
        return None
    # لو كل الأرقام في النص أقل من 500 وبعدها PIP → مش إشارة حقيقية
    _all_nums = re.findall(r'\b(\d+)\s*PIPS?\b', text, re.IGNORECASE)
    _real_prices = re.findall(r'\b(\d{4,5})\b', text)
    if _all_nums and not _real_prices:
        return None
    smap = {"GOLD":gold_sym,"الذهب":gold_sym,"الدهب":gold_sym,"ذهب":gold_sym,"XAUUSD":gold_sym,
            "XAUUSD (GOLD)":gold_sym,"BTC":"BTCUSD","BITCOIN":"BTCUSD","BTC/USD":"BTCUSD",
            "BTCUSDT":"BTCUSD","بيتكوين":"BTCUSD","بتكوين":"BTCUSD"}
    up = text.upper()
    symbol = None
    _sell_emojis = ["🔽","⬇️","🟥","↘️"]; _buy_emojis = ["🔼","⬆️","🟩","↗️","🔺"]
    _ecnt_sell = sum(text.count(e) for e in _sell_emojis)
    _ecnt_buy  = sum(text.count(e) for e in _buy_emojis)
    _has_action = any(w in up for w in ["BUY","SELL","شراء","بيع"])
    _has_symbol = bool(re.search(r"\b(XAUUSD|GOLD|الذهب|BTC|BTCUSD|XAU)\b", text, re.IGNORECASE))
    _mgmt_kws = ["اغلق","اقفل","إغلاق","إقفال","خروج","close","exit","تأمين","breakeven"]
    _is_mgmt = any(kw in text.lower() for kw in _mgmt_kws)
    if not _has_action and not _is_mgmt and _has_symbol:
        if _ecnt_sell > _ecnt_buy and _ecnt_sell >= 2: text = "SELL GOLD NOW " + text; up = text.upper()
        elif _ecnt_buy > _ecnt_sell and _ecnt_buy >= 2: text = "BUY GOLD NOW " + text; up = text.upper()
    m = re.search(r"\b(XAUUSD\.gc|XAUUSD\.m|XAUUSDm|XAUUSD|GOLD|GBPUSD|EURUSD|USDJPY|GBPJPY|AUDUSD|USDCAD|USDCHF|NZDUSD|EURJPY|BTCUSD|XAGUSD|[A-Z]{6})\b", up)
    if m:
        candidate = smap.get(m.group(0), m.group(0))
        if candidate in VALID_SYMBOLS or "XAU" in candidate: symbol = candidate
        elif candidate in SYMBOL_ALIASES and SYMBOL_ALIASES[candidate]:
            symbol = SYMBOL_ALIASES[candidate]
    if not symbol:
        for k in sorted(smap, key=len, reverse=True):
            if k.upper() in up or k in text: symbol = smap[k]; break
    if not symbol:
        _ar_kws = ["شراء","بيع","دخول","خد شراء","خد بيع"]
        has_action = any(kw in up for kw in ["BUY","SELL","LIMIT"]) or any(kw in text for kw in _ar_kws)
        has_price  = bool(re.search(r"\b\d{4,5}\.?\d*\b", text))
        has_now    = bool(re.search(r"\b(BUY|SELL)\s+(NOW|GOLD|XAUUSD)\b", text, re.IGNORECASE))
        if has_action and (has_price or has_now or any(kw in text for kw in _ar_kws)):
            symbol = gold_sym
        else:
            return None
    if symbol not in VALID_SYMBOLS and "XAU" not in symbol: return None
    # GOLD_ONLY: تجاهل أي symbol مش XAU
    if GOLD_ONLY:
        # لو النص فيه symbol صريح غير XAU → reject
        _non_gold = re.search(
            r"\b(EURUSD|GBPUSD|USDJPY|GBPJPY|EURCAD|CHFJPY|AUDUSD|EURJPY"
            r"|USDCAD|USDCHF|NZDUSD|BTCUSD|ETHUSD|XAGUSD|US30|NAS100)\b",
            text, re.IGNORECASE)
        if _non_gold and "XAU" not in text.upper() and "GOLD" not in text.upper():
            return None
        if "XAU" not in symbol and "GOLD" not in symbol.upper() and symbol != gold_sym:
            return None
    cond_buy = re.search(
        r"(?:لو السعر وصل|لو وصل|لما يوصل|IF THE PRICE REACHES|PRICE REACHES|WHEN PRICE REACHES)"
        r"[\s\S]{0,30}?(\d{3,5}\.?\d*)[\s\S]{0,20}?(?:خد شراء|خذ شراء|ادخل شراء|شراء برضو|شراء|BUY)",
        text, re.IGNORECASE)
    if cond_buy:
        return {"symbol":symbol,"action":"BUY","order_type":"LIMIT","entry":float(cond_buy.group(1)),
                "sl":None,"tp1":None,"tp2":None,"tp3":None,"tp4":None}
    cond_sell = re.search(
        r"(?:لو السعر وصل|لو وصل|لما يوصل|IF THE PRICE REACHES|PRICE REACHES|WHEN PRICE REACHES)"
        r"[\s\S]{0,30}?(\d{3,5}\.?\d*)[\s\S]{0,20}?(?:خد بيع|خذ بيع|ادخل بيع|بيع برضو|بيع|SELL)",
        text, re.IGNORECASE)
    if cond_sell:
        return {"symbol":symbol,"action":"SELL","order_type":"LIMIT","entry":float(cond_sell.group(1)),
                "sl":None,"tp1":None,"tp2":None,"tp3":None,"tp4":None}
    order_type = "MARKET"; action = _explicit_command_action
    if action and re.search(
            rf"(?im)^\s*(?:(?:XAUUSD(?:M|\.M|\.VNW|\.GC)?|XAU|GOLD)\s+)?"
            rf"{action}\s+(?:(?:XAUUSD(?:M|\.M|\.VNW|\.GC)?|XAU|GOLD)\s+)?LIMIT\b",
            text):
        order_type = "LIMIT"
    if not action:
        for kw in sorted(BUY_LIMIT_KEYWORDS, key=len, reverse=True):
            if kw.upper() in up or kw in text: action = "BUY"; order_type = "LIMIT"; break
    if not action:
        for kw in sorted(SELL_LIMIT_KEYWORDS, key=len, reverse=True):
            if kw.upper() in up or kw in text: action = "SELL"; order_type = "LIMIT"; break
    if action and order_type == "LIMIT":
        _limit_words = ["معلق","نعلق","طلب","عرض","LIMIT"]
        if not any(kw in text or kw in up for kw in _limit_words): order_type = "MARKET"

    # ── Context-Aware Action Detection ─────────────────────────────────────
    # الكلمات القصيرة (بيع/شراء/BUY/SELL) لازم تكون في سياق تداول حقيقي:
    # 1️⃣ محاطة بسعر (رقم 4 أرقام) في نفس السطر أو السطر التالي/السابق
    # 2️⃣ مسبوقة بـ GOLD/XAU/ذهب في نفس الجملة
    # 3️⃣ مش مسبوقة بنفي: لا/لن/ما/مش/مو/not/no/don't
    # ❌ "لا نبيع الأوهام" / "لن نشتري وهم" / "we don't sell"
    # ✅ "بيع الذهب 4477" / "SELL @ 4480" / "خد شراء من 4470"

    def _has_price_context(kw_pos, window=120):
        """هل في سعر ذهب (4000-5500) في نطاق window حرف من موضع الكلمة؟"""
        nearby = text[max(0, kw_pos-window):kw_pos+window]
        prices = re.findall(r'\b(4[0-9]{3}|5[0-5][0-9]{2})\.?\d*\b', nearby)
        return len(prices) > 0

    def _has_negation(kw_pos, text, window=25):
        """هل في نفي قبل الكلمة في نطاق window حرف؟"""
        before = text[max(0, kw_pos-window):kw_pos]
        neg_words = ['لا ', 'لن ', 'ما ', 'مش ', 'مو ', 'لم ', 'ليس ', 'مب ',
                     "don't", "doesn't", "not ", "no ", "never ", "won't "]
        return any(n in before.lower() for n in neg_words)

    def _has_gold_context(kw_pos, text, window=60):
        """هل في إشارة للذهب قريبة من الكلمة؟"""
        nearby = text[max(0, kw_pos-window):kw_pos+window]
        return bool(re.search(r'\b(gold|xau|ذهب|دهب|الذهب)\b', nearby, re.IGNORECASE))

    # الكلمات الضعيفة — تحتاج فحص context
    WEAK_BUY  = {"BUY","LONG","شراء","شرا","شِرا","شتري","اشتري","اشترى","نشتري","نشترى","هنشتري","هشتري","هيشتري","ادخلها"}
    WEAK_SELL = {"SELL","SHORT","بيع","نبيع","هنبيع","هبيع","هيبيع"}

    if not action:
        # فحص الكلمات القوية أولاً
        # للكلمات الإنجليزية: بدون negation check (BUY NOW / SELL GOLD لا تظهر في إعلانات)
        # للكلمات العربية: نفحص النفي (لا شراء الآن / لن نبيع)
        _AR_STRONG_BUY  = {"شراء الان","شراء الآن","شراء الأن","خد شراء","خذ شراء",
                           "ادخل شراء","دخول شراء","دخول شرا","شراء من منطقة","شتري الذهب",
                           "هنشتري الذهب","هشتري الذهب","هيشتري الذهب"}
        _EN_STRONG_BUY  = {"TYPE: BUY","GOLDBUY","BUY NOW","BUY GOLD NOW","GOLD BUY NOW",
                           "GOLD BUY","BUY XAU","XAU BUY","BUY XAUUSD","BUY NOW AT",
                           "GOLD BUY NOW SCALPING"}
        _AR_STRONG_SELL = {"بيع الان","بيع الآن","بيع الأن","خد بيع","خذ بيع","ادخل بيع",
                           "دخول بيع","دخول بيع الان","دخول بيع الآن","بيع من منطقة",
                           "ابيع","نبيع الذهب","هنبيع الذهب","هبيع الذهب","هيبيع الذهب",
                           "جدد بيع","نقفل شراء","اغلق شراء"}
        _EN_STRONG_SELL = {"TYPE: SELL","GOLDSELL","SELL NOW","SELL GOLD NOW","GOLD SELL NOW",
                           "GOLD SELL","SELL XAU","XAU SELL","SELL XAUUSD"}

        def _neg_check(kw, txt):
            """wrapper يستخدم _has_negation الموجودة بالأعلى"""
            m = re.search(re.escape(kw), txt, re.IGNORECASE)
            if not m: return False
            return _has_negation(m.start(), txt)

        for kw in sorted(_EN_STRONG_BUY, key=len, reverse=True):
            if kw.upper() in up: action = "BUY"; break
        if not action:
            for kw in sorted(_AR_STRONG_BUY, key=len, reverse=True):
                if kw in text and not _neg_check(kw, text): action = "BUY"; break
        if not action:
            for kw in sorted(_EN_STRONG_SELL, key=len, reverse=True):
                if kw.upper() in up: action = "SELL"; break
        if not action:
            for kw in sorted(_AR_STRONG_SELL, key=len, reverse=True):
                if kw in text and not _neg_check(kw, text): action = "SELL"; break

    if not action:
        # فحص الكلمات الضعيفة مع context
        for kw in sorted(WEAK_BUY, key=len, reverse=True):
            _m = re.search(r'\b' + re.escape(kw) + r'\b', text, re.IGNORECASE)
            if _m:
                _pos = _m.start()
                if _has_negation(_pos, text):
                    continue  # "لا شراء" / "لن نشتري" → تجاهل
                # يكفي وجود سعر أو سياق ذهب
                if _has_price_context(_pos) or _has_gold_context(_pos, text):
                    action = "BUY"; break
        if not action:
            for kw in sorted(WEAK_SELL, key=len, reverse=True):
                _m = re.search(r'\b' + re.escape(kw) + r'\b', text, re.IGNORECASE)
                if _m:
                    _pos = _m.start()
                    if _has_negation(_pos, text):
                        continue  # "لا بيع" / "لن نبيع" → تجاهل
                    if _has_price_context(_pos) or _has_gold_context(_pos, text):
                        action = "SELL"; break

    if not action:
        if "GOLDBUY" in up: action = "BUY"
        elif "GOLDSELL" in up: action = "SELL"
    if not action: return None
    sl = find_sl(text); entry = find_entry(text)
    if order_type == "LIMIT" and not entry:
        entry = _extract_leading_limit_entry(text, action)
    # ── FIX 15 (شوهد في الإنتاج 12/6): اختصار السعر — "Sl 96.9" والدخول 4194
    # يعني 4196.9. من غير الإكمال كان بيتعكس بالمرآة لـ8291 ويتشال ويتحط
    # Auto SL $15 بدل ستوب القناة $2.9 (صفقة EXAMPLE-CHANNEL خسرت -$15.73 بسببها)
    def _complete_short(v, ref):
        if v is None or v >= 1000 or not ref or ref < 1000: return v
        # حارس: لو الرقم ده ظاهر في النص متبوع بـ"نقطة/pips" فهو عدد نقاط مش
        # سعر مختصر — نسقطه ويتولاه Auto SL ("SL 30 pips" مش سعر 4130!)
        _vs = f"{v:g}"
        if re.search(rf'{re.escape(_vs)}\s*(?:نقطه|نقطة|نقاط|نقط|pips?|points?|بيب)', text, re.IGNORECASE):
            return None
        _frac = v - int(v)
        _done = _complete_short_price(int(v), ref)
        return _done + _frac
    _ref0 = entry
    if not _ref0:   # FIX: ماكانش lazy — الـ lambda default كانت بتنده tick دايماً
        try:
            _t0 = mt5.symbol_info_tick(gold_sym)
            _ref0 = _t0.bid if _t0 else None
        except Exception:
            _ref0 = None
    if _ref0:
        sl = _complete_short(sl, _ref0)
    # ── Standalone SL: رقم منفرد على سطر بعد entry zone ─────────────────
    # "Buy Gold now 4496/4490\n4480\ntp 4510" → 4480 = SL
    if not sl and entry and action:
        _lines = text.split('\n')
        _zone_found = False
        for _li, _l in enumerate(_lines):
            _ls = _l.strip()
            # سطر الـ entry zone
            if re.search(r'\d{4,5}[/\-]\d{4,5}', _ls): _zone_found = True; continue
            if _zone_found:
                _sm = re.match(r'^(\d{4,5}\.?\d*)$', _ls)
                if _sm:
                    _sv = float(_sm.group(1))
                    # تأكد إن الـ SL في الاتجاه الصح
                    if action == "BUY"  and _sv < entry: sl = _sv; break
                    if action == "SELL" and _sv > entry: sl = _sv; break
                elif _ls: _zone_found = False  # نص تاني → انتهت منطقة الـ SL
    _tps = find_tps(text)
    tp1,tp2,tp3,tp4 = _tps["tp1"],_tps["tp2"],_tps["tp3"],_tps["tp4"]
    m2 = re.search(r"TP[\s\-]*?(\d+)\s*PIPS?", text, re.IGNORECASE)
    if m2 and not tp1: tp1 = pips_to_price(symbol, int(m2.group(1)), action, base_price=entry)
    # ── Pip TPs: يشتغل دايماً لملء tp2/tp3/tp4 حتى لو tp1 موجود ─────────
    if entry and action:
        _pt1, _pt2, _pt3, _pt4 = parse_pip_tps(text, entry, action, gold_sym)
        if _pt1 and not tp1: tp1 = _pt1
        if _pt2 and not tp2: tp2 = _pt2   # يملأ الناقص بس
        if _pt3 and not tp3: tp3 = _pt3
        if _pt4 and not tp4: tp4 = _pt4
    # ── TP Validation: اتجاه صح + تصحيح typo (3518 → 4518) ──────────────
    if entry and action:
        sl = fix_sl_direction(action, entry, sl)   # ← تصحيح SL الغلط
        # FIX (Cascade Channel 15/6): عُدّ الأهداف الأصلية والمتناقضة قبل تصفيتها —
        # BUY بكل الأهداف تحت الدخول (أو SELL بالعكس) = إشارة مقلوبة/screenshot
        # نتيجة → نرفضها بدل دخول أعمى بستوب مقصوص. (الحارس في validate كان
        # متأخر: parse بيصفّي الأهداف لـ None الأول فالعدّ بيطلع صفر هناك)
        _orig_tps = [t for t in (tp1,tp2,tp3,tp4) if t is not None]
        _wrong_tps = [t for t in _orig_tps
                      if (action=="BUY" and t <= entry) or (action=="SELL" and t >= entry)]
        # Correct a dropped thousands digit only when +1000 is dramatically
        # closer to the entry.  A genuine target such as SELL 4001 → TP 3994
        # must never be rewritten to 4994.
        def _fix_thousand_typo(tp):
            if tp is None:
                return None
            if 3000 <= tp < 4000 and entry >= 4000:
                candidate = tp + 1000
                if abs(candidate - entry) + 100 < abs(tp - entry):
                    return candidate
            return tp
        _wrong_real = [t for t in _wrong_tps if _fix_thousand_typo(t) == t]
        if len(_orig_tps) >= 2 and len(_wrong_real) == len(_orig_tps):
            log.warning(f"🚫 إشارة متناقضة: {action} وكل الـ{len(_orig_tps)} أهداف في "
                        f"الجهة الغلط (entry={entry}) ← رفض (screenshot/نتيجة/typo اتجاه)")
            return None
        def _fix_tp(tp):
            if tp is None: return None
            tp = _fix_thousand_typo(tp)
            if action == "BUY"  and tp <= entry: return None
            if action == "SELL" and tp >= entry: return None
            return tp
        tp1 = _fix_tp(tp1)
        tp2 = _fix_tp(tp2)
        tp3 = _fix_tp(tp3)
        tp4 = _fix_tp(tp4)
    # ── Continuation TPs: أرقام منفصلة بعد السطر الأول للـ TP ─────────────
    if entry and action and tp1 and (not tp2 or not tp3):
        _is_buy_c = action == "BUY"
        _in_tp = False
        for _line in text.split('\n'):
            _l = _line.strip()
            if not _l: continue
            if re.match(r'^(?:TP|Tp)\d?\s*[:=\-]?\s*\d', _l): _in_tp = True; continue
            if _in_tp:
                _m = re.match(r'^(\d{4,5}\.?\d*)$', _l)
                if _m:
                    _v = float(_m.group(1))
                    if _is_buy_c and _v > entry:
                        if not tp2: tp2 = _v
                        elif not tp3: tp3 = _v
                        elif not tp4: tp4 = _v
                    elif not _is_buy_c and _v < entry:
                        if not tp2: tp2 = _v
                        elif not tp3: tp3 = _v
                        elif not tp4: tp4 = _v
                elif not re.match(r'^\d{4,5}', _l) and _l not in ('', 'Open', 'open', 'OPEN'):
                    _in_tp = False
    return {"symbol":symbol,"action":action,"order_type":order_type,
            "entry":entry,"sl":sl,"tp1":tp1,"tp2":tp2,"tp3":tp3,"tp4":tp4,
            "_explicit_entry_intent": bool(_explicit_command_action)}


def generic_fallback_parse(text: str, gold_sym: str) -> dict | None:
    """
    آخر خط دفاع — لما Regex و Claude فشلوا
    محافظ جداً: BUY/SELL + سعر واضح + SL أو TP
    """
    up = text.upper()
    if   "BUY"  in up or "شراء" in text or "شرا" in text: action = "BUY"
    elif "SELL" in up or "بيع"  in text:                   action = "SELL"
    else: return None
    prices = [float(p) for p in re.findall(r'\b(4\d{3}\.?\d*)\b', text)
              if 4000 <= float(p) <= 5500]
    if not prices: return None

    # استخرج الـ TP و SL أولاً لاستبعادها من الـ entry
    _tp_data = find_tps(text)
    _sl_val  = find_sl(text)
    _tp_vals = {v for v in [_tp_data.get(f"tp{i}") for i in range(1,5)] if v}
    _sl_vals = {_sl_val} if _sl_val else set()
    _excluded = _tp_vals | _sl_vals

    # entry: نجرب find_entry() المخصص أولاً (أدق)، وإلا أول سعر بعد استبعاد TP/SL
    # الإشارات بتبدأ بالـ entry → أول سعر أدق من min/max (يمنع خلط entry/TP)
    _entry_prices = [p for p in prices if p not in _excluded]
    if not _entry_prices: _entry_prices = prices

    _fe = find_entry(text)
    if _fe and 4000 <= _fe <= 5500:
        entry = _fe
    else:
        entry = _entry_prices[0]

    has_sl = bool(re.search(r'\b(SL|sl|Stop|ستوب|وقف)\b', text, re.IGNORECASE))
    has_tp = bool(re.search(r'\b(TP|tp|Target|هدف)\b', text, re.IGNORECASE))
    if not has_sl and not has_tp: return None
    sl = _sl_val
    _t = _tp_data
    tp1, tp2, tp3, tp4 = _t.get("tp1"), _t.get("tp2"), _t.get("tp3"), _t.get("tp4")
    if sl: sl = fix_sl_direction(action, entry, sl)
    if sl:
        if action == "BUY"  and sl >= entry: sl = None
        if action == "SELL" and sl <= entry: sl = None
    log.info(f"🔄 Generic Fallback: {action} @ {entry} SL:{sl} TP:{tp1}")
    return {"symbol": gold_sym, "action": action, "order_type": "MARKET",
            "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2, "tp3": tp3, "tp4": tp4}


async def _read_signal_from_image(event, ch_name: str) -> str | None:
    """
    Vision API: يقرأ إشارة BUY/SELL من صورة بدون caption
    يرجع: "BUY GOLD NOW" أو "SELL GOLD NOW" أو نص إشارة كامل بسعر/SL/TP
    """
    if not ANTHROPIC_API_KEY:
        return None
    try:
        import base64, urllib.request, json
        # تحميل الصورة من Telegram
        _photo_bytes = await event.download_media(bytes)
        if not _photo_bytes or len(_photo_bytes) < 100:
            return None

        # ضغط الصورة لو كبيرة (> 1MB)
        if len(_photo_bytes) > 1_000_000:
            try:
                from PIL import Image as _PIL; import io as _io
                _img = _PIL.open(_io.BytesIO(_photo_bytes))
                _img.thumbnail((800, 800))
                _buf = _io.BytesIO()
                _img.save(_buf, format='JPEG', quality=70)
                _photo_bytes = _buf.getvalue()
            except Exception:
                pass

        _b64 = base64.b64encode(_photo_bytes).decode()

        # Vision API call — يستخرج الإشارة الكاملة
        _body = json.dumps({
            "model": "claude-haiku-4-5-20251001",
            "max_tokens": 80,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64",
                     "media_type": "image/jpeg", "data": _b64}},
                    {"type": "text", "text":
                     "You are reading an image from a Telegram gold/forex channel. Decide if it "
                     "is a LIVE NEW signal written AS TEXT that followers should enter now.\n\n"
                     "Reply NONE (do NOT extract numbers) if the image is ANY of these:\n"
                     "- A CHART or graph: candlesticks, lines, arrows, trend lines, drawn levels, "
                     "support/resistance, price axis numbers, or any technical drawing. "
                     "Numbers on a chart axis or pointed at by an arrow are NOT a signal.\n"
                     "- A trading platform/terminal screenshot (MT4/MT5 order list, broker app, "
                     "position cards, P/L columns, open/closed trades)\n"
                     "- A profit/result/celebration, advertisement, or past/recap signal\n"
                     "- A BUY whose TPs are all below entry, or a SELL whose TPs are all above\n\n"
                     "ONLY treat as a signal if the image shows EXPLICIT WRITTEN TEXT with the "
                     "words like Buy/Sell AND an entry AND Stop/SL AND Target/TP — a typed "
                     "instruction, not a drawing. The labels must be written next to the numbers.\n\n"
                     "If (and only if) it is such written text, reply EXACTLY:\n"
                     "ACTION ENTRY SL TP1 TP2 TP3\n"
                     "Example: BUY 4424 SL4405 TP4435 TP4445 TP4455\n"
                     "Example: SELL 4450 SL4460 TP4440\n\n"
                     "If you are not 100% sure every number has a written label (Entry/SL/TP) "
                     "next to it, reply NONE. When in doubt, reply NONE. "
                     "Reply with NONE or the exact format. Nothing else."}
                ]
            }]
        }).encode()

        _req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=_body,
            headers={"Content-Type": "application/json",
                     "x-api-key": ANTHROPIC_API_KEY,
                     "anthropic-version": "2023-06-01"})
        with urllib.request.urlopen(_req, timeout=8) as _resp:
            _data = json.loads(_resp.read())
            _answer = _data["content"][0]["text"].strip().upper()

        if not _answer or "NONE" in _answer:
            return None

        # ── Parse الـ response ──────────────────────────────────────────────
        import re as _re
        _ans = _answer.strip()

        # لو BUY/SELL فقط بدون أرقام
        if _ans in ("BUY", "BUY NOW", "BUY GOLD NOW"):
            return "BUY GOLD NOW"
        if _ans in ("SELL", "SELL NOW", "SELL GOLD NOW"):
            return "SELL GOLD NOW"

        # لو فيه أرقام → نبني نص إشارة كامل
        _action = "BUY" if _ans.startswith("BUY") else "SELL" if _ans.startswith("SELL") else None
        if not _action:
            return None

        # استخرج الأرقام
        _nums = _re.findall(r'\d{4,5}(?:\.\d+)?', _ans)
        if not _nums:
            return f"{_action} GOLD NOW"

        _entry = _nums[0] if _nums else None
        _sl    = None
        _tps   = []

        _sl_m = _re.search(r'SL\s*(\d{4,5}(?:\.\d+)?)', _ans)
        if _sl_m:
            _sl = _sl_m.group(1)
        _tp_ms = _re.findall(r'TP\s*(\d{4,5}(?:\.\d+)?)', _ans)
        if _tp_ms:
            _tps = _tp_ms

        # ── خط الدفاع المنطقي بعد Vision (وازن الأرقام) ──────────────────
        # حتى لو Vision غلط وقرأ أرقام من chart/أسهم/محاور، نتأكد إنها متماسكة
        # كإشارة حقيقية. لو مش متماسكة → نتجاهل الأرقام ونرجّع NONE.
        try:
            _gs_v = get_gold_symbol()
            _tk_v = mt5.symbol_info_tick(_gs_v) if _gs_v else None
            _cur_v = (_tk_v.bid if _tk_v else 0) or 0
            _ent_v = float(_entry) if _entry else 0
            if _cur_v > 0 and _ent_v > 0:
                # (1) الدخول لازم قريب من السعر الحالي (±3% للذهب)
                if abs(_ent_v - _cur_v) / _cur_v > 0.03:
                    log.info(f"👁️ Vision [{ch_name}]: entry {_ent_v} بعيد عن السوق "
                             f"{_cur_v:.0f} (>3%) ← تجاهل (chart مش إشارة)")
                    return None
                # (2) الـ SL لو موجود: مسافة معقولة (مش $140 زي chart axis) + اتجاه صح
                if _sl:
                    _sl_v = float(_sl)
                    _sl_dist = abs(_ent_v - _sl_v)
                    if _sl_dist > _ent_v * 0.015 or _sl_dist < 0.3:
                        log.info(f"👁️ Vision [{ch_name}]: SL {_sl_v} مسافته غير منطقية "
                                 f"من {_ent_v} ({_sl_dist:.1f}) ← تجاهل SL (نسيب Auto)")
                        _sl = None
                    else:
                        _sl_wrong = (_action=="BUY" and _sl_v >= _ent_v) or \
                                    (_action=="SELL" and _sl_v <= _ent_v)
                        if _sl_wrong:
                            log.info(f"👁️ Vision [{ch_name}]: SL في الجهة الغلط ← تجاهل SL")
                            _sl = None
                # (3) الأهداف المتناقضة (كلها في الجهة الغلط) → الإشارة مشكوكة
                if _tps:
                    _tps_f = [float(t) for t in _tps]
                    _wrong = [t for t in _tps_f
                              if (_action=="BUY" and t <= _ent_v) or
                                 (_action=="SELL" and t >= _ent_v)]
                    if len(_tps_f) >= 2 and len(_wrong) == len(_tps_f):
                        log.info(f"👁️ Vision [{ch_name}]: كل الأهداف في الجهة الغلط "
                                 f"← رفض (chart/نتيجة)")
                        return None
                    # شيل الأهداف الغلط فقط لو البعض صح
                    _tps = [str(t) for t in _tps_f
                            if not ((_action=="BUY" and t <= _ent_v) or
                                    (_action=="SELL" and t >= _ent_v))]
        except Exception as _vg:
            log.debug(f"Vision sanity [{ch_name}]: {_vg}")

        # بناء نص إشارة
        _sig_text = f"{_action} GOLD NOW {_entry}"
        if _sl:  _sig_text += f"\nSL {_sl}"
        for _tp in _tps[:3]:
            _sig_text += f"\nTP {_tp}"

        return _sig_text

    except Exception as _ve:
        log.debug(f"Vision API [{ch_name}]: {_ve}")
        return None


def parse_multiple(text, gold_sym):
    sigs = []
    # ── Pattern: ENTRY - X - Y  SL - Z  TP1 - A  TP2 - B ... ─────────────
    # مثال: XAUUSD SELL  ENTRY - 4403 - 4406  SL - 4410  TP1 - 4400
    _ez = re.search(
        r"(BUY|SELL)"
        r".*?(?:ENTRY|Zone|دخول|entry)[:\s]*[-–]?\s*(?:From|من)?\s*[-:–]?\s*(\d+\.?\d*)"
        r"\s*[-–,\n]*\s*(?:To|الى|إلى|ل)?\s*[-:–]?\s*(\d+\.?\d*)"
        r".*?(?:SL|sl|STOP|Stop\s*Loss)\s*[-:–]?\s*(\d+\.?\d*)",
        text, re.IGNORECASE | re.DOTALL)
    if _ez:
        _act       = _ez.group(1).upper()
        _zone_min  = float(_ez.group(2))
        _zone_max  = float(_ez.group(3))
        _sl        = float(_ez.group(4))
        _tps       = re.findall(r"TP\d?\s*[-:–]\s*(\d+\.?\d*)", text, re.IGNORECASE)
        _tp1 = float(_tps[0]) if len(_tps) > 0 else None
        _tp2 = float(_tps[1]) if len(_tps) > 1 else None
        _tp3 = float(_tps[2]) if len(_tps) > 2 else None
        _tp4 = float(_tps[3]) if len(_tps) > 3 else None
        _sym   = gold_sym
        for _kw,_gs in [("XAUUSD",gold_sym),("GOLD",gold_sym),("XAUUSDm",gold_sym)]:
            if _kw in text.upper(): _sym = _gs; break

        # ── لو في "XAUUSD BUY/SELL" صريح قبل الـ ENTRY → ينفذ MARKET فوراً ──
        # يشمل كمان "XAUUSD — BUY" و "XAUUSD: SELL" (مع فاصل)
        _has_direct_action = bool(re.search(
            r'\b(?:XAUUSD|GOLD|XAU)[^\w]{0,5}(?:BUY|SELL)\b', text, re.IGNORECASE))

        # ── Validate zone numbers (gold price range) ──────────────────────
        _zone_valid = (3000 <= _zone_min <= 6000 and 3000 <= _zone_max <= 6000)
        if not _zone_valid:
            log.debug(f"⚠️ Zone invalid: {_zone_min}-{_zone_max} ← skip zone logic, fallback to parse()")
        else:
            if _has_direct_action:
              _tick = mt5.symbol_info_tick(_sym)
              _cur  = (_tick.bid if _act=="SELL" else _tick.ask) if _tick else (_zone_min+_zone_max)/2
              sig = {"symbol":_sym, "action":_act, "order_type":"MARKET",
                     "entry":round(_cur,2), "sl":_sl,
                     "tp1":_tp1, "tp2":_tp2, "tp3":_tp3, "tp4":_tp4}
              log.info(f"⚡ Direct {_act} → MARKET @ {_cur:.2f} (zone تجاهل)")
              sigs.append(sig)
              return sigs
            # ZONE_TOLERANCE: هامش مسموح فوق/تحت المنطقة (بالـ $)
            ZONE_TOLERANCE = 5.0   # 5$ هامش مرونة لـ XAUUSD
            _tick = mt5.symbol_info_tick(_sym)
            _cur  = (_tick.bid if _act=="SELL" else _tick.ask) if _tick else None
            if not _cur:
                _entry = (_zone_min + _zone_max) / 2
                _otype = "MARKET"
            else:
                _in_zone      = _zone_min <= _cur <= _zone_max

                if _act == "SELL":
                    if _in_zone:
                        _entry = _cur; _otype = "MARKET"
                    elif _cur > _zone_max and _cur <= _zone_max + ZONE_TOLERANCE:
                        _entry = _cur; _otype = "MARKET"
                    elif _cur < _zone_min and _cur >= _zone_min - ZONE_TOLERANCE:
                        _entry = _cur; _otype = "MARKET"
                        log.info(f"📐 Zone SELL — السوق {_cur:.2f} أقل من zone_min {_zone_min} بـ {_zone_min-_cur:.2f}$ → ينفذ")
                    else:
                        log.info(f"⏭️ Zone SELL {_zone_min}-{_zone_max} | السوق {_cur:.2f} خارج الهامش ← تجاهل")
                        return sigs
                else:  # BUY
                    if _in_zone:
                        _entry = _cur; _otype = "MARKET"
                    elif _cur < _zone_min and _cur >= _zone_min - ZONE_TOLERANCE:
                        _entry = _cur; _otype = "MARKET"
                    elif _cur > _zone_max and _cur <= _zone_max + ZONE_TOLERANCE:
                        _entry = _cur; _otype = "MARKET"
                        log.info(f"📐 Zone BUY — السوق {_cur:.2f} أعلى من zone_max {_zone_max} بـ {_cur-_zone_max:.2f}$ → ينفذ")
                    else:
                        log.info(f"⏭️ Zone BUY {_zone_min}-{_zone_max} | السوق {_cur:.2f} خارج الهامش ← تجاهل")
                        return sigs
            sig = {"symbol":_sym,"action":_act,"order_type":_otype,
                   "entry":round(_entry,2),"sl":_sl,
                   "tp1":_tp1,"tp2":_tp2,"tp3":_tp3,"tp4":_tp4,
                   "entry_zone_min":_zone_min,"entry_zone_max":_zone_max}
            log.info(f"📐 Zone parse: {_act} zone={_zone_min}-{_zone_max} entry={_entry:.2f} [{_otype}]")
            sigs.append(sig)
            return sigs
    m = re.search(
        r"(XAUUSD|GOLD|XAUUSDm)\s+(buy|sell)\s+([\d\s,\.]+?)\s+(?:TP|tp)\s+(\d+\.?\d*)\s+(?:sl|SL)\s+(\d+\.?\d*)",
        text, re.IGNORECASE)
    if m:
        sym = {"GOLD":gold_sym,"XAUUSD":gold_sym}.get((m.group(1) or "XAUUSD").upper(), gold_sym)
        act = m.group(2).upper()
        entries = [float(x) for x in re.findall(r"\d+\.?\d*", m.group(3))]
        tp_val  = float(m.group(4)); sl_val = float(m.group(5))
        order_type = "LIMIT" if any(kw in text for kw in ["نعلق طلب","نعلق عرض","معلق","BUY LIMIT","SELL LIMIT"]) else "MARKET"
        tick_now = mt5.symbol_info_tick(sym)
        current_price = (tick_now.ask if act == "BUY" else tick_now.bid) if tick_now else None
        if act == "BUY":
            # BUY ZONE: دخول عند أقل سعر في المنطقة
            best_entry = min(entries)
        else:
            # SELL ZONE: دخول عند أعلى سعر في المنطقة
            # لو السوق داخل المنطقة → market order بالسعر الحالي
            zone_min, zone_max = min(entries), max(entries)
            if current_price and zone_min <= current_price <= zone_max:
                best_entry = current_price  # تنفيذ فوري بالسعر الحالي
                order_type = "MARKET"
            elif current_price and current_price > zone_min:
                best_entry = zone_max   # أعلى نقطة في المنطقة
            else:
                best_entry = zone_min   # أقل نقطة
        sigs.append({"symbol":sym,"action":act,"order_type":order_type,"entry":best_entry,
                     "sl":sl_val,"tp1":tp_val,"tp2":None,"tp3":None,"tp4":None})
        return sigs
    for line in text.split("\n"):
        m2 = re.search(
            r"(?:(XAUUSD|GOLD|XAUUSDm)\s+)??(buy|sell)\s+(?:XAUUSD|GOLD|XAUUSDm)?\s*@?\s*(\d+\.?\d*)\s+(?:TP|tp)\s+(\d+\.?\d*)\s+(?:sl|SL)\s+(\d+\.?\d*)",
            line, re.IGNORECASE)
        if m2:
            order_type = "LIMIT" if any(kw in text for kw in ["نعلق طلب","نعلق عرض","معلق","BUY LIMIT","SELL LIMIT"]) else "MARKET"
            sigs.append({"symbol":gold_sym,"action":m2.group(2).upper(),"order_type":order_type,
                         "entry":float(m2.group(3)),"tp1":float(m2.group(4)),"sl":float(m2.group(5)),
                         "tp2":None,"tp3":None,"tp4":None})
    if sigs: return sigs
    sig = parse(text, gold_sym)
    return [sig] if sig else []

def validate(sig):
    """تصحح SL/TP/entry تلقائياً بدل ما تتجاهل الإشارة"""
    # ── إشارة بدون أي بيانات → تحليل فني مش صفقة ──────────────────────
    _has_data = (sig.get("entry") or sig.get("sl") or
                 sig.get("tp1") or sig.get("tp2") or sig.get("tp3") or sig.get("tp4"))
    # _force = أمر سوق مقصود بناه البوت (reverse / quick-entry) — يعدّي حتى بدون بيانات
    if not _has_data and not sig.get("_force"):
        log.debug(f"⏭️ validate: إشارة بدون entry/sl/tp ← تجاهل (تحليل فني محتمل)")
        sig["action"] = None  # يمنع place() من التنفيذ
        return
    tick = mt5.symbol_info_tick(sig["symbol"])
    if not tick: return
    price = tick.ask if sig["action"] == "BUY" else tick.bid
    ref_price = sig.get("entry") or price
    is_buy = sig["action"] == "BUY"

    # ── SL على الجانب الغلط → شيل ──────────────────────────────────────
    sl = sig.get("sl")
    if sl:
        if sl < 100 or sl > 99999:
            log.warning(f"⚠️ SL={sl} خارج نطاق الذهب ← Auto SL")
            sig["sl"] = None; sl = None
    if sl:
        sl_wrong = (is_buy and sl >= ref_price) or (not is_buy and sl <= ref_price)
        sl_too_close = abs(sl - ref_price) < 0.5
        sl_too_far = abs(sl - price) / price * 100 > 50
        if sl_wrong or sl_too_close or sl_too_far:
            log.warning(f"⚠️ SL={sl} غلط ({'جانب خاطئ' if sl_wrong else 'قريب جداً' if sl_too_close else 'بعيد جداً'}) ← Auto SL")
            sig["sl"] = None

    # ── TP على الجانب الغلط → شيل (Trailing يشتغل) ─────────────────────
    # FIX (شوهد 15/6 — Cascade Channel): عدّ الأهداف الأصلية والمتناقضة عشان
    # نكتشف إشارة مقلوبة الاتجاه (كل الأهداف في الجهة الغلط = typo/قناة غلطت)
    _tp_orig = sum(1 for k in ["tp1","tp2","tp3","tp4"] if sig.get(k) is not None)
    _tp_wrong_cnt = 0
    for k in ["tp1","tp2","tp3","tp4"]:
        v = sig.get(k)
        if v is None: continue
        tp_wrong   = (is_buy and v <= ref_price) or (not is_buy and v >= ref_price)
        tp_too_far = abs(v - price) / price * 100 > 50
        tp_too_close = abs(v - ref_price) < 0.1
        if tp_wrong: _tp_wrong_cnt += 1
        if tp_wrong or tp_too_far or tp_too_close:
            log.warning(f"⚠️ {k}={v} غلط ({'جانب خاطئ' if tp_wrong else 'قريب جداً' if tp_too_close else 'بعيد جداً'}) ← تجاهل TP")
            sig[k] = None

    # ── حارس التناقض: القناة بعتت أهداف وكلها في الجهة الغلط → الاتجاه مشكوك ──
    # (BUY بأهداف كلها تحت الدخول = إشارة مقلوبة/typo). نرفض بدل دخول أعمى
    # بستوب مقصوص خارج خطة القناة (صفقة Cascade Channel: SL $138→$12، صفر أهداف).
    if _tp_orig >= 2 and _tp_wrong_cnt == _tp_orig:
        log.warning(f"🚫 إشارة متناقضة: {sig['action']} وكل الـ{_tp_orig} أهداف في الجهة "
                    f"الغلط (entry={ref_price}) ← رفض (اتجاه مشكوك/typo)")
        sig["action"] = None
        return

    # ── إعادة ترتيب الـ TPs بعد الحذف ──────────────────────────────────
    tps = [sig.get(f"tp{j}") for j in range(1,5)]
    tps = [t for t in tps if t is not None]
    for idx, k in enumerate(["tp1","tp2","tp3","tp4"]):
        sig[k] = tps[idx] if idx < len(tps) else None


# ════════════════════════════════════════════════════════════════════════════
# Trade Execution
# ════════════════════════════════════════════════════════════════════════════

def _cap_sl_for_loss(action, ref_price, sl, volume, max_loss, info, cur_price=None):
    """يرجّع SL مضيّق لو الخسارة (مسافة SL × volume) هتتعدّى max_loss — يحترم min stop.
    cur_price: لو موجود، نتأكد إن الـ SL المضيّق لسه على الجهة الصح من السعر الحي
    (صفقة بتخسر بالفعل → تضييق ممكن يطلّع SL غلط الجهة → نسيبه زي ما هو)."""
    if not (sl and ref_price and volume and info):
        return sl
    try:
        tick_val = getattr(info, "trade_tick_value", 0) or 1.0
        tick_sz  = getattr(info, "trade_tick_size", 0) or info.point
        dist_pts = abs(sl - ref_price) / info.point
        if dist_pts <= 0:
            return sl
        loss = volume * (dist_pts * info.point / tick_sz) * tick_val
        if loss <= max_loss * 1.05:
            return sl
        min_stop_pts = (getattr(info, "trade_stops_level", 0) or 0) + 1
        tight_pts = max(dist_pts * (max_loss / loss), min_stop_pts)
        if tight_pts >= dist_pts:
            return sl
        nd  = tight_pts * info.point
        new = round(ref_price - nd if action == "BUY" else ref_price + nd, info.digits)
        # تحقق: الـ SL المضيّق لازم يكون على الجهة الصح من السعر الحي (لو معروف)
        if cur_price:
            _gap = (getattr(info, "trade_stops_level", 0) or 0) * info.point
            _bad = (action == "BUY"  and new >= cur_price - _gap) or \
                   (action == "SELL" and new <= cur_price + _gap)
            if _bad:
                log.warning(f"⚠️ الصفقة تعدّت max_loss بالفعل (السعر {cur_price}) — SL سيبناه {sl}")
                return sl
        log.warning(f"⚠️ SL مضيّق لاحترام max_loss=${max_loss}: {sl}→{new} (كانت ${loss:.2f})")
        return new
    except Exception:
        return sl


def _protected_stop_update(action, current_sl, requested_sl):
    """Return a stop that can only preserve or reduce live risk.

    Channel continuations may tighten an SL, but they can never move it away
    from the trade after a safer channel/Profit-Lock stop is already active.
    The pure helper is shared by open positions and pending orders so both
    paths enforce exactly the same fail-closed rule.
    """
    try:
        current = float(current_sl or 0.0)
    except (TypeError, ValueError):
        current = 0.0
    try:
        requested = float(requested_sl or 0.0)
    except (TypeError, ValueError):
        return current, "invalid"

    direction = str(action or "").upper()
    if direction not in ("BUY", "SELL"):
        return current, "invalid_action"
    if requested <= 0:
        return current, "missing"
    if current <= 0:
        return requested, "initial"

    eps = 1e-9
    loosens = ((direction == "BUY" and requested < current - eps) or
               (direction == "SELL" and requested > current + eps))
    if loosens:
        return current, "loosen_rejected"
    if abs(requested - current) <= eps:
        return current, "unchanged"
    return requested, "tightened"


def _update_channel_positions(sig, chat_id):
    try:
        positions = mt5.positions_get() or []
        channel_positions = [p for p in positions if is_position_for_channel(p, chat_id)]
        if not channel_positions: return False
        action = sig.get("action")
        # FIX (نقطة 4 + نقطة 2): لو الرسالة TP/SL-only (action=None) نستنتج الاتجاه.
        # لو القناة فاتحة BUY و SELL مع بعض، ماينفعش ناخد أول صفقة على طول (ممكن
        # نعدّل الاتجاه الغلط). بدلها: نحدد الاتجاه من مكان الـ TP نسبة للسعر —
        # TP فوق السوق = صفقة BUY، TP تحت السوق = صفقة SELL. لو مفيش TP (SL بس)
        # وفيه اتجاهين، نسيب التحديث بدل ما نخمّن غلط.
        if action is None and channel_positions:
            _types = {p.type for p in channel_positions}
            if len(_types) == 1:
                # اتجاه واحد بس — واضح
                action = "BUY" if channel_positions[0].type == 0 else "SELL"
            else:
                # BUY و SELL مفتوحين — نحدد من الـ TP نسبة للسعر الحالي
                _tk_inf = mt5.symbol_info_tick(channel_positions[0].symbol)
                _tp_ref = sig.get("tp1")
                if _tp_ref and _tk_inf:
                    _mid = (_tk_inf.bid + _tk_inf.ask) / 2.0
                    action = "BUY" if _tp_ref > _mid else "SELL"
                    log.info(f"🔀 القناة فاتحة BUY+SELL — TP={_tp_ref} نسبة للسعر "
                             f"{_mid:.2f} → تحديث {action}")
                else:
                    log.warning("⚠️ تحديث TP/SL بدون اتجاه والقناة فاتحة BUY+SELL "
                                "ومفيش TP يحدد الاتجاه ← تجاهل (تجنّب تعديل غلط)")
                    return False
            sig["action"] = action
        # An explicit entry identifies which setup is being edited.  Do not let
        # a fresh setup update every older same-direction position in the channel.
        if sig.get("entry") and action in ("BUY", "SELL"):
            directional = [p for p in channel_positions
                           if ((action == "BUY" and p.type == 0) or
                               (action == "SELL" and p.type == 1))]
            matched = _match_channel_items_by_entry(
                directional, float(sig.get("entry")), tolerance=2.0)
            if matched:
                channel_positions = matched
            elif directional:
                return False
        # validate TPs قبل التحديث (دلوقتي action متعرّف فالتأكد بيشتغل صح)
        if sig.get("entry") or sig.get("tp1"):
            validate(sig)
            action = sig.get("action") or action   # validate ممكن تمسحها
        tp1 = sig.get("tp1"); tp2 = sig.get("tp2"); tp3 = sig.get("tp3"); tp4 = sig.get("tp4")
        sl  = sig.get("sl")
        if not globals().get("USE_VIRTUAL_TP_TRAILING", True):
            tp1 = tp2 = tp3 = tp4 = None
        if not tp1 and not sl: return False
        updated_any = False
        attempted_any = False
        for p in channel_positions:
            # action دلوقتي متعرّف (من الإشارة أو من اتجاه الصفقة) — نطابق عادي
            _dir_ok = ((action == "BUY" and p.type == 0)
                       or (action == "SELL" and p.type == 1))
            if _dir_ok:
                # تحقق إن SL منطقي (مش خطأ إملائي زي 5543 بدل 4543)
                tick_chk = mt5.symbol_info_tick(p.symbol)
                if sl and tick_chk:
                    _cur_upd = tick_chk.bid if p.type == 0 else tick_chk.ask
                    _sl_dist_usd = abs(sl - _cur_upd)   # المسافة بالـ $ (price units)
                    if _sl_dist_usd > 200:   # SL بعيد أكتر من $200 = خطأ إملائي
                        log.warning(f"⚠️ SL={sl} بعيد {_sl_dist_usd:.1f}$ — يبدو خطأ إملائي ← تجاهل SL")
                        sl = None
                    elif _sl_dist_usd < 0.05:   # SL قريب جداً = 5 cents
                        log.warning(f"⚠️ SL={sl} قريب جداً {_sl_dist_usd:.2f}$ ← تجاهل SL")
                        sl = None
                should_update = (p.tp == 0.0 or p.tp is None or tp1)
                if should_update:
                    new_sl = sl or p.sl
                    is_buy_pos = p.type == 0
                    if sl is not None:
                        _stop_action = "BUY" if is_buy_pos else "SELL"
                        new_sl, _stop_policy = _protected_stop_update(
                            _stop_action, getattr(p, "sl", 0.0), sl)
                        if _stop_policy == "loosen_rejected":
                            log.warning(
                                f"🛡️ Protected SL update rejected #{p.ticket} | {_stop_action} "
                                f"requested={float(sl):g} current={float(getattr(p, 'sl', 0) or 0):g} "
                                "— loosening forbidden"
                            )
                    # ── احترام max_trade_loss على مسار التحديث (كان ثغرة: سبب خسارة -$27) ──
                    try:
                        _maxloss_u = _max_loss_for_channel(chat_id)
                        if sl is not None and new_sl:
                            _otype_u = mt5.ORDER_TYPE_BUY if is_buy_pos else mt5.ORDER_TYPE_SELL
                            _risk_u = mt5.order_calc_profit(
                                _otype_u, p.symbol, float(p.volume), float(p.price_open), float(new_sl))
                            _risk_u = abs(float(_risk_u)) if _risk_u is not None else None
                            if _risk_u is not None and _risk_u > _maxloss_u * 1.05:
                                log.warning(
                                    f"⛔ Position SL update risk rejected #{p.ticket} | supplied risk=${_risk_u:.2f} "
                                    f"> budget=${_maxloss_u:.2f} — current SL preserved; no artificial tightening"
                                )
                                new_sl = float(p.sl or 0.0)
                    except Exception as exc:
                        log.debug(f"position update risk check: {exc}")
                    tps = [t for t in [tp1, tp2, tp3, tp4] if t]
                    # ── FIX (10016 Invalid stops): تحقق إن SL/TP صالحين قبل الإرسال ──
                    # كان بيبعت SL/TP من الإشارة بدون فحص stops_level ولا اتجاههم
                    # بالنسبة للسعر الحالي (مثال حي من اللوج: BUY بـ SL:4048.96 فوق TP:4044)
                    try:
                        _vinfo = mt5.symbol_info(p.symbol)
                        _vtk   = mt5.symbol_info_tick(p.symbol)
                        if _vinfo and _vtk:
                            _vcur  = _vtk.bid if is_buy_pos else _vtk.ask
                            _vgap  = ((getattr(_vinfo, "trade_stops_level", 0) or 0) + 2) * _vinfo.point
                            # SL لازم على الجهة الصح من السعر الحالي بمسافة stops_level
                            if new_sl:
                                _sl_bad = (is_buy_pos and new_sl > _vcur - _vgap) or \
                                          (not is_buy_pos and new_sl < _vcur + _vgap)
                                if _sl_bad:
                                    # لو SL الحالي للصفقة صالح → سيبه؛ غير كده شيل التحديث
                                    log.warning(f"⚠️ Update #{p.ticket}: SL={new_sl} يخالف stops_level "
                                                f"(cur={_vcur:.2f} gap={_vgap:.2f}) ← أبقي SL الحالي")
                                    new_sl = p.sl or 0.0   # 0.0 = بدون SL (None بترفضها MT5)
                            # TP لازم على الجهة الصح ومتعارضش مع SL
                            def _tp_ok(_t):
                                if not _t: return False
                                if is_buy_pos and _t < _vcur + _vgap: return False
                                if not is_buy_pos and _t > _vcur - _vgap: return False
                                if new_sl:
                                    if is_buy_pos and _t <= new_sl: return False
                                    if not is_buy_pos and _t >= new_sl: return False
                                return True
                            _dropped = [t for t in tps if not _tp_ok(t)]
                            tps = [t for t in tps if _tp_ok(t)]
                            if _dropped:
                                log.warning(f"⚠️ Update #{p.ticket}: TPs {_dropped} غير صالحة (سعر تخطّاها) ← اتشالت")
                            _tps_pad = tps + [None]*4
                            tp1, tp2, tp3, tp4 = _tps_pad[0], _tps_pad[1], _tps_pad[2], _tps_pad[3]
                    except Exception as _vue:
                        log.debug(f"update sanity check: {_vue}")
                    if not tps and not (new_sl and new_sl != p.sl):
                        log.info(f"⏭️ Update #{p.ticket}: مفيش SL/TP صالح بعد الفحص ← تجاهل")
                        continue
                    if tps:
                        # سجّل الـ TPs في trailing state دايماً حتى لو SL update فشل
                        register_trailing_tp(p.ticket, tp1, tp2, tp3, tp4)
                        _trailing_state.setdefault(p.ticket, {})
                        _trailing_state[p.ticket]["tps"] = tps
                        _trailing_state[p.ticket]["idx"] = 0
                    if p.ticket in _trailing_state and len(tps) > 1:
                        _trailing_state[p.ticket]["tps"] = tps
                        _trailing_state[p.ticket]["idx"] = 0
                        r = safe_sltp(p.symbol, p.ticket, new_sl, None)
                        if r and r.retcode in (mt5.TRADE_RETCODE_DONE, 10025, 1):
                            log.info(f"✅ Updated #{p.ticket} | TPs:{tps} SL:{new_sl}")
                            updated_any = True
                            attempted_any = True
                            continue
                    else:
                        new_tp = (tp1 or p.tp) if USE_CHANNEL_TP_LADDER else None
                        if USE_CHANNEL_TP_LADDER and len(tps) > 1:
                            is_buy = p.type == 0
                            new_tp = max(tps) if is_buy else min(tps)
                        r = safe_sltp(p.symbol, p.ticket, new_sl, new_tp)
                        if r and r.retcode in (mt5.TRADE_RETCODE_DONE, 10025, 1, 10008):
                            log.info(f"✅ Updated #{p.ticket} | SL:{new_sl} TP:{new_tp}")
                            updated_any = True
                            attempted_any = True
                            continue
                        else:
                            attempted_any = True
                            _err = mt5.last_error()
                            _rc  = r.retcode if r else 'no_result'
                            log.error(f"❌ Update failed #{p.ticket} | retcode:{_rc} | err:{_err} | SL:{new_sl} TP:{new_tp} | cur_sl:{p.sl} cur_tp:{p.tp}")
        return updated_any or attempted_any
    except Exception as e:
        log.warning(f"⚠️ update_channel_trade error: {e}")
    return False


def _update_channel_pending(sig, chat_id):
    """Apply a continuation/edit to pending orders from the same channel.

    This closes the gap where an initial signal was converted to LIMIT and the
    edited Telegram message carrying SL/TP arrived during channel cooldown.
    The update is consumed as management; it never opens a second order.
    """
    try:
        orders = [o for o in (mt5.orders_get() or []) if is_position_for_channel(o, chat_id)]
        if not orders:
            return False
        action = str(sig.get("action") or "").upper()
        if action not in ("BUY", "SELL"):
            dirs = {_mt5_obj_action(o) for o in orders}
            dirs.discard(None)
            if len(dirs) != 1:
                return False
            action = next(iter(dirs))
        candidates = [o for o in orders if _mt5_obj_action(o) == action]
        entry_hint = sig.get("entry")
        if entry_hint and candidates:
            close = _match_channel_items_by_entry(candidates, float(entry_hint), tolerance=1.50)
            if close:
                candidates = close
            else:
                # A different explicit entry is a new setup, not a continuation
                # for an older pending order from the same channel.
                return False
        if not candidates:
            return False

        raw_tps = [sig.get(k) for k in ("tp1", "tp2", "tp3", "tp4") if sig.get(k)]
        sl_hint = sig.get("sl")
        recognized = bool(sl_hint or raw_tps)
        if not recognized:
            return False
        updated_any = False
        for order in candidates:
            order_entry = float(getattr(order, "price_open", 0) or 0)
            order_action = _mt5_obj_action(order) or action
            old_sl = float(getattr(order, "sl", 0) or 0)
            new_sl = float(sl_hint) if sl_hint else old_sl
            if sl_hint is not None:
                new_sl, _stop_policy = _protected_stop_update(
                    order_action, old_sl, sl_hint)
                if _stop_policy == "loosen_rejected":
                    log.warning(
                        f"🛡️ Protected pending SL update rejected #{order.ticket} | {order_action} "
                        f"requested={float(sl_hint):g} current={old_sl:g} — loosening forbidden"
                    )
            if new_sl:
                wrong = ((order_action == "BUY" and new_sl >= order_entry) or
                         (order_action == "SELL" and new_sl <= order_entry))
                if wrong:
                    log.warning(f"⚠️ Pending update #{order.ticket}: SL={new_sl} wrong side of entry={order_entry} ← keep current")
                    new_sl = float(getattr(order, "sl", 0) or 0)
                try:
                    volume = float(getattr(order, "volume_initial", 0) or
                                   getattr(order, "volume_current", 0) or LOT_SIZE)
                    order_type = mt5.ORDER_TYPE_BUY if order_action == "BUY" else mt5.ORDER_TYPE_SELL
                    risk = mt5.order_calc_profit(order_type, order.symbol, volume, order_entry, new_sl)
                    risk = abs(float(risk)) if risk is not None else None
                    budget = _max_loss_for_channel(chat_id)
                    if sl_hint and risk is not None and risk > budget * 1.05:
                        log.warning(
                            f"⛔ Pending SL update risk rejected #{order.ticket} | supplied risk=${risk:.2f} "
                            f"> budget=${budget:.2f} — current SL preserved; no artificial tightening"
                        )
                        new_sl = float(getattr(order, "sl", 0) or 0)
                except Exception as exc:
                    log.debug(f"pending update risk check: {exc}")

            valid_tps = []
            for value in raw_tps:
                value = float(value)
                if ((order_action == "BUY" and value > order_entry) or
                        (order_action == "SELL" and value < order_entry)):
                    if value not in valid_tps:
                        valid_tps.append(value)
            if valid_tps:
                _pending_limit_tps[int(order.ticket)] = {
                    "chat_id": chat_id, "symbol": order.symbol, "action": order_action,
                    "entry": order_entry, "sl": new_sl,
                    "tps": valid_tps, "ts": _time_module.time(),
                }
                if not USE_CHANNEL_TP_LADDER:
                    log.info(
                        f"🧩 Pending continuation #{order.ticket}: captured TPs={valid_tps}; "
                        "broker TP remains disabled (Profit Lock/trailing policy)")
                updated_any = True

            if new_sl and abs(new_sl - old_sl) > 1e-9:
                broker_tp = None
                if USE_CHANNEL_TP_LADDER and valid_tps:
                    broker_tp = max(valid_tps) if order_action == "BUY" else min(valid_tps)
                result, ok = _modify_pending_order(order, sl=new_sl, tp=broker_tp)
                if ok:
                    log.info(f"✅ Pending updated #{order.ticket} | SL:{new_sl} TPs:{valid_tps or 'trailing'}")
                    updated_any = True
                else:
                    rc = getattr(result, "retcode", None) if result else None
                    log.error(f"❌ Pending update failed #{order.ticket} | retcode:{rc} SL:{new_sl}")
                    # It was still recognized as a continuation; consume it so
                    # cooldown cannot turn the edit into a second trade.
                    updated_any = True
        return updated_any
    except Exception as exc:
        log.warning(f"⚠️ pending continuation update error: {exc}")
        return False


def update_channel_trade(sig, chat_id):
    """Update open positions and/or pending orders for one channel."""
    pos_ok = _update_channel_positions(dict(sig or {}), chat_id)
    ord_ok = _update_channel_pending(dict(sig or {}), chat_id)
    return bool(pos_ok or ord_ok)


def safe_sltp(symbol, position, sl, tp, allow_explicit_tp=False):
    """SLTP آمن — يجرب كل type_filling تلقائياً.

    Production policy forces TP=0.0 so neither channel targets nor a stale
    broker-side TP can close a position.
    """
    if not allow_explicit_tp and not USE_CHANNEL_TP_LADDER and not ENABLE_SAFETY_TP:
        # Preserve a TP that was explicitly set by contextual management.
        # New channel TPs are still disabled unless allow_explicit_tp=True.
        try:
            _pp = mt5.positions_get(ticket=position) or []
            _pos = _pp[0] if _pp else None
            _same_existing_tp = bool(_pos and getattr(_pos, "tp", 0) and tp and
                                     abs(float(tp) - float(_pos.tp)) <= max(0.00001, (mt5.symbol_info(symbol).point if mt5.symbol_info(symbol) else 0.01) * 2))
            _context_pos = bool(_pos and any(is_position_for_channel(_pos, cid)
                                            for cid in CONTEXTUAL_SHORT_PRICE_CHANNELS))
            _be_exit = bool(
                _pos
                and _trailing_state.get(int(position), {}).get(
                    "breakeven_exit_at_entry"
                )
            )
            if not (_same_existing_tp and (_context_pos or _be_exit)):
                tp = 0.0
        except Exception:
            tp = 0.0
    def _rec(ok):  # عدّاد رصدي فقط — معزول بـ try/except (مايأثرش على التداول)
        try: get_metrics(BOT_TAG).record_sl_update(success=ok)
        except Exception: pass
    # FIX (تدقيق 20/7): تحويل دفاعي — int من الأسعار المختصرة ("ستوب 60"→4560)
    # كان بيوصل هنا فيرفضه الـ bridge بـ (-2, Invalid "sl") وتحريك الستوب يفشل بصمت
    try:
        _sl_f  = float(sl or 0.0)
        _tp_f  = float(tp or 0.0)
        _pos_i = int(position)
    except (TypeError, ValueError):
        log.warning(f"⚠️ safe_sltp: قيم غير رقمية sl={sl!r} tp={tp!r} pos={position!r} ← تجاهل")
        return None
    for filling in [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN]:
        req = {"action": mt5.TRADE_ACTION_SLTP, "symbol": symbol,
               "position": _pos_i, "sl": _sl_f, "tp": _tp_f, "type_filling": filling}
        r = _mt5_order_send(req)
        if r and r.retcode == mt5.TRADE_RETCODE_DONE:
            _rec(True)
            return r
        if r and r.retcode != 10030:  # 10030 = invalid filling → try next
            _rec(False)
            return r
    _rec(False)
    return r


def _safe_breakeven_target(position, desired_price=None):
    """Return a valid non-losing SL target, or (None, reason).

    A breakeven command must never be converted into a stop on the losing side
    merely to satisfy the broker's minimum stop distance. When price has not
    moved far enough in favor, the command is deferred instead of realizing a loss.
    """
    try:
        info = mt5.symbol_info(position.symbol)
        tick = mt5.symbol_info_tick(position.symbol)
        if not info or not tick:
            return None, "market_data_unavailable"
        point = float(getattr(info, "point", 0.01) or 0.01)
        digits = int(getattr(info, "digits", 2) or 2)
        gap = (float(getattr(info, "trade_stops_level", 0) or 0) + 2.0) * point
        entry = float(position.price_open)
        current = float(tick.bid if int(position.type) == 0 else tick.ask)
        desired = float(desired_price if desired_price is not None else entry)
        old_sl = float(getattr(position, "sl", 0) or 0)

        if int(position.type) == 0:  # BUY
            desired = max(entry, desired)
            highest_valid = current - gap
            if highest_valid < entry:
                return None, f"not_in_profit current={current:.5f} entry={entry:.5f}"
            target = min(desired, highest_valid)
            if old_sl > 0 and old_sl >= target - point:
                return None, "already_protected"
        else:  # SELL
            desired = min(entry, desired)
            lowest_valid = current + gap
            if lowest_valid > entry:
                return None, f"not_in_profit current={current:.5f} entry={entry:.5f}"
            target = max(desired, lowest_valid)
            if old_sl > 0 and old_sl <= target + point:
                return None, "already_protected"

        return float(round(target, digits)), "ok"
    except Exception as exc:
        return None, f"validation_error:{exc}"


def _apply_breakeven_instruction(position):
    """Apply an explicit channel breakeven instruction safely.

    When the trade is already far enough in profit, move SL to entry.  When it
    is currently losing, place an explicit broker TP at entry so a retrace
    exits at breakeven even if the bot restarts.  A barely-profitable trade that
    cannot yet accept an entry SL is deferred; it is never closed at a loss.
    """
    entry = float(getattr(position, "price_open", 0) or 0)
    be_price, be_reason = _safe_breakeven_target(position, entry)
    ok_codes = (
        mt5.TRADE_RETCODE_DONE,
        1,
        10008,
        getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025),
    )
    if be_price is not None:
        result = safe_sltp(
            position.symbol,
            position.ticket,
            be_price,
            0.0,
            allow_explicit_tp=True,
        )
        if result and result.retcode in ok_codes:
            state = _trailing_state.setdefault(int(position.ticket), {})
            state.pop("breakeven_exit_at_entry", None)
            state.pop("breakeven_exit_price", None)
            state.pop("breakeven_exit_pending", None)
            state.pop("breakeven_last_attempt", None)
            _save_trailing_state()
            log.info(f"✅ Breakeven #{position.ticket} | SL → {be_price}")
            return True, "sl_at_entry", be_price
        log.error(
            f"❌ Breakeven failed #{position.ticket} | target={be_price}"
        )
        return False, "sl_failed", be_price

    # A losing position cannot use an SL at entry yet, but TP-at-entry is on
    # the valid profit side and faithfully implements "قفل على الدخول".
    try:
        tick = mt5.symbol_info_tick(position.symbol)
        current = (
            float(tick.bid)
            if int(position.type) == 0
            else float(tick.ask)
        ) if tick else 0.0
        is_losing = (
            (int(position.type) == 0 and current < entry)
            or (int(position.type) != 0 and current > entry)
        )
    except Exception:
        is_losing = False
    if is_losing and entry > 0:
        state = _trailing_state.setdefault(int(position.ticket), {})
        state["breakeven_exit_at_entry"] = True
        state["breakeven_exit_price"] = entry
        state["breakeven_exit_pending"] = True
        state["breakeven_last_attempt"] = _time_module.time()
        result = safe_sltp(
            position.symbol,
            position.ticket,
            getattr(position, "sl", 0),
            entry,
            allow_explicit_tp=True,
        )
        if result and result.retcode in ok_codes:
            state["breakeven_exit_pending"] = False
            _save_trailing_state()
            log.info(
                f"🎯 Breakeven exit armed #{position.ticket} | "
                f"TP → entry {entry}"
            )
            return True, "tp_at_entry", entry
        _save_trailing_state()
        log.warning(
            f"⏳ Breakeven exit pending #{position.ticket} | "
            f"TP={entry} will retry from trailing monitor"
        )
        return False, "tp_pending", entry

    log.info(f"⏸️ Breakeven deferred #{position.ticket} | {be_reason}")
    return False, "deferred", be_reason

def execute_claude_mgmt(mgmt, chat_id, target_ticket=None):
    all_positions = mt5.positions_get() or []
    if target_ticket:
        # استهداف صفقة واحدة محددة (عبر reply_to)
        channel_positions = [p for p in all_positions if p.ticket == target_ticket]
        if not channel_positions:
            log.warning(f"⚠️ Targeted ticket #{target_ticket} not found — fallback to channel positions")
            channel_positions = [p for p in all_positions if is_position_for_channel(p, chat_id)]
    else:
        channel_positions = [p for p in all_positions if is_position_for_channel(p, chat_id)]
    if not channel_positions:
        log.info("ℹ️ مفيش صفقات للقناة دي"); return
    mgmt_type = mgmt.get("type")
    if mgmt_type == "close_pips":
        pips = mgmt.get("pips", 15)
        for p in channel_positions:
            sym_info = mt5.symbol_info(p.symbol)
            if not sym_info: continue
            pip_val = _gold_pip_size(p.symbol)
            close_price = p.price_open + (pips * pip_val) if p.type == 0 else p.price_open - (pips * pip_val)
            r = safe_sltp(p.symbol, p.ticket, p.sl, round(close_price, sym_info.digits))
            if r and r.retcode == mt5.TRADE_RETCODE_DONE:
                log.info(f"✅ TP set to {close_price:.2f} ({pips} pips) for #{p.ticket}")
    elif mgmt_type == "move_sl_all":
        # ستوب الكل 4420 → حرّك SL لـ 4420 لكل صفقات القناة
        new_sl = mgmt.get("price")
        if new_sl:
            for p in channel_positions:
                r = safe_sltp(p.symbol, p.ticket, float(new_sl), p.tp)
                if r and r.retcode == mt5.TRADE_RETCODE_DONE:
                    log.info(f"🔧 SL moved to {new_sl} for #{p.ticket}")
    elif mgmt_type == "close_all":
        for p in channel_positions:
            tick = mt5.symbol_info_tick(p.symbol)
            if not tick: continue
            price = tick.bid if p.type == 0 else tick.ask
            req = {"action":mt5.TRADE_ACTION_DEAL,"symbol":p.symbol,"volume":p.volume,
                   "type":mt5.ORDER_TYPE_SELL if p.type == 0 else mt5.ORDER_TYPE_BUY,
                   "position":p.ticket,"price":price,"deviation":20,"magic":p.magic,
                   "comment":f"{BOT_TAG}CLS",
                   "type_time":mt5.ORDER_TIME_GTC}
            for _fill in [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN]:
                req["type_filling"] = _fill
                r = _mt5_order_send(req)
                if r and r.retcode == mt5.TRADE_RETCODE_DONE: log.info(f"✅ Closed #{p.ticket}"); break
    elif mgmt_type == "pending_close":
        if chat_id in _pending_close and mgmt.get("price"):
            _pending_close[chat_id]["price"] = mgmt["price"]
    elif mgmt_type == "close_at":
        price = mgmt.get("price")
        if price:
            for p in channel_positions:
                r = safe_sltp(p.symbol, p.ticket, p.sl, float(price))
                if r and r.retcode == mt5.TRADE_RETCODE_DONE: log.info(f"✅ TP set to {price} for #{p.ticket}")
    elif mgmt_type == "close_first":
        if channel_positions:
            p = min(channel_positions, key=lambda x: x.time)
            tick = mt5.symbol_info_tick(p.symbol)
            if tick:
                price = tick.bid if p.type == 0 else tick.ask
                req = {"action":mt5.TRADE_ACTION_DEAL,"symbol":p.symbol,"volume":p.volume,
                       "type":mt5.ORDER_TYPE_SELL if p.type == 0 else mt5.ORDER_TYPE_BUY,
                       "position":p.ticket,"price":price,"deviation":20,"magic":p.magic,
                       "type_time":mt5.ORDER_TIME_GTC}
                for _fill in [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN]:
                    req["type_filling"] = _fill
                    r = _mt5_order_send(req)
                    if r and r.retcode == mt5.TRADE_RETCODE_DONE: log.info(f"✅ Closed first #{p.ticket}"); break
    elif mgmt_type == "modify_sl":
        price = mgmt.get("price")
        if price:
            for p in channel_positions:
                r = safe_sltp(p.symbol, p.ticket, float(price), p.tp)
                if r and r.retcode == mt5.TRADE_RETCODE_DONE: log.info(f"✅ SL set to {price} for #{p.ticket}")
    elif mgmt_type == "breakeven":
        for p in channel_positions:
            _apply_breakeven_instruction(p)
    elif mgmt_type == "lock_profit":
        # امنو الربح → SL ينتقل لسعر الدخول + 100 نقطة ربح
        for p in channel_positions:
            sym_info = mt5.symbol_info(p.symbol)
            if not sym_info: continue
            lock_sl = round(
                p.price_open + sym_info.point * 100 if p.type == 0
                else p.price_open - sym_info.point * 100,
                sym_info.digits)
            # تأكد إن الـ SL بيحقق ربح فعلاً
            tick = mt5.symbol_info_tick(p.symbol)
            if tick:
                cur = tick.bid if p.type == 0 else tick.ask
                if (p.type == 0 and cur > lock_sl) or (p.type == 1 and cur < lock_sl):
                    r = safe_sltp(p.symbol, p.ticket, lock_sl, p.tp)
                    if r and r.retcode == mt5.TRADE_RETCODE_DONE:
                        log.info(f"🔒 Lock profit #{p.ticket} | SL→{lock_sl:.2f}")


def _cascade_step_reached(action, anchor_price, market_price, step_price):
    """True once price moved one full reinforcement step in trade direction."""
    action = str(action or "").upper()
    anchor = float(anchor_price or 0)
    market = float(market_price or 0)
    step = max(0.0, float(step_price or 0))
    if action == "BUY":
        return market - anchor >= step
    if action == "SELL":
        return anchor - market >= step
    return False


def _cascade_target_price(action, entry_price, target_distance, digits=2):
    """Exact price target for one reinforcement; the base trade never uses it."""
    action = str(action or "").upper()
    entry = float(entry_price or 0)
    distance = max(0.0, float(target_distance or 0))
    if action == "BUY":
        return round(entry + distance, int(digits))
    if action == "SELL":
        return round(entry - distance, int(digits))
    return 0.0


def _cascade_target_reached(action, executable_exit_price, target_price):
    """Direction-aware target check using the price that can actually close."""
    action = str(action or "").upper()
    current = float(executable_exit_price or 0)
    target = float(target_price or 0)
    if action == "BUY":
        return current >= target
    if action == "SELL":
        return current <= target
    return False


def _channel_direction_positions(chat_id, symbol, action):
    """Current positions owned by this channel, symbol and direction."""
    wanted_buy = str(action or "").upper() == "BUY"
    return [
        p for p in (mt5.positions_get(symbol=symbol) or [])
        if is_position_for_channel(p, chat_id)
        and ((int(getattr(p, "type", 0)) == 0) == wanted_buy)
    ]


def _get_explicit_cascade_context(chat_id, *, touch=False):
    """Return one fresh explicit cascade plan, never a stale/restarted plan."""
    try:
        cid = int(chat_id)
    except (TypeError, ValueError):
        return None
    now = _time_module.time()
    with _state_lock:
        state = _explicit_cascade_context.get(cid)
        if not isinstance(state, dict):
            return None
        if now > float(state.get("expires_at", 0) or 0):
            _explicit_cascade_context.pop(cid, None)
            return None
        if touch:
            state["updated_at"] = now
            state["expires_at"] = now + float(_EXPLICIT_CASCADE_TTL_SEC)
        return state


def _remember_explicit_cascade_context(
    chat_id, *, action, symbol, step_price, target_price,
    additions_goal, base_ticket, base_entry,
):
    """Arm only the lifecycle metadata for a deterministic full plan."""
    now = _time_module.time()
    state = {
        "chat_id": int(chat_id),
        "action": str(action or "").upper(),
        "symbol": str(symbol or ""),
        "step_price": max(0.01, float(step_price)),
        "target_price": max(0.01, float(target_price)),
        "additions_goal": max(1, min(int(additions_goal), 10)),
        "additions_opened": 0,
        "target_closed": 0,
        "base_ticket": int(base_ticket or 0),
        "base_entry": float(base_entry or 0),
        "anchor_price": float(base_entry or 0),
        "active_reinforcements": {},
        "closed_reinforcements": [],
        "status": "ACTIVE_BASE",
        "updated_at": now,
        "expires_at": now + float(_EXPLICIT_CASCADE_TTL_SEC),
    }
    with _state_lock:
        _explicit_cascade_context[int(chat_id)] = state
    return state


def _update_explicit_cascade_reference(
    chat_id, reference, *, step_price=None, additions_goal=None,
):
    """Refresh plan geometry from a descriptive restatement; opens no order."""
    state = _get_explicit_cascade_context(chat_id, touch=True)
    if not state:
        return False
    with _state_lock:
        state["anchor_price"] = float(reference)
        if step_price is not None:
            state["step_price"] = max(0.01, float(step_price))
        if additions_goal is not None:
            state["additions_goal"] = max(
                int(state.get("additions_opened", 0) or 0),
                max(1, min(int(additions_goal), 10)),
            )
    return True


def _register_cascade_reinforcement(
    chat_id, ticket, entry, target, *, source="AUTO", count_as_new=True,
):
    """Attach one plan-owned reinforcement to the shared target monitor."""
    state = _get_explicit_cascade_context(chat_id, touch=True)
    if not state:
        return False
    ticket = int(ticket or 0)
    if ticket <= 0:
        return False
    with _state_lock:
        active = state.setdefault("active_reinforcements", {})
        if ticket not in active and count_as_new:
            state["additions_opened"] = int(
                state.get("additions_opened", 0) or 0
            ) + 1
        active[ticket] = {
            "entry": float(entry),
            "target": float(target),
            "source": str(source),
        }
        state["anchor_price"] = float(entry)
        state["status"] = "REINFORCEMENTS_ACTIVE"
    return True


def _mark_cascade_reinforcement_closed(
    chat_id, ticket, *, reason, entry=None, target=None,
):
    """Keep enough plan history for an explicit re-entry command."""
    state = _get_explicit_cascade_context(chat_id, touch=True)
    if not state:
        return False
    ticket = int(ticket or 0)
    with _state_lock:
        item = state.setdefault("active_reinforcements", {}).pop(ticket, {})
        record = {
            "ticket": ticket,
            "entry": float(entry if entry is not None else item.get("entry", 0) or 0),
            "target": float(target if target is not None else item.get("target", 0) or 0),
            "reason": str(reason),
            "closed_at": _time_module.time(),
            "reentered": False,
        }
        state.setdefault("closed_reinforcements", []).append(record)
        if str(reason).startswith("target"):
            state["target_closed"] = int(state.get("target_closed", 0) or 0) + 1
    return True


def _select_cascade_reinforcement_positions(
    channel_positions, state=None, *, keep_entry=None,
):
    """Return plan additions while preserving exactly one base/runner."""
    positions = list(channel_positions or [])
    if not positions:
        return [], None
    base = None
    if keep_entry is not None:
        matched = _match_channel_items_by_entry(
            positions, float(keep_entry), tolerance=1.25
        )
        if matched:
            base = min(
                matched,
                key=lambda item: (
                    getattr(item, "time", 0), getattr(item, "ticket", 0)
                ),
            )
    if base is None and state:
        base_ticket = int(state.get("base_ticket", 0) or 0)
        base = next(
            (
                item for item in positions
                if int(getattr(item, "ticket", 0) or 0) == base_ticket
            ),
            None,
        )
    if base is None:
        base = min(
            positions,
            key=lambda item: (
                getattr(item, "time", 0), getattr(item, "ticket", 0)
            ),
        )
    return [
        item for item in positions
        if int(getattr(item, "ticket", 0) or 0)
        != int(getattr(base, "ticket", 0) or 0)
    ], base


def _schedule_runtime_coroutine(coro):
    """Schedule from either the asyncio thread or a management worker thread."""
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is not None:
        return running.create_task(coro)
    loop = globals().get("_runtime_loop")
    if loop is not None and loop.is_running():
        return asyncio.run_coroutine_threadsafe(coro, loop)
    try:
        coro.close()
    except Exception:
        pass
    return None


def execute_management_cmd(cmd, chat_id=None, target_ticket=None, audit_meta=None):
    import time as _t
    audit_meta = dict(audit_meta or {})

    def _stamp_entry_audit(sig):
        """Carry the originating Telegram receipt into direct context entries."""
        for key in (
            "_msg_id",
            "_sent_utc",
            "_received_utc",
            "_recv_epoch",
            "_telegram_lag_ms",
            "_market_on_arrival",
        ):
            if key in audit_meta:
                sig[key] = audit_meta[key]
        return sig

    def _entry_result(kind, attempted, succeeded, action=None, order_type=None,
                      signal_group_id=None):
        return {
            "entry_command": str(kind),
            "entries_attempted": int(attempted),
            "entries_succeeded": int(succeeded),
            "action": action,
            "order_type": order_type,
            "signal_group_id": signal_group_id,
        }

    # ── reverse_on_sl: سجّل الـ flag للقناة ─────────────────────────────────
    if cmd["type"] == "reverse_on_sl":
        _reverse_on_sl[chat_id] = {
            "action":  cmd["action"],
            "expires": _t.time() + 7200,  # 2 ساعة
        }
        log.info(f"🔄 Reverse on SL: لو ضرب استوب من القناة → {cmd['action']} | chat={chat_id}")
        return
    all_positions = mt5.positions_get() or []
    all_orders = mt5.orders_get() or []
    # ── استهداف صفقة واحدة أو مجموعة عقود من نفس Telegram message ────────
    if target_ticket:
        _targets = set(target_ticket) if isinstance(target_ticket, (list, tuple, set)) else {target_ticket}
        channel_positions = [p for p in all_positions if p.ticket in _targets]
        channel_orders = [o for o in all_orders if o.ticket in _targets]
        if not channel_positions and not channel_orders:
            log.warning(f"⚠️ ticket/order {_targets} غير موجود → fallback لكل صفقات القناة")
            channel_positions = [p for p in all_positions if is_position_for_channel(p, chat_id)]
            channel_orders = [o for o in all_orders if is_position_for_channel(o, chat_id)]
    else:
        channel_positions = [p for p in all_positions if is_position_for_channel(p, chat_id)]
        channel_orders = [o for o in all_orders if is_position_for_channel(o, chat_id)]

    if cmd["type"] in (
        "close_cascade_reinforcements",
        "close_cascade_reinforcements_at",
    ):
        cascade_state = _get_explicit_cascade_context(chat_id, touch=True)
        reinforcements, base = _select_cascade_reinforcement_positions(
            channel_positions,
            cascade_state,
            keep_entry=cmd.get("keep_entry"),
        )
        if not reinforcements:
            log.info(
                "ℹ️ مفيش تعزيزات مفتوحة للقناة — الأساسية محفوظة"
            )
            return
        target = (
            float(cmd.get("price") or 0)
            if cmd["type"] == "close_cascade_reinforcements_at"
            else 0.0
        )
        for position in reinforcements:
            ticket = int(getattr(position, "ticket", 0) or 0)
            entry = float(getattr(position, "price_open", 0) or 0)
            if target > 0:
                tick = mt5.symbol_info_tick(position.symbol)
                current = (
                    float(tick.bid if int(position.type) == 0 else tick.ask)
                    if tick else None
                )
                reached = bool(
                    current is not None
                    and (
                        (int(position.type) == 0 and current >= target)
                        or (int(position.type) != 0 and current <= target)
                    )
                )
                if cascade_state:
                    item = cascade_state.setdefault(
                        "active_reinforcements", {}
                    ).get(ticket)
                    if item is not None:
                        item["target"] = target
                if not reached:
                    result = safe_sltp(
                        position.symbol,
                        ticket,
                        getattr(position, "sl", 0),
                        target,
                        allow_explicit_tp=True,
                    )
                    ok = bool(
                        result and result.retcode in (
                            mt5.TRADE_RETCODE_DONE,
                            1,
                            10008,
                            getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025),
                        )
                    )
                    log.info(
                        f"✅ Reinforcement target {target} → #{ticket}"
                        if ok else
                        f"❌ Reinforcement target failed #{ticket}"
                    )
                    continue
            _, ok = _close_position_now(
                position,
                chat_id=chat_id,
                comment="CASCADE_ONLY",
            )
            if ok:
                _mark_cascade_reinforcement_closed(
                    chat_id,
                    ticket,
                    reason="channel_close_reinforcement",
                    entry=entry,
                    target=target or None,
                )
            log.info(
                f"✅ Reinforcement closed #{ticket}; "
                f"base #{getattr(base, 'ticket', '?')} kept"
                if ok else f"❌ Reinforcement close failed #{ticket}"
            )
        return

    if cmd["type"] == "reenter_closed_cascade_reinforcements":
        cascade_state = _get_explicit_cascade_context(chat_id, touch=True)
        if not cascade_state:
            log.info(
                "ℹ️ Re-entry ignored — no fresh explicit cascade plan"
            )
            return _entry_result(
                "reenter_closed_cascade_reinforcements", 0, 0
            )
        records = [
            item for item in cascade_state.get("closed_reinforcements", [])
            if not item.get("reentered")
        ][-4:]
        if not records:
            log.info("ℹ️ مفيش تعزيزات مقفلة مؤهلة لإعادة الدخول")
            return _entry_result(
                "reenter_closed_cascade_reinforcements", 0, 0,
                cascade_state.get("action"), "MARKET",
            )
        action = str(cascade_state.get("action") or "").upper()
        symbol = str(cascade_state.get("symbol") or get_gold_symbol())
        group_id = _signal_group_id(
            chat_id,
            audit_meta.get("_msg_id"),
            f"CASCADE_REENTRY:{action}:{len(records)}",
        )
        succeeded = 0
        for record in records:
            before = {
                int(getattr(p, "ticket", 0) or 0)
                for p in _channel_direction_positions(chat_id, symbol, action)
            }
            signal = _stamp_entry_audit({
                "symbol": symbol,
                "action": action,
                "order_type": "MARKET",
                "entry": None,
                "sl": None,
                "tp1": None,
                "tp2": None,
                "tp3": None,
                "tp4": None,
                "ch_comment": build_channel_comment(chat_id),
                "_force": True,
                "_explicit_additional": True,
                "_explicit_entry_intent": True,
                "_legacy_reason": "CASCADE_REENTRY",
            })
            _stamp_signal_group_budget([signal], chat_id, group_id)
            result = place(signal, chat_id=chat_id)
            if not result:
                continue
            refreshed = _channel_direction_positions(chat_id, symbol, action)
            new_position = max(
                [
                    p for p in refreshed
                    if int(getattr(p, "ticket", 0) or 0) not in before
                ],
                key=lambda p: (
                    getattr(p, "time", 0), getattr(p, "ticket", 0)
                ),
                default=None,
            )
            if new_position is not None:
                entry = float(getattr(new_position, "price_open", 0) or 0)
                info = mt5.symbol_info(symbol)
                target = _cascade_target_price(
                    action,
                    entry,
                    float(cascade_state.get("target_price", 4.0) or 4.0),
                    int(getattr(info, "digits", 2) or 2) if info else 2,
                )
                _register_cascade_reinforcement(
                    chat_id,
                    int(new_position.ticket),
                    entry,
                    target,
                    source="REENTRY",
                    count_as_new=False,
                )
            record["reentered"] = True
            succeeded += 1
        log.info(
            f"🔁 Cascade reinforcements re-entry | "
            f"{succeeded}/{len(records)} {action} risk="
            f"${_max_loss_for_channel(chat_id):.2f}/order"
        )
        return _entry_result(
            "reenter_closed_cascade_reinforcements",
            len(records),
            succeeded,
            action,
            "MARKET",
            group_id,
        )

    if cmd["type"] == "close_pips":
        pips = max(0.0, float(cmd.get("pips") or 0))
        if not channel_positions and not channel_orders:
            log.info("ℹ️ مفيش صفقة أو أمر معلّق للقناة دي")
            return
        for p in channel_positions:
            pip_size = _gold_pip_size(p.symbol)
            tp_price = round(
                float(p.price_open) + pips * pip_size if p.type == 0
                else float(p.price_open) - pips * pip_size,
                int(getattr(mt5.symbol_info(p.symbol), "digits", 2) or 2))
            tick = mt5.symbol_info_tick(p.symbol)
            cur = (tick.bid if p.type == 0 else tick.ask) if tick else None
            reached = cur is not None and ((p.type == 0 and cur >= tp_price) or (p.type != 0 and cur <= tp_price))
            if reached:
                _, ok = _close_position_now(p, chat_id=chat_id, comment="PIP_EXIT")
                log.info(f"✅ {pips:g} pips already reached → closed #{p.ticket}" if ok
                         else f"❌ {pips:g} pips immediate close failed #{p.ticket}")
            else:
                r = safe_sltp(p.symbol, p.ticket, p.sl, tp_price, allow_explicit_tp=True)
                ok = bool(r and r.retcode in (mt5.TRADE_RETCODE_DONE, 1, 10008, getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025)))
                log.info(f"✅ TP {pips:g} pips → {tp_price} for #{p.ticket}" if ok
                         else f"❌ TP pips update failed #{p.ticket}")
        for o in channel_orders:
            pip_size = _gold_pip_size(o.symbol)
            tp_price = round(
                float(o.price_open) + pips * pip_size if _mt5_obj_action(o) == "BUY"
                else float(o.price_open) - pips * pip_size,
                int(getattr(mt5.symbol_info(o.symbol), "digits", 2) or 2))
            _, ok = _modify_pending_order(o, tp=tp_price)
            log.info(f"✅ Pending TP {pips:g} pips → {tp_price} for #{o.ticket}" if ok
                     else f"❌ Pending TP pips update failed #{o.ticket}")
        return

    if cmd["type"] in (
        "attach_tp_by_entry",
        "close_entry_at",
        "close_entries_at",
    ):
        entries = [
            float(value)
            for value in (
                cmd.get("entries")
                if cmd.get("type") == "close_entries_at"
                else [cmd.get("entry")]
            )
            if value is not None
        ]
        target = float(cmd.get("price") or 0)
        pos_matches = []
        ord_matches = []
        for entry in entries:
            pos_matches.extend(
                _match_channel_items_by_entry(channel_positions, entry)
            )
            ord_matches.extend(
                _match_channel_items_by_entry(channel_orders, entry)
            )
        pos_matches = list(
            {int(item.ticket): item for item in pos_matches}.values()
        )
        ord_matches = list(
            {int(item.ticket): item for item in ord_matches}.values()
        )
        if not pos_matches and not ord_matches:
            log.info(f"ℹ️ مفيش صفقة/أمر للقناة قريب من دخول {entries}")
            return
        cascade_state = _get_explicit_cascade_context(chat_id, touch=True)
        for p in pos_matches:
            entry = float(getattr(p, "price_open", 0) or 0)
            if cascade_state:
                cascade_item = cascade_state.setdefault(
                    "active_reinforcements", {}
                ).get(int(p.ticket))
                if cascade_item is not None:
                    cascade_item["target"] = target
                    cascade_item["target_source"] = "CHANNEL_OVERRIDE"
                    log.info(
                        f"🎯 Cascade target override #{p.ticket} | "
                        f"entry={entry} target={target}"
                    )
            tick = mt5.symbol_info_tick(p.symbol)
            cur = (tick.bid if p.type == 0 else tick.ask) if tick else None
            reached = cur is not None and ((p.type == 0 and cur >= target) or (p.type != 0 and cur <= target))
            if reached:
                _, ok = _close_position_now(p, chat_id=chat_id, comment="ENTRY_TP")
                if ok and cascade_state and int(p.ticket) in cascade_state.get(
                    "active_reinforcements", {}
                ):
                    _mark_cascade_reinforcement_closed(
                        chat_id,
                        int(p.ticket),
                        reason="target_channel_override",
                        entry=entry,
                        target=target,
                    )
                log.info(f"✅ Target {target} reached → closed entry {entry} #{p.ticket}" if ok
                         else f"❌ Targeted close failed entry {entry} #{p.ticket}")
            else:
                r = safe_sltp(p.symbol, p.ticket, p.sl, target, allow_explicit_tp=True)
                ok = bool(r and r.retcode in (mt5.TRADE_RETCODE_DONE, 1, 10008, getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025)))
                log.info(f"✅ Target {target} attached to entry {entry} #{p.ticket}" if ok
                         else f"❌ Target attach failed entry {entry} #{p.ticket}")
        for o in ord_matches:
            entry = float(getattr(o, "price_open", 0) or 0)
            _, ok = _modify_pending_order(o, tp=target)
            log.info(f"✅ Target {target} attached to pending entry {entry} #{o.ticket}" if ok
                     else f"❌ Pending target attach failed entry {entry} #{o.ticket}")
        return

    if cmd["type"] == "close_entry_now":
        entry = float(cmd.get("entry") or 0)
        pos_matches = _match_channel_items_by_entry(channel_positions, entry)
        ord_matches = _match_channel_items_by_entry(channel_orders, entry)
        if not pos_matches and not ord_matches:
            log.info(f"ℹ️ مفيش صفقة/أمر للقناة قريب من دخول {entry}")
            return
        for p in pos_matches:
            _, ok = _close_position_now(p, chat_id=chat_id, comment="ENTRY_NOW")
            log.info(f"✅ Closed entry {entry} #{p.ticket}" if ok else f"❌ Close failed entry {entry} #{p.ticket}")
        for o in ord_matches:
            r = _mt5_order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": int(o.ticket)})
            ok = bool(r and r.retcode in (mt5.TRADE_RETCODE_DONE, 1, 10008))
            log.info(f"✅ Removed pending entry {entry} #{o.ticket}" if ok else f"❌ Remove pending failed #{o.ticket}")
        return

    if cmd["type"] == "entry_at_price":
        price = float(cmd.get("price") or 0)
        action = str(cmd.get("action") or "BUY").upper()
        if price > 0 and action in ("BUY", "SELL"):
            sig = {"symbol": get_gold_symbol(), "action": action, "order_type": "LIMIT",
                   "entry": price, "sl": None, "tp1": None, "tp2": None,
                   "tp3": None, "tp4": None, "ch_comment": build_channel_comment(chat_id),
                   "_explicit_additional": True, "_legacy_reason": "ENTRY_AT_PRICE"}
            _stamp_entry_audit(sig)
            group_id = _signal_group_id(
                chat_id, audit_meta.get("_msg_id"), f"ENTRY_AT_PRICE:{action}:{price}"
            )
            _stamp_signal_group_budget([sig], chat_id, group_id)
            placed = bool(place(sig, chat_id=chat_id))
            return _entry_result(
                "entry_at_price", 1, int(placed), action, "LIMIT", group_id
            )
        return _entry_result("entry_at_price", 0, 0, action, "LIMIT")
    elif cmd["type"] == "modify_sl_pips":
        pips = max(0.0, float(cmd.get("pips") or 0))
        for p in channel_positions:
            info = mt5.symbol_info(p.symbol)
            if not info or pips <= 0:
                continue
            # Preserve the old intent: move the stop toward profit by N pips.
            pip_value = max(float(info.point or 0.01) * 10.0, float(info.point or 0.01))
            dist = pips * pip_value
            if p.type == 0:
                new_sl = (float(p.sl) + dist) if float(p.sl or 0) > 0 else (float(p.price_open) - dist)
            else:
                new_sl = (float(p.sl) - dist) if float(p.sl or 0) > 0 else (float(p.price_open) + dist)
            new_sl = round(new_sl, int(getattr(info, "digits", 2) or 2))
            r = safe_sltp(p.symbol, p.ticket, new_sl, p.tp)
            if r and r.retcode in (mt5.TRADE_RETCODE_DONE, 1, 10008, getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025)):
                log.info(f"✅ SL moved {pips:g} pips #{p.ticket} → {new_sl}")
        return
    elif cmd["type"] == "reinforce":
        count = max(1, min(int(cmd.get("count") or 1), 3))
        cascade_state = (
            _get_explicit_cascade_context(chat_id, touch=True)
            if cmd.get("_cascade_manual") else None
        )
        requested_action = str(cmd.get("action") or "").upper()
        latest = max(channel_positions, key=lambda p: getattr(p, "time", 0), default=None)
        if cascade_state:
            requested_action = str(
                cascade_state.get("action") or requested_action
            ).upper()
            remaining = max(
                0,
                int(cascade_state.get("additions_goal", 0) or 0)
                - int(cascade_state.get("additions_opened", 0) or 0),
            )
            count = min(count, remaining)
            if count <= 0:
                log.info(
                    "ℹ️ Explicit reinforcement ignored — four planned "
                    "additions already opened; use the explicit re-entry command"
                )
                return _entry_result(
                    "reinforce", 0, 0, requested_action, "MARKET"
                )
        if requested_action not in ("BUY", "SELL"):
            requested_action = _mt5_obj_action(latest) if latest else None
        if requested_action not in ("BUY", "SELL"):
            ctx = _channel_trade_context.get(chat_id, {})
            requested_action = ctx.get("action")
        if requested_action not in ("BUY", "SELL"):
            log.info("ℹ️ Reinforce ignored — no channel direction context")
            return
        symbol = (
            (cascade_state or {}).get("symbol")
            or getattr(latest, "symbol", None)
            or get_gold_symbol()
        )
        reinforce_sigs = [
            _stamp_entry_audit({
                "symbol": symbol, "action": requested_action,
                "order_type": "MARKET", "entry": None,
                # A fresh manual reinforcement receives its own full $7 risk
                # cap from its actual fill; never inherit a stale base stop.
                "sl": None if cascade_state else (
                    getattr(latest, "sl", None) if latest else None
                ),
                "tp1": None, "tp2": None, "tp3": None, "tp4": None,
                "ch_comment": build_channel_comment(chat_id), "_force": True,
                "_explicit_additional": True,
                "_legacy_reason": (
                    "CASCADE_MANUAL_REINFORCEMENT"
                    if cascade_state else "REINFORCE"
                ),
                "_explicit_entry_intent": True,
            })
            for _ in range(count)
        ]
        _reinforce_group = _signal_group_id(
            chat_id, audit_meta.get("_msg_id"),
            f"REINFORCE:{requested_action}:{count}"
        )
        _stamp_signal_group_budget(
            reinforce_sigs, chat_id, _reinforce_group
        )
        succeeded = 0
        for idx, sig in enumerate(reinforce_sigs):
            before_tickets = (
                {
                    int(getattr(p, "ticket", 0) or 0)
                    for p in _channel_direction_positions(
                        chat_id, symbol, requested_action
                    )
                }
                if cascade_state else set()
            )
            result = place(sig, chat_id=chat_id)
            succeeded += int(bool(result))
            if result and cascade_state:
                refreshed = _channel_direction_positions(
                    chat_id, symbol, requested_action
                )
                new_position = max(
                    [
                        p for p in refreshed
                        if int(getattr(p, "ticket", 0) or 0)
                        not in before_tickets
                    ],
                    key=lambda p: (
                        getattr(p, "time", 0), getattr(p, "ticket", 0)
                    ),
                    default=None,
                )
                if new_position is not None:
                    entry = float(
                        getattr(new_position, "price_open", 0) or 0
                    )
                    info = mt5.symbol_info(symbol)
                    target = _cascade_target_price(
                        requested_action,
                        entry,
                        float(cascade_state.get("target_price", 4.0) or 4.0),
                        int(getattr(info, "digits", 2) or 2) if info else 2,
                    )
                    _register_cascade_reinforcement(
                        chat_id,
                        int(new_position.ticket),
                        entry,
                        target,
                        source="MANUAL",
                    )
                    log.info(
                        f"🎯 Manual cascade target #{new_position.ticket} "
                        f"→ {target}"
                    )
            log.info(f"✅ Reinforce {idx+1}/{count} {requested_action}" if result else
                     f"❌ Reinforce {idx+1}/{count} failed")
        return _entry_result(
            "reinforce", count, succeeded, requested_action, "MARKET",
            _reinforce_group,
        )
    elif cmd["type"] == "execute_pending_market":
        # Convert only this channel's pending orders. No duplicate reinforcement.
        if channel_orders:
            attempted = 0
            succeeded = 0
            executed_action = None
            group_id = _signal_group_id(
                chat_id, audit_meta.get("_msg_id"), "EXECUTE_PENDING_MARKET"
            )
            for o in list(channel_orders):
                action = _mt5_obj_action(o)
                if action not in ("BUY", "SELL"):
                    continue
                attempted += 1
                executed_action = action
                remove = _mt5_order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
                if not remove or remove.retcode not in (mt5.TRADE_RETCODE_DONE, 1, 10008):
                    log.warning(f"⚠️ Pending #{o.ticket} cancellation failed — no market replacement")
                    continue
                sig = {"symbol": o.symbol, "action": action, "order_type": "MARKET",
                       "entry": None, "sl": float(getattr(o, "sl", 0) or 0) or None,
                       "tp1": None, "tp2": None, "tp3": None, "tp4": None,
                       "ch_comment": build_channel_comment(chat_id), "_force": True,
                       "_explicit_additional": True, "_legacy_reason": "YALLA_EXECUTE",
                       "_explicit_entry_intent": True}
                _stamp_entry_audit(sig)
                _stamp_signal_group_budget([sig], chat_id, group_id)
                placed = bool(place(sig, chat_id=chat_id))
                succeeded += int(placed)
                log.info(
                    f"⚡ Pending #{o.ticket} → MARKET {action}"
                    if placed else
                    f"❌ Pending #{o.ticket} market replacement failed"
                )
            return _entry_result(
                "execute_pending_market", attempted, succeeded,
                executed_action, "MARKET", group_id,
            )
        else:
            return execute_management_cmd(
                {"type": "reinforce", "count": 1},
                chat_id=chat_id,
                target_ticket=target_ticket,
                audit_meta=audit_meta,
            )
    elif cmd["type"] == "start_cascade":
        existing_task = _cascade_tasks.get(chat_id)
        if existing_task is not None and not existing_task.done():
            log.info(f"⏭️ Cascade already running [{CHANNELS.get(chat_id, chat_id)}]")
            return
        _cascade_tasks.pop(chat_id, None)
        latest = max(
            channel_positions,
            key=lambda p: getattr(p, "time", 0),
            default=None,
        )
        action = str(cmd.get("action") or "").upper()
        if action not in ("BUY", "SELL"):
            action = _mt5_obj_action(latest) if latest else _channel_trade_context.get(chat_id, {}).get("action")
        if action not in ("BUY", "SELL"):
            log.info("ℹ️ Cascade ignored — no channel direction context")
            return
        symbol = getattr(latest, "symbol", None) or get_gold_symbol()
        info = mt5.symbol_info(symbol)
        digits = int(getattr(info, "digits", 2) or 2) if info else 2
        legacy_pips = max(
            1.0,
            min(float(cmd.get("pips") or cmd.get("step_pips") or 25), 500.0),
        )
        legacy_tp_pips = max(
            1.0,
            min(float(cmd.get("tp_pips") or cmd.get("target_pips") or 35), 500.0),
        )
        step_price = max(
            0.01,
            float(
                cmd.get("step_price")
                or legacy_pips * _gold_pip_size(symbol)
            ),
        )
        target_price = max(
            0.01,
            float(
                cmd.get("target_price")
                or legacy_tp_pips * _gold_pip_size(symbol)
            ),
        )
        if cmd.get("reinforcements") is not None:
            additions = max(1, min(int(cmd.get("reinforcements")), 10))
        else:
            # Legacy ``levels`` counted the already-open base trade.
            legacy_levels = max(2, min(int(cmd.get("levels") or 4), 10))
            additions = legacy_levels - 1
        open_base = bool(cmd.get("open_base", False))
        keep_base_runner = bool(cmd.get("keep_base_runner", True))

        same_direction = _channel_direction_positions(chat_id, symbol, action)
        base = min(
            same_direction,
            key=lambda p: (
                getattr(p, "time", 0),
                getattr(p, "ticket", 0),
            ),
            default=None,
        )
        base_attempted = 0
        base_succeeded = 0
        if base is None and open_base:
            base_attempted = 1
            before_tickets = {
                int(getattr(p, "ticket", 0) or 0)
                for p in same_direction
            }
            base_sig = _stamp_entry_audit({
                "symbol": symbol,
                "action": action,
                "order_type": "MARKET",
                "entry": None,
                "sl": None,
                "tp1": None,
                "tp2": None,
                "tp3": None,
                "tp4": None,
                "ch_comment": build_channel_comment(chat_id),
                "_force": True,
                "_explicit_additional": True,
                "_explicit_entry_intent": True,
                "_legacy_reason": "CASCADE_BASE",
            })
            base_group = _signal_group_id(
                chat_id,
                audit_meta.get("_msg_id"),
                f"CASCADE_BASE:{action}",
            )
            _stamp_signal_group_budget([base_sig], chat_id, base_group)
            base_result = place(base_sig, chat_id=chat_id)
            if base_result:
                refreshed = _channel_direction_positions(
                    chat_id, symbol, action
                )
                new_positions = [
                    p for p in refreshed
                    if int(getattr(p, "ticket", 0) or 0)
                    not in before_tickets
                ]
                base = max(
                    new_positions or refreshed,
                    key=lambda p: (
                        getattr(p, "time", 0),
                        getattr(p, "ticket", 0),
                    ),
                    default=None,
                )
                base_succeeded = int(base is not None)
            if base is None:
                log.warning(
                    f"❌ Explicit cascade base failed "
                    f"[{CHANNELS.get(chat_id, chat_id)}] — monitor not armed"
                )
                return _entry_result(
                    "start_cascade",
                    base_attempted,
                    base_succeeded,
                    action,
                    "MARKET",
                    base_group,
                )

        if base is None:
            log.info(
                f"ℹ️ Cascade ignored [{CHANNELS.get(chat_id, chat_id)}] — "
                "no same-direction base trade"
            )
            return

        base_ticket = int(getattr(base, "ticket", 0) or 0)
        base_entry = float(getattr(base, "price_open", 0) or 0)
        cascade_state = _remember_explicit_cascade_context(
            chat_id,
            action=action,
            symbol=symbol,
            step_price=step_price,
            target_price=target_price,
            additions_goal=additions,
            base_ticket=base_ticket,
            base_entry=base_entry,
        )
        tmpl = {"symbol": symbol, "action": action, "order_type": "MARKET",
                "entry": None, "sl": None,
                "tp1": None, "tp2": None, "tp3": None, "tp4": None,
                "ch_comment": build_channel_comment(chat_id), "_force": True,
                "_explicit_additional": True,
                "_explicit_entry_intent": True,
                "_legacy_reason": "CASCADE_REINFORCEMENT"}
        task = _schedule_runtime_coroutine(cascade_monitor(
            chat_id,
            symbol,
            action,
            step_price,
            additions,
            tmpl,
            target_distance=target_price,
            base_ticket=base_ticket,
            anchor_price=base_entry,
            keep_base_runner=keep_base_runner,
        ))
        if task is None:
            _explicit_cascade_context.pop(int(chat_id), None)
            log.warning(
                "⚠️ Cascade command ignored — runtime event loop unavailable"
            )
            return _entry_result(
                "start_cascade",
                base_attempted,
                base_succeeded,
                action,
                "MARKET",
                None,
            )
        _cascade_tasks[chat_id] = task
        log.info(
            f"🔁 Explicit cascade START "
            f"[{CHANNELS.get(chat_id, chat_id)}] | {action} "
            f"base=#{base_ticket}@{base_entry:.{digits}f} "
            f"additions={additions} step=${step_price:.2f} "
            f"target=${target_price:.2f} "
            f"base_runner={'YES' if keep_base_runner else 'NO'} "
            f"risk=${_max_loss_for_channel(chat_id):.2f}/order"
        )
        return _entry_result(
            "start_cascade",
            base_attempted,
            base_succeeded,
            action,
            "MARKET",
            None,
        )
    elif cmd["type"] == "close_all":
        if not channel_positions:
            log.info("ℹ️ مفيش صفقات للقناة دي"); return
        for p in channel_positions:
            tick = mt5.symbol_info_tick(p.symbol)
            if not tick: continue
            price = tick.bid if p.type == 0 else tick.ask
            req = {"action":mt5.TRADE_ACTION_DEAL,"symbol":p.symbol,"volume":p.volume,
                   "type":mt5.ORDER_TYPE_SELL if p.type == 0 else mt5.ORDER_TYPE_BUY,
                   "position":p.ticket,"price":price,"deviation":20,
                   "magic":get_channel_magic(chat_id) if chat_id else 20240101,
                   "comment":f"{BOT_TAG}CLS","type_time":mt5.ORDER_TIME_GTC}
            closed = False
            for filling in [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN]:
                req["type_filling"] = filling
                r = _mt5_order_send(req)
                if r and r.retcode == mt5.TRADE_RETCODE_DONE:
                    log.info(f"✅ Closed {p.ticket}"); closed = True; break
            if not closed: log.error(f"❌ Close failed {p.ticket}")
    elif cmd["type"] in ["close_at","exit_at","modify_tp"]:
        base_price = cmd.get("price")
        if not channel_positions and not channel_orders:
            log.info("ℹ️ مفيش صفقة أو أمر معلّق للقناة دي")
            return
        for p in channel_positions:
            price = base_price
            if cmd.get("pips"):
                info = mt5.symbol_info(p.symbol); tick = mt5.symbol_info_tick(p.symbol)
                cp = tick.ask if p.type == 0 else tick.bid
                price = round(cp + cmd["pips"]*info.point*100 if p.type == 0 else cp - cmd["pips"]*info.point*100, info.digits)
            elif cmd.get("price2"):
                p1, p2 = cmd["price"], cmd["price2"]
                price = p2 if p.type == 0 else p1
            _allow_tp = chat_id in CONTEXTUAL_SHORT_PRICE_CHANNELS
            # لو الرسالة وصلت متأخرة والسعر حقق الهدف بالفعل، اقفل فوراً بدل
            # إرسال TP غير صالح وترك الصفقة مفتوحة.
            _tick_exit = mt5.symbol_info_tick(p.symbol)
            _cur_exit = ((_tick_exit.bid if p.type == 0 else _tick_exit.ask)
                         if _tick_exit else None)
            _already_reached = bool(_allow_tp and _cur_exit is not None and
                                    ((p.type == 0 and _cur_exit >= price) or
                                     (p.type != 0 and _cur_exit <= price)))
            if _already_reached:
                r, _ok = _close_position_now(p, chat_id=chat_id, comment="CTXEXIT")
                log.info(f"✅ Target {price} already reached → closed position #{p.ticket} @ {_cur_exit}" if _ok
                         else f"❌ Immediate target close failed position #{p.ticket}")
            else:
                r = safe_sltp(p.symbol, p.ticket, p.sl, price, allow_explicit_tp=_allow_tp)
                _ok = bool(r and r.retcode in (mt5.TRADE_RETCODE_DONE, 1, 10008, getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025)))
                log.info(f"✅ EXIT@{price} → position #{p.ticket}" if _ok else f"❌ EXIT update failed position #{p.ticket}")
        for o in channel_orders:
            price = base_price
            if cmd.get("price2"):
                p1, p2 = cmd["price"], cmd["price2"]
                price = p2 if _mt5_obj_action(o) == "BUY" else p1
            r, ok = _modify_pending_order(o, tp=price)
            log.info(f"✅ EXIT@{price} → pending #{o.ticket}" if ok else f"❌ EXIT update failed pending #{o.ticket}")
    elif cmd["type"] == "modify_sl":
        if not channel_positions and not channel_orders:
            log.info("ℹ️ مفيش صفقة أو أمر معلّق للقناة دي")
            return
        for p in channel_positions:
            r = safe_sltp(p.symbol, p.ticket, cmd["price"], p.tp)
            _ok = bool(r and r.retcode in (mt5.TRADE_RETCODE_DONE, 1, 10008, getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025)))
            log.info(f"✅ SL → {cmd['price']} for position #{p.ticket}" if _ok else f"❌ SL update failed position #{p.ticket}")
        for o in channel_orders:
            r, ok = _modify_pending_order(o, sl=cmd["price"])
            log.info(f"✅ SL → {cmd['price']} for pending #{o.ticket}" if ok else f"❌ SL update failed pending #{o.ticket}")
    elif cmd["type"] == "breakeven":
        if not channel_positions:
            log.info("ℹ️ Breakeven ignored — no open position for this channel")
            return
        for p in channel_positions:
            trail_state = _trailing_state.get(p.ticket)
            if trail_state and trail_state.get("idx", 0) > 0:
                tps = trail_state.get("tps", [])
                last_idx = trail_state.get("idx", 0) - 1
                desired_be = tps[last_idx] if last_idx < len(tps) else p.price_open
            else:
                desired_be = p.price_open
            # Without the optional TP ladder desired_be is exactly price_open.
            # Keep the helper generic for restored states that still carry a
            # ladder reference.
            if desired_be != p.price_open:
                be_price, _ = _safe_breakeven_target(p, desired_be)
                if be_price is not None:
                    r = safe_sltp(p.symbol, p.ticket, be_price, p.tp)
                    if r and r.retcode in (
                        mt5.TRADE_RETCODE_DONE,
                        1,
                        10008,
                        getattr(mt5, 'TRADE_RETCODE_NO_CHANGES', 10025),
                    ):
                        log.info(f"✅ Breakeven #{p.ticket} | SL → {be_price}")
                        continue
            _apply_breakeven_instruction(p)


def _release_lock(timer, key):
    """إطلاق Lock فوراً عند الفشل"""
    timer.cancel(); _placing_lock.discard(key)

def _audit_trend(symbol, timeframe, bars=40):
    """Small, deterministic trend snapshot: EMA9 vs EMA21 and last close."""
    try:
        rates = mt5.copy_rates_from_pos(symbol, timeframe, 0, bars)
        if rates is None or len(rates) < 22:
            return "UNKNOWN"
        closes = [float(x['close']) for x in rates]
        def ema(vals, n):
            k = 2.0/(n+1.0); v = vals[0]
            for x in vals[1:]: v = x*k + v*(1-k)
            return v
        e9, e21 = ema(closes[-30:],9), ema(closes[-30:],21)
        if e9 > e21 and closes[-1] >= e9: return "BULLISH"
        if e9 < e21 and closes[-1] <= e9: return "BEARISH"
        return "SIDEWAYS"
    except Exception:
        return "UNKNOWN"

def _channel_performance_gate(chat_id, ch_name):
    """Auto-pause only after >=10 closed trades. Small samples continue normally."""
    try:
        from channel_guard import evaluate_channel
        return evaluate_channel(mt5, BOT_TAG, chat_id, ch_name,
            build_channel_comment(chat_id),
            min_trades=10,
            min_win_rate=None,              # informational only — never pauses by itself
            min_profit_factor=0.80,         # statistical pause requires Net<0 AND PF<0.80
            stat_min_trades=20,
            pause_hours=24,
            max_consecutive_losses=999,     # V58: four-loss / two-hour pause is handled locally
            evaluation_days=7,
            max_recent_trades=30,
            be_tolerance=0.10,
            logger=log)
    except Exception as e:
        log.warning(f"⚠️ Channel guard unavailable [{ch_name}] ID={chat_id}: {e} — execution allowed")
        return True, "guard_error"

def _apply_retest_zone_arrival_policy(sig, chat_id=None):
    """Resolve one-order retest zones safely at the moment of execution.

    Pending before the zone: keep one LIMIT at the first-touch edge.
    Already inside the zone: execute one MARKET order (the condition is met).
    Price has crossed beyond the full zone: reject instead of chasing.
    """
    if sig.get("order_type") != "LIMIT" or not sig.get("_entry_zone_one_order"):
        return True
    try:
        low = float(sig.get("_entry_zone_low"))
        high = float(sig.get("_entry_zone_high"))
    except (TypeError, ValueError):
        return True
    if low > high:
        low, high = high, low
    action = str(sig.get("action") or "").upper()
    if action not in ("BUY", "SELL"):
        return False
    tick = mt5.symbol_info_tick(sig.get("symbol"))
    if not tick:
        return True  # normal execution path will handle the missing tick/reconnect
    current = float(tick.ask if action == "BUY" else tick.bid)
    info = mt5.symbol_info(sig.get("symbol"))
    point = float(getattr(info, "point", 0.01) or 0.01) if info else 0.01
    broker_near = max(
        0.25,
        (float(getattr(info, "trade_stops_level", 0) or 0) + 2.0) * point
        if info else 0.25,
    )
    ch_name = CHANNEL_LABELS.get(chat_id, CHANNELS.get(chat_id, str(chat_id)))
    in_or_broker_near = (
        low <= current <= high + broker_near
        if action == "BUY"
        else low - broker_near <= current <= high
    )
    if in_or_broker_near:
        sig["order_type"] = "MARKET"
        sig["entry"] = high if action == "BUY" else low
        sig["_zone_triggered_on_arrival"] = True
        log.info(f"🎯 Retest zone active on arrival [{ch_name}] | {action} "
                 f"market={current:.2f} zone={low:.2f}-{high:.2f} "
                 f"broker_near={broker_near:.2f} → one MARKET order")
        return True
    if (action == "BUY" and current < low) or (action == "SELL" and current > high):
        log.warning(f"⏭️ Retest zone already missed [{ch_name}] | {action} "
                    f"market={current:.2f} zone={low:.2f}-{high:.2f} — no chase")
        return False
    # Not reached yet: one pending order at the first-touch edge.
    sig["entry"] = high if action == "BUY" else low
    log.info(f"🧭 Retest zone pending [{ch_name}] | {action} LIMIT "
             f"zone={low:.2f}-{high:.2f} entry={sig['entry']:.2f} one_order=True")
    return True



def _margin_preflight(symbol: str, mt5_order_type: int, volume: float, price: float):
    """Return (ok, required, free) before sending a new MT5 order."""
    now = _time_module.time()
    blocked_until = float(_margin_blocked_until.get(BOT_TAG, 0.0) or 0.0)
    if blocked_until > now:
        return False, None, None
    try:
        account = mt5.account_info()
        if not account:
            return True, None, None
        required = mt5.order_calc_margin(mt5_order_type, symbol, float(volume), float(price))
        if required is None:
            return True, None, float(getattr(account, "margin_free", 0) or 0)
        required = max(0.0, float(required))
        free = max(0.0, float(getattr(account, "margin_free", 0) or 0))
        reserve = max(0.50, required * 0.05)
        if free + 1e-9 < required + reserve:
            _margin_blocked_until[BOT_TAG] = now + max(60.0, float(MARGIN_RETRY_COOLDOWN_SEC))
            return False, required, free
        return True, required, free
    except Exception as exc:
        log.debug(f"margin preflight unavailable: {exc}")
        return True, None, None


def place(sig, chat_id=None):
    """Serialize admission for channels that share one source exposure cap."""
    try:
        clustered = int(chat_id) in _SOURCE_CLUSTER_BY_CHANNEL
    except (TypeError, ValueError):
        clustered = False
    if clustered:
        with _source_cluster_admission_lock:
            return _place_impl(sig, chat_id)
    return _place_impl(sig, chat_id)


def _place_impl(sig, chat_id=None):
    def _reject(category, reason):
        sig["_reject_category"] = str(category or "execution_guard")
        sig["_reject_reason"] = str(reason or "place_failed")
        return False

    validate(sig)
    # ── حارس: لو validate() ألغى الـ action (إشارة بدون بيانات) → لا تنفّذ ──
    # بدون ده كان place() بيكمل بـ action=None ويفتح SELL بالغلط
    if not sig.get("action"):
        log.debug("⏭️ place: action=None بعد validate ← تجاهل (مفيش entry/sl/tp)")
        return _reject("parse_validation", "action_removed_by_validate")
    try:
        _place_terminal = mt5.terminal_info()
        _place_account = mt5.account_info()
        _place_auth_ok, _place_auth_reason = _mt5_session_verdict(
            MT5_LOGIN, _place_account, _place_terminal)
    except Exception as _place_auth_exc:
        _place_auth_ok = False
        _place_auth_reason = f"auth_check_error:{_place_auth_exc}"
    if not _place_auth_ok:
        log.warning(
            f"⚠️ MT5 غير موثّق للحساب المطلوب ({_place_auth_reason})، "
            "جاري تسجيل الدخول الصريح..."
        )
        if not connect_mt5():
            log.error("❌ فشل تسجيل/إعادة اتصال MT5 — الأمر مرفوض fail-closed")
            return _reject("mt5_auth", f"reconnect_failed:{_place_auth_reason}")
    _trade_snapshot = _mt5_trade_readiness_snapshot()
    if not _trade_snapshot.get("ready"):
        _trade_reason = str(_trade_snapshot.get("reason") or "mt5_not_trade_ready")
        log.warning(
            f"⛔ MT5 process alive but not trade-ready [{BOT_TAG}] | "
            f"reason={_trade_reason} — order rejected fail-closed"
        )
        return _reject("mt5_trade_ready", _trade_reason)
    channel_magic   = get_channel_magic(chat_id) if chat_id is not None else 20240101
    channel_comment = build_channel_comment(chat_id) if chat_id is not None else f"{BOT_TAG}UNK"
    symbol = sig["symbol"]; action = sig["action"]
    if chat_id in SHADOW_CHANNELS:
        log.info(
            f"👤 SHADOW entry blocked [{CHANNEL_LABELS.get(chat_id, chat_id)}] | "
            f"{action} {symbol} — parsed and measured, no MT5 order"
        )
        return _reject("shadow_policy", "channel_in_shadow_mode")
    if not _apply_retest_zone_arrival_policy(sig, chat_id):
        return _reject("late_entry", "retest_zone_arrival_policy")
    # The zone policy may convert LIMIT to MARKET, but direction/symbol stay unchanged.
    _ch_real_name = CHANNEL_LABELS.get(chat_id, CHANNELS.get(chat_id, str(chat_id)))
    _pause_rem = _channel_loss_pause_remaining(chat_id)
    if _pause_rem > 0:
        log.warning(f"⏸️ Channel paused after 4 consecutive losses [{_ch_real_name}] — "
                    f"{int(_pause_rem//60)}m remaining; bot/other channels continue")
        return _reject("channel_pause", "four_loss_pause")
    if chat_id not in BYPASS_DAILY_LOSS and not check_daily_loss():
        log.warning(
            f"⛔ Central daily-loss gate [{_ch_real_name}] — no new order"
        )
        return _reject("daily_loss", "daily_loss_limit")
    if chat_id is None:
        _performance_ok, _performance_reason = True, "no_channel_context"
    else:
        try:
            _performance_ok, _performance_reason = _channel_performance_gate(
                chat_id, _ch_real_name
            )
        except Exception as _performance_exc:
            _performance_ok = False
            _performance_reason = f"performance_check_error:{_performance_exc}"
    if not _performance_ok:
        log.warning(
            f"⛔ Central performance gate [{_ch_real_name}] | "
            f"{_performance_reason}"
        )
        return _reject("performance_guard", _performance_reason)
    _channel_blocked, _channel_reason, _channel_details = (
        _channel_exposure_verdict(chat_id)
    )
    if _channel_blocked:
        log.warning(
            f"⛔ Central channel exposure blocked [{_ch_real_name}] | "
            f"open={_channel_details.get('count')}/"
            f"{_channel_details.get('max_open')} reason={_channel_reason} "
            "— fail-closed"
        )
        sig["_reject_details"] = _channel_details
        return _reject("channel_exposure", _channel_reason)
    _m1 = "UNKNOWN"
    _m5 = "UNKNOWN"
    try:
        _tick_audit = mt5.symbol_info_tick(symbol)
        _info_audit = mt5.symbol_info(symbol)
        _bid_audit = float(_tick_audit.bid) if _tick_audit else 0.0
        _ask_audit = float(_tick_audit.ask) if _tick_audit else 0.0
        _spread_pts = ((_ask_audit-_bid_audit)/_info_audit.point) if (_info_audit and _info_audit.point and _tick_audit) else 0.0
        _m1 = _audit_trend(symbol, mt5.TIMEFRAME_M1)
        _m5 = _audit_trend(symbol, mt5.TIMEFRAME_M5)
        log.info(
            f"🧾 SIGNAL_AUDIT | Channel:{_ch_real_name} | ID:{chat_id} | "
            f"SentUTC:{sig.get('_sent_utc','?')} | ReceivedUTC:{sig.get('_received_utc','?')} | "
            f"TG_Lag:{sig.get('_telegram_lag_ms',0)}ms | MarketOnArrival:{sig.get('_market_on_arrival','?')} | "
            f"Bid:{_bid_audit:.2f} Ask:{_ask_audit:.2f} Spread:{_spread_pts:.1f}pt | "
            f"Trend M1:{_m1} M5:{_m5} | EntryType:{sig.get('order_type','MARKET')}"
        )
    except Exception as _ae:
        log.warning(f"⚠️ SIGNAL_AUDIT snapshot failed: {_ae}")

    # V85.8 final trend snapshot is observational. The channel's explicit side
    # remains authoritative; all unrelated admission/risk safeguards stay live.
    _execution_trend = _trend_observation(action, _m1, _m5)
    sig["_execution_trend_alignment"] = _execution_trend["alignment"]
    _trend_log = (
        log.warning
        if _execution_trend["alignment"] == "opposed"
        else log.info
    )
    _trend_log(
        f"🧭 CHANNEL_PRIORITY execution [{_ch_real_name}] | {action} "
        f"M1={_m1} M5={_m5} "
        f"alignment={_execution_trend['alignment'].upper()} "
        "signal_side=KEPT"
    )

    _cluster_blocked, _cluster_reason, _cluster_details = _source_cluster_exposure(chat_id)
    if _cluster_blocked:
        log.warning(
            f"🕸️ Source-cluster exposure blocked [{_ch_real_name}] | "
            f"cluster={_cluster_details.get('cluster')} "
            f"open={_cluster_details.get('count')}/"
            f"{_cluster_details.get('max_open')} reason={_cluster_reason}"
        )
        sig["_reject_details"] = _cluster_details
        return _reject("source_cluster_exposure", _cluster_reason)

    # ── فحص مضاعفة الأوامر المعلقة (LIMIT) ──────────────────────────────
    # يمنع فتح نفس الأمر المعلق مرتين في نفس الوقت (threading issue)
    _lock_key = f"{chat_id}_{sig.get('action','')}_{sig.get('entry','')}_{sig.get('order_type','')}_{sig.get('_entry_seq',1)}"
    if _lock_key in _placing_lock:
        log.info(f"⏭️ In-flight lock — تجاهل صفقة مكررة: {_lock_key}")
        return _reject("duplicate_guard", "inflight_lock")
    _placing_lock.add(_lock_key)
    # Lock strategy:
    # ✅ SUCCESS  → نسيب الـ timer (30s) يحذف الـ lock تلقائياً (anti-dup window)
    # ❌ FAILURE  → نستدعي _release_lock فوراً (cancel timer + discard)
    import threading
    _lock_release_timer = threading.Timer(30, _placing_lock.discard, [_lock_key])
    _lock_release_timer.start()
    # FIX (نقطة 7): أي فشل بعد ما أخدنا الـ lock لازم يطلّقه فوراً، مش يستنى الـ
    # 30 ثانية — وإلا إشارة سليمة بنفس المواصفات تتمنع بالغلط في الفترة دي.
    # _fail() بتطلّق الـ lock وترجّع False. نستخدمها بدل return False المجرّدة.
    _quota_reserved = False
    _group_risk_reservation = None
    def _fail(category=None, reason=None):
        nonlocal _quota_reserved, _group_risk_reservation
        if _quota_reserved:
            _release_daily_trade_slot()
            _quota_reserved = False
        if _group_risk_reservation:
            _release_signal_group_risk(_group_risk_reservation)
            _group_risk_reservation = None
        _release_lock(_lock_release_timer, _lock_key)
        return _reject(category, reason) if category or reason else False

    def _reserve_quota_or_fail() -> bool:
        nonlocal _quota_reserved
        if _quota_reserved:
            return True
        if not _reserve_daily_trade_slot():
            used, limit = _daily_trade_quota_status()
            log.warning(
                f"⛔ Daily entry quota reached [{BOT_TAG}] | {used}/{limit} — no new order"
            )
            _reject("daily_entry_quota", f"{used}/{limit}")
            return False
        _quota_reserved = True
        return True
    if sig.get("order_type") == "LIMIT" and chat_id:
        _ch_magic = get_channel_magic(chat_id)
        _ch_tag   = str(abs(chat_id) % 100000)
        _exist_orders = mt5.orders_get(symbol=symbol) or []
        for _o in _exist_orders:
            _o_action = "BUY" if _o.type in (2,4) else "SELL"
            _o_comment = getattr(_o, 'comment', '') or ''
            if (not sig.get("_explicit_multi_entry") and _o_action == action and
                (_ch_tag in _o_comment or _o.magic == _ch_magic) and
                abs(_o.price_open - (sig.get("entry") or 0)) < 5.0):  # 5$ tolerance for gold
                log.info(f"⏭️ Pending order already exists #{_o.ticket} — مش هنكرر")
                return _fail("duplicate_guard", "matching_pending_exists")
    if ALLOWED_SYMBOLS:
        _sym_base = re.sub(r'[.m]+$', '', symbol.upper())
        if not any(_sym_base in s.upper() or s.upper() in _sym_base for s in ALLOWED_SYMBOLS):
            log.info(f"⏭️ {symbol} مش مسموح على هذا البروكر (allowed: {ALLOWED_SYMBOLS})")
            return _fail("symbol_policy", "symbol_not_allowed")
    entry = sig.get("entry"); sl = sig.get("sl"); tp = sig.get("tp1")
    # ── FIX (تدقيق 20/7): تحويل دفاعي لـ float ─────────────────────────────
    # الـ MT5 bridge بيرفض price/sl/tp لو النوع int (شوهد 3×: "Invalid sl").
    # أي محلل (AI قديم / أسعار مختصرة / legacy) ممكن يسرّب int — نقفل الباب هنا.
    try:
        if entry is not None: entry = float(entry)
        if sl    is not None: sl    = float(sl)
        if tp    is not None: tp    = float(tp)
    except (TypeError, ValueError):
        log.warning(f"⚠️ place: قيم سعرية غير رقمية entry={entry!r} sl={sl!r} tp={tp!r} ← تجاهل الإشارة")
        return _fail("parse_validation", "non_numeric_price_field")
    mt5.symbol_select(symbol, True)

    # ── بوابة حالة التداول (6/7 — من LOG افتتاح الأحد) ─────────────────────
    # في أول دقايق افتتاح السوق البروكر بيفعّل التداول تدريجياً: الرمز بيبقى
    # Close-Only (retcode 10044) أو معطّل — وأي أمر فتح مرفوض مهما كان نمط
    # التعبئة (شفنا 10030×5 → قدح الـ Circuit Breaker وتعطّل دقيقتين).
    # الفحص هنا قبل الإرسال: لو الرمز مش Full Trading نتخطى الإشارة بلوج
    # واضح — من غير محاولات فاشلة ولا قدح CB.
    _tm_info = mt5.symbol_info(symbol)
    if _tm_info is not None:
        _tm = getattr(_tm_info, "trade_mode", None)
        _TM_FULL = getattr(mt5, "SYMBOL_TRADE_MODE_FULL", 4)
        if _tm is not None and _tm != _TM_FULL:
            _tm_names = {0: "DISABLED", 1: "LONG_ONLY", 2: "SHORT_ONLY", 3: "CLOSE_ONLY"}
            log.warning(f"⛔ {symbol} مش متاح للفتح دلوقتي "
                        f"(trade_mode={_tm_names.get(_tm, _tm)}) — تخطّي الإشارة "
                        f"(غالباً افتتاح/إغلاق سوق — البروكر بيفعّل التداول تدريجياً)")
            return _fail("market_state", f"trade_mode={_tm}")

    if sl and entry and abs(sl - entry) < 0.5:
        log.warning(f"⚠️ SL={sl} = Entry={entry}, will use auto SL"); sl = None
    if sl and entry:
        if action == "BUY" and sl >= entry: log.warning(f"⚠️ BUY: SL={sl} >= Entry={entry}"); sl = None
        elif action == "SELL" and sl <= entry: log.warning(f"⚠️ SELL: SL={sl} <= Entry={entry}"); sl = None
    if sl:
        _tick_check = mt5.symbol_info_tick(symbol)
        if _tick_check:
            current = _tick_check.ask if action == "BUY" else _tick_check.bid
            if action == "BUY" and sl >= current: log.warning(f"⚠️ BUY: SL={sl} >= current={current}"); sl = None
            elif action == "SELL" and sl <= current: log.warning(f"⚠️ SELL: SL={sl} <= current={current}"); sl = None
    if sl and sl < 0:
        sym_info_pip = mt5.symbol_info(symbol); tick_pip = mt5.symbol_info_tick(symbol)
        if sym_info_pip and tick_pip:
            price_pip = tick_pip.ask if action == "BUY" else tick_pip.bid
            pip_dist = abs(sl) * sym_info_pip.point * 100
            sl = round(price_pip - pip_dist if action == "BUY" else price_pip + pip_dist, sym_info_pip.digits)
    # ملاحظة: الـ Auto-SL بيتحسب بعد تحديد الرمز (info) عبر _auto_sl_distance()
    # المبني على المخاطرة — مسار واحد موحّد يحترم max_trade_loss لكل بوت
    info = mt5.symbol_info(symbol)
    if not info:
        for sfx in [".gc","m",".m","c","+","_",".vnw",".pro",".spr",".ecn"]:
            if mt5.symbol_info(symbol + sfx):
                symbol = symbol + sfx; info = mt5.symbol_info(symbol); break
    if not info:
        _fallback = get_gold_symbol()
        if _fallback and "XAU" in _fallback.upper():
            symbol = _fallback; info = mt5.symbol_info(symbol)
    if not info:
        log.error(f"❌ {symbol} not found")
        return _fail("symbol_policy", "symbol_not_found")
    if not info.visible: mt5.symbol_select(symbol, True)
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        return _fail("market_state", "symbol_tick_unavailable")
    _price_now = tick.ask if action == "BUY" else tick.bid
    # Safety mode: كل أمر منفرد لا يتجاوز LOT_SIZE حتى لو الإشارة أو الـ Cascade طلبت أكبر.
    try:
        _requested_lot = float(sig.get("volume", LOT_SIZE) or LOT_SIZE)
    except (TypeError, ValueError):
        _requested_lot = float(LOT_SIZE)
    _step = float(getattr(info, "volume_step", 0.01) or 0.01)
    _minv = float(getattr(info, "volume_min", _step) or _step)
    _maxv = float(getattr(info, "volume_max", LOT_SIZE) or LOT_SIZE)
    _lot_cap = min(float(LOT_SIZE), _maxv)
    _lot_size = max(_minv, min(_requested_lot, _lot_cap))
    _lot_size = round(round(_lot_size / _step) * _step, 8)
    if _requested_lot > _lot_size + 1e-9:
        log.warning(f"🛡️ Safety lot cap: requested={_requested_lot:g} → {_lot_size:g} (max={LOT_SIZE:g})")
    # تقليل المخاطرة فقط عندما يكون الاتجاهان القصيران ضد الصفقة بوضوح.
    _counter_trend = ((action == "BUY" and _m1 == "BEARISH" and _m5 == "BEARISH") or
                      (action == "SELL" and _m1 == "BULLISH" and _m5 == "BULLISH"))
    if _counter_trend and COUNTER_TREND_LOT_FACTOR < 1.0:
        _raw_lot = float(_lot_size) * max(0.01, COUNTER_TREND_LOT_FACTOR)
        _step = float(getattr(info, "volume_step", 0.01) or 0.01)
        _minv = float(getattr(info, "volume_min", _step) or _step)
        _lot_size = max(_minv, round(_raw_lot / _step) * _step)
        log.info(f"⚖️ Counter-trend M1/M5 ضد {action} → lot {_lot_size} (factor={COUNTER_TREND_LOT_FACTOR:.2f})")
    # ── 🛡️ فلتر النزيف (طلب المستخدم) ──────────────────────────────────────
    # البوت يلتزم بكل إشارات القنوات — بدون حد لعدد الصفقات — لكن:
    # لو الصفقات المفتوحة بتاعتنا بنفس الاتجاه على نفس الرمز خسرانة مجتمعةً
    # أكتر من BLEED_BLOCK_USD → السوق بيقول "الاتجاه ده غلط دلوقتي" →
    # مفيش دخول جديد بنفس الاتجاه لحد ما النزيف يقف (تقفل/ترجع تكسب).
    # الاتجاه المعاكس والصفقات الكسبانة مش بيتأثروا (التكثيف مع الرابح مسموح).
    if sig.get("order_type") == "MARKET":
        try:
            _bl_positions = mt5.positions_get(symbol=symbol) or []
            _bl_dir_type  = 0 if action == "BUY" else 1
            _bl_ours = [p for p in _bl_positions
                        if p.type == _bl_dir_type and _is_our_position(p)]
            _bl_pnl = sum(p.profit for p in _bl_ours)
            if _bl_ours and _bl_pnl <= -BLEED_BLOCK_USD:
                log.warning(f"🛡️ Bleeding filter: {len(_bl_ours)}×{action} مفتوحين "
                            f"خسرانين ${_bl_pnl:.2f} (حد -${BLEED_BLOCK_USD}) ← "
                            f"إشارة {action} جديدة مرفوضة لحد ما النزيف يقف")
                return _fail("bleeding_guard", "directional_open_loss_limit")
        except Exception as _bl_e:
            log.debug(f"bleeding filter: {_bl_e}")   # أي خطأ → ما نمنعش التداول
    # ── V85.12 independent $7 risk ceiling per order ────────────────────
    # No budget is shared between tickets, messages, directions or channels.
    # Daily-loss, margin, channel exposure and broker-SL checks remain active.
    _group_total_loss = _max_loss_for_channel(chat_id)
    _max_loss = _signal_risk_budget(sig, chat_id)

    def _calc_real_loss(lot, from_price, to_price):
        """حساب الخسارة الحقيقية باستخدام order_calc_profit"""
        try:
            order_type = mt5.ORDER_TYPE_BUY if action == "BUY" else mt5.ORDER_TYPE_SELL
            profit = mt5.order_calc_profit(order_type, symbol, lot, from_price, to_price)
            return abs(profit) if profit is not None else None
        except Exception as _ex:
            return None

    def _auto_sl_distance():
        """احسب مسافة SL بالـ price units بحيث الخسارة = _max_loss
        XAUUSD 0.01 lot: 1 price unit ($1 move) = $1 risk → dist = max_loss"""
        try:
            return _risk_budget_price_distance(
                _max_loss,
                _lot_size,
                info.trade_tick_value,
                info.trade_tick_size,
            )
        except Exception as _e:
            log.debug(f"⚠️ suppressed: {_e}")
        # Fallback: $1 per price unit per lot
        return _max_loss / max(_lot_size, 0.01)

    def _final_risk_estimate(reference_price, stop_price):
        if stop_price is None:
            return None
        calculated = _calc_real_loss(
            _lot_size, float(reference_price), float(stop_price)
        )
        if calculated is not None:
            return max(0.0, float(calculated))
        try:
            distance = abs(float(reference_price) - float(stop_price))
            tick_value = float(info.trade_tick_value or 0)
            tick_size = float(info.trade_tick_size or info.point or 0)
            if tick_value > 0 and tick_size > 0:
                return (distance / tick_size) * tick_value * _lot_size
        except Exception:
            pass
        return None

    def _reserve_final_group_risk(reference_price, stop_price):
        nonlocal _group_risk_reservation
        risk = _final_risk_estimate(reference_price, stop_price)
        if risk is None:
            log.warning(
                f"⛔ Per-order risk verification unavailable [{_ch_real_name}] "
                "— order rejected fail-closed"
            )
            _reject("risk_budget", "final_risk_unavailable")
            return False
        ok, reservation, remaining = _reserve_signal_group_risk(
            sig, chat_id, risk
        )
        if not ok:
            log.warning(
                f"⛔ Per-order risk blocked [{_ch_real_name}] | "
                f"ticket_risk=${risk:.2f} ceiling=${_max_loss:.2f} "
                f"group={sig.get('_signal_group_id')} "
                f"seq={sig.get('_signal_group_seq', 1)}/"
                f"{sig.get('_signal_group_size', 1)}"
            )
            _reject(
                "risk_budget",
                f"ticket={risk:.2f}>ceiling={_max_loss:.2f}",
            )
            return False
        _group_risk_reservation = reservation
        sig["_executed_risk_usd"] = round(float(risk), 4)
        log.info(
            f"🧮 Per-order risk [{_ch_real_name}] | "
            f"ticket=${risk:.2f} order_cap=${float(_max_loss):.2f} "
            f"seq={sig.get('_signal_group_seq', 1)}/"
            f"{sig.get('_signal_group_size', 1)}"
        )
        return True

    def _record_order_ledger(ticket, execution_price, entry_type):
        try:
            recv_epoch = float(sig.get("_recv_epoch") or 0)
            receive_to_mt5_ms = (
                max(0, int((_time_module.time() - recv_epoch) * 1000))
                if recv_epoch > 0 else None
            )
        except (TypeError, ValueError):
            receive_to_mt5_ms = None
        _ledger_event(
            "order_placed",
            chat_id=chat_id,
            channel_name=_ch_real_name,
            message_id=sig.get("_msg_id"),
            signal_group_id=sig.get("_signal_group_id"),
            sig={**sig, "entry": execution_price, "sl": sl},
            risk_budget=sig.get("_executed_risk_usd"),
            ticket=int(ticket) if ticket else None,
            receive_to_mt5_ms=receive_to_mt5_ms,
            details={
                "entry_type": entry_type,
                "group_seq": sig.get("_signal_group_seq", 1),
                "group_size": sig.get("_signal_group_size", 1),
                "group_total_budget": sig.get(
                    "_signal_total_risk_budget", _group_total_loss
                ),
            },
        )

    if not sl:
        _dist = _auto_sl_distance()
        # أوامر LIMIT: احسب SL من سعر الدخول مش السوق الحالي (عشان الجهة تطلع صح)
        _sl_ref = entry if (sig.get("order_type") == "LIMIT" and entry) else _price_now
        sl = round(_sl_ref - _dist if action == "BUY" else _sl_ref + _dist, info.digits)
        # FIX (طلب المستخدم): اللوت ثابت — المسافة محسوبة أصلاً للوت المضبوط
        log.info(f"⚙️ Auto SL={sl} lot={_lot_size} (max ${_max_loss} loss)")
    else:
        # SL = entry (خطأ إملائي) → auto SL
        _sl_from_price = abs(sl - _price_now) / info.point
        if _sl_from_price < 5:
            log.warning(f"⚠️ SL={sl} قريب جداً من الدخول ({_sl_from_price:.0f}pt) ← Auto SL")
            _dist = _auto_sl_distance()
            sl = round(_price_now - _dist if action == "BUY" else _price_now + _dist, info.digits)
            # FIX (طلب المستخدم): اللوت ثابت — _auto_sl_distance أصلاً بتحسب
            # مسافة ميزانية القناة عند اللوت المضبوط، فمفيش تعديل لوت هنا.
        else:
            # ── FIX (طلب المستخدم): اللوت مقدّس — مفيش أي تعديل لوت نهائياً ──
            # اللوت = اللي في الـ config حرفياً. القاعدة الوحيدة المتبقية:
            # لو خسارة SL القناة أكبر من ميزانيتها، السلوك العام هو الرفض.
            # استثناء V85 الوحيد: LIMIT retest الموثق لقناة البروفيسور يُقرب
            # إلى $5 بعد تحقق مستقل؛ مفيش قناة أخرى تقدر تستخدم الاستثناء.
            # FIX (bug 16/6 — BUY LIMIT @4321 طلّع SL 4326 فوق الدخول):
            # لـ LIMIT order المرجع لازم يكون سعر الأمر المعلّق (entry) مش السعر
            # الحالي — وإلا التقصير بيحسب من مكان غلط ويطلّع SL في الجهة الغلط.
            _ref_price   = entry if (sig.get("order_type") == "LIMIT" and entry) else _price_now
            _sl_dist_pts = abs(sl - _ref_price) / info.point
            if _sl_dist_pts > 0:
                _tick_val  = info.trade_tick_value or 1.0
                _tick_sz   = info.trade_tick_size  or info.point
                _loss_per_lot = (_sl_dist_pts * info.point / _tick_sz) * _tick_val
                _actual_loss  = _lot_size * _loss_per_lot
                # V85: only a configured channel late-retest profile may replace
                # an over-budget supplied SL. The profile and internal marker are
                # both required, so ordinary/native orders remain fail-closed.
                _profile_sl_cap = _late_retest_sl_cap_enabled(sig, chat_id)

                _risk_limit = (_max_loss + 0.01) if _profile_sl_cap else (_max_loss * 1.05)
                if _actual_loss > _risk_limit:
                    if not _profile_sl_cap:
                        _remaining_group = _signal_group_remaining(sig, chat_id)
                        _can_consume_remainder = bool(
                            sig.get("_signal_group_verified")
                            and _actual_loss <= _remaining_group * 1.05 + 0.01
                        )
                        if _can_consume_remainder:
                            _max_loss = min(_remaining_group, _actual_loss)
                            log.warning(
                                f"🛡️ Per-order risk fallback [{_ch_real_name}] | "
                                f"leg target=${_risk_limit/1.05:.2f} cannot fit supplied SL "
                                f"at min lot; this leg may consume ${_actual_loss:.2f} of "
                                f"${_remaining_group:.2f} order budget"
                            )
                        else:
                            log.warning(f"⛔ Risk rejected [{_ch_real_name}] | supplied SL risk=${_actual_loss:.2f} "
                                        f"> order_cap=${_max_loss:.2f} "
                                        f"at {_lot_size} lot")
                            return _fail(
                                "risk_budget",
                                f"supplied_sl={_actual_loss:.2f}>order_cap={_remaining_group:.2f}",
                            )

                    if _profile_sl_cap:
                        _original_sl = sl
                        _cap_candidate = _risk_capped_sl_candidate(
                            action,
                            _ref_price,
                            info.digits,
                            _max_loss,
                            _lot_size,
                            info.trade_tick_value,
                            info.trade_tick_size,
                        )
                        _capped_sl = _cap_candidate.get("sl") if _cap_candidate else None
                        _capped_loss = (
                            _calc_real_loss(_lot_size, _ref_price, _capped_sl)
                            if _capped_sl is not None else None
                        )
                        if _capped_loss is None and _cap_candidate:
                            _capped_loss = _cap_candidate.get("risk")
                        if (
                            not _cap_candidate
                            or _capped_loss is None
                            or _capped_loss > _max_loss + 0.01
                        ):
                            log.warning(
                                f"⛔ Extended retest risk cap failed closed [{_ch_real_name}] | "
                                f"entry={_ref_price} candidate_sl={_capped_sl} "
                                f"verified_risk={_capped_loss} budget=${_max_loss:.2f}"
                            )
                            return _fail("risk_budget", "retest_cap_verification_failed")
                        sl = _capped_sl
                        sig["_original_channel_sl"] = _original_sl
                        sig["_risk_capped_sl"] = True
                        sig["sl"] = sl
                        log.warning(
                            f"🛡️ Extended retest SL capped [{_ch_real_name}] | "
                            f"original={_original_sl} risk=${_actual_loss:.2f} → "
                            f"SL={sl} risk=${_capped_loss:.2f} budget=${_max_loss:.2f}"
                        )
        # ── لـ LIMIT orders: تأكد إن الـ SL على الجانب الصح من entry ────────
        # SELL LIMIT: SL لازم فوق entry / BUY LIMIT: SL لازم تحت entry
        if sig.get("order_type") == "LIMIT" and entry:
            if action == "SELL" and sl and sl < entry:
                _dist = _auto_sl_distance()
                old_sl = sl
                sl = round(entry + _dist, info.digits)
                log.warning(f"⚠️ SL fix SELL LIMIT: {old_sl} < entry {entry} → {sl}")
            elif action == "BUY" and sl and sl > entry:
                _dist = _auto_sl_distance()
                old_sl = sl
                sl = round(entry - _dist, info.digits)
                log.warning(f"⚠️ SL fix BUY LIMIT: {old_sl} > entry {entry} → {sl}")
    if sig.get("order_type") == "LIMIT":
        if not entry:
            return _fail("parse_validation", "limit_entry_missing")
        tick_now = mt5.symbol_info_tick(symbol)
        current  = (tick_now.ask if action == "BUY" else tick_now.bid) if tick_now else None
        # ── احترم نوع الأمر الأصلي — لا نحوّل LIMIT → STOP تلقائياً ──────
        # لو الإشارة BUY LIMIT → BUY_LIMIT فقط
        # لو السعر تجاوز الـ entry بأكتر من 5 pip → تجاهل الإشارة
        if action == "BUY":
            order_type_mt5 = mt5.ORDER_TYPE_BUY_LIMIT
            if current and entry >= current:
                log.warning(f"⚠️ BUY LIMIT entry={entry} >= current={current:.2f} — signal ignored")
                return _fail("late_entry", "buy_limit_no_longer_pending")
        else:
            order_type_mt5 = mt5.ORDER_TYPE_SELL_LIMIT
            if current and entry <= current:
                log.warning(f"⚠️ SELL LIMIT entry={entry} <= current={current:.2f} — signal ignored")
                return _fail("late_entry", "sell_limit_no_longer_pending")
        req = {"action":mt5.TRADE_ACTION_PENDING,"symbol":symbol,
               "volume":_lot_size,
               "type":order_type_mt5,"price":entry,"deviation":20,"magic":channel_magic,
               "comment":channel_comment,"type_time":mt5.ORDER_TIME_GTC,"type_filling":mt5.ORDER_FILLING_RETURN}
        if sl:
            # Stop Level Validation
            stops_level = info.trade_stops_level * info.point if info else 0
            if stops_level > 0 and abs(entry - sl) < stops_level:
                sl = round(entry - stops_level * 1.5 if action == "BUY" else entry + stops_level * 1.5, info.digits)
                log.info(f"⚙️ SL adjusted for stops_level: {sl}")
            req["sl"] = sl
        if not _reserve_final_group_risk(entry, sl):
            return _fail()
        # TP مش بيتحدد — Trailing SL هو اللي يقفل
        _margin_ok, _margin_need, _margin_free = _margin_preflight(
            symbol, order_type_mt5, _lot_size, entry)
        if not _margin_ok:
            log.warning(
                f"⛔ Margin preflight blocked [{BOT_TAG}] {action} LIMIT {symbol} | "
                f"required={_margin_need if _margin_need is not None else '?'} "
                f"free={_margin_free if _margin_free is not None else '?'} "
                f"cooldown={MARGIN_RETRY_COOLDOWN_SEC:.0f}s"
            )
            return _fail("margin", "margin_preflight")
        # ── FIX (10030): جرّب كل الـ filling modes زي مسار الـ MARKET ──
        # كان RETURN ثابت → بروكرات بترفضه بـ "Unsupported filling mode"
        if not _reserve_quota_or_fail():
            return _fail()
        r = None
        for _pf in [mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK]:
            req["type_filling"] = _pf
            try:
                _chk = mt5.order_check(req)
                if _chk and getattr(_chk, "retcode", 0) not in (0, 1, 10008, 10009):
                    log.warning(f"🧪 LIMIT order_check | retcode={getattr(_chk,'retcode',None)} "
                                f"comment={getattr(_chk,'comment','')} entry={entry} sl={sl} filling={_pf}")
            except Exception:
                pass
            r = _mt5_order_send(req)
            if r is None: continue
            if r.retcode in (
                    mt5.TRADE_RETCODE_DONE,
                    getattr(mt5, "TRADE_RETCODE_PLACED", 10008)):
                log.info(f"✅ LIMIT {symbol} @ {entry} SL:{sl} TP:None(Trailing)")
                try:
                    from channel_guard import register_trade_audit
                    _ord_a = getattr(r, "order", None) or getattr(r, "deal", None)
                    if _ord_a:
                        register_trade_audit(_ord_a, chat_id, _ch_real_name, symbol, action, entry,
                            "PENDING_LIMIT", sig, logger=log)
                except Exception as _rae:
                    log.debug(f"pending audit register: {_rae}")
                _record_order_ledger(
                    getattr(r, "order", None) or getattr(r, "deal", None),
                    entry,
                    "PENDING_LIMIT",
                )
                # FIX (نقطة 6): الأمر LIMIT بيفقد أهداف الـ TP لأنه بيرجّع هنا قبل
                # register_trailing_tp (اللي بتشتغل على مسار Market بس). نخزّن الـ
                # TPs في _pending_limit_tps مربوطة بـ order ticket، وأول ما الأمر
                # يتحوّل لصفقة (يتفعّل) نربط الأهداف بالصفقة. كده الإدارة بعد
                # التفعيل تبقى كاملة (سلّم + safety) بدل ما تكون ناقصة.
                try:
                    _ord_tk = getattr(r, "order", None) or getattr(r, "deal", None)
                    if _ord_tk:
                        _pending_limit_tps[int(_ord_tk)] = {
                            "chat_id": chat_id, "symbol": symbol, "action": action,
                            "entry": float(entry), "sl": float(sl) if sl is not None else None,
                            "risk_budget": float(_max_loss),
                            "tps": [float(t) for t in [sig.get("tp1"), sig.get("tp2"),
                                                       sig.get("tp3"), sig.get("tp4")]
                                    if t is not None],
                            "ts": _time_module.time(), "entry_type": "PENDING_LIMIT"}
                except Exception as _ple:
                    log.debug(f"pending limit tps: {_ple}")
                return True
            if r.retcode != 10030:
                break   # خطأ تاني مش filling → مفيش فايدة من إعادة المحاولة
            log.debug(f"⚠️ LIMIT filling {_pf} rejected (10030) — trying next")
        if r is None:
            return _fail("broker", "limit_order_send_no_result")
        log.error(f"❌ {r.retcode}|{r.comment}")
        return _fail("broker", f"limit_retcode={r.retcode}")
    price = tick.ask if action == "BUY" else tick.bid
    req = {"action":mt5.TRADE_ACTION_DEAL,"symbol":symbol,
           "volume":_lot_size,
           "type":mt5.ORDER_TYPE_BUY if action == "BUY" else mt5.ORDER_TYPE_SELL,
           "price":price,"deviation":20,"magic":channel_magic,"comment":channel_comment,
           "type_time":mt5.ORDER_TIME_GTC}
    if sl:
        # Stop Level Validation للـ MARKET order
        stops_level = info.trade_stops_level * info.point if info else 0
        price_ref   = tick.ask if action == "BUY" else tick.bid
        # ① جهة الـ SL غلط (السوق تحرّك بعد إشارة قديمة) → سبب 'Invalid sl argument'
        _wrong_side = (action == "BUY"  and sl >= price_ref) or \
                      (action == "SELL" and sl <= price_ref)
        if _wrong_side:
            _d = _auto_sl_distance()
            sl = round(price_ref - _d if action == "BUY" else price_ref + _d, info.digits)
            log.warning(f"⚠️ SL غلط الجهة (سوق تحرّك) → Auto SL={sl}")
        # ② SL قريب جداً من حد البروكر
        elif stops_level > 0 and abs(price_ref - sl) < stops_level:
            sl = round(price_ref - stops_level * 1.5 if action == "BUY" else price_ref + stops_level * 1.5, info.digits)
            log.info(f"⚙️ SL adjusted for stops_level: {sl}")
        req["sl"] = sl
    if not _reserve_final_group_risk(req["price"], sl):
        return _fail()
    # TP مش بيتحدد — Trailing SL هو اللي يقفل
    _margin_ok, _margin_need, _margin_free = _margin_preflight(
        symbol, req["type"], _lot_size, req["price"])
    if not _margin_ok:
        log.warning(
            f"⛔ Margin preflight blocked [{BOT_TAG}] {action} MARKET {symbol} | "
            f"required={_margin_need if _margin_need is not None else '?'} "
            f"free={_margin_free if _margin_free is not None else '?'} "
            f"cooldown={MARGIN_RETRY_COOLDOWN_SEC:.0f}s"
        )
        return _fail("margin", "margin_preflight")
    if not _reserve_quota_or_fail():
        return _fail()
    _fill_attempt = 0
    for filling in [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN]:
        req["type_filling"] = filling
        # تحديث السعر قبل كل محاولة (مهم لتجنب 10030)
        _tk_now = mt5.symbol_info_tick(symbol)
        if _tk_now:
            price = _tk_now.ask if action == "BUY" else _tk_now.bid
            req["price"] = price
        r = _mt5_order_send(req)
        _fill_attempt += 1
        if r is None: continue
        if r.retcode == mt5.TRADE_RETCODE_DONE:
            _circuit_breaker.record_success()
            get_metrics(BOT_TAG).record_order(success=True, latency_ms=0)
            # latency_ms يتحدث من الـ handler بعد اكتمال التنفيذ
            log.info(f"✅ Order {action} {symbol} @ {price} SL:{sl} TP:None(Trailing)")
            # Execution Confirmation
            _time_module.sleep(0.3)
            _r_order = getattr(r, 'order', None) or getattr(r, 'deal', None)
            # انتظر قليلاً ثم جيب الـ ticket من positions مباشرة (أدق)
            _time_module.sleep(0.5)
            _conf = mt5.positions_get(symbol=symbol) or []
            _ticket = None
            if _r_order and any(p.ticket == _r_order for p in _conf):
                _ticket = _r_order   # r.order هو الـ ticket فعلاً ✅
            # ── Execution Validation ─────────────────────────────────────────
            # بعض البروكرات بيرجعوا DONE لكن الصفقة مش فاتحة فعلاً
            if not _conf or not any(p.symbol == symbol for p in _conf):
                log.warning(f"⚠️ MT5 DONE لكن مفيش position على {symbol} — broker delayed?")
            elif _conf:
                # fallback: آخر position على نفس الـ symbol بنفس الـ magic
                _mine = [p for p in _conf if p.magic == channel_magic]
                if _mine: _ticket = max(_mine, key=lambda p: p.ticket).ticket
            if not _ticket and _r_order:
                _ticket = _r_order  # last resort
            if _ticket and not any(p.ticket == _ticket for p in _conf):
                log.warning(f"⚠️ MT5 order OK لكن position #{_ticket} مش موجود!")
            _filled_position = next(
                (
                    p for p in _conf
                    if _ticket and int(getattr(p, "ticket", 0) or 0)
                    == int(_ticket)
                ),
                None,
            )
            if _filled_position is not None:
                _post_fill = _enforce_post_fill_risk_cap(
                    _filled_position,
                    action,
                    _max_loss,
                    chat_id=chat_id,
                )
                if _post_fill.get("sl") is not None:
                    sl = float(_post_fill["sl"])
                    sig["sl"] = sl
                if _post_fill.get("risk") is not None:
                    sig["_executed_risk_usd"] = round(
                        float(_post_fill["risk"]), 4
                    )
            # Register TP targets for monitor_trailing_tp
            _tp1 = sig.get("tp1"); _tp2 = sig.get("tp2")
            _tp3 = sig.get("tp3"); _tp4 = sig.get("tp4")
            if _ticket and USE_VIRTUAL_TP_TRAILING and any([_tp1, _tp2, _tp3, _tp4]):
                register_trailing_tp(_ticket, _tp1, _tp2, _tp3, _tp4)
            if _ticket:
                _awaiting_tps.pop(chat_id, None)
                log.info(f"🛡️ #{_ticket} TP disabled — managed by SL / Profit Lock / trailing only")
                try:
                    from channel_guard import register_trade_audit
                    register_trade_audit(_ticket, chat_id, _ch_real_name, symbol, action, price,
                        sig.get('order_type','MARKET'), sig, logger=log)
                except Exception as _rae:
                    log.debug(f"trade audit register: {_rae}")
            _record_order_ledger(
                _ticket or _r_order,
                price,
                sig.get("order_type", "MARKET"),
            )
            # ── Signal Registry: ربط message_id بالصفقة ───────────────────
            if _ticket and sig.get("_msg_id"):
                _mid = sig["_msg_id"]
                _reg = _signal_registry.setdefault(_mid, {
                    "ticket": _ticket, "tickets": [], "symbol": symbol,
                    "action": action, "chat_id": chat_id, "ts": _time_module.time(),
                })
                _reg.setdefault("tickets", [])
                if _ticket not in _reg["tickets"]:
                    _reg["tickets"].append(_ticket)
                _reg["ticket"] = _ticket
                _reg["ts"] = _time_module.time()
            elif _tp2 and r.order:
                _time_module.sleep(0.2)
            # نجح التنفيذ — نسيب الـ timer (30s) يطلّق الـ lock تلقائياً
            return r
        elif r.retcode in (mt5.TRADE_RETCODE_REQUOTE,
                            mt5.TRADE_RETCODE_PRICE_CHANGED,
                            getattr(mt5, 'TRADE_RETCODE_PRICE_OFF', 10021)):
            # السعر تغير → خد السعر الجديد وحاول تاني
            _tk = mt5.symbol_info_tick(symbol)
            if _tk:
                price = _tk.ask if action == "BUY" else _tk.bid
                req["price"] = price
                log.debug(f"Requote → updated price={price:.3f}")
            continue

        elif r.retcode == getattr(mt5, 'TRADE_RETCODE_INVALID_STOPS', 10016):
            # SL أقرب من stop_level المسموح → نحسب SL جديد
            _inf = mt5.symbol_info(symbol)
            if _inf and _inf.trade_stops_level > 0:
                _min_dist = _inf.trade_stops_level * _inf.point
                _tk2 = mt5.symbol_info_tick(symbol)
                _cur = (_tk2.ask if action == "BUY" else _tk2.bid) if _tk2 else price
                # احسب SL جديد يحترم stop_level مع buffer 20%
                _safe_dist = _min_dist * 1.2
                _new_sl = round(_cur - _safe_dist if action == "BUY" else _cur + _safe_dist, _inf.digits)
                # تحقق: الخسارة الجديدة مش أكبر من _max_loss × 1.5
                _new_loss = _calc_real_loss(_lot_size, _cur, _new_sl)
                if _new_loss and _new_loss <= _max_loss * 1.5:
                    sl = _new_sl; req["sl"] = sl
                    log.warning(f"⚠️ INVALID_STOPS → SL adjusted to {sl:.2f} (stop_level={_min_dist:.2f})")
                    continue
            log.warning(f"❌ INVALID_STOPS — SL تعديل فشل")
            break

        elif r.retcode in (getattr(mt5, 'TRADE_RETCODE_MARKET_CLOSED', 10018),
                            getattr(mt5, 'TRADE_RETCODE_TRADE_DISABLED', 10027)):
            # السوق مغلق أو التداول محظور — مش بنحاول تاني
            _reason = "السوق مغلق" if r.retcode == getattr(mt5, 'TRADE_RETCODE_MARKET_CLOSED', 10018) else "التداول محظور"
            log.warning(f"⏸️ {_reason} (retcode={r.retcode}) — تجاهل الإشارة")
            return _fail(
                "market_state", f"retcode={r.retcode}"
            )   # FIX: نحرّر الـ lock فوراً (مش 30s) — مش خطأ من البوت

        elif r.retcode in (getattr(mt5, 'TRADE_RETCODE_NO_MONEY', 10019),
                            getattr(mt5, 'TRADE_RETCODE_LIMIT_VOLUME', 10024)):
            if r.retcode == getattr(mt5, 'TRADE_RETCODE_NO_MONEY', 10019):
                _margin_blocked_until[BOT_TAG] = _time_module.time() + max(60.0, float(MARGIN_RETRY_COOLDOWN_SEC))
            log.warning(f"❌ Fatal retcode {r.retcode} — إيقاف المحاولة; margin cooldown armed")
            break

        elif r.retcode != 10030:
            _circuit_breaker.record_failure(f"retcode={r.retcode}")
            get_metrics(BOT_TAG).record_order(success=False, retcode=r.retcode)
        else:
            # 10030 = Unsupported filling mode → جرب الـ mode التاني
            log.debug(f"⚠️ Filling mode {filling} rejected (10030) — trying next")
    log.error(f"❌ {r.retcode if r else 'None'}|{r.comment if r else mt5.last_error()}")
    _circuit_breaker.record_failure("no_result")
    return _fail(
        "margin"
        if r and r.retcode in (
            getattr(mt5, 'TRADE_RETCODE_NO_MONEY', 10019),
            getattr(mt5, 'TRADE_RETCODE_LIMIT_VOLUME', 10024),
        )
        else "broker",
        f"market_retcode={getattr(r, 'retcode', None)}",
    )


# ════════════════════════════════════════════════════════════════════════════
# Monitors
# ════════════════════════════════════════════════════════════════════════════

def register_trailing_tp(ticket, tp1, tp2, tp3, tp4):
    """Store channel targets as virtual trailing markers, never broker exits."""
    if not globals().get("USE_VIRTUAL_TP_TRAILING", True):
        # Preserve non-TP state (for example locked_profit_usd), but remove
        # disabled virtual targets.  Broker TP is controlled separately by
        # USE_CHANNEL_TP_LADDER and remains off in production.
        _st = _trailing_state.setdefault(ticket, {})
        _st.pop("tps", None)
        _st.pop("idx", None)
        _save_trailing_state()
        return
    tps = [t for t in [tp1, tp2, tp3, tp4] if t is not None]
    if tps:
        _st = _trailing_state.setdefault(ticket, {})
        _st["tps"] = tps
        _st["idx"] = 0
        log.info(
            f"🎯 Virtual TP markers registered #{ticket} | targets={tps} | "
            "TP1=no close; +$1 Profit Lock / trailing only"
        )
    _save_trailing_state()


async def monitor_quick_entry_timeout():
    """Keep Quick Entry linkage for the full continuation window.

    مهم: حتى لو الصفقة اتقفلت بالـSL قبل وصول رسالة التفاصيل، نحتفظ بالربط
    لمدة TP_ATTACH_WINDOW_SEC حتى لا تُفتح صفقة ثانية لنفس الإشارة.
    """
    while True:
        try:
            _now = _time_module.time()
            expired = [ch for ch, q in list(_quick_entry.items())
                       if (_now - float(q.get("time", _now))) > TP_ATTACH_WINDOW_SEC]
            for ch in expired:
                _quick_entry.pop(ch, None)
        except Exception as e:
            log.warning(f"⚠️ monitor_quick_entry_timeout error: {e}")
        await asyncio.sleep(15)



def close_position(p, reason="manual", deviation=None):
    """إغلاق صفقة واحدة فوراً بسعر السوق (DEAL عكسي).
    يرجّع True لو نجح. يستخدم deviation واسع و retry للإغلاق الطارئ.
    """
    _dev = int(deviation if deviation is not None else ACTIVE_STOP_DEVIATION)
    _attempt_notes = []
    try:
        for _attempt in range(2):
            tick = mt5.symbol_info_tick(p.symbol)
            if not tick:
                _attempt_notes.append(f"attempt={_attempt+1}: no_tick last_error={getattr(mt5, 'last_error', lambda: None)()}")
                sync_sleep(0.05)
                continue

            price = tick.bid if p.type == 0 else tick.ask
            req = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": p.symbol,
                "volume": p.volume,
                "type": mt5.ORDER_TYPE_SELL if p.type == 0 else mt5.ORDER_TYPE_BUY,
                "position": p.ticket,
                "price": price,
                "deviation": _dev,
                "magic": getattr(p, "magic", 0),
                "comment": f"{BOT_TAG}AS",
                "type_time": mt5.ORDER_TIME_GTC,
            }

            for _fill in (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN):
                req["type_filling"] = _fill
                r = _mt5_order_send(req)
                _rc = getattr(r, "retcode", None) if r else None
                _cm = getattr(r, "comment", "") if r else "no_response"
                if r and _rc == mt5.TRADE_RETCODE_DONE:
                    return True
                _attempt_notes.append(
                    f"attempt={_attempt+1} fill={_fill} retcode={_rc} comment={_cm} price={price} dev={_dev}"
                )
            sync_sleep(0.05)

        try:
            _le = mt5.last_error()
        except Exception:
            _le = None
        log.warning(
            f"🛑 close_position failed #{getattr(p,'ticket','?')} | reason={reason} | "
            f"symbol={getattr(p,'symbol','?')} volume={getattr(p,'volume','?')} "
            f"profit={float(getattr(p,'profit',0.0) or 0.0):.2f} | "
            f"last_error={_le} | " + " ; ".join(_attempt_notes[-6:])
        )
        return False
    except Exception as _ce:
        log.error(f"close_position #{getattr(p,'ticket','?')}: {_ce}", exc_info=True)
        return False

def _meta_age_expired(_meta, _max_age=900):
    """True لو الـ metadata بتاعت أمر LIMIT بقى عمرها أكتر من 15 دقيقة
    (الأمر غالباً اتلغى أو اتنفّذ من غير ما نمسكه) → تتشال للتنظيف."""
    if not _meta: return True
    try:
        return (_time_module.time() - _meta.get("ts", 0)) > _max_age
    except Exception:
        return False


# نطاق magic بتاع البوت (ثابت — مابيتمسحش زي الـ comment)
BOT_MAGIC_MIN = 20240000
BOT_MAGIC_MAX = 20340001

def _is_our_position(p):
    """True لو الصفقة بتاعة البوت (مش يدوية ولا EA تاني).
    - أولاً: الـ comment فيه BOT_TAG (مع حماية لو BOT_TAG فاضي → مايطابقش الكل).
    - وإلا: الـ magic في نطاق البوت (fallback لو البروكر مسح الـ comment).
    الصفقات اليدوية (magic=0, comment="") بتتستبعد. مابنضيّقش لقناة بعينها عشان
    مانخاطرش باستبعاد صفقة بوت حقيقية — في حد الخسارة، استبعاد صفقة تابعة للبوت
    (False Negative) أخطر من إن الفلتر يبقى واسع شوية."""
    try:
        _cmt = (getattr(p, "comment", "") or "").strip()
        _mg  = int(getattr(p, "magic", 0) or 0)
        if BOT_TAG and BOT_TAG in _cmt:
            return True
        if BOT_MAGIC_MIN <= _mg <= BOT_MAGIC_MAX:
            return True
        return False
    except Exception:
        return False

def _deal_net(d):
    """صافي الـ deal = ربح + عمولة + سواب + رسوم (لو الحقول موجودة)."""
    return ((getattr(d, "profit", 0.0) or 0.0) + (getattr(d, "commission", 0.0) or 0.0)
            + (getattr(d, "swap", 0.0) or 0.0) + (getattr(d, "fee", 0.0) or 0.0))




MIN_PROFIT_LOCK_USD = 1.00


def _active_stop_reference_snapshot(state: dict, entry: float, is_buy: bool,
                                    current_sl: float, tick_size: float,
                                    tick_value: float, volume: float):
    """Return a stable Active Stop reference captured before protection moves.

    V85.15 re-read ``position.sl`` every cycle.  Once Hard Protection moved a
    $6.05 stop to 90% ($5.44), the next cycle treated $5.44 as the *new* full
    risk and applied 90% again (about $4.90).  Persisting the original SL/risk
    removes that compounding while still allowing a genuine channel SL update
    to become the reference until Hard Protection freezes it.

    Returns ``(reference_sl, reference_risk_usd, frozen, changed)``.
    """
    state = state if isinstance(state, dict) else {}
    try:
        entry = float(entry)
        current_sl = float(current_sl or 0.0)
        tick_size = float(tick_size or 0.0)
        tick_value = float(tick_value or 0.0)
        volume = float(volume or 0.0)
    except (TypeError, ValueError):
        return 0.0, 0.0, False, False

    changed = False
    saved_entry = float(state.get("active_stop_reference_entry", 0.0) or 0.0)
    if saved_entry and abs(saved_entry - entry) > max(tick_size, 0.00001) * 2:
        for key in (
            "active_stop_reference_entry", "active_stop_reference_sl",
            "active_stop_reference_risk_usd", "active_stop_reference_frozen",
            "active_stop_hard_sl",
        ):
            state.pop(key, None)
        changed = True

    frozen = bool(state.get("active_stop_reference_frozen", False))
    reference_sl = float(state.get("active_stop_reference_sl", 0.0) or 0.0)
    reference_risk = float(
        state.get("active_stop_reference_risk_usd", 0.0) or 0.0
    )
    current_valid = bool(
        current_sl > 0
        and (current_sl < entry if is_buy else current_sl > entry)
        and tick_size > 0 and tick_value > 0 and volume > 0
    )

    # Until the first Hard Protection move, a stricter SL explicitly supplied
    # by the channel is allowed to become the new reference.  After freeze,
    # every trailing/Profit Lock cycle keeps using the captured original risk.
    if current_valid and (not frozen or reference_risk <= 0 or reference_sl <= 0):
        candidate_risk = abs(
            (entry - current_sl) / tick_size * tick_value * volume
        )
        if candidate_risk > 0 and (
            abs(reference_sl - current_sl) > max(tick_size, 0.00001) / 2
            or abs(reference_risk - candidate_risk) > 0.005
            or not saved_entry
        ):
            reference_sl = current_sl
            reference_risk = candidate_risk
            state["active_stop_reference_entry"] = entry
            state["active_stop_reference_sl"] = reference_sl
            state["active_stop_reference_risk_usd"] = reference_risk
            changed = True

    valid_reference = bool(
        reference_sl > 0 and reference_risk > 0
        and (reference_sl < entry if is_buy else reference_sl > entry)
    )
    if not valid_reference:
        return 0.0, 0.0, frozen, changed
    return reference_sl, reference_risk, frozen, changed


def _profit_lock_target_usd(peak_profit_usd: float) -> float:
    """Adaptive progressive protection with a strict +$1 first floor.

    The old wide fixed gaps ($0.30 -> $1.00 -> $2.50) allowed a trade that
    peaked near $1.60 to give almost all of that move back.  V67 keeps the
    original $1.50 activation threshold, then advances the protected floor
    continuously as the peak improves:

      < $1.50 peak: no tightening; leave the setup room to develop.
      $1.50..<$2.50: retain 45% of peak, but never less than +$1.
      $2.50..<$4.00: retain 55% of peak, never below $1.00.
      >= $4.00: retain 65% of peak, never below $2.50.

    The protected SL is therefore never placed at bare breakeven by the
    automatic Profit Lock.  TP1 is a virtual trail trigger and never an exit.
    """
    try:
        peak = max(0.0, float(peak_profit_usd or 0.0))
    except (TypeError, ValueError):
        return 0.0
    if peak < 1.50:
        return 0.0
    if peak < 2.50:
        return round(max(MIN_PROFIT_LOCK_USD, peak * 0.45), 2)
    if peak < 4.00:
        return round(max(1.00, peak * 0.55), 2)
    return round(max(2.50, peak * 0.65), 2)


def _profit_usd_to_price(entry: float, is_buy: bool, target_profit_usd: float,
                         tick_size: float, tick_value: float, volume: float,
                         digits: int) -> float | None:
    """Convert a desired gross profit floor to an SL price safely."""
    try:
        if tick_size <= 0 or tick_value <= 0 or volume <= 0 or target_profit_usd < 0:
            return None
        delta = target_profit_usd * tick_size / (tick_value * volume)
        return round(entry + delta if is_buy else entry - delta, digits)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _shadow_reentry_default_state():
    return {
        "policy_id": str(globals().get("SHADOW_REENTRY_POLICY_ID", "LEGACY")),
        "trial_started_at": 0.0,
        "trial_complete_logged": False,
        "items": {},
        "results": [],
    }


def _save_shadow_reentry_state():
    """Persist the analytics-only trial atomically.

    This file contains observations only.  It is never used by ``place()`` and
    is intentionally excluded from release ZIPs.
    """
    global _shadow_reentry_last_save_ts
    try:
        with _shadow_reentry_lock:
            payload = {
                "schema": 2,
                "bot": BOT_TAG,
                "version": __version__,
                "policy_id": str(SHADOW_REENTRY_POLICY_ID),
                "trial_started_at": float(
                    _shadow_reentry_state.get("trial_started_at") or 0.0
                ),
                "trial_complete_logged": bool(
                    _shadow_reentry_state.get("trial_complete_logged", False)
                ),
                "items": dict(_shadow_reentry_state.get("items") or {}),
                "results": list(
                    _shadow_reentry_state.get("results") or []
                )[-SHADOW_REENTRY_MAX_RESULTS:],
            }
            tmp = _SHADOW_REENTRY_FILE.with_suffix(
                _SHADOW_REENTRY_FILE.suffix + ".tmp"
            )
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, _SHADOW_REENTRY_FILE)
            _shadow_reentry_last_save_ts = _time_module.time()
        return True
    except Exception as exc:
        log.warning(f"⚠️ Shadow re-entry state save failed [{BOT_TAG}]: {exc}")
        return False


_shadow_reentry_last_save_ts = 0.0


def _shadow_reentry_save_due(force=False):
    now = _time_module.time()
    if force or now - float(_shadow_reentry_last_save_ts or 0.0) >= 5.0:
        return _save_shadow_reentry_state()
    return False


def _load_shadow_reentry_state():
    global _shadow_reentry_state
    state = _shadow_reentry_default_state()
    try:
        if _SHADOW_REENTRY_FILE.exists():
            raw = json.loads(
                _SHADOW_REENTRY_FILE.read_text(encoding="utf-8") or "{}"
            )
            if isinstance(raw, dict):
                stored_policy = str(raw.get("policy_id") or "LEGACY")
                if stored_policy != str(SHADOW_REENTRY_POLICY_ID):
                    log.info(
                        f"🧪 SHADOW_REENTRY_TRIAL_RESET [{BOT_TAG}] | "
                        f"old_policy={stored_policy} "
                        f"new_policy={SHADOW_REENTRY_POLICY_ID} "
                        "reason=profit_trail_recalibration mode=NO_ORDER"
                    )
                    with _shadow_reentry_lock:
                        _shadow_reentry_state = state
                    return state
                state["policy_id"] = stored_policy
                state["trial_started_at"] = float(
                    raw.get("trial_started_at") or 0.0
                )
                state["trial_complete_logged"] = bool(
                    raw.get("trial_complete_logged", False)
                )
                if isinstance(raw.get("items"), dict):
                    state["items"] = raw["items"]
                if isinstance(raw.get("results"), list):
                    state["results"] = raw["results"][
                        -SHADOW_REENTRY_MAX_RESULTS:
                    ]
    except Exception as exc:
        log.warning(
            f"⚠️ Shadow re-entry state unreadable [{BOT_TAG}] — "
            f"starting a clean trial state: {exc}"
        )
    with _shadow_reentry_lock:
        _shadow_reentry_state = state
    return state


def _ensure_shadow_reentry_trial_started(now=None):
    """Start the configured observation window once and preserve it on restart."""
    if not SHADOW_REENTRY_ENABLED:
        return False
    now = float(now if now is not None else _time_module.time())
    started = False
    with _shadow_reentry_lock:
        if float(_shadow_reentry_state.get("trial_started_at") or 0.0) <= 0:
            _shadow_reentry_state["trial_started_at"] = now
            _shadow_reentry_state["trial_complete_logged"] = False
            started = True
    if started:
        _shadow_reentry_save_due(force=True)
        log.info(
            f"🧪 SHADOW_REENTRY_TRIAL_STARTED [{BOT_TAG}] | "
            f"days={SHADOW_REENTRY_TRIAL_DAYS:g} risk=${SHADOW_REENTRY_RISK_USD:.2f} "
            f"reclaim=${SHADOW_REENTRY_RECLAIM_USD:.2f} "
            f"policy={SHADOW_REENTRY_POLICY_ID} mode=NO_ORDER"
        )
    return True


def _shadow_reentry_trial_active(now=None):
    if not SHADOW_REENTRY_ENABLED:
        return False
    now = float(now if now is not None else _time_module.time())
    with _shadow_reentry_lock:
        started = float(
            _shadow_reentry_state.get("trial_started_at") or 0.0
        )
    if started <= 0:
        return False
    duration = max(0.0, float(SHADOW_REENTRY_TRIAL_DAYS)) * 86400.0
    return duration > 0 and now < started + duration


def _shadow_reentry_candidate_eligible(reason, pnl):
    """Pure eligibility gate for a low-profit Profit-Lock close."""
    try:
        value = float(pnl)
    except (TypeError, ValueError):
        return False
    normalized = " ".join(str(reason or "").strip().casefold().split())
    return bool(
        normalized == "profit lock"
        and value > float(SHADOW_REENTRY_MIN_PROFIT_USD)
        and value < float(SHADOW_REENTRY_MAX_PROFIT_USD)
    )


def _shadow_rate_value(bar, name, index):
    try:
        return float(bar[name])
    except Exception:
        try:
            return float(getattr(bar, name))
        except Exception:
            try:
                return float(bar[index])
            except Exception:
                return 0.0


def _shadow_m1_direction_confirmed(rates, action):
    """Require the last CLOSED M1 body to point in the original direction."""
    if rates is None:
        return False
    try:
        if len(rates) < 1:
            return False
        bar = rates[-1]
    except Exception:
        return False
    open_price = _shadow_rate_value(bar, "open", 1)
    close_price = _shadow_rate_value(bar, "close", 4)
    action = str(action or "").upper()
    if action == "BUY":
        return close_price > open_price
    if action == "SELL":
        return close_price < open_price
    return False


def _shadow_closed_m1_snapshot(symbol, action):
    try:
        rates = mt5.copy_rates_from_pos(
            symbol, mt5.TIMEFRAME_M1, 1, 1
        )
        if not _shadow_m1_direction_confirmed(rates, action):
            return None
        bar = rates[-1]
        return {
            "time": int(_shadow_rate_value(bar, "time", 0)),
            "open": _shadow_rate_value(bar, "open", 1),
            "close": _shadow_rate_value(bar, "close", 4),
        }
    except Exception:
        return None


def _shadow_close_price(close_deals, trade):
    """Resolve the actual exit deal price, with a read-only tick fallback."""
    try:
        exits = [
            deal for deal in (close_deals or [])
            if getattr(deal, "entry", None) in (1, 2, 3)
            and float(getattr(deal, "price", 0) or 0) > 0
        ]
        if exits:
            exits.sort(
                key=lambda deal: (
                    int(getattr(deal, "time_msc", 0) or 0),
                    int(getattr(deal, "time", 0) or 0),
                    int(getattr(deal, "ticket", 0) or 0),
                )
            )
            return float(getattr(exits[-1], "price"))
    except Exception:
        pass
    try:
        tick = mt5.symbol_info_tick(trade.get("symbol"))
        if tick:
            return float(
                tick.bid
                if str(trade.get("action")).upper() == "BUY"
                else tick.ask
            )
    except Exception:
        pass
    return 0.0


def _shadow_origin_already_seen(origin_key):
    with _shadow_reentry_lock:
        if any(
            str(item.get("origin_key")) == str(origin_key)
            for item in (_shadow_reentry_state.get("items") or {}).values()
        ):
            return True
        return any(
            str(item.get("origin_key")) == str(origin_key)
            for item in (_shadow_reentry_state.get("results") or [])
        )


def _arm_shadow_reentry_candidate(
    ticket, trade, pnl, close_reason, audit_row=None, close_deals=None
):
    """Arm exactly one hypothetical retry for an original signal group."""
    if not SHADOW_REENTRY_ENABLED:
        return False
    now = _time_module.time()
    _ensure_shadow_reentry_trial_started(now)
    if not _shadow_reentry_trial_active(now):
        return False
    if not _shadow_reentry_candidate_eligible(close_reason, pnl):
        return False
    audit_row = dict(audit_row or {})
    action = str(
        audit_row.get("action") or trade.get("action") or ""
    ).upper()
    symbol = str(
        audit_row.get("symbol") or trade.get("symbol") or ""
    )
    chat_id = trade.get("chat_id") or audit_row.get("channel_id")
    close_price = _shadow_close_price(close_deals, trade)
    if (
        action not in ("BUY", "SELL")
        or not symbol
        or chat_id is None
        or close_price <= 0
    ):
        log.warning(
            f"🧪 SHADOW_REENTRY_SKIPPED [{BOT_TAG}] | ticket={ticket} "
            "reason=missing_identity_or_close_price mode=NO_ORDER"
        )
        return False
    signal_group_id = audit_row.get("signal_group_id")
    origin_key = (
        f"group:{signal_group_id}"
        if signal_group_id
        else f"ticket:{int(ticket)}"
    )
    if _shadow_origin_already_seen(origin_key):
        log.info(
            f"🧪 SHADOW_REENTRY_SKIPPED [{BOT_TAG}] | ticket={ticket} "
            f"origin={origin_key} reason=one_retry_already_recorded mode=NO_ORDER"
        )
        return False
    reclaim = (
        close_price + float(SHADOW_REENTRY_RECLAIM_USD)
        if action == "BUY"
        else close_price - float(SHADOW_REENTRY_RECLAIM_USD)
    )
    try:
        info = mt5.symbol_info(symbol)
        digits = int(getattr(info, "digits", 2) or 2)
    except Exception:
        digits = 2
    item_key = f"{BOT_TAG}:{int(ticket)}"
    item = {
        "id": item_key,
        "origin_key": origin_key,
        "original_ticket": int(ticket),
        "signal_group_id": signal_group_id,
        "message_id": audit_row.get("message_id"),
        "chat_id": int(chat_id),
        "channel": (
            audit_row.get("channel")
            or CHANNEL_LABELS.get(int(chat_id))
            or CHANNELS.get(int(chat_id))
            or str(chat_id)
        ),
        "symbol": symbol,
        "action": action,
        "original_entry": float(
            audit_row.get("entry") or trade.get("entry") or 0.0
        ),
        "original_pnl": round(float(pnl), 4),
        "original_mfe": audit_row.get("mfe"),
        "original_mae": audit_row.get("mae"),
        "close_reason": str(close_reason),
        "close_price": round(close_price, digits),
        "reclaim_price": round(reclaim, digits),
        "armed_at": now,
        "expires_at": now + float(SHADOW_REENTRY_ARM_TTL_SEC),
        "stage": "ARMED",
        "mode": "NO_ORDER",
        "policy_id": str(
            globals().get("SHADOW_REENTRY_POLICY_ID", "LEGACY")
        ),
        "risk_usd": float(SHADOW_REENTRY_RISK_USD),
    }
    with _shadow_reentry_lock:
        _shadow_reentry_state.setdefault("items", {})[item_key] = item
    _shadow_reentry_save_due(force=True)
    _shadow_ledger = globals().get("_ledger_event")
    if callable(_shadow_ledger):
        _shadow_ledger(
            "shadow_reentry_armed",
            chat_id=int(chat_id),
            channel_name=item.get("channel"),
            message_id=item.get("message_id"),
            signal_group_id=item.get("signal_group_id"),
            sig={
                "action": action,
                "symbol": symbol,
                "entry": item.get("close_price"),
            },
            risk_budget=SHADOW_REENTRY_RISK_USD,
            ticket=int(ticket),
            pnl=float(pnl),
            details={
                "policy_id": globals().get(
                    "SHADOW_REENTRY_POLICY_ID", "LEGACY"
                ),
                "reclaim_price": item.get("reclaim_price"),
                "mode": "NO_ORDER",
            },
        )
    log.info(
        f"🧪 SHADOW_REENTRY_ARMED [{BOT_TAG}] | ticket={ticket} "
        f"ch={item['channel']} action={action} close={item['close_price']:.2f} "
        f"reclaim={item['reclaim_price']:.2f} pnl=${float(pnl):+.2f} "
        f"ttl={SHADOW_REENTRY_ARM_TTL_SEC:.0f}s mode=NO_ORDER"
    )
    return True


def _shadow_profit_usd(item, current_price):
    """Gross hypothetical PnL; never sends or modifies a broker order."""
    try:
        action = str(item.get("action") or "").upper()
        symbol = str(item.get("symbol") or "")
        volume = float(item.get("volume") or LOT_SIZE)
        entry = float(item.get("shadow_entry") or 0.0)
        current = float(current_price)
        order_type = (
            mt5.ORDER_TYPE_BUY if action == "BUY" else mt5.ORDER_TYPE_SELL
        )
        value = mt5.order_calc_profit(
            order_type, symbol, volume, entry, current
        )
        if value is not None:
            return float(value)
        info = mt5.symbol_info(symbol)
        tick_size = float(
            getattr(info, "trade_tick_size", 0)
            or getattr(info, "point", 0)
            or 0
        )
        tick_value = float(getattr(info, "trade_tick_value", 0) or 0)
        if tick_size <= 0 or tick_value <= 0:
            return None
        movement = (
            current - entry if action == "BUY" else entry - current
        )
        return movement / tick_size * tick_value * volume
    except Exception:
        return None


def _shadow_risk_distance(symbol, action, entry, volume, risk_usd):
    """Price distance equivalent to the configured hypothetical $7 risk."""
    try:
        order_type = (
            mt5.ORDER_TYPE_BUY
            if str(action).upper() == "BUY"
            else mt5.ORDER_TYPE_SELL
        )
        probe_exit = (
            float(entry) - 1.0
            if str(action).upper() == "BUY"
            else float(entry) + 1.0
        )
        one_unit = mt5.order_calc_profit(
            order_type, symbol, float(volume), float(entry), probe_exit
        )
        if one_unit is not None and abs(float(one_unit)) > 0:
            return float(risk_usd) / abs(float(one_unit))
    except Exception:
        pass
    try:
        info = mt5.symbol_info(symbol)
        return _risk_budget_price_distance(
            risk_usd,
            volume,
            getattr(info, "trade_tick_value", 0),
            getattr(info, "trade_tick_size", 0),
        )
    except Exception:
        return 0.0


def _shadow_finalize(item_key, reason, result_pnl=None, exit_price=None):
    now = _time_module.time()
    with _shadow_reentry_lock:
        item = _shadow_reentry_state.setdefault("items", {}).pop(
            str(item_key), None
        )
        if not item:
            return False
        result = dict(item)
        result.update({
            "stage": "RESULT",
            "result_reason": str(reason),
            "result_at": now,
            "result_pnl": (
                round(float(result_pnl), 4)
                if result_pnl is not None
                else None
            ),
            "shadow_exit": (
                float(exit_price) if exit_price is not None else None
            ),
            "triggered": bool(item.get("opened_at")),
        })
        results = _shadow_reentry_state.setdefault("results", [])
        results.append(result)
        del results[:-SHADOW_REENTRY_MAX_RESULTS]
    _shadow_reentry_save_due(force=True)
    pnl_text = (
        f"${float(result_pnl):+.2f}"
        if result_pnl is not None
        else "n/a"
    )
    _shadow_ledger = globals().get("_ledger_event")
    if callable(_shadow_ledger):
        _shadow_ledger(
            "shadow_reentry_result",
            chat_id=item.get("chat_id"),
            channel_name=item.get("channel"),
            message_id=item.get("message_id"),
            signal_group_id=item.get("signal_group_id"),
            sig={
                "action": item.get("action"),
                "symbol": item.get("symbol"),
                "entry": item.get("shadow_entry"),
            },
            risk_budget=item.get("risk_usd"),
            ticket=item.get("original_ticket"),
            pnl=result_pnl,
            mfe=item.get("peak_profit_usd"),
            mae=item.get("mae_usd"),
            details={
                "policy_id": item.get("policy_id"),
                "triggered": bool(item.get("opened_at")),
                "result_reason": str(reason),
                "mode": "NO_ORDER",
            },
        )
    log.info(
        f"🧪 SHADOW_REENTRY_RESULT [{BOT_TAG}] | "
        f"ticket={item.get('original_ticket')} ch={item.get('channel')} "
        f"action={item.get('action')} triggered={bool(item.get('opened_at'))} "
        f"reason={reason} pnl={pnl_text} mode=NO_ORDER"
    )
    return True


def _shadow_cancel_channel(chat_id, reason):
    """Cancel/close only hypothetical observations for this Telegram source."""
    if not SHADOW_REENTRY_ENABLED or chat_id is None:
        return 0
    with _shadow_reentry_lock:
        candidates = [
            (key, dict(item))
            for key, item in (
                _shadow_reentry_state.get("items") or {}
            ).items()
            if int(item.get("chat_id") or 0) == int(chat_id)
        ]
    cancelled = 0
    for key, item in candidates:
        pnl = None
        exit_price = None
        if item.get("stage") == "OPEN":
            try:
                tick = mt5.symbol_info_tick(item.get("symbol"))
                if tick:
                    exit_price = float(
                        tick.bid
                        if item.get("action") == "BUY"
                        else tick.ask
                    )
                    pnl = _shadow_profit_usd(item, exit_price)
            except Exception:
                pass
        cancelled += int(
            _shadow_finalize(
                key, f"CANCELLED_{reason}", pnl, exit_price
            )
        )
    return cancelled


def _shadow_management_requires_cancel(cmd):
    kind = str((cmd or {}).get("type") or "").lower()
    return kind in {
        "breakeven",
        "close_all",
        "close_at",
        "exit_at",
        "close_entry_now",
        "close_entry_at",
        "close_entries_at",
        "attach_tp_by_entry",
        "close_pips",
    }


def _shadow_note_explicit_signals(chat_id, sigs):
    if not SHADOW_REENTRY_ENABLED:
        return 0
    actions = {
        str(sig.get("action") or "").upper()
        for sig in (sigs or [])
        if str(sig.get("action") or "").upper() in ("BUY", "SELL")
    }
    if not actions:
        return 0
    with _shadow_reentry_lock:
        original_actions = {
            str(item.get("action") or "").upper()
            for item in (
                _shadow_reentry_state.get("items") or {}
            ).values()
            if int(item.get("chat_id") or 0) == int(chat_id)
        }
    if any(
        action in actions
        for action in (
            "SELL" if original == "BUY" else "BUY"
            for original in original_actions
            if original in ("BUY", "SELL")
        )
    ):
        return _shadow_cancel_channel(chat_id, "OPPOSITE_SIGNAL")
    return 0


def _shadow_trial_summary():
    with _shadow_reentry_lock:
        results = list(_shadow_reentry_state.get("results") or [])
    triggered = [row for row in results if row.get("triggered")]
    measured = [
        float(row["result_pnl"])
        for row in triggered
        if row.get("result_pnl") is not None
    ]
    wins = [pnl for pnl in measured if pnl > 0]
    losses = [pnl for pnl in measured if pnl < 0]
    gross_win = sum(wins)
    gross_loss = sum(losses)
    return {
        "armed": len(results),
        "triggered": len(triggered),
        "no_reclaim": sum(
            1 for row in results
            if row.get("result_reason") == "NO_RECLAIM_5M"
        ),
        "cancelled": sum(
            1 for row in results
            if str(row.get("result_reason") or "").startswith("CANCELLED_")
        ),
        "measured": len(measured),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": 100.0 * len(wins) / len(measured) if measured else 0.0,
        "profit_factor": (
            gross_win / abs(gross_loss) if gross_loss < 0 else None
        ),
        "gross_win": gross_win,
        "gross_loss": gross_loss,
        "net": sum(measured),
    }


def _shadow_maybe_complete_trial(now=None):
    if not SHADOW_REENTRY_ENABLED:
        return False
    now = float(now if now is not None else _time_module.time())
    with _shadow_reentry_lock:
        started = float(
            _shadow_reentry_state.get("trial_started_at") or 0.0
        )
        already = bool(
            _shadow_reentry_state.get("trial_complete_logged")
        )
        active_items = len(_shadow_reentry_state.get("items") or {})
    end = started + max(
        0.0, float(SHADOW_REENTRY_TRIAL_DAYS)
    ) * 86400.0
    if started <= 0 or now < end or active_items or already:
        return False
    stats = _shadow_trial_summary()
    _shadow_pf = stats.get("profit_factor")
    _shadow_pf_text = "∞" if _shadow_pf is None else f"{float(_shadow_pf):.2f}"
    log.info(
        f"🧪 SHADOW_REENTRY_TRIAL_COMPLETE [{BOT_TAG}] | "
        f"days={SHADOW_REENTRY_TRIAL_DAYS:g} armed={stats['armed']} "
        f"triggered={stats['triggered']} no_reclaim={stats['no_reclaim']} "
        f"cancelled={stats['cancelled']} measured={stats['measured']} "
        f"wins={stats['wins']} losses={stats['losses']} "
        f"WR={stats['win_rate']:.1f}% PF={_shadow_pf_text} "
        f"net=${stats['net']:+.2f} policy={SHADOW_REENTRY_POLICY_ID} "
        "mode=NO_ORDER"
    )
    with _shadow_reentry_lock:
        _shadow_reentry_state["trial_complete_logged"] = True
    _shadow_reentry_save_due(force=True)
    return True


def _shadow_open_candidate(item_key, tick, m1_bar, now):
    with _shadow_reentry_lock:
        item = dict(
            (_shadow_reentry_state.get("items") or {}).get(
                str(item_key)
            ) or {}
        )
    if not item or item.get("stage") != "ARMED":
        return False
    action = str(item.get("action") or "").upper()
    entry = float(tick.ask if action == "BUY" else tick.bid)
    volume = float(LOT_SIZE)
    distance = _shadow_risk_distance(
        item.get("symbol"), action, entry, volume,
        SHADOW_REENTRY_RISK_USD,
    )
    if distance <= 0:
        return _shadow_finalize(
            item_key, "RISK_METADATA_UNAVAILABLE", None, entry
        )
    try:
        info = mt5.symbol_info(item.get("symbol"))
        digits = int(getattr(info, "digits", 2) or 2)
    except Exception:
        digits = 2
    shadow_sl = round(
        entry - distance if action == "BUY" else entry + distance,
        digits,
    )
    with _shadow_reentry_lock:
        current = (
            _shadow_reentry_state.get("items") or {}
        ).get(str(item_key))
        if not current or current.get("stage") != "ARMED":
            return False
        current.update({
            "stage": "OPEN",
            "opened_at": float(now),
            "eval_expires_at": float(now) + float(SHADOW_REENTRY_EVAL_SEC),
            "shadow_entry": round(entry, digits),
            "shadow_sl": shadow_sl,
            "volume": volume,
            "peak_profit_usd": 0.0,
            "mae_usd": 0.0,
            "locked_profit_usd": 0.0,
            "trail_active": False,
            "m1_bar_time": int(m1_bar.get("time") or 0),
            "m1_open": float(m1_bar.get("open") or 0.0),
            "m1_close": float(m1_bar.get("close") or 0.0),
        })
        item = dict(current)
    _shadow_reentry_save_due(force=True)
    _shadow_ledger = globals().get("_ledger_event")
    if callable(_shadow_ledger):
        _shadow_ledger(
            "shadow_reentry_triggered",
            chat_id=item.get("chat_id"),
            channel_name=item.get("channel"),
            message_id=item.get("message_id"),
            signal_group_id=item.get("signal_group_id"),
            sig={
                "action": action,
                "symbol": item.get("symbol"),
                "entry": entry,
                "sl": shadow_sl,
            },
            risk_budget=SHADOW_REENTRY_RISK_USD,
            ticket=item.get("original_ticket"),
            details={
                "policy_id": item.get("policy_id"),
                "m1_open": m1_bar.get("open"),
                "m1_close": m1_bar.get("close"),
                "mode": "NO_ORDER",
            },
        )
    log.info(
        f"🧪 SHADOW_REENTRY_TRIGGERED [{BOT_TAG}] | "
        f"ticket={item.get('original_ticket')} ch={item.get('channel')} "
        f"{action} {item.get('symbol')} entry={entry:.2f} "
        f"SL={shadow_sl:.2f} risk=${SHADOW_REENTRY_RISK_USD:.2f} "
        f"M1={m1_bar.get('open'):.2f}→{m1_bar.get('close'):.2f} "
        "mode=NO_ORDER"
    )
    return True


def _shadow_process_open_item(item_key, item, tick, now):
    action = str(item.get("action") or "").upper()
    current_price = float(tick.bid if action == "BUY" else tick.ask)
    pnl = _shadow_profit_usd(item, current_price)
    if pnl is None:
        return False
    sl = float(item.get("shadow_sl") or 0.0)
    stop_hit = bool(
        sl > 0
        and (
            (action == "BUY" and current_price <= sl)
            or (action == "SELL" and current_price >= sl)
        )
    )
    if stop_hit:
        reason = (
            "SHADOW_PROFIT_LOCK"
            if float(item.get("locked_profit_usd") or 0.0) > 0
            else "SHADOW_RISK_SL"
        )
        return _shadow_finalize(
            item_key, reason, pnl, current_price
        )
    if now >= float(item.get("eval_expires_at") or now):
        return _shadow_finalize(
            item_key, "TIME_30M", pnl, current_price
        )

    peak = max(float(item.get("peak_profit_usd") or 0.0), float(pnl))
    mae = min(float(item.get("mae_usd") or 0.0), float(pnl))
    locked = float(item.get("locked_profit_usd") or 0.0)
    trail_active = bool(item.get("trail_active"))
    new_sl = sl
    wanted = _profit_lock_target_usd(peak)
    try:
        info = mt5.symbol_info(item.get("symbol"))
        tick_size = float(
            getattr(info, "trade_tick_size", 0)
            or getattr(info, "point", 0)
            or 0
        )
        tick_value = float(getattr(info, "trade_tick_value", 0) or 0)
        point = float(getattr(info, "point", 0) or 0.01)
        digits = int(getattr(info, "digits", 2) or 2)
    except Exception:
        tick_size = tick_value = 0.0
        point, digits = 0.01, 2

    if (
        wanted > 0
        and pnl >= wanted + 0.05
        and (wanted - locked >= 0.10 or locked <= 0)
    ):
        lock_price = _profit_usd_to_price(
            float(item.get("shadow_entry") or 0),
            action == "BUY",
            wanted,
            tick_size,
            tick_value,
            float(item.get("volume") or LOT_SIZE),
            digits,
        )
        if lock_price is not None and (
            (action == "BUY" and lock_price > new_sl)
            or (action == "SELL" and (new_sl == 0 or lock_price < new_sl))
        ):
            new_sl = lock_price
            locked = wanted
            trail_active = True

    if trail_active and tick_size > 0 and tick_value > 0:
        atr = get_atr(item.get("symbol")) or (200 * point)
        atr_distance = float(atr) * 2.0
        atr_step = max(float(atr) * 0.3, 20 * point)
        lock_price = _profit_usd_to_price(
            float(item.get("shadow_entry") or 0),
            action == "BUY",
            max(locked, _profit_lock_target_usd(peak)),
            tick_size,
            tick_value,
            float(item.get("volume") or LOT_SIZE),
            digits,
        )
        if lock_price is not None:
            if action == "BUY":
                candidate = round(
                    max(lock_price, current_price - atr_distance), digits
                )
                if candidate > new_sl + atr_step:
                    new_sl = candidate
            else:
                candidate = round(
                    min(lock_price, current_price + atr_distance), digits
                )
                if new_sl == 0 or candidate < new_sl - atr_step:
                    new_sl = candidate

    with _shadow_reentry_lock:
        current = (
            _shadow_reentry_state.get("items") or {}
        ).get(str(item_key))
        if not current or current.get("stage") != "OPEN":
            return False
        current.update({
            "last_price": current_price,
            "last_pnl_usd": round(float(pnl), 4),
            "peak_profit_usd": round(float(peak), 4),
            "mae_usd": round(float(mae), 4),
            "locked_profit_usd": round(float(locked), 4),
            "trail_active": bool(trail_active),
            "shadow_sl": round(float(new_sl), digits),
            "last_update_at": float(now),
        })
    _shadow_reentry_save_due()
    return True


async def monitor_shadow_reentries():
    """Evaluate the 3-day retry experiment without ever placing a trade."""
    while True:
        try:
            now = _time_module.time()
            with _shadow_reentry_lock:
                items = [
                    (key, dict(item))
                    for key, item in (
                        _shadow_reentry_state.get("items") or {}
                    ).items()
                ]
            for key, item in items:
                stage = item.get("stage")
                if stage == "ARMED":
                    if now >= float(item.get("expires_at") or now):
                        _shadow_finalize(key, "NO_RECLAIM_5M")
                        continue
                    tick = mt5.symbol_info_tick(item.get("symbol"))
                    if not tick:
                        continue
                    action = str(item.get("action") or "").upper()
                    executable_price = float(
                        tick.ask if action == "BUY" else tick.bid
                    )
                    reclaim = float(item.get("reclaim_price") or 0.0)
                    reclaimed = (
                        executable_price >= reclaim
                        if action == "BUY"
                        else executable_price <= reclaim
                    )
                    if not reclaimed:
                        continue
                    m1_bar = _shadow_closed_m1_snapshot(
                        item.get("symbol"), action
                    )
                    if m1_bar:
                        _shadow_open_candidate(key, tick, m1_bar, now)
                elif stage == "OPEN":
                    tick = mt5.symbol_info_tick(item.get("symbol"))
                    if tick:
                        _shadow_process_open_item(
                            key, item, tick, now
                        )
            _shadow_maybe_complete_trial(now)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning(
                f"⚠️ monitor_shadow_reentries [{BOT_TAG}]: {exc}",
                exc_info=True,
            )
        await safe_sleep(1.0)


async def monitor_trailing_stop():
    """
    V85.16 adaptive progressive profit-lock trailing:
      - Before peak $1.50: leave the trade room.
      - From peak $1.50: the first automatic protected floor is +$1, not BE.
      - TP1 is a virtual marker: it never closes; it arms the same +$1 trail.
      - $2.50..<$4.00: continuously retain about 55% of the peak.
      - From $4.00: retain about 65% of the peak while ATR leaves trend room.
      - Re-apply after each meaningful ~$0.10 improvement in protected profit.
    """
    PROFIT_GUARD_TRIGGER = 1.50
    PROFIT_LOCK_STEP     = 0.10
    PROFIT_APPLY_BUFFER  = 0.05
    TP1_SECURE_USD       = MIN_PROFIT_LOCK_USD
    ATR_TRAIL_MULT       = 2.0
    ATR_TRAIL_STEP       = 0.3
    TRAIL_DIST_FALLBACK  = 200
    TRAIL_STEP_FALLBACK  = 20
    MAX_SPIKE_POINTS     = 500
    SAFETY_TP_ATR        = 1.5
    SAFETY_TP_STEP       = 0.3

    _pos_locks: dict = {}
    _emg_tp_set: set  = set()   # tickets اللي اتحدد ليها Emergency TP
    _last_state_save   = 0.0      # debounce: max once every 5s
    import time as _tsave

    async def _maybe_save():
        nonlocal _last_state_save
        now = _tsave.time()
        if now - _last_state_save < 5:
            return   # debounce: skip if saved recently
        _last_state_save = now
        await asyncio.to_thread(_save_trailing_state)
    def _get_pos_lock(ticket):
        if ticket not in _pos_locks:
            _pos_locks[ticket] = asyncio.Lock()
        return _pos_locks[ticket]

    while True:
        try:
            positions    = mt5.positions_get() or []
            open_tickets = {p.ticket for p in positions}
            _worst_loss_usd = 0.0   # أكبر خسارة في الدورة دي (للفحص السريع لو قربت من الـ Active Stop)

            # Pending activation tracking. Some brokers keep the order ticket as
            # the position ticket; others assign a new one. Match first by exact
            # ticket, then by channel ownership + symbol + direction + entry.
            if _pending_limit_tps:
                _claimed_positions = set()
                for _ptk in list(_pending_limit_tps.keys()):
                    _meta_cur = _pending_limit_tps.get(_ptk) or {}
                    _matched_pos = next((p for p in positions if int(p.ticket) == int(_ptk)), None)
                    if _matched_pos is None:
                        _cid = _meta_cur.get("chat_id")
                        _action = str(_meta_cur.get("action") or "").upper()
                        _symbol = str(_meta_cur.get("symbol") or "")
                        _entry = float(_meta_cur.get("entry") or 0.0)
                        _created = float(_meta_cur.get("ts") or 0.0)
                        _candidates = []
                        for _p in positions:
                            if int(_p.ticket) in _claimed_positions:
                                continue
                            if _cid is not None and not is_position_for_channel(_p, int(_cid)):
                                continue
                            if _symbol and str(_p.symbol) != _symbol:
                                continue
                            if _action and _mt5_obj_action(_p) != _action:
                                continue
                            _opened = float(getattr(_p, "time", 0) or 0)
                            if _created and _opened and _opened < (_created - 120.0):
                                continue
                            _distance = abs(float(getattr(_p, "price_open", 0) or 0) - _entry)
                            if _entry and _distance > 2.0:
                                continue
                            _candidates.append((_distance, _opened, int(_p.ticket), _p))
                        if _candidates:
                            _candidates.sort(key=lambda row: (row[0], row[1], row[2]))
                            _matched_pos = _candidates[0][3]
                    if _matched_pos is not None:
                        _meta = _pending_limit_tps.pop(_ptk, None) or {}
                        _new_ticket = int(_matched_pos.ticket)
                        _claimed_positions.add(_new_ticket)
                        _pending_risk = float(
                            _meta.get("risk_budget")
                            or _max_loss_for_channel(_meta.get("chat_id"))
                        )
                        _post_fill = await asyncio.to_thread(
                            _enforce_post_fill_risk_cap,
                            _matched_pos,
                            _mt5_obj_action(_matched_pos),
                            _pending_risk,
                            _meta.get("chat_id"),
                        )
                        if _post_fill.get("sl") is not None:
                            _meta["sl"] = float(_post_fill["sl"])
                        if _post_fill.get("closed"):
                            log.warning(
                                f"🛑 Pending #{_ptk} activation #{_new_ticket} "
                                "closed immediately because the actual fill "
                                "could not retain the hard per-order risk cap"
                            )
                            continue
                        _t = list(_meta.get("tps") or [])
                        if USE_VIRTUAL_TP_TRAILING and _t:
                            register_trailing_tp(
                                _new_ticket,
                                _t[0] if len(_t) > 0 else None,
                                _t[1] if len(_t) > 1 else None,
                                _t[2] if len(_t) > 2 else None,
                                _t[3] if len(_t) > 3 else None,
                            )
                        else:
                            _trailing_state.setdefault(_new_ticket, {})
                        try:
                            from channel_guard import migrate_trade_audit, ensure_trade_audit
                            _migrated = migrate_trade_audit(
                                int(_ptk), _new_ticket,
                                actual_entry=float(_matched_pos.price_open),
                                entry_type="TRIGGERED_PENDING", logger=log,
                            )
                            if not _migrated and _meta.get("chat_id") is not None:
                                _cid = int(_meta["chat_id"])
                                ensure_trade_audit(
                                    _new_ticket, _cid,
                                    CHANNEL_LABELS.get(_cid, CHANNELS.get(_cid, str(_cid))),
                                    _matched_pos.symbol, _mt5_obj_action(_matched_pos),
                                    float(_matched_pos.price_open), "TRIGGERED_PENDING",
                                    {"_telegram_lag_ms": None, "_market_on_arrival": None},
                                    opened_at=float(getattr(_matched_pos, "time", 0) or _time_module.time()),
                                    logger=log,
                                )
                        except Exception as _pending_audit_exc:
                            log.debug(f"pending audit migration: {_pending_audit_exc}")
                        log.info(
                            f"🔗 Pending #{_ptk} اتفعّل كصفقة #{_new_ticket}"
                            + (f" → ربطنا {len(_t)} أهداف افتراضية للتريلينج" if USE_VIRTUAL_TP_TRAILING and _t else
                               " → Profit Lock/trailing ready")
                        )
                    elif _meta_age_expired(_meta_cur):
                        _pending_limit_tps.pop(_ptk, None)   # تنظيف أوامر قديمة لغيت

            _state_pruned = False
            for tk in list(_trail_activated_global.keys()):
                if tk not in open_tickets:
                    del _trail_activated_global[tk]
                    _state_pruned = True
            for tk in list(_pos_locks.keys()):
                if tk not in open_tickets: del _pos_locks[tk]
            for tk in list(_active_stop_breach_since.keys()):
                if tk not in open_tickets: _active_stop_breach_since.pop(tk, None)
            _active_stop_hard_set.intersection_update(open_tickets)
            _position_age_clock_warned.intersection_update(open_tickets)
            _emg_tp_set -= _emg_tp_set - open_tickets  # cleanup closed positions
            with _state_lock:
                for tk in list(_peak.keys()):
                    if tk not in open_tickets:
                        del _peak[tk]
                        _state_pruned = True
                for tk in list(_trailing_state.keys()):
                    if tk not in open_tickets:
                        del _trailing_state[tk]
                        _state_pruned = True
            if _state_pruned:
                await asyncio.to_thread(_save_trailing_state)

            for p in positions:
                # FIX (الأهم): صفقات البوت بس — ما نلمسش صفقاتك اليدوية ولا أي
                # EA تاني على نفس الحساب (كان ممكن يقفلها -$5 أو يحرّك SL/TP).
                if not _is_our_position(p):
                    continue
                sym_info = mt5.symbol_info(p.symbol)
                tick     = mt5.symbol_info_tick(p.symbol)
                if not sym_info or not tick: continue

                is_buy  = p.type == 0
                pt      = sym_info.point
                digits  = sym_info.digits
                entry   = p.price_open
                sl      = p.sl
                tk      = p.ticket
                current = tick.bid if is_buy else tick.ask
                profit_pts = (current - entry) / pt if is_buy else (entry - current) / pt

                # ── حساب الربح الحالي بالدولار (موجّه — موجب ربح/سالب خسارة) ──
                # bug خطير (19/6): كان abs() → الخسارة تبان ربح، فالـ SL يتحرك
                # غلط ويقفل صفقات خاسرة كأنها مؤمّنة (VIP GOLD على Xlence).
                # ملاحظة: الحساب ده اتنقل بره الـ lock وفوق الـ Spike Filter عشان
                # الـ Active Stop يشتغل دايماً (شوف الإصلاح تحت).
                _tick_val = sym_info.trade_tick_value or 1.0
                _tick_sz  = sym_info.trade_tick_size  or pt
                _dir_sign = 1.0 if is_buy else -1.0
                _profit_usd = _dir_sign * (current - entry) / _tick_sz * _tick_val * p.volume \
                              if _tick_sz > 0 else 0.0
                # استخدم رقم MT5 الحي أيضاً؛ أحياناً يكون أدق لأنه يشمل spread/commission/symbol math.
                _mt5_profit_usd = float(getattr(p, "profit", 0.0) or 0.0)
                _loss_probe_usd = min(_profit_usd, _mt5_profit_usd)
                if _loss_probe_usd < _worst_loss_usd:
                    _worst_loss_usd = _loss_probe_usd   # أكبر خسارة لحد دلوقتي في الدورة

                # Explicit ``قفل على الدخول`` issued while a trade was losing:
                # keep a broker TP at the opening price. If the broker rejected
                # the first attempt because the target was too close, retry
                # every five seconds. If price crosses the entry first, close
                # immediately instead of leaving the position exposed again.
                # The intent lives in _trailing_state, so restart preserves it.
                _be_exit_state = _trailing_state.get(int(tk), {})
                if _be_exit_state.get("breakeven_exit_at_entry"):
                    _be_exit_price = float(
                        _be_exit_state.get("breakeven_exit_price") or entry
                    )
                    _be_exit_reached = bool(
                        (is_buy and current >= _be_exit_price)
                        or ((not is_buy) and current <= _be_exit_price)
                    )
                    if _be_exit_reached:
                        async with _get_pos_lock(tk):
                            _be_closed = close_position(
                                p,
                                reason="breakeven_entry_exit",
                                deviation=ACTIVE_STOP_DEVIATION,
                            )
                        if _be_closed:
                            try:
                                from channel_guard import mark_close_reason
                                mark_close_reason(tk, "Channel close at entry")
                            except Exception:
                                pass
                            log.info(
                                f"🎯 Breakeven entry exit #{tk} | "
                                f"target={_be_exit_price:.{digits}f} "
                                f"market={current:.{digits}f}"
                            )
                            with _state_lock:
                                _trailing_state.pop(tk, None)
                                _peak.pop(tk, None)
                            await asyncio.to_thread(_save_trailing_state)
                            continue
                    else:
                        _be_existing_tp = float(getattr(p, "tp", 0) or 0)
                        _be_tp_ok = abs(_be_existing_tp - _be_exit_price) <= max(
                            pt * 2, 0.00001
                        )
                        _be_last_attempt = float(
                            _be_exit_state.get("breakeven_last_attempt", 0) or 0
                        )
                        if (not _be_tp_ok
                                and _tsave.time() - _be_last_attempt >= 5.0):
                            _be_exit_state["breakeven_last_attempt"] = _tsave.time()
                            _be_retry = safe_sltp(
                                p.symbol,
                                tk,
                                p.sl,
                                _be_exit_price,
                                allow_explicit_tp=True,
                            )
                            if _be_retry and _be_retry.retcode in (
                                mt5.TRADE_RETCODE_DONE,
                                1,
                                10008,
                                getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025),
                            ):
                                _be_exit_state["breakeven_exit_pending"] = False
                                log.info(
                                    f"🎯 Breakeven exit armed #{tk} | "
                                    f"TP → entry {_be_exit_price}"
                                )
                            else:
                                _be_exit_state["breakeven_exit_pending"] = True
                                log.debug(
                                    f"Breakeven TP retry pending #{tk} | "
                                    f"target={_be_exit_price}"
                                )
                            await _maybe_save()

                # ── 🛑 Active Stop V85.16: مخاطرة دخول ثابتة بلا تراكم ──
                # 1) أول 8 دقائق: مهلة تنفّس كاملة.
                # 2) عند 75% من مخاطرة الدخول الأصلية: إنذار فقط.
                # 3) عند 90%: إغلاق بعد تأكيد 60ث.
                # 4) عند 97%: حزام SL فعلي قريب جداً من SL القناة.
                # مرجع المخاطرة يتجمّد قبل تحريك الحزام، لذلك 97% لا تصبح
                # 97% من 97% في الدورة التالية.
                _p_time = getattr(p, "time", 0)
                _age_now = _mt5_server_now()
                try:
                    _raw_age = float(_age_now) - float(_p_time) if _p_time else None
                except (TypeError, ValueError, OverflowError):
                    _raw_age = None
                _age = _position_age_for_protection(_age_now, _p_time)
                _age_guarded = _raw_age is None or _raw_age < 0

                _as_chat_id = _channel_id_for_mt5_object(p)
                _as_profile = dict(CHANNEL_ACTIVE_STOP_PROFILES.get(_as_chat_id, {}) or {})
                _as_min_age = max(0.0, float(_as_profile.get("min_age", ACTIVE_STOP_MIN_AGE)))
                _as_warn_ratio = float(_as_profile.get("warn_ratio", ACTIVE_STOP_CHANNEL_SL_RATIO))
                _as_confirm_ratio = float(_as_profile.get("confirm_ratio", ACTIVE_STOP_CONFIRM_RATIO))
                _as_hard_ratio = float(_as_profile.get("hard_ratio", ACTIVE_STOP_HARD_RATIO))
                _as_confirm_sec = max(0.0, float(_as_profile.get("confirm_sec", ACTIVE_STOP_CONFIRM_SEC)))
                _as_fallback = float(_as_profile.get("fallback_usd", ACTIVE_STOP_FALLBACK_USD))
                if _age_guarded and tk not in _position_age_clock_warned:
                    _position_age_clock_warned.add(tk)
                    log.warning(
                        f"⏳ Protection age guarded #{tk} | raw_age={_raw_age} → age=0s; "
                        f"min_age={_as_min_age:.0f}s remains enforced"
                    )

                _warn_ratio = max(0.10, min(_as_warn_ratio, 0.90))
                _confirm_ratio = max(_warn_ratio, min(_as_confirm_ratio, 0.95))
                _hard_ratio = max(_confirm_ratio, min(_as_hard_ratio, 0.98))
                _fallback_reference = abs(
                    _as_fallback or ACTIVE_STOP_TRIGGER_USD or ACTIVE_STOP_USD
                )
                _warn_trigger = max(0.01, _fallback_reference * _warn_ratio)
                _confirm_trigger = max(
                    _warn_trigger, _fallback_reference * _confirm_ratio
                )
                _hard_trigger = max(
                    _confirm_trigger, _fallback_reference * _hard_ratio
                )
                _trigger_source = f"fixed fallback risk ${_fallback_reference:.2f}"
                _full_sl_loss = 0.0
                _sl_price = 0.0
                _sl_valid = False
                _current_sl_price = 0.0
                try:
                    _current_sl_price = float(getattr(p, "sl", 0.0) or 0.0)
                    _as_state = _trailing_state.setdefault(int(tk), {})
                    (_sl_price, _full_sl_loss, _as_reference_frozen,
                     _as_reference_changed) = _active_stop_reference_snapshot(
                        _as_state, entry, is_buy, _current_sl_price,
                        _tick_sz, _tick_val, p.volume,
                    )
                    _sl_valid = bool(_sl_price and _full_sl_loss > 0)
                    if _as_reference_changed:
                        await _maybe_save()
                    if _sl_valid:
                        _warn_trigger = max(0.01, _full_sl_loss * _warn_ratio)
                        _confirm_trigger = max(_warn_trigger, _full_sl_loss * _confirm_ratio)
                        _hard_trigger = max(_confirm_trigger, _full_sl_loss * _hard_ratio)
                        _trigger_source = f"fixed entry SL risk ${_full_sl_loss:.2f}"
                except Exception:
                    pass

                if ACTIVE_STOP_USD > 0 and _age >= _as_min_age:
                    _loss_abs = abs(min(0.0, _loss_probe_usd))

                    # ضع SL احتياطي حسب hard_ratio من المرجع الأصلي، مرة واحدة.
                    if _sl_valid and _full_sl_loss > 0 and tk not in _active_stop_hard_set:
                        try:
                            _hard_sl = entry - abs(entry - _sl_price) * _hard_ratio if is_buy else entry + abs(_sl_price - entry) * _hard_ratio
                            _hard_sl = round(_hard_sl, digits)
                            _already_protected = bool(
                                _current_sl_price > 0 and (
                                    _current_sl_price >= _hard_sl
                                    if is_buy else _current_sl_price <= _hard_sl
                                )
                            )
                            if _already_protected:
                                _active_stop_hard_set.add(tk)
                                _as_state["active_stop_reference_frozen"] = True
                                _as_state["active_stop_hard_sl"] = _hard_sl
                                await _maybe_save()
                            # لا نحاول وضع SL خلف السعر الحالي؛ لو السعر وصل له، الإغلاق السوقي تحت يتعامل.
                            _gap = ((getattr(sym_info, "trade_stops_level", 0) or 0) + 2) * pt
                            _can_set = (_hard_sl < current - _gap) if is_buy else (_hard_sl > current + _gap)
                            if (not _already_protected) and _can_set:
                                _r_hard = safe_sltp(p.symbol, tk, _hard_sl, p.tp)
                                if _r_hard and _r_hard.retcode in (mt5.TRADE_RETCODE_DONE, 1, 10008, getattr(mt5, 'TRADE_RETCODE_NO_CHANGES', 10025)):
                                    _active_stop_hard_set.add(tk)
                                    _as_state["active_stop_reference_frozen"] = True
                                    _as_state["active_stop_hard_sl"] = _hard_sl
                                    await _maybe_save()
                                    log.info(
                                        f"🧱 Hard protection #{tk} | SL→{_hard_sl} عند "
                                        f"{_hard_ratio:.0%} من المخاطرة الأصلية ({_trigger_source})"
                                    )
                        except Exception as _e_hard:
                            log.debug(f"Hard protection failed #{tk}: {_e_hard}")

                    # warn_ratio مجرد إنذار. لو رجعت الخسارة بوضوح تحته نمسح التأكيد.
                    if _loss_abs < (_warn_trigger * 0.85):
                        _active_stop_breach_since.pop(tk, None)
                    elif _loss_abs >= _warn_trigger and tk not in _active_stop_breach_since:
                        _active_stop_breach_since[tk] = _tsave.time()
                        log.warning(f"🟠 Active Stop armed #{tk} | loss=${_loss_abs:.2f} >= warn=${_warn_trigger:.2f} ({_warn_ratio:.0%}, {_trigger_source})")

                    _breach_for = _tsave.time() - _active_stop_breach_since.get(tk, _tsave.time())
                    _must_close = (_loss_abs >= _hard_trigger) or (
                        _loss_abs >= _confirm_trigger and _breach_for >= _as_confirm_sec
                    )
                    if _must_close:
                        async with _get_pos_lock(tk):
                            _r_as = close_position(p, reason="active_stop", deviation=ACTIVE_STOP_DEVIATION)
                        if _r_as:
                            try:
                                from channel_guard import mark_close_reason
                                mark_close_reason(tk, "Auto SL / Active Stop V85.16")
                            except Exception:
                                pass
                            with _state_lock:
                                _pk_pr = _peak.get(tk, entry)
                            _peak_profit = (_dir_sign * (_pk_pr - entry) / _tick_sz * _tick_val * p.volume) if _tick_sz > 0 else 0.0
                            _peak_profit = max(0.0, _peak_profit)
                            _was_profit = _peak_profit >= 1.0
                            _active_stop_stats["total"] += 1
                            _configured_risk = (_full_sl_loss if _full_sl_loss > 0 else _max_loss_for_channel(_as_chat_id))
                            _active_stop_stats["saved_usd"] += max(0.0, abs(_configured_risk) - _loss_abs)
                            _active_stop_stats["was_profit" if _was_profit else "pure_loss"] += 1
                            _why = f"hard {_hard_ratio:.0%}" if _loss_abs >= _hard_trigger else f"{_confirm_ratio:.0%} confirmed {_breach_for:.0f}s"
                            log.warning(
                                f"🛑 Active Stop V85.16 #{tk} | loss=${_loss_abs:.2f} | {_why} | "
                                f"warn=${_warn_trigger:.2f} confirm=${_confirm_trigger:.2f} hard=${_hard_trigger:.2f} "
                                f"age={_age:.0f}s peak=${_peak_profit:.2f}")
                            with _state_lock:
                                _peak.pop(tk, None)
                                _trailing_state.pop(tk, None)
                            _active_stop_breach_since.pop(tk, None)
                            _active_stop_hard_set.discard(tk)
                            _trail_activated_global.pop(tk, None)
                            await asyncio.to_thread(_save_trailing_state)
                            continue

                # ── Spike Filter (direction-aware) — يحمي تحريك الـ SL بس ────
                # بيتجاهل تحريك الـ SL (trailing/BE) لو فيه بُعد كبير عن القمة،
                # لكنه مابيمنعش الـ Active Stop فوق (قطع الخسارة بيشتغل دايماً).
                old_peak = _peak.get(tk)
                if old_peak:
                    favorable = max(old_peak, current) if is_buy else min(old_peak, current)
                    jump = abs(current - favorable) / pt
                    if jump > MAX_SPIKE_POINTS:
                        log.debug(f"⚡ Spike #{tk}: {jump:.0f}pt — skip SL move")
                        continue
                # _peak يتحدّث جوا async with فقط (مش هنا) لتجنب التكرار

                async with _get_pos_lock(tk):
                    # peak_profit بالدولار (أعلى ربح حققناه — موجّه برضه — للـ trailing/BE)
                    with _state_lock:
                        _old_peak = _peak.get(tk, entry)
                        if is_buy:  _peak[tk] = max(_old_peak, current)
                        else:       _peak[tk] = min(_old_peak, current)
                    _peak_price  = _peak.get(tk, entry)
                    _peak_profit = _dir_sign * (_peak_price - entry) / _tick_sz * _tick_val * p.volume \
                                   if _tick_sz > 0 else 0.0
                    _peak_profit = max(0.0, _peak_profit)   # القمة مش بتبقى سالبة

                    _atr = get_atr(p.symbol) or (TRAIL_DIST_FALLBACK * pt)

                    # ── TP ladder and adaptive profit guard ─────────────────
                    _st = _trailing_state.setdefault(tk, {})
                    _tps = (_st.get("tps") or []) if USE_VIRTUAL_TP_TRAILING else []
                    _idx = _st.get("idx", 0)
                    _ladder_floor = None
                    if _tps:
                        _adv = False
                        while _idx < len(_tps) and (
                                (is_buy and current >= _tps[_idx]) or
                                (not is_buy and current <= _tps[_idx])):
                            _idx += 1
                            _adv = True
                        if _adv:
                            _st["idx"] = _idx
                            log.info(
                                f"🪜 TP{_idx} crossed #{tk} @ {current:.2f} — "
                                "NO CLOSE; +$1 Profit Lock / trailing continues until reversal"
                            )
                            _trail_activated_global[tk] = True
                            await _maybe_save()
                        if _idx >= 2:
                            _ladder_floor = _tps[_idx - 2]
                        elif _idx == 1:
                            # Never turn TP1 into a breakeven stop.  If TP1 is
                            # unusually close, wait until +$1 is actually
                            # available before applying the first floor.
                            if _profit_usd >= (TP1_SECURE_USD + PROFIT_APPLY_BUFFER):
                                _ladder_floor = _profit_usd_to_price(
                                    entry, is_buy, TP1_SECURE_USD,
                                    _tick_sz, _tick_val, p.volume, digits
                                )

                    # Automatic floor: first lock is +$1, then 55% / 65% as
                    # the peak expands.  There is no automatic BE-only stage.
                    _wanted_lock_usd = _profit_lock_target_usd(_peak_profit)
                    _last_lock_usd = float(_st.get("locked_profit_usd", 0.0) or 0.0)
                    _can_apply_lock = (
                        _wanted_lock_usd > 0
                        and _profit_usd >= (_wanted_lock_usd + PROFIT_APPLY_BUFFER)
                        and (_wanted_lock_usd - _last_lock_usd >= PROFIT_LOCK_STEP
                             or _last_lock_usd <= 0.0)
                    )
                    if _can_apply_lock:
                        _lock_price = _profit_usd_to_price(
                            entry, is_buy, _wanted_lock_usd, _tick_sz, _tick_val, p.volume, digits
                        )
                        _improves = (_lock_price is not None) and (
                            (is_buy and (sl == 0 or _lock_price > sl)) or
                            ((not is_buy) and (sl == 0 or _lock_price < sl))
                        )
                        if _improves:
                            r = safe_sltp(p.symbol, tk, _lock_price, p.tp)
                            if r and r.retcode in (mt5.TRADE_RETCODE_DONE, 1, 10008, 10025):
                                sl = _lock_price
                                _st["locked_profit_usd"] = _wanted_lock_usd
                                _trail_activated_global[tk] = True
                                try:
                                    from channel_guard import mark_close_reason
                                    mark_close_reason(tk, "Profit Lock")
                                except Exception:
                                    pass
                                log.info(
                                    f"🔐 Profit Lock #{tk} | SL→{_lock_price:.2f} | "
                                    f"locked≈${_wanted_lock_usd:.2f} peak=${_peak_profit:.2f}"
                                )
                                await _maybe_save()

                    # ATR trailing starts only after a real profit lock or TP crossing.
                    _trail_now = bool(_trail_activated_global.get(tk))
                    _trail_floor_ready = _profit_usd >= (
                        MIN_PROFIT_LOCK_USD + PROFIT_APPLY_BUFFER
                    )
                    if _trail_now and _trail_floor_ready:
                        _atr_trail = _atr * ATR_TRAIL_MULT
                        _atr_step = max(_atr * ATR_TRAIL_STEP, TRAIL_STEP_FALLBACK * pt)

                        if is_buy:
                            _sl_atr = round(current - _atr_trail, digits)
                            _lock_usd = max(MIN_PROFIT_LOCK_USD,
                                            float(_st.get("locked_profit_usd", 0.0) or 0.0),
                                            _profit_lock_target_usd(_peak_profit))
                            _sl_plock = _profit_usd_to_price(
                                entry, True, _lock_usd, _tick_sz, _tick_val, p.volume, digits
                            ) or entry
                            new_sl = round(max(_sl_plock, _sl_atr), digits)
                            if _ladder_floor is not None:
                                new_sl = max(new_sl, round(_ladder_floor, digits))
                            if new_sl > (sl or 0) + _atr_step:
                                r = safe_sltp(p.symbol, tk, new_sl, p.tp)
                                if r and r.retcode in (mt5.TRADE_RETCODE_DONE,1,10008,10025):
                                    try:
                                        from channel_guard import mark_close_reason
                                        mark_close_reason(tk, "Trailing")
                                    except Exception:
                                        pass
                                    log.info(f"📈 HF Trail #{tk} | {sl:.2f}→{new_sl:.2f} | "
                                             f"sl_atr={_sl_atr:.2f} sl_lock={_sl_plock:.2f} peak=${_peak_profit:.2f}")
                                    _st["locked_profit_usd"] = max(
                                        float(_st.get("locked_profit_usd", 0.0) or 0.0),
                                        _lock_usd,
                                    )
                                    sl = new_sl
                                    await _maybe_save()
                        else:
                            _sl_atr = round(current + _atr_trail, digits)
                            _lock_usd = max(MIN_PROFIT_LOCK_USD,
                                            float(_st.get("locked_profit_usd", 0.0) or 0.0),
                                            _profit_lock_target_usd(_peak_profit))
                            _sl_plock = _profit_usd_to_price(
                                entry, False, _lock_usd, _tick_sz, _tick_val, p.volume, digits
                            ) or entry
                            new_sl = round(min(_sl_plock, _sl_atr), digits)
                            if _ladder_floor is not None:
                                new_sl = min(new_sl, round(_ladder_floor, digits))
                            if sl == 0 or new_sl < sl - _atr_step:
                                r = safe_sltp(p.symbol, tk, new_sl, p.tp)
                                if r and r.retcode in (mt5.TRADE_RETCODE_DONE,1,10008,10025):
                                    try:
                                        from channel_guard import mark_close_reason
                                        mark_close_reason(tk, "Trailing")
                                    except Exception:
                                        pass
                                    log.info(f"📈 HF Trail #{tk} | {sl:.2f}→{new_sl:.2f} | "
                                             f"sl_atr={_sl_atr:.2f} sl_lock={_sl_plock:.2f} peak=${_peak_profit:.2f}")
                                    _st["locked_profit_usd"] = max(
                                        float(_st.get("locked_profit_usd", 0.0) or 0.0),
                                        _lock_usd,
                                    )
                                    sl = new_sl
                                    await _maybe_save()
                        # ATR trail applied above — no duplicate block needed

                    # ── FIX(ج): Trailing Safety TP — شبكة أمان متحركة ──────────
                    # TP حقيقي في MT5 دايماً أبعد من السعر بـ ATR×1.5 وبيزحف معاه —
                    # عمره ما يقفل عند أهداف القناة (طلب المستخدم: يكمل طول ما
                    # الاتجاه صح)، بس يحمي لو البوت وقع أو حصل سبايك شاذ.
                    if ENABLE_SAFETY_TP and (_tps or _trail_activated_global.get(tk)):
                        _tp_buf  = _atr * SAFETY_TP_ATR
                        _tp_step = max(_atr * SAFETY_TP_STEP, TRAIL_STEP_FALLBACK * pt)
                        if is_buy:
                            _anchor = max(_tps[-1], current) if _tps else current
                            _want_tp = round(_anchor + _tp_buf, digits)
                            _need = (not p.tp) or (_want_tp > p.tp + _tp_step)
                        else:
                            _anchor = min(_tps[-1], current) if _tps else current
                            _want_tp = round(_anchor - _tp_buf, digits)
                            _need = (not p.tp) or (_want_tp < p.tp - _tp_step)
                        if _need and _want_tp > 0:
                            _cur_sl = sl if sl else p.sl
                            r = safe_sltp(p.symbol, tk, _cur_sl, _want_tp)
                            if r and r.retcode in (mt5.TRADE_RETCODE_DONE,1,10008,10025):
                                log.info(f"🛡️ Safety TP #{tk} | {p.tp or 0:.2f}→{_want_tp:.2f} (ATR×{SAFETY_TP_ATR})")



        except asyncio.CancelledError: raise
        except Exception as e:
            log.warning(f"⚠️ monitor_trailing_stop: {e}", exc_info=True)
        _pos_count = len(mt5.positions_get() or [])
        # FIX (24/6): لو فيه صفقة في خسارة قربت من الـ Active Stop (عدّت نصف الحد)
        # → افحص أسرع (كل 0.3s) عشان نلحق نقفلها عند -$5 قبل ما السعر يطفر للـ SL.
        # ده بيمنع إن حركة سريعة تعدّي -$5 وتوصل -$12 في دورة واحدة.
        if _pos_count > 0 and _worst_loss_usd <= -(abs(ACTIVE_STOP_USD) * 0.5):
            await safe_sleep(0.3)
        else:
            await safe_sleep(1 if _pos_count > 0 else 3)

def _check_pending_orders_once():
    """دورة واحدة من فحص الأوامر المعلقة — مفصولة عشان تتختبر"""
    orders = mt5.orders_get() or []
    if not orders: return
    # ⚠️ FIX (bug #11): الفحص القديم كان str(abs(ch_id)) in comment —
    # يعني بيدوّر على رقم القناة الكامل (13 رقم) جوه comment فيه آخر 5 أرقام بس
    # ("1003448102018" in "EXNESS10043" → False دايماً) → الـ monitor عمره
    # ما لغى أي أمر معلق → أوامر فضلت معلقة أيام (شوهد فعلياً 9→12 يونيو)
    _identity_source = CHANNEL_LABELS or CHANNELS
    _our_comments = {build_channel_comment(cid)
                     for cid in _identity_source.keys() if isinstance(cid, int)}
    now = _mt5_server_now()
    for o in orders:
        comment = getattr(o, "comment", "") or ""
        if comment not in _our_comments: continue
        age_minutes = (now - o.time_setup) / 60
        # حارس: لو الفرق طلع سالب (offset غلط لحظياً) → تجاهل الدورة دي
        if age_minutes < 0:
            log.debug(f"⏱️ pending #{o.ticket}: age سالب ({age_minutes:.1f}m) — offset لسه بيتظبط")
            continue
        if age_minutes > PENDING_ORDER_TTL_MIN:
            r = _mt5_order_send({"action":mt5.TRADE_ACTION_REMOVE,"order":o.ticket})
            if r and r.retcode in (mt5.TRADE_RETCODE_DONE, 1):
                _pending_limit_tps.pop(int(o.ticket), None)
                try:
                    from channel_guard import discard_trade_audit
                    _cancelled_audit = (
                        discard_trade_audit(int(o.ticket)) or {}
                    )
                    _release_signal_group_risk((
                        _cancelled_audit.get("signal_group_id"),
                        _cancelled_audit.get("risk_budget"),
                    ))
                except Exception as _cancel_audit_exc:
                    log.debug(f"pending audit discard #{o.ticket}: {_cancel_audit_exc}")
                log.info(f"🗑️ Cancelled pending #{o.ticket} | {o.symbol} @ {o.price_open} | age:{age_minutes:.1f}min")
            else:
                log.warning(f"⚠️ Cancel failed #{o.ticket} | {mt5.last_error()}")

async def monitor_pending_orders():
    """Cancel stale pending orders after configurable PENDING_ORDER_TTL_MIN."""
    while True:
        try:
            await asyncio.to_thread(_check_pending_orders_once)
        except Exception as e:
            log.warning(f"⚠️ monitor_pending_orders error: {e}")
        await asyncio.sleep(30)


async def _pqueue_cleanup():
    """تنظيف سجلات PersistentQueue القديمة كل يوم"""
    while True:
        try:
            if _pqueue:
                _pqueue.cleanup_old(days=7)
                log.debug("🧹 PersistentQueue cleanup done")
        except Exception as _e:
            log.debug(f"pqueue_cleanup: {_e}")
        await asyncio.sleep(86400)  # مرة كل يوم

async def monitor_closed_trades():
    open_tickets = {}
    try:
        # في executor: النداء تقيل (تاريخ 72 ساعة) وكان بيحجب الـ event loop
        # دقايق على سيرفر بطيء → النبضة الدورية تتجوّع → دبح watchdog
        await asyncio.get_event_loop().run_in_executor(None, _reconcile_daily_realized)
    except Exception as _rce: log.debug(f"reconcile: {_rce}")
    while True:
        try:
            positions = mt5.positions_get() or []
            current_tickets = {p.ticket for p in positions}
            for p in positions:
                if not _is_our_position(p):      # نتجاهل اليدوية/EA تاني
                    continue
                if p.ticket not in open_tickets:
                    # استخراج chat_id من الـ comment: "EXNESS12345" → 12345
                    _cmt = p.comment or ""
                    _cid_from_comment = None
                    _cid_match = re.search(r'\d{3,6}$', _cmt)
                    if _cid_match:
                        _tag_num = int(_cid_match.group())
                        # ابحث في CHANNELS (keys = int chat_ids) مش COMMENT_TO_CHANNEL
                        _identity_source = CHANNEL_LABELS or CHANNELS
                        _cid_from_comment = next(
                            (cid for cid in _identity_source
                             if isinstance(cid, int) and abs(cid) % 100000 == _tag_num), None)
                    open_tickets[p.ticket] = {
                        "ticket":p.ticket,"symbol":p.symbol,
                        "action":"BUY" if p.type == 0 else "SELL",
                        "entry":p.price_open,"sl":p.sl,"tp":p.tp,"volume":p.volume,
                        "comment":p.comment,"time":datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "chat_id": _cid_from_comment}
            closed = set(open_tickets.keys()) - current_tickets
            for ticket in closed:
                trade = open_tickets.pop(ticket)
                from datetime import timedelta

                def _calc_pnl(hist, tkt):
                    # بحث بـ position_id (الطريقة الأساسية)
                    d = next((x for x in reversed(hist) if x.position_id == tkt and x.entry == 1), None)
                    if d: return _deal_net(d), True
                    related = [x for x in hist if x.position_id == tkt]
                    if related: return sum(_deal_net(x) for x in related), True
                    # بحث بـ order ID (بعض البروكرز زي XLENCE)
                    d = next((x for x in reversed(hist) if x.order == tkt), None)
                    if d: return _deal_net(d), True
                    # بحث بـ deal ticket مباشرة
                    d = next((x for x in reversed(hist) if x.ticket == tkt), None)
                    if d: return _deal_net(d), True
                    # أي deal مرتبط بالـ ticket بأي طريقة
                    related2 = [x for x in hist if tkt in (x.position_id, x.order, x.ticket)]
                    if related2: return sum(_deal_net(x) for x in related2), True
                    return 0.0, False

                # Retry loop — ينتظر MT5 يحدّث الـ history
                pnl, found = 0.0, False
                # ① الأقوى: استعلام مباشر بالـ position (بيتخطّى مشكلة التوقيت تماماً)
                try:
                    _by_pos = await asyncio.to_thread(mt5.history_deals_get, position=ticket) or []
                    # لازم يكون فيه deal قفل (entry=OUT/INOUT/OUT_BY) قبل ما نقبل النتيجة
                    if any(getattr(x, "entry", None) in (1, 2, 3) for x in _by_pos):
                        pnl, found = sum(_deal_net(x) for x in _by_pos), True  # الفتح profit=0 فآمن
                except Exception:
                    pass
                # ② fallback: نافذة زمنية مع buffer مستقبلي (سيرفر البروكر ممكن يكون مقدّم بساعات)
                for attempt in range(12):  # 12 محاولة × 5s = 60 ثانية
                    if found: break
                    if attempt > 0:
                        await asyncio.sleep(5)
                        try:
                            _bp = await asyncio.to_thread(mt5.history_deals_get, position=ticket) or []
                            if any(getattr(x, "entry", None) in (1, 2, 3) for x in _bp):
                                pnl, found = sum(_deal_net(x) for x in _bp), True
                                break
                        except Exception:
                            pass
                    _future   = datetime.now() + timedelta(days=1)   # غطّي فرق توقيت السيرفر
                    from_time = datetime.now() - timedelta(hours=24)
                    # FIX (تدقيق 20/7): النداءات الثقيلة دي كانت على الـ event loop مباشرة
                    # — نفس نمط التجويع اللي دبح البوتات قبل كده (اتصلح للـ reconcile بس)
                    history   = await asyncio.to_thread(mt5.history_deals_get, from_time, _future) or []
                    pnl, found = _calc_pnl(history, ticket)
                    if found: break
                    # من المحاولة 6 → نبحث في 7 أيام
                    if attempt >= 6:
                        hist7 = await asyncio.to_thread(
                            mt5.history_deals_get, datetime.now() - timedelta(days=7), _future) or []
                        pnl, found = _calc_pnl(hist7, ticket)
                        if found: break

                if not found:
                    _future = datetime.now() + timedelta(days=1)
                    hist2 = await asyncio.to_thread(
                        mt5.history_deals_get, datetime.now() - timedelta(days=30), _future) or []
                    pnl, found = _calc_pnl(hist2, ticket)

                ch_display = COMMENT_TO_CHANNEL.get(trade['comment'], trade['comment'])
                # V54: لا نحذف DONE عند الإغلاق. exec_id مبني على Telegram msg_id؛
                # الاحتفاظ به يمنع إعادة تسليم نفس الرسالة بعد reconnect، بينما أي
                # رسالة جديدة لها msg_id جديد وتظل قابلة للتنفيذ تلقائياً.
                if found:
                    result = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "BE")
                    emoji  = "✅" if pnl > 0 else ("❌" if pnl < 0 else "➖")
                    sign   = "+" if pnl >= 0 else ""
                    log.info(f"{emoji} CLOSED #{ticket} | {trade['action']} {trade['symbol']} "
                             f"| Entry:{trade['entry']} | PnL:{sign}${pnl:.2f} | {result}"
                             f" | CH:{ch_display} | OpenTime:{trade['time']} | CloseTime:{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
                    _closed_audit = {"row": {}, "reason": "history_only"}
                    _close_deals = []
                    try:
                        from channel_guard import close_trade_audit
                        _close_deals = await asyncio.to_thread(mt5.history_deals_get, position=ticket) or []
                        _closed_audit = (
                            close_trade_audit(
                                ticket, pnl, _close_deals, logger=log
                            )
                            or _closed_audit
                        )
                    except Exception as _cae:
                        log.debug(f"close audit: {_cae}")
                    _audit_row = dict(_closed_audit.get("row") or {})
                    _audit_risk = _audit_row.get("risk_budget")
                    _release_signal_group_risk((
                        _audit_row.get("signal_group_id"),
                        _audit_risk,
                    ))
                    try:
                        _audit_r = (
                            float(pnl) / float(_audit_risk)
                            if float(_audit_risk or 0) > 0 else None
                        )
                    except (TypeError, ValueError, ZeroDivisionError):
                        _audit_r = None
                    _closed_ch_id = trade.get("chat_id") or _audit_row.get(
                        "channel_id"
                    )
                    try:
                        _arm_shadow_reentry_candidate(
                            ticket,
                            trade,
                            pnl,
                            _closed_audit.get("reason"),
                            audit_row=_audit_row,
                            close_deals=_close_deals,
                        )
                    except Exception as _shadow_arm_exc:
                        log.warning(
                            f"⚠️ Shadow re-entry arm failed #{ticket}: "
                            f"{_shadow_arm_exc}"
                        )
                    _ledger_event(
                        "trade_closed",
                        chat_id=_closed_ch_id,
                        channel_name=_audit_row.get("channel") or ch_display,
                        message_id=_audit_row.get("message_id"),
                        signal_group_id=_audit_row.get("signal_group_id"),
                        reason_category="trade_outcome",
                        reason=_closed_audit.get("reason"),
                        sig={
                            "action": trade.get("action"),
                            "symbol": trade.get("symbol"),
                            "entry": trade.get("entry"),
                            "_telegram_lag_ms": _audit_row.get(
                                "telegram_lag_ms"
                            ),
                        },
                        risk_budget=_audit_risk,
                        ticket=ticket,
                        pnl=pnl,
                        r_multiple=_audit_r,
                        mfe=_audit_row.get("mfe"),
                        mae=_audit_row.get("mae"),
                        details={
                            "outcome": result,
                            "entry_type": _audit_row.get("entry_type"),
                            "favorable_first": _audit_row.get(
                                "moved_favorable_first"
                            ),
                        },
                    )

                    # FIX (خسارة ضرب الوقف): جمّع الربح/الخسارة المحقّق في الإجمالي
                    # اليومي — ده المصدر الموثوق اللي بيمسك حتى إغلاق البروكر بضرب الوقف.
                    try: add_daily_realized(pnl, position_id=ticket)
                    except Exception as _dre: log.debug(f"add_daily_realized: {_dre}")

                    # V58: count real losses; pause this channel only after 4 consecutive losses.
                    if pnl < -abs(CHANNEL_LOSS_TOLERANCE_USD):
                        _paused_now = _pause_channel_after_loss(_closed_ch_id, pnl, ticket=ticket)
                        # التعزيز/Cascade الصريح من القناة يظل شغالاً خلال الخسائر 1–3
                        # حتى لا نضيّع توصية التعويض. يتوقف فقط عند تفعيل Pause بعد الخسارة الرابعة.
                        if _paused_now:
                            _ctask = _cascade_tasks.get(_closed_ch_id)
                            if _ctask and not _ctask.done():
                                _ctask.cancel()
                    elif pnl > abs(CHANNEL_LOSS_TOLERANCE_USD):
                        _clear_channel_loss_pause_on_win(_closed_ch_id, pnl)

                    # ── Reverse on SL ──────────────────────────────────────
                    if result == "LOSS":
                        import time as _t
                        ch_id = trade.get("chat_id")
                        rev = _reverse_on_sl.get(ch_id)
                        if rev and _t.time() < rev["expires"]:
                            if _channel_loss_pause_remaining(ch_id) > 0:
                                log.warning(f"⏸️ Reverse-on-SL blocked: channel {ch_id} is in 4-loss / 2-hour pause")
                                del _reverse_on_sl[ch_id]
                                continue
                            rev_action = rev["action"]
                            # gold_sym مش global → نجيبه من الـ trade symbol
                            _rev_sym = trade.get("symbol") or get_gold_symbol() or "XAUUSDm"
                            log.info(f"🔄 Reverse on SL → فتح {rev_action} بعد الخسارة | ch={ch_id}")
                            rev_sig = {
                                "symbol":     _rev_sym,
                                "action":     rev_action,
                                "order_type": "MARKET",
                                "entry":      None,
                                "sl":         None,
                                "tp1":        None, "tp2": None, "tp3": None, "tp4": None,
                                "_force":     True,   # أمر سوق مقصود → ينفّذ بالاتجاه الصح + Auto-SL
                                "ch_comment": trade.get("comment", ""),
                            }
                            loop = asyncio.get_running_loop()
                            # fire-and-forget: place() sync → run in executor
                            loop.run_in_executor(None, place, rev_sig, ch_id)
                            del _reverse_on_sl[ch_id]  # مرة واحدة بس
                else:
                    log.warning(f"⚠️ CLOSED #{ticket} | {trade['action']} {trade['symbol']} | PnL: unknown (history not found)")
        except Exception as e:
            log.warning(f"⚠️ monitor error: {e}")
        try:
            from channel_guard import update_open_trade_excursions
            await asyncio.to_thread(update_open_trade_excursions, mt5, logger=log)
        except Exception as _ue:
            log.debug(f"excursion audit: {_ue}")
        await asyncio.sleep(10)


async def _restart_task(coro_fn, name):
    """يعيد تشغيل الـ task مع Exponential Backoff: 5s→30s→2m→5m"""
    _delays = [5, 30, 120, 300]
    _attempt = 0
    while True:
        try:
            await coro_fn()
            _attempt = 0
            # Infinite service tasks should not return. A clean return caused a
            # zero-delay restart loop (100% CPU) in misconfigured tasks.
            log.warning(f"⚠️ Task '{name}' returned unexpectedly — restart in {_delays[0]}s")
            await safe_sleep(_delays[0])
        except asyncio.CancelledError:
            log.info(f"⏹️ Task '{name}' cancelled — stopping"); return
        except Exception as e:
            delay = _delays[min(_attempt, len(_delays)-1)]
            log.error(f"💥 Task '{name}' crash #{_attempt+1}: {e} — retry in {delay}s",
                      exc_info=True)
            _attempt += 1
            await safe_sleep(delay)


# ════════════════════════════════════════════════════════════════════════════
# Notify / Helpers
# ════════════════════════════════════════════════════════════════════════════


# ════════════════════════════════════════════════════════════════════════════
# Smart Alerts — إشعارات تيليجرام للأحداث المهمة
# ════════════════════════════════════════════════════════════════════════════
_alert_cooldowns: dict = {}   # {alert_key: last_sent_ts} — منع الإرسال المتكرر

async def smart_alert(key: str, msg: str, cooldown_sec: int = 300):
    """
    إرسال تنبيه تيليجرام مع cooldown لمنع الـ spam
    key:          معرف التنبيه (مثل "circuit_open", "queue_full")
    cooldown_sec: ثواني قبل إرسال نفس التنبيه مرة تانية
    """
    import time as _alt
    now = _alt.time()
    last = _alert_cooldowns.get(key, 0)
    if now - last < cooldown_sec:
        return   # في cooldown
    _alert_cooldowns[key] = now
    await notify(msg)

async def _monitor_alerts():
    """
    مراقبة مستمرة — يرسل تنبيه لو:
    - Circuit Breaker فتح
    - Queue فاضت
    - Daily loss اقترب
    - MT5 disconnect
    - BotMetrics latency عالي
    """
    import time as _mat
    while True:
        try:
            # ── Circuit Breaker open ─────────────────────────────────────────
            if _circuit_breaker.state == "OPEN":
                await smart_alert("circuit_open",
                    f"🔴 <b>[{BOT_TAG}]</b> Circuit Breaker مفتوح\n"
                    f"MT5 رفض {_circuit_breaker.FAILURE_THRESHOLD} صفقات متتالية\n"
                    f"التنفيذ موقف لمدة {_circuit_breaker.RECOVERY_SECONDS}s",
                    cooldown_sec=300)

            # ── Queue overflow ───────────────────────────────────────────────
            if _signal_queue and _signal_backlog_size() > QUEUE_MAX_SIZE * 0.8:
                await smart_alert("queue_full",
                    f"⚠️ <b>[{BOT_TAG}]</b> Queue ممتلئة {_signal_backlog_size()}/{QUEUE_MAX_SIZE}\n"
                    f"ممكن إشارات تضيع — افحص الـ channels",
                    cooldown_sec=120)

            # ── High latency ─────────────────────────────────────────────────
            if _metrics.exec_ms > 5000:
                await smart_alert("high_latency",
                    f"🐌 <b>[{BOT_TAG}]</b> Latency عالية\n"
                    f"exec={_metrics.exec_ms:.0f}ms | mt5={_metrics.mt5_ms:.0f}ms",
                    cooldown_sec=600)

            # ── Daily loss warning (80%) ─────────────────────────────────────
            try:
                _pnl_now = check_daily_loss.__wrapped__() if hasattr(check_daily_loss,'__wrapped__') else None
            except Exception as _e: log.debug(f"⚠️ exception: {_e}")

            # ── MT5 disconnect ───────────────────────────────────────────────
            if not mt5.terminal_info():
                await smart_alert("mt5_disconnect",
                    f"❌ <b>[{BOT_TAG}]</b> MT5 غير متصل!\n"
                    f"تحقق من الـ terminal",
                    cooldown_sec=60)

        except Exception as _ae:
            log.debug(f"monitor_alerts: {_ae}")
        await asyncio.sleep(30)


# ════════════════════════════════════════════════════════════════════════════
# Dynamic Channel Registration — إضافة قنوات بدون restart
# ════════════════════════════════════════════════════════════════════════════
_dynamic_channels_file = None   # يتحدد في main()
_telegram_signal_handler = None
_telegram_album_handler = None
_dynamic_event_channels: set = set()

def _load_dynamic_channels() -> dict:
    """
    يقرأ dynamic_channels_{BOT_TAG}.json
    Format: {"channel_id": "channel_name", ...}
    """
    if not _dynamic_channels_file: return {}
    try:
        if pathlib.Path(_dynamic_channels_file).exists():
            import json as _dcj
            data = _dcj.loads(pathlib.Path(_dynamic_channels_file).read_text(encoding="utf-8"))
            return {int(k): v for k, v in data.items()}
    except Exception as _e:
        log.debug(f"dynamic_channels load: {_e}")
    return {}

async def _watch_dynamic_channels():
    """
    كل 60 ثانية — يتحقق لو في قنوات جديدة في الملف
    لو لقى قنوات جديدة → يضيفها لـ CHANNELS بدون restart
    """
    import time as _wdc
    _last_mtime = 0
    while True:
        try:
            _f = pathlib.Path(str(_dynamic_channels_file))
            if _f.exists():
                mtime = _f.stat().st_mtime
                if mtime > _last_mtime:
                    _last_mtime = mtime
                    new_channels = _load_dynamic_channels()
                    added = {k: v for k, v in new_channels.items() if k not in CHANNELS}
                    if added:
                        candidate = dict(CHANNELS)
                        candidate.update(added)
                        try:
                            _validate_channel_identity_map(candidate)
                        except RuntimeError as collision_exc:
                            log.error(
                                f"⛔ Dynamic channels rejected — unsafe magic/comment collision: {collision_exc}"
                            )
                            await smart_alert(
                                "dynamic_channel_collision",
                                f"⛔ <b>[{BOT_TAG}]</b> Dynamic channel rejected بسبب تصادم الهوية\n"
                                f"{collision_exc}", cooldown_sec=300,
                            )
                            await asyncio.sleep(60)
                            continue

                        handler_fn = globals().get("_telegram_signal_handler")
                        activated = {}
                        registration_failed = False
                        for ch_id, ch_name in added.items():
                            # Updating CHANNELS alone is insufficient: the original
                            # Telethon decorator captured a static chats list.
                            if int(ch_id) not in _dynamic_event_channels:
                                registered_builders = []
                                try:
                                    if handler_fn is None:
                                        raise RuntimeError("signal handler is not registered yet")
                                    builders = [
                                        (handler_fn, events.NewMessage(chats=[int(ch_id)])),
                                        (handler_fn, events.MessageEdited(chats=[int(ch_id)])),
                                    ]
                                    album_fn = globals().get("_telegram_album_handler")
                                    if album_fn is not None:
                                        builders.append((album_fn, events.Album(chats=[int(ch_id)])))
                                    for callback, builder in builders:
                                        client.add_event_handler(callback, builder)
                                        registered_builders.append((callback, builder))
                                    _dynamic_event_channels.add(int(ch_id))
                                except Exception as reg_exc:
                                    # Roll back partial registration; otherwise the next
                                    # retry would duplicate NewMessage/Edit callbacks.
                                    for callback, builder in registered_builders:
                                        try:
                                            client.remove_event_handler(callback, builder)
                                        except Exception:
                                            pass
                                    log.error(
                                        f"❌ Dynamic handler registration failed [{ch_name}] "
                                        f"ID={ch_id}: {reg_exc}", exc_info=True,
                                    )
                                    registration_failed = True
                                    continue
                            activated[int(ch_id)] = ch_name
                            CHANNELS[int(ch_id)] = ch_name
                            CHANNEL_LABELS[int(ch_id)] = ch_name
                            log.info(f"📡 Dynamic channel active: [{ch_name}] (ID={ch_id})")
                            await smart_alert(
                                "new_channel",
                                f"📡 <b>[{BOT_TAG}]</b> قناة جديدة أُضيفت وفُعّل الاستماع لها\n{ch_name}",
                                cooldown_sec=10,
                            )
                        if activated:
                            COMMENT_TO_CHANNEL.clear()
                            COMMENT_TO_CHANNEL.update(build_comment_to_channel_map())
                        if registration_failed:
                            # Retry the unchanged file next cycle instead of silently
                            # abandoning a channel after one transient Telethon error.
                            _last_mtime = 0
        except Exception as _e:
            log.debug(f"watch_dynamic_channels: {_e}")
        await asyncio.sleep(60)

async def notify(msg):
    if not NOTIFY_CHAT_ID: return
    try:
        await client.send_message(int(NOTIFY_CHAT_ID), msg, parse_mode="html")
    except Exception as e:
        log.warning(f"⚠️ notify error: {e}")


async def _notify_chunked(msg, max_chars=3500):
    """Deliver long operational reports without crossing Telegram's limit."""
    if not msg:
        return
    chunks = []
    current = ""
    for line in str(msg).splitlines():
        candidates = [line[i:i + max_chars] for i in range(0, len(line), max_chars)] or [""]
        for piece in candidates:
            proposed = piece if not current else f"{current}\n{piece}"
            if len(proposed) > max_chars:
                chunks.append(current)
                current = piece
            else:
                current = proposed
    if current:
        chunks.append(current)
    for chunk in chunks:
        await notify(chunk)


async def delayed_close(chat_id, gold_sym):
    import time
    _pending_close[chat_id] = {"time": time.time(), "price": None}
    await asyncio.sleep(20)
    info = _pending_close.pop(chat_id, None)
    if not info: return
    all_pos = mt5.positions_get() or []
    channel_pos = [p for p in all_pos if is_position_for_channel(p, chat_id)]
    if not channel_pos: return
    if info.get("price"):
        for p in channel_pos:
            r = safe_sltp(p.symbol, p.ticket, p.sl, float(info["price"]))
            if r and r.retcode == mt5.TRADE_RETCODE_DONE: log.info(f"✅ Close at {info['price']} for #{p.ticket}")
    else:
        await asyncio.to_thread(
            execute_claude_mgmt, {"type": "close_all"}, chat_id
        )

async def cascade_monitor(
    chat_id,
    gold_sym,
    action,
    pips,
    levels,
    sig_template,
    tp_pips=35,
    *,
    target_distance=None,
    base_ticket=None,
    anchor_price=None,
    keep_base_runner=True,
):
    """Execute an explicit channel cascade without applying a TP to the base.

    For the V85.14 plan, ``pips`` and ``target_distance`` are already gold
    price distances ($3 and $4), while ``levels`` is the number of additional
    trades.  Legacy callers remain compatible: their pips are converted with
    ``_gold_pip_size`` and their level count still includes the base.

    Only tickets opened by this task receive the fixed target.  The original
    base remains a runner under the normal SL / Profit Lock / trailing policy.
    """
    cascade_state = _get_explicit_cascade_context(chat_id, touch=True)
    additions_opened = int(
        (cascade_state or {}).get("additions_opened", 0) or 0
    )
    target_closed = int(
        (cascade_state or {}).get("target_closed", 0) or 0
    )
    active_reinforcements = (
        (cascade_state or {}).setdefault("active_reinforcements", {})
    )
    last_attempt_at = 0.0
    base_closed_logged = False
    complete_logged = False
    explicit_distances = target_distance is not None or base_ticket is not None
    try:
        gold_sym = str(gold_sym or get_gold_symbol())
        action = str(action or "").upper()
        sym_info = mt5.symbol_info(gold_sym)
        tick = mt5.symbol_info_tick(gold_sym) if sym_info else None
        if action not in ("BUY", "SELL") or not sym_info or not tick:
            log.warning(
                f"⚠️ Cascade [{CHANNELS.get(chat_id, chat_id)}]: "
                f"direction/symbol/tick unavailable {action} {gold_sym}"
            )
            return

        digits = int(getattr(sym_info, "digits", 2) or 2)
        pip_size = _gold_pip_size(gold_sym)
        step_distance = (
            max(0.01, float(pips))
            if explicit_distances
            else max(0.01, float(pips) * pip_size)
        )
        exit_distance = (
            max(0.01, float(target_distance))
            if target_distance is not None
            else max(0.01, float(tp_pips) * pip_size)
        )
        additions_goal = (
            max(1, min(int(levels), 10))
            if explicit_distances
            else max(1, min(int(levels) - 1, 9))
        )

        positions = _channel_direction_positions(
            chat_id, gold_sym, action
        )
        if base_ticket:
            base = next(
                (
                    p for p in positions
                    if int(getattr(p, "ticket", 0) or 0)
                    == int(base_ticket)
                ),
                None,
            )
        else:
            base = min(
                positions,
                key=lambda p: (
                    getattr(p, "time", 0),
                    getattr(p, "ticket", 0),
                ),
                default=None,
            )
        if base is None:
            log.info(
                f"🔁 Explicit cascade END "
                f"[{CHANNELS.get(chat_id, chat_id)}] — base trade unavailable"
            )
            return

        base_ticket = int(getattr(base, "ticket", 0) or 0)
        last_anchor = float(
            anchor_price
            or getattr(base, "price_open", 0)
            or (tick.ask if action == "BUY" else tick.bid)
        )
        if cascade_state is not None:
            cascade_state["anchor_price"] = last_anchor

        while True:
            await asyncio.sleep(1.0)
            cascade_state = _get_explicit_cascade_context(chat_id)
            if cascade_state is None:
                log.info(
                    f"🔁 Explicit cascade END "
                    f"[{CHANNELS.get(chat_id, chat_id)}] — plan lease expired"
                )
                break
            active_reinforcements = cascade_state.setdefault(
                "active_reinforcements", {}
            )
            additions_opened = int(
                cascade_state.get("additions_opened", 0) or 0
            )
            target_closed = int(
                cascade_state.get("target_closed", 0) or 0
            )
            last_anchor = float(
                cascade_state.get("anchor_price", last_anchor) or last_anchor
            )
            tick = mt5.symbol_info_tick(gold_sym)
            if not tick:
                continue
            positions = _channel_direction_positions(
                chat_id, gold_sym, action
            )
            by_ticket = {
                int(getattr(p, "ticket", 0) or 0): p
                for p in positions
            }
            base_alive = base_ticket in by_ticket

            # First enforce the channel's +$4 target on this plan's
            # reinforcement tickets only.  The base ticket is never included.
            executable_exit = float(
                tick.bid if action == "BUY" else tick.ask
            )
            for ticket, item in list(active_reinforcements.items()):
                position = by_ticket.get(ticket)
                if position is None:
                    _mark_cascade_reinforcement_closed(
                        chat_id,
                        ticket,
                        reason="external_close",
                        entry=item.get("entry"),
                        target=item.get("target"),
                    )
                    log.info(
                        f"ℹ️ Cascade reinforcement #{ticket} ended by "
                        "SL / Profit Lock / trailing / manual close"
                    )
                    continue
                target = float(item["target"])
                if not _cascade_target_reached(
                    action, executable_exit, target
                ):
                    continue
                closed = await asyncio.to_thread(
                    close_position,
                    position,
                    f"cascade_target_{exit_distance:.2f}",
                )
                if not closed:
                    continue
                _mark_cascade_reinforcement_closed(
                    chat_id,
                    ticket,
                    reason="target_reached",
                    entry=item.get("entry"),
                    target=target,
                )
                target_closed = int(
                    cascade_state.get("target_closed", 0) or 0
                )
                try:
                    from channel_guard import mark_close_reason
                    mark_close_reason(
                        ticket,
                        f"Cascade target +${exit_distance:.2f}",
                    )
                except Exception:
                    pass
                log.info(
                    f"🎯 Cascade target closed #{ticket} "
                    f"[{CHANNELS.get(chat_id, chat_id)}] | "
                    f"{action} entry={item['entry']:.{digits}f} "
                    f"target={target:.{digits}f} "
                    f"market={executable_exit:.{digits}f}"
                )

            if additions_opened >= additions_goal:
                if not active_reinforcements:
                    cascade_state["status"] = "COMPLETE_WAITING_REENTRY"
                    if not complete_logged:
                        log.info(
                            f"🔁 Explicit cascade COMPLETE "
                            f"[{CHANNELS.get(chat_id, chat_id)}] | "
                            f"additions={additions_opened}/{additions_goal} "
                            f"targets_closed={target_closed}; explicit "
                            "re-entry/close commands remain available"
                        )
                        complete_logged = True
                continue

            # Existing reinforcement targets remain managed if the base exits.
            # Unopened additions are never automatic after that point, but the
            # monitor stays alive for an explicit ``يلا ادخل أول تعزيز``.
            if not base_alive:
                cascade_state["status"] = "WAITING_EXPLICIT_REINFORCEMENT"
                if not base_closed_logged:
                    log.info(
                        f"🔁 Explicit cascade WAITING "
                        f"[{CHANNELS.get(chat_id, chat_id)}] — "
                        "base closed; automatic additions stopped, explicit "
                        "channel reinforcement commands remain available"
                    )
                    base_closed_logged = True
                continue

            trigger_market = float(
                tick.ask if action == "BUY" else tick.bid
            )
            if not _cascade_step_reached(
                action,
                last_anchor,
                trigger_market,
                step_distance,
            ):
                continue
            now = _time_module.time()
            if now - last_attempt_at < 30.0:
                continue
            last_attempt_at = now

            before_tickets = set(by_ticket)
            sig = dict(sig_template)
            sig.update({
                "symbol": gold_sym,
                "action": action,
                "order_type": "MARKET",
                "entry": None,
                "sl": None,
                "tp1": None,
                "tp2": None,
                "tp3": None,
                "tp4": None,
                "_force": True,
                "_explicit_additional": True,
                "_explicit_entry_intent": True,
                "_legacy_reason": "CASCADE_REINFORCEMENT",
            })
            group_id = _signal_group_id(
                chat_id,
                None,
                f"CASCADE:{base_ticket}:{additions_opened + 1}",
            )
            _stamp_signal_group_budget([sig], chat_id, group_id)
            result = await asyncio.to_thread(place, sig, chat_id)
            if not result:
                log.warning(
                    f"❌ Cascade reinforcement "
                    f"{additions_opened + 1}/{additions_goal} failed "
                    f"[{CHANNELS.get(chat_id, chat_id)}] — retry in 30s "
                    f"while step remains valid"
                )
                continue

            last_attempt_at = 0.0
            new_position = None
            for _ in range(4):
                refreshed = _channel_direction_positions(
                    chat_id, gold_sym, action
                )
                candidates = [
                    p for p in refreshed
                    if int(getattr(p, "ticket", 0) or 0)
                    not in before_tickets
                ]
                if candidates:
                    new_position = max(
                        candidates,
                        key=lambda p: (
                            getattr(p, "time", 0),
                            getattr(p, "ticket", 0),
                        ),
                    )
                    break
                await asyncio.sleep(0.25)

            if new_position is None:
                # The order was accepted, so count the level and move the
                # anchor.  Never open duplicates merely because MT5 exposed
                # the position ticket late.
                last_anchor = trigger_market
                with _state_lock:
                    cascade_state["additions_opened"] = int(
                        cascade_state.get("additions_opened", 0) or 0
                    ) + 1
                    cascade_state["anchor_price"] = last_anchor
                additions_opened = int(cascade_state["additions_opened"])
                log.warning(
                    f"⚠️ Cascade reinforcement "
                    f"{additions_opened}/{additions_goal} accepted but its "
                    "position ticket was not observable; target monitor skipped"
                )
                continue

            ticket = int(getattr(new_position, "ticket", 0) or 0)
            entry = float(
                getattr(new_position, "price_open", 0)
                or trigger_market
            )
            target = _cascade_target_price(
                action, entry, exit_distance, digits
            )
            _register_cascade_reinforcement(
                chat_id,
                ticket,
                entry,
                target,
                source="AUTO",
            )
            additions_opened = int(
                cascade_state.get("additions_opened", 0) or 0
            )
            last_anchor = entry
            log.info(
                f"🔁 Cascade reinforcement "
                f"{additions_opened}/{additions_goal} "
                f"[{CHANNELS.get(chat_id, chat_id)}] | "
                f"{action} #{ticket} entry={entry:.{digits}f} "
                f"target={target:.{digits}f} "
                f"risk=${_max_loss_for_channel(chat_id):.2f}"
            )
    except asyncio.CancelledError:
        log.info(
            f"🔁 Explicit cascade CANCELLED "
            f"[{CHANNELS.get(chat_id, chat_id)}]"
        )
        raise
    except Exception as exc:
        log.error(
            f"⚠️ Cascade monitor failed "
            f"[{CHANNELS.get(chat_id, chat_id)}]: {exc}",
            exc_info=True,
        )
    finally:
        _cascade_tasks.pop(chat_id, None)
        log.info(
            f"🔁 Cascade cleanup [{CHANNELS.get(chat_id, chat_id)}] — "
            f"additions={additions_opened} "
            f"targets_closed={target_closed} "
            f"base_runner={'YES' if keep_base_runner else 'NO'}"
        )


def log_recent_history(days=7):
    global COMMENT_TO_CHANNEL
    COMMENT_TO_CHANNEL = build_comment_to_channel_map()
    try:
        from datetime import timedelta
        deals = mt5.history_deals_get(datetime.now() - timedelta(days=days), datetime.now())
        if not deals: log.info("📋 لا توجد صفقات مغلقة في التاريخ الأخير"); return
        positions = {}
        for d in deals:
            if d.type not in (0, 1): continue
            # ★ FIX (4/7 — من فيديو الداشبورد): الفلتر القديم كان بيشترط إن
            # *كل* deal تعليقه يبدأ بـ BOT_TAG — لكن صفقات الإغلاق اللي البروكر
            # نفّذها (SL/TP hit — وده حال كل المكاسب مع الـ trailing) تعليقها
            # "[sl ...]" فكانت بتترفض → الصفقة تفضل بـ deal واحد → تتشال من
            # العرض. النتيجة: الـ HISTORY كان بيعرض الخسائر بس (Active Stop
            # بيقفل بتعليق البوت) ويخفي المكاسب كلها! دلوقتي: بنجمّع كل الـ
            # deals الأول، والفلتر على مستوى الصفقة من deal الفتح (تعليق أو magic).
            positions.setdefault(d.position_id, []).append(d)
        count = 0
        for pid, pos_deals in positions.items():
            open_deal  = min(pos_deals, key=lambda d: d.time)
            close_deal = max(pos_deals, key=lambda d: d.time)
            if open_deal.ticket == close_deal.ticket: continue
            # فلتر صفقات البوت — من deal الفتح (اللي بيشيل هوية البوت دايماً)
            _oc = open_deal.comment or ""
            _om = getattr(open_deal, "magic", 0)
            if not ((BOT_TAG and _oc.startswith(BOT_TAG)) or
                    (BOT_MAGIC_MIN <= _om <= BOT_MAGIC_MAX)):
                continue
            pnl    = sum(d.profit for d in pos_deals)
            action = "BUY" if open_deal.type == 0 else "SELL"
            result = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "BE")
            emoji  = "✅" if pnl > 0 else ("❌" if pnl < 0 else "➖")
            sign   = "+" if pnl >= 0 else ""
            ch_name = COMMENT_TO_CHANNEL.get(open_deal.comment or "", open_deal.comment or "")
            close_dt = datetime.fromtimestamp(close_deal.time).strftime('%Y-%m-%d %H:%M:%S')
            log.info(f"[HISTORY] {emoji} CLOSED #{pid} | {action} {open_deal.symbol} "
                     f"| Entry:{open_deal.price:.2f} | PnL:{sign}${pnl:.2f} | {result} | CH:{ch_name}"
                     f" | CloseTime:{close_dt}")
            count += 1
        log.info(f"📋 تم لوج {count} صفقة مغلقة من آخر {days} أيام")
    except Exception as e:
        log.warning(f"⚠️ log_recent_history error: {e}")


# ════════════════════════════════════════════════════════════════════════════
# Main & Keepalive
# ════════════════════════════════════════════════════════════════════════════

def _comment_to_channel_name(comment):
    """يحوّل comment الصفقة (EXNESS10014) لاسم القناة لو معروف."""
    if not comment:
        return "?"
    # COMMENT_TO_CHANNEL بيربط الـ comment بالاسم
    for cmt, name in COMMENT_TO_CHANNEL.items():
        if comment.startswith(cmt) or cmt.startswith(comment):
            return name
    return comment   # fallback: الـ comment نفسه


def _build_perf_report(days=1):
    """يبني تقرير أداء من تاريخ MT5 لآخر N يوم. يرجّع نص جاهز للوج/الإرسال."""
    import collections as _rc
    _srv_now = _mt5_server_now()
    _from = _server_epoch_to_dt(_srv_now - days * 86400)
    _to   = _server_epoch_to_dt(_srv_now + 60)
    deals = mt5.history_deals_get(_from, _to) or []
    # نجمّع الإغلاقات (entry 1/2/3) حسب القناة
    by_ch = _rc.defaultdict(lambda: {"net": 0.0, "n": 0, "w": 0})
    total_net = 0.0
    total_n = 0
    for d in deals:
        if getattr(d, "entry", 0) not in (1, 2, 3):
            continue
        pnl = d.profit + getattr(d, "swap", 0) + getattr(d, "commission", 0)
        ch = _comment_to_channel_name(getattr(d, "comment", "") or "")
        by_ch[ch]["net"] += pnl
        by_ch[ch]["n"] += 1
        if pnl > 0:
            by_ch[ch]["w"] += 1
        total_net += pnl
        total_n += 1

    if total_n == 0:
        return None  # مفيش صفقات

    period = "اليوم" if days == 1 else f"آخر {days} أيام"
    lines = [f"📊 تقرير أداء {BOT_TAG} — {period}",
             f"الصافي: ${total_net:+.2f} | {total_n} صفقة | "
             f"فوز {100*sum(c['w'] for c in by_ch.values())/total_n:.0f}%"]

    # أفضل وأسوأ القنوات
    ranked = sorted(by_ch.items(), key=lambda x: -x[1]["net"])
    winners = [r for r in ranked if r[1]["net"] >= 5][:3]
    losers  = [r for r in ranked if r[1]["net"] <= -5][-3:]
    if winners:
        lines.append("🏆 أفضل: " + " | ".join(
            f"{ch[:18]} ${c['net']:+.0f}" for ch, c in winners))
    if losers:
        lines.append("🔴 أسوأ: " + " | ".join(
            f"{ch[:18]} ${c['net']:+.0f}" for ch, c in losers))

    # عداد الـ Active Stop
    _as = _active_stop_stats
    if _as["total"] > 0:
        lines.append(
            f"🛑 Active Stop: {_as['total']} صفقة | وفّرنا ~${_as['saved_usd']:.0f} | "
            f"خسارة خالصة {_as['pure_loss']} (صح) / كانت ربح {_as['was_profit']} (مراجعة)")
    return "\n".join(lines)


async def daily_report_loop():
    """يطلّع تقرير يومي عند نهاية اليوم (23:30 سيرفر) + أسبوعي كل جمعة."""
    import asyncio as _dra
    _last_daily = None
    _last_weekly = None
    while True:
        try:
            _srv = _mt5_server_now()
            import datetime as _dd
            _now = _dd.datetime.utcfromtimestamp(_srv)
            _daykey = _now.strftime("%Y-%m-%d")
            # تقرير يومي: بعد 23:30 سيرفر، مرة واحدة في اليوم
            if _now.hour == 23 and _now.minute >= 30 and _last_daily != _daykey:
                _rep = await asyncio.to_thread(_build_perf_report, days=1)
                if _rep:
                    log.info("─" * 50)
                    for _ln in _rep.split("\n"):
                        log.info(_ln)
                    log.info("─" * 50)
                    try:
                        await notify(_rep)
                    except Exception:
                        pass
                if _weekly_ledger is not None:
                    try:
                        _filter_report = await asyncio.to_thread(
                            _weekly_ledger.format_filter_report, 7
                        )
                        if _filter_report:
                            log.info(
                                "🎯 تقييم القنوات المستمر — اتجاه + نتائج "
                                "مجموعات الإشارات:"
                            )
                            for _ln in _filter_report.split("\n"):
                                log.info(_ln)
                            await _notify_chunked(_filter_report)
                    except Exception as _filter_report_exc:
                        log.warning(
                            f"⚠️ channel filter evaluation failed: "
                            f"{_filter_report_exc}"
                        )
                # reset عداد الـ Active Stop لليوم الجديد
                _active_stop_stats.update({"total": 0, "saved_usd": 0.0,
                                           "was_profit": 0, "pure_loss": 0})
                _last_daily = _daykey
            # تقرير أسبوعي: الجمعة بعد 23:35 سيرفر (weekday()==4)
            if (_now.weekday() == 4 and _now.hour == 23 and _now.minute >= 35
                    and _last_weekly != _daykey):
                _wrep = await asyncio.to_thread(_build_perf_report, days=7)
                if _wrep:
                    log.info("═" * 50)
                    log.info("📅 التقرير الأسبوعي:")
                    for _ln in _wrep.split("\n"):
                        log.info(_ln)
                    log.info("═" * 50)
                    try:
                        await notify("📅 أسبوعي:\n" + _wrep)
                    except Exception:
                        pass
                if _weekly_ledger is not None:
                    try:
                        _ledger_report = await asyncio.to_thread(
                            _weekly_ledger.format_report, 7
                        )
                        if _ledger_report:
                            log.info("📚 التقرير الأسبوعي حسب مجموعة الإشارة:")
                            for _ln in _ledger_report.split("\n"):
                                log.info(_ln)
                            await _notify_chunked(_ledger_report)
                        await asyncio.to_thread(_weekly_ledger.prune, 90)
                    except Exception as _ledger_report_exc:
                        log.warning(
                            f"⚠️ weekly ledger report failed: {_ledger_report_exc}"
                        )
                _last_weekly = _daykey
        except Exception as _dre:
            log.debug(f"daily_report: {_dre}")
        await _dra.sleep(60)   # افحص كل دقيقة


async def heartbeat_writer():
    """Write liveness and *trade readiness* as separate health dimensions."""
    import json as _hbj, time as _hbt
    globals()["_periodic_hb_active"] = True
    while True:
        try:
            try:
                _snapshot = await asyncio.wait_for(
                    asyncio.to_thread(_mt5_trade_readiness_snapshot),
                    timeout=5.0,
                )
            except asyncio.TimeoutError:
                _snapshot = {
                    "ready": False,
                    "reason": "trade_ready_probe_timeout",
                    "account_login": None,
                    "terminal_connected": False,
                    "autotrading": False,
                }
            _ready = bool(_snapshot.get("ready"))
            _tg_fresh = _telegram_freshness_snapshot()
            _hb = _hbj.dumps({
                "ts": _hbt.time(),
                "bot": BOT_TAG,
                "process_alive": True,
                # Backward-compatible liveness flag. Trading readiness is a
                # separate dimension so a disabled AutoTrading button produces
                # an actionable warning instead of a watchdog restart loop.
                "ok": True,
                "mt5_authenticated": bool(_mt5_authenticated),
                "mt5_trade_ready": _ready,
                "state": "trade_ready" if _ready else _snapshot.get("reason"),
                "trade_reason": _snapshot.get("reason"),
                "mt5_login": _snapshot.get("account_login"),
                "terminal_connected": bool(_snapshot.get("terminal_connected")),
                "autotrading": bool(_snapshot.get("autotrading")),
                "telegram_freshness": _tg_fresh.get("state"),
                "telegram_freshness_reason": _tg_fresh.get("reason"),
                "telegram_update_age_sec": _tg_fresh.get(
                    "update_age_sec"
                ),
                "telegram_max_lag_sec": _tg_fresh.get("max_lag_sec"),
                "telegram_recoveries": _tg_fresh.get("recoveries"),
            })
            _write_hb_atomic(BOT_TAG, _hb)
        except Exception as _hbe:
            log.warning(f"heartbeat_writer: {_hbe}")
        # ── فحص reset file كل 15 ثانية ──────────────────────────────────
        try:
            global _daily_loss_hard_stop, _daily_loss_last_day, _daily_loss_override
            _reset_f = pathlib.Path(f"daily_loss_reset_{BOT_TAG}.txt")
            if _reset_f.exists():
                try: _reset_f.unlink()
                except Exception: pass
                _daily_loss_hard_stop = False
                _daily_loss_override  = True   # ← bypass إعادة الحساب
                _daily_loss_last_day  = datetime.now().toordinal()
                _save_daily_loss_state()
                log.warning(f"♻️ [{BOT_TAG}] Daily loss RESET — trading resumed!")
        except Exception: pass
        await asyncio.sleep(15)


async def keepalive_monitor():
    while True:
        await asyncio.sleep(300)
        try:
            me = await client.get_me()
            if me:
                    _fresh = _telegram_freshness_snapshot()
                    _fresh_age = _fresh.get("update_age_sec")
                    _fresh_age_text = (
                        f"{float(_fresh_age):.0f}s"
                        if _fresh_age is not None
                        else "no-update-yet"
                    )
                    log.info(
                        f"💓 Keepalive OK | {me.first_name} | "
                        f"Telegram={_fresh.get('state')} "
                        f"update_age={_fresh_age_text} "
                        f"max_lag={float(_fresh.get('max_lag_sec') or 0):.0f}s"
                    )
                    await asyncio.to_thread(_save_trailing_state)
                    # تحقق من AutoTrading كل 5 دقايق
                    _ti = mt5.terminal_info()
                    if _ti and not getattr(_ti, 'trade_allowed', True):
                        log.warning(f"⚠️ [{BOT_TAG}] AutoTrading مُعطَّل — Ctrl+E في MT5 لتفعيله!")
                    pass  # heartbeat_writer handles this
            else:
                log.warning("⚠️ Keepalive: get_me returned no user; leaving Telethon auto_reconnect active")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"⚠️ Keepalive error: {e}")
            # لا نستدعي disconnect هنا لأنه ينهي run_until_disconnected.
            # Telethon auto_reconnect يتولى أخطاء الشبكة؛ connect فقط لو العميل منفصل فعلاً.
            if not client.is_connected():
                await asyncio.sleep(10)
                try:
                    await client.connect()
                    log.info("✅ Keepalive connected client again")
                except Exception as e2:
                    log.error(f"❌ Keepalive connect failed: {e2}")


async def _run_queued_signal(item):
    """Process one queued item with full per-channel serialization.

    The channel lock is acquired before the global semaphore. Therefore bursts from
    one channel cannot consume all concurrency slots while waiting behind themselves.
    asyncio.Lock is FIFO-fair, and the dispatcher receives strict arrival order,
    so a channel continuation/edit cannot overtake its parent message.
    """
    global _signal_backlog_count
    _seq, priority_hint, event, is_edited = item
    recv_ts = getattr(event, '_recv_ts', None)
    chat_id = int(getattr(event, 'chat_id', 0) or 0)
    channel_lock = _channel_processing_locks.setdefault(chat_id, asyncio.Lock())
    try:
        async with channel_lock:
            limiter = _signal_processing_limit
            if limiter is None:
                # Defensive fallback; main() normally creates the semaphore.
                limiter = asyncio.Semaphore(1)
            async with limiter:
                _proc = globals().get('_process_signal_fn')
                if _proc:
                    await _proc(event, is_edited, recv_ts)
                else:
                    log.warning("⚠️ _process_signal not ready — signal dropped")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.error(f"⚠️ Ordered signal task error ch={chat_id}: {exc}", exc_info=True)
    finally:
        _signal_backlog_count = max(0, _signal_backlog_count - 1)
        try:
            _signal_queue.task_done()
        except Exception:
            pass


async def signal_queue_dispatcher():
    """Lightweight dispatcher; processing is bounded and ordered per channel."""
    global _signal_backlog_count
    while True:
        item = await _signal_queue.get()
        try:
            task = asyncio.create_task(_run_queued_signal(item))
            _signal_processing_tasks.add(task)
            task.add_done_callback(_signal_processing_tasks.discard)
        except asyncio.CancelledError:
            _signal_backlog_count = max(0, _signal_backlog_count - 1)
            try:
                _signal_queue.task_done()
            except Exception:
                pass
            raise
        except Exception as exc:
            _signal_backlog_count = max(0, _signal_backlog_count - 1)
            try:
                _signal_queue.task_done()
            except Exception:
                pass
            log.error(f"⚠️ Signal dispatcher failed to schedule item: {exc}", exc_info=True)

async def main(cfg):
    global client, _runtime_loop
    _runtime_loop = asyncio.get_running_loop()
    if not connect_mt5(): return
    await asyncio.to_thread(_reconcile_daily_trade_quota)
    # ── Startup Reconciliation — مزامنة _trailing_state مع MT5 الحقيقي ──
    # يكتشف صفقات اتفتحت/اتقفلت والبوت كان واقف + ينضّف الـ state القديم
    if _reconcile_positions is not None:
        try:
            _before_keys = set(_trailing_state)
            await _reconcile_positions(_trailing_state, mt5, position_filter=_is_our_position)
            _open_ours = {p.ticket for p in (mt5.positions_get() or []) if _is_our_position(p)}
            _reconcile_dirty = _before_keys != set(_trailing_state)
            with _state_lock:
                for _tk in list(_peak):
                    if _tk not in _open_ours:
                        _peak.pop(_tk, None)
                        _reconcile_dirty = True
                for _tk in list(_trail_activated_global):
                    if _tk not in _open_ours:
                        _trail_activated_global.pop(_tk, None)
                        _reconcile_dirty = True
            # Critical fix: reconciliation mutates memory; persist it immediately
            # so closed tickets do not return on the next restart.
            if _reconcile_dirty or not _STATE_FILE.exists():
                if _save_trailing_state():
                    log.info(f"💾 Reconciled trailing state saved: {len(_trailing_state)} open state(s)")
        except Exception as _re:
            log.warning(f"⚠️ reconciliation failed (تجاهل): {_re}")
    try:
        import subprocess
        if os.name == "nt":  # Windows فقط
            subprocess.run(["w32tm", "/resync", "/force"], capture_output=True, timeout=10)
            log.info("🕐 تمت مزامنة الساعة مع الإنترنت")
    except Exception as _e: log.debug(f"⚠️ suppressed: {_e}")
    # v28: عرض التاريخ اتأجل 5 دقايق بعد الإقلاع — كان أتقل جزء في البداية
    # (سحب ومعالجة 7 أيام صفقات ×7 بوتات مع بعض = قلب حمل الـ CPU 100%).
    # البوت بيوصل للاستماع أسرع، والعرض بييجي بعد ما الزحمة تعدي.
    async def _deferred_history():
        await asyncio.sleep(300)
        try:
            await asyncio.to_thread(log_recent_history, days=7)
        except Exception as _dh:
            log.debug(f"deferred history: {_dh}")
    asyncio.get_event_loop().create_task(_deferred_history())         if False else None   # placeholder — التسجيل الفعلي تحت مع باقي الـ tasks
    globals()["_history_deferred"] = _deferred_history
    gold_sym = get_gold_symbol()
    log.info(f"🥇 Gold symbol: {gold_sym}")
    # الآن gold_sym معروف → نحدث الـ aliases
    SYMBOL_ALIASES["GOLD"]   = gold_sym
    SYMBOL_ALIASES["XAU"]    = gold_sym
    SYMBOL_ALIASES["XAUUSD"] = gold_sym
    trade_lock = Lock()

    # ── Telegram session isolation ───────────────────────────────────────────
    # ممنوع مشاركة نفس ملف SQLite بين أكثر من process. كل بوت يستخدم نسخة
    # مستقلة داخل sessions/، مع نفس حساب Telegram ونفس تسجيل الدخول.
    _base_dir = pathlib.Path(__file__).resolve().parent
    _session_dir = _base_dir / "sessions"
    _session_dir.mkdir(parents=True, exist_ok=True)
    _session_stem = pathlib.Path(str(cfg.get("session") or f"session_{BOT_TAG.lower()}" )).stem
    cfg["session"] = str(_session_dir / _session_stem)
    log.info(f"🔐 Telegram session: {cfg['session']}.session")

    # ── تنظيف session WAL files من الـ run السابق ────────────────────────────
    for _ext in [".session-wal", ".session-shm"]:
        _p = pathlib.Path(cfg["session"] + _ext)
        if _p.exists():
            try:
                _p.unlink()
                log.info(f"🧹 Cleaned stale session file: {_p.name}")
            except Exception as _e:
                log.warning(f"⚠️ Could not clean {_p.name}: {_e}")

    # ── Signal Queue init ──────────────────────────────────────────────────────
    global _signal_queue, _pqueue, _dynamic_channels_file
    global _signal_processing_limit, _channel_processing_locks
    global _signal_processing_tasks, _signal_backlog_count, _signal_concurrency
    _signal_queue = asyncio.PriorityQueue(maxsize=QUEUE_MAX_SIZE)
    _signal_concurrency = max(1, min(_env_int("SIGNAL_WORKERS", 3), 12))
    _signal_processing_limit = asyncio.Semaphore(_signal_concurrency)
    _channel_processing_locks = {}
    _signal_processing_tasks = set()
    _signal_backlog_count = 0
    # Dynamic channels file
    _dynamic_channels_file = f"dynamic_channels_{BOT_TAG}.json"
    # حذف heartbeat القديم — يمنع false frozen detection عند الـ restart
    try:
        _old_hb = pathlib.Path(f"heartbeat_{BOT_TAG}.json")
        if _old_hb.exists(): _old_hb.unlink()
    except Exception as _e: log.debug(f"⚠️ exception: {_e}")
    _dyn = _load_dynamic_channels()
    if _dyn:
        CHANNELS.update(_dyn)
        CHANNEL_LABELS.update(_dyn)
        log.info(f"📡 Loaded {len(_dyn)} dynamic channels")
    _validate_channel_identity_map()
    COMMENT_TO_CHANNEL.clear()
    COMMENT_TO_CHANNEL.update(build_comment_to_channel_map())
    # Prometheus Metrics init
    global _prom
    _prom = _init_prometheus(BOT_TAG)

    # Redis Bus init (optional — fallback to in-memory queue)
    global _redis_bus
    try:
        from redis_bus import get_bus as _get_redis_bus
        _redis_bus = _get_redis_bus()
        if _redis_bus.available:
            _redis_bus.ensure_groups(BOT_TAG)
            log.info("🔵 Redis متاح لكن غير مستخدم — النسخة Local-only (الـ workers معطّلين)")
        else:
            log.info("🟡 Redis unavailable — using local Queue mode")
    except ImportError:
        _redis_bus = None
        log.debug("redis_bus not found — local mode")

    # Persistent Queue init + recovery
    _pqueue = PersistentQueue(BOT_TAG)
    # ── مسح الـ DONE القديمة عند كل startup ──────────────────────────────────
    # الـ DONE من session قديم تمنع إعادة تنفيذ نفس الإشارة
    # خصوصاً Quick Entry "BUY/SELL NOW" بدون SL
    try:
        _open_pos   = mt5.positions_get() or []
        _open_tickets = {p.ticket for p in _open_pos}
        # احذف الـ DONE القديمة (أكبر من ساعة) لأنها من sessions قديمة
        # ⚠️ FIX: كان _pqueue.db (مش موجودة → AttributeError مكتوم) والمقارنة كانت
        # رقم ضد نص datetime() (في SQLite الرقم دايماً أصغر → كانت هتمسح الكل)
        import time as _clt
        _pqueue._conn.execute(
            "DELETE FROM signals WHERE status='DONE' AND created_at < ?",
            (_clt.time() - 3600,))  # hourly cleanup — مقارنة رقمية صحيحة
        _pqueue._conn.commit()
        log.info("🧹 Startup: cleared old DONE signals from previous session")
    except Exception as _cl_e:
        log.debug(f"startup cleanup: {_cl_e}")

    # ── Orphan Trades Restoration ────────────────────────────────────────────
    _positions = [p for p in (mt5.positions_get() or []) if _is_our_position(p)]
    if _positions:
        log.info(f"🔍 Found {len(_positions)} open position(s) on startup — restoring state")
        for _op in _positions:
            _op_action = "BUY" if _op.type == 0 else "SELL"
            _restored_state = _trailing_state.get(int(_op.ticket), {})
            _preserve_be_tp = bool(
                _restored_state.get("breakeven_exit_at_entry")
            )
            if (not USE_CHANNEL_TP_LADDER and not ENABLE_SAFETY_TP
                    and getattr(_op, "tp", 0) and not _preserve_be_tp):
                _tp_clear = safe_sltp(_op.symbol, _op.ticket, _op.sl or 0.0, 0.0)
                if _tp_clear and _tp_clear.retcode in (mt5.TRADE_RETCODE_DONE, 1, 10008, 10025):
                    log.info(f"🧹 Cleared stale TP from #{_op.ticket} — trailing-only policy")
                else:
                    log.warning(f"⚠️ Could not clear stale TP from #{_op.ticket}")
            # تسجيل في _trailing_state لو مش موجود
            if _op.ticket not in _trailing_state:
                _trailing_state[_op.ticket] = {}
            # لا نفعّل trailing لمجرد أن الصفقة مستعادة؛ قد تكون خاسرة أو لم
            # تصل لعتبة الحماية بعد. نعيد التفعيل فقط لو الحالة المحفوظة تثبت
            # أن Profit Lock/TP ladder كان قد بدأ بالفعل.
            _restored_st = _trailing_state.get(_op.ticket, {})
            if (_restored_st.get("locked_profit_usd", 0) or _restored_st.get("idx", 0)):
                _trail_activated_global[_op.ticket] = True
            try:
                _audit_cid = _channel_id_for_mt5_object(_op)
                if _audit_cid is not None:
                    from channel_guard import ensure_trade_audit
                    ensure_trade_audit(
                        int(_op.ticket), int(_audit_cid),
                        CHANNEL_LABELS.get(_audit_cid, CHANNELS.get(_audit_cid, str(_audit_cid))),
                        _op.symbol, _op_action, float(_op.price_open), "RESTORED",
                        {"_telegram_lag_ms": None, "_market_on_arrival": None},
                        opened_at=float(getattr(_op, "time", 0) or _time_module.time()),
                        logger=log,
                    )
            except Exception as _audit_restore_exc:
                log.debug(f"audit restore #{_op.ticket}: {_audit_restore_exc}")
            log.info(
                f"  ↺ Restored #{_op.ticket} | {_op_action} {_op.symbol} "
                f"@ {_op.price_open} | SL:{_op.sl} | profit:{_op.profit:.2f}$")
        _save_trailing_state()

    # Restore metadata for pending orders too. Without this, a pending created
    # before a restart could trigger later with a new position ticket and lose
    # its channel audit linkage.
    _startup_pending = [o for o in (mt5.orders_get() or []) if _is_our_position(o)]
    if _startup_pending:
        log.info(f"🔍 Found {len(_startup_pending)} pending order(s) on startup — restoring linkage")
        for _ord in _startup_pending:
            try:
                _ord_cid = _channel_id_for_mt5_object(_ord)
                _ord_action = _mt5_obj_action(_ord)
                if _ord_cid is None or _ord_action not in ("BUY", "SELL"):
                    log.warning(f"⚠️ Pending #{_ord.ticket}: channel ownership unresolved — audit restore skipped")
                    continue
                _ord_ticket = int(_ord.ticket)
                _pending_limit_tps.setdefault(_ord_ticket, {
                    "chat_id": int(_ord_cid), "symbol": _ord.symbol,
                    "action": _ord_action, "entry": float(_ord.price_open),
                    "sl": float(getattr(_ord, "sl", 0) or 0) or None,
                    "tps": [],
                    "ts": float(getattr(_ord, "time_setup", 0) or _time_module.time()),
                    "entry_type": "RESTORED_PENDING",
                })
                from channel_guard import ensure_trade_audit
                ensure_trade_audit(
                    _ord_ticket, int(_ord_cid),
                    CHANNEL_LABELS.get(_ord_cid, CHANNELS.get(_ord_cid, str(_ord_cid))),
                    _ord.symbol, _ord_action, float(_ord.price_open),
                    "RESTORED_PENDING",
                    {"_telegram_lag_ms": None, "_market_on_arrival": None},
                    opened_at=float(getattr(_ord, "time_setup", 0) or _time_module.time()),
                    logger=log,
                )
            except Exception as _pending_restore_exc:
                log.debug(f"pending restore #{getattr(_ord, 'ticket', '?')}: {_pending_restore_exc}")

    _live_audit_tickets = {
        int(obj.ticket) for obj in list(_positions) + list(_startup_pending)
        if int(getattr(obj, "ticket", 0) or 0) > 0
    }
    await asyncio.to_thread(
        _restore_open_signal_group_risk,
        _live_audit_tickets,
    )

    _recovered = _pqueue.recover()
    if _recovered:
        import time as _rec_t
        # تجاهل الإشارات القديمة (أكبر من 5 دقايق) — قد انتهى وقتها
        _fresh = [r for r in _recovered if _rec_t.time() - r[9] < 300]
        _stale = len(_recovered) - len(_fresh)
        if _stale:
            log.info(f"⏭️ Recovered: {_stale} قديمة تجاهلت، {len(_fresh)} طازجة")
            # mark stale as FAILED
            for r in _recovered:
                if _rec_t.time() - r[9] >= 300:
                    _pqueue.mark(r[0], "FAILED")
        if _fresh:
            log.info(f"🔄 Recovered {len(_fresh)} signals from persistent queue")
    client = TelegramClient(
        cfg["session"], API_ID, API_HASH,
        connection_retries=None, retry_delay=5,
        auto_reconnect=True, receive_updates=True)
    # v27: شلنا catch_up=True التلقائي — كان بيخلي الـ7 بوتات يسحبوا آلاف
    # التحديثات القديمة مع بعض عند كل تشغيل (CPU 100% على 2 كور) وأغلبها
    # بيترمى بفلتر العمر أصلاً. إعادة مزامنة التيار بقت موجّهة بس:
    # client.catch_up() في كاشف الصمت 🔇 عند الحاجة الفعلية.

    # ── Retry على database locked ─────────────────────────────────────────────
    for _attempt in range(6):
        try:
            await client.start(phone=PHONE)
            break
        except Exception as _e:
            if "database is locked" in str(_e).lower():
                log.warning(f"⏳ Session locked — retry {_attempt+1}/6 in 10s...")
                await asyncio.sleep(10)
                # نظّف WAL مرة تانية قبل الإعادة
                for _ext in [".session-wal", ".session-shm"]:
                    _p = pathlib.Path(cfg["session"] + _ext)
                    if _p.exists():
                        try: _p.unlink()
                        except Exception as _e: log.debug(f"⚠️ suppressed: {_e}")
            else:
                raise
    else:
        log.error("❌ Failed to start Telegram client after 6 attempts")
        return
    _set_telegram_freshness("FRESH", "client_started")
    log.info(f"🤖 {BOT_TAG} Bot Started!")
    for ch_id, ch_name in CHANNELS.items():
        log.info(f"   📡 {ch_name}")

    @client.on(events.NewMessage(chats=list(CHANNELS.keys())))
    @client.on(events.MessageEdited(chats=list(CHANNELS.keys())))
    async def handler(event):
        """Telegram handler — يضيف فقط في الـ Queue بدون معالجة مباشرة"""
        import time as _qt
        _recv_ts = _qt.time()
        _telegram_freshness["last_update_ts"] = _recv_ts
        is_edited = isinstance(event, events.MessageEdited.Event)
        _tg_lag = 0.0
        # Transport liveness alone is insufficient: LOG(5) showed successful
        # get_me pings while channel updates arrived up to 460 seconds late.
        try:
            _msg_dt = getattr(event.message, "edit_date", None) or event.message.date
            if _msg_dt:
                _tg_lag = max(0.0, _recv_ts - _msg_dt.timestamp())
                if _tg_lag > 20:
                    log.warning(f"⏱️ Telegram lag: الرسالة اتأخرت {_tg_lag:.0f}s "
                                f"من ch:{event.chat_id} (freshness gap detected)")
        except Exception:
            _tg_lag = 0.0
        _stale_lag = max(
            20.0, _env_float("TELEGRAM_STALE_LAG_SEC", 30.0)
        )
        if _tg_lag >= _stale_lag:
            changed = _set_telegram_freshness(
                "STALE",
                f"update_lag:{_tg_lag:.0f}s",
                lag_sec=_tg_lag,
                now=_recv_ts,
            )
            globals()["_freshness_recovery_requested"] = True
            globals()["_freshness_recovery_reason"] = (
                f"delayed_update:{_tg_lag:.0f}s"
            )
            globals()["_freshness_request_ts"] = _recv_ts
            if changed:
                log.warning(
                    f"🟠 TELEGRAM_FRESHNESS [{BOT_TAG}] STALE | "
                    f"lag={_tg_lag:.0f}s channel={event.chat_id}"
                )
            _ledger_event(
                "telegram_freshness_lag",
                chat_id=event.chat_id,
                channel_name=CHANNELS.get(
                    event.chat_id, str(event.chat_id)
                ),
                message_id=getattr(
                    getattr(event, "message", None), "id", None
                ),
                telegram_lag_ms=int(_tg_lag * 1000),
                reason_category="telegram_freshness",
                reason=f"delayed_update:{_tg_lag:.0f}s",
            )
        elif str(_telegram_freshness.get("state")) == "FRESH":
            _telegram_freshness["last_good_update_ts"] = _recv_ts
            _set_telegram_freshness(
                "FRESH", "live_update", lag_sec=_tg_lag, now=_recv_ts
            )
        priority = 1 if is_edited else 5
        if _signal_backlog_size() >= QUEUE_MAX_SIZE:
            log.warning(f"⚠️ Signal backlog full ({QUEUE_MAX_SIZE}) — dropped signal from {event.chat_id}")
            return
        try:
            globals()["_last_msg_ts"] = _recv_ts   # لكاشف الصمت
            if _tg_lag < _stale_lag:
                globals()["_silence_strikes"] = 0
            event._recv_ts = _recv_ts  # store for worker
            _enqueue_signal(priority, event, is_edited)
        except asyncio.QueueFull:
            log.warning(f"⚠️ Queue full — signal dropped")

    # Keep a reference for runtime dynamic-channel registration. The decorator's
    # chats list is static, so the watcher adds event builders for new channels.
    global _telegram_signal_handler, _dynamic_event_channels
    _telegram_signal_handler = handler
    _dynamic_event_channels = {int(cid) for cid in CHANNELS if isinstance(cid, int)}

    async def silence_watch():
        """Watch update freshness, event-loop stalls and transport health."""
        import time as _sw
        globals().setdefault("_last_msg_ts", _sw.time())
        globals().setdefault("_last_silence_probe_ts", 0.0)
        globals().setdefault("_silence_strikes", 0)
        globals().setdefault("_freshness_recovery_requested", False)
        globals().setdefault("_freshness_recovery_reason", "")
        globals().setdefault("_freshness_request_ts", 0.0)
        quiet_limit = max(300, _env_int("SILENCE_LIMIT_SEC", 1200))
        probe_cooldown = max(
            300,
            _env_int(
                "SILENCE_TRANSPORT_PROBE_COOLDOWN_SEC", 1800
            ),
        )
        interval = max(
            5.0, _env_float("TELEGRAM_FRESHNESS_INTERVAL_SEC", 15.0)
        )
        loop_gap_limit = max(
            20.0, _env_float("TELEGRAM_EVENT_LOOP_GAP_SEC", 30.0)
        )
        recovery_cooldown = max(
            30.0,
            _env_float("TELEGRAM_RECOVERY_COOLDOWN_SEC", 120.0),
        )
        lease_stale = max(
            45.0,
            _env_float("TELEGRAM_RECOVERY_LEASE_STALE_SEC", 90.0),
        )
        last_tick = _sw.monotonic()
        log.info(
            f"📡 TELEGRAM_FRESHNESS active | interval={interval:g}s "
            f"loop_gap={loop_gap_limit:g}s quiet={quiet_limit}s "
            f"transport_probe={probe_cooldown}s "
            "mode=lag+loop-watch+serialized-catchup"
        )
        while True:
            await asyncio.sleep(interval)
            now = _sw.time()
            monotonic_now = _sw.monotonic()
            loop_gap = max(
                0.0, monotonic_now - last_tick - interval
            )
            last_tick = monotonic_now
            if loop_gap >= loop_gap_limit:
                changed = _set_telegram_freshness(
                    "STALE",
                    f"event_loop_gap:{loop_gap:.0f}s",
                    lag_sec=loop_gap,
                    now=now,
                )
                globals()["_freshness_recovery_requested"] = True
                globals()["_freshness_recovery_reason"] = (
                    f"event_loop_gap:{loop_gap:.0f}s"
                )
                globals()["_freshness_request_ts"] = now
                if changed:
                    log.warning(
                        f"🟠 TELEGRAM_FRESHNESS [{BOT_TAG}] STALE | "
                        f"event_loop_gap={loop_gap:.0f}s"
                    )

            quiet = now - float(globals().get("_last_msg_ts", now) or now)
            requested = bool(
                globals().get("_freshness_recovery_requested", False)
            )
            if not requested and quiet > quiet_limit:
                last_probe = float(
                    globals().get("_last_silence_probe_ts", 0.0) or 0.0
                )
                if now - last_probe >= probe_cooldown:
                    globals()["_last_silence_probe_ts"] = now
                    transport_ok = False
                    ping_error = None
                    if client.is_connected():
                        try:
                            ping_id = (
                                int(now * 1000)
                                & 0x7FFFFFFFFFFFFFFF
                            )
                            await asyncio.wait_for(
                                client(PingRequest(ping_id=ping_id)),
                                timeout=10.0,
                            )
                            transport_ok = True
                        except Exception as exc:
                            ping_error = exc
                    else:
                        ping_error = RuntimeError("client disconnected")
                    if transport_ok:
                        previous = int(
                            globals().get("_silence_strikes", 0) or 0
                        )
                        globals()["_silence_strikes"] = 0
                        log.info(
                            f"ℹ️ [{BOT_TAG}] channels quiet "
                            f"{quiet/60:.0f}m; transport healthy "
                            f"(strikes {previous}→0)"
                        )
                    else:
                        strikes = int(
                            globals().get("_silence_strikes", 0) or 0
                        ) + 1
                        globals()["_silence_strikes"] = strikes
                        globals()["_freshness_recovery_requested"] = True
                        globals()["_freshness_recovery_reason"] = (
                            f"transport_probe:{ping_error}"
                        )
                        globals()["_freshness_request_ts"] = now
                        _set_telegram_freshness(
                            "STALE",
                            f"transport_probe:{ping_error}",
                            now=now,
                        )
                        requested = True
            if not requested:
                continue

            request_ts = float(
                globals().get("_freshness_request_ts", 0.0) or 0.0
            )
            if now - request_ts < 5.0:
                continue
            last_recovery = float(
                _telegram_freshness.get("last_recovery_ts", 0.0)
                or 0.0
            )
            if now - last_recovery < recovery_cooldown:
                continue
            lease = _acquire_telegram_recovery_lease(
                now=now, stale_after=lease_stale
            )
            if not lease:
                continue
            reason = str(
                globals().get("_freshness_recovery_reason")
                or "freshness_unknown"
            )
            _set_telegram_freshness(
                "RECOVERING", reason, now=now
            )
            log.warning(
                f"🟡 TELEGRAM_FRESHNESS [{BOT_TAG}] RECOVERING | "
                f"reason={reason} lease=acquired"
            )
            try:
                if not client.is_connected():
                    await asyncio.wait_for(
                        client.connect(), timeout=20.0
                    )
                await asyncio.wait_for(client.catch_up(), timeout=45.0)
                ping_id = int(_sw.time() * 1000) & 0x7FFFFFFFFFFFFFFF
                await asyncio.wait_for(
                    client(PingRequest(ping_id=ping_id)), timeout=10.0
                )
                globals()["_silence_strikes"] = 0
                globals()["_freshness_recovery_requested"] = False
                globals()["_freshness_recovery_reason"] = ""
                recovery_ts = _sw.time()
                _telegram_freshness["last_recovery_ts"] = recovery_ts
                _telegram_freshness["last_good_update_ts"] = recovery_ts
                _telegram_freshness["recoveries"] = (
                    int(_telegram_freshness.get("recoveries", 0) or 0)
                    + 1
                )
                _set_telegram_freshness(
                    "FRESH", "catch_up_verified", now=recovery_ts
                )
                log.info(
                    f"🟢 TELEGRAM_FRESHNESS [{BOT_TAG}] FRESH | "
                    "catch_up completed and Ping verified"
                )
            except Exception as exc:
                _telegram_freshness["last_recovery_ts"] = _sw.time()
                _set_telegram_freshness(
                    "STALE", f"recovery_failed:{exc}"
                )
                log.error(
                    f"🔴 TELEGRAM_FRESHNESS [{BOT_TAG}] recovery "
                    f"failed: {exc}"
                )
            finally:
                _release_telegram_recovery_lease(lease)

    async def edit_poller():
        """✏️ Edit Poller (6/7 — من إشارة EDIT-POLL الضايعة): قنوات معينة بتحط
        الإشارة بتعديل رسالة قديمة — وتيليجرام مش دايماً بيدفع حدث التعديل
        للجلسة (القناة دي مالهاش أي Got difference في اللوج). فبنسألها
        بنفسنا كل 20ث: آخر 4 رسايل، لو المحتوى اتغيّر والتعديل طازة →
        نحقنها في نفس مسار المعالجة كإشارة معدّلة. الـ dedup الموجود
        (content hash) بيمنع التكرار لو الحدث وصل من تيليجرام برضه."""
        import hashlib as _eh, time as _et, types as _ty
        if not EDIT_POLL_IDS: return
        log.info(f"✏️ Edit Poller شغّال على {len(EDIT_POLL_IDS)} قناة: "
                 f"{[CHANNELS.get(c, c) for c in EDIT_POLL_IDS]}")
        _first_pass = True
        while True:
            try:
                for _cid in EDIT_POLL_IDS:
                    try:
                        _msgs = await client.get_messages(_cid, limit=4)
                    except Exception as _ge:
                        log.debug(f"edit_poller get_messages {_cid}: {_ge}")
                        continue
                    for _m in (_msgs or []):
                        _txt = getattr(_m, "message", None) or ""
                        if not _txt.strip(): continue
                        _key  = (_cid, _m.id)
                        _hash = _eh.sha1(_txt.encode()).hexdigest()
                        _old  = _edit_poll_cache.get(_key)
                        _edit_poll_cache[_key] = _hash
                        if _first_pass or _old is None or _old == _hash:
                            continue   # أول مسح / رسالة جديدة (NewMessage بيغطيها) / مفيش تغيير
                        # اتعدّلت! — بس لازم التعديل يكون طازة
                        _ed = getattr(_m, "edit_date", None)
                        _age = (_et.time() - _ed.timestamp()) if _ed else 9999
                        if _age > 600:
                            log.debug(f"✏️ تعديل قديم ({_age:.0f}s) — تجاهل"); continue
                        log.info(f"✏️ [Edit Poller] {CHANNELS.get(_cid, _cid)}: "
                                 f"رسالة #{_m.id} اتعدّلت (منذ {_age:.0f}s) → للمعالجة")
                        _ns = _ty.SimpleNamespace(chat_id=_cid, message=_m,
                                                  _recv_ts=_et.time())
                        try:
                            _enqueue_signal(1, _ns, True)
                        except asyncio.QueueFull:
                            log.warning("⚠️ Queue full — poller edit dropped")
                    # تنظيف الكاش لو كبر
                    if len(_edit_poll_cache) > 500:
                        for _k in list(_edit_poll_cache)[:250]: _edit_poll_cache.pop(_k, None)
                _first_pass = False
            except Exception as _pe:
                log.debug(f"edit_poller: {_pe}")
            await asyncio.sleep(20)

    @client.on(events.Album(chats=list(CHANNELS.keys())))
    async def album_handler(event):
        """Album handler — صور بتيجي كـ album (grouped photos) مش NewMessage"""
        import time as _qt
        _recv_ts = _qt.time()
        # نأخذ أول صورة في الـ album (اللي عليها الـ caption)
        for msg in event.messages:
            _cap = getattr(msg, 'message', '') or ''
            if _cap.strip():
                # صورة فيها نص → نعالجها
                # نبني fake event بيحتوي على الـ message والـ chat_id
                class _AlbumEvent:
                    message   = msg
                    chat_id   = event.chat_id
                    is_channel = getattr(event, 'is_channel', True)
                try:
                    _album_event = _AlbumEvent()
                    _album_event._recv_ts = _recv_ts
                    _enqueue_signal(5, _album_event, False)
                    log.info(f"📥 [Album] من {event.chat_id} | caption='{_cap[:80]}'")
                except asyncio.QueueFull:
                    pass
                break

    global _telegram_album_handler
    _telegram_album_handler = album_handler

    async def _process_signal(event, is_edited, recv_ts):
        """Worker: معالجة إشارة واحدة من الـ Queue"""
        import time as _pt
        # Queue age is recorded immediately, but V69 no longer drops the
        # message before its intent is known.  Only *new entry* intent expires
        # after QUEUE_ENTRY_TIMEOUT_SEC. Urgent management/SL/TP continuations
        # are allowed through and remain protected by the separate Telegram
        # message-age gate below (10 minutes).
        if recv_ts is None:
            recv_ts = _pt.time()  # Album events مش بيجيلهم recv_ts → استخدم الوقت الحالي
        queue_wait_ms = int((_pt.time() - recv_ts) * 1000)
        _queue_entry_expired = queue_wait_ms > QUEUE_ENTRY_TIMEOUT_SEC * 1000
        _queue_preparsed_mgmt = None
        _queue_update_candidate = False

        # ── أول سطر: سجّل استلام أي رسالة (قبل أي فلتر) ─────────────────
        msg = event.message
        _msg_id        = getattr(msg, 'id', None)
        _ch_name_early = CHANNELS.get(event.chat_id, str(event.chat_id))
        _is_photo      = bool(getattr(msg, 'photo',    None))
        _is_doc        = bool(getattr(msg, 'document', None))
        _is_sticker    = bool(getattr(msg, 'sticker',  None))
        _raw_text      = (getattr(msg, 'message', '') or getattr(msg, 'caption', '') or '').strip()
        _zone_auto_event = getattr(event, "_zone_auto_meta", None)

        # ── Message-level dedup ──────────────────────────────────────────
        # نفس الرسالة بنفس المحتوى (NewMessage + MessageEdited لنفس البوست،
        # أو إعادة تسليم) → تخطّي. التعديل الحقيقي (محتوى مختلف) يُعالَج عادي.
        if _msg_id is not None and _is_duplicate_message(event.chat_id, _msg_id, _raw_text):
            log.debug(f"🔁 Duplicate skip [{_ch_name_early}] #{_msg_id} (نفس المحتوى)")
            return

        _ledger_event(
            "message_received",
            chat_id=event.chat_id,
            channel_name=_ch_name_early,
            message_id=_msg_id,
            details={
                "edited": bool(is_edited),
                "photo": bool(_is_photo),
                "document": bool(_is_doc),
                "text_length": len(_raw_text),
            },
        )

        # Early log لكل رسالة — يساعد في التشخيص
        if _is_photo or _is_doc:
            log.info(f"📥 [{_ch_name_early}] {'صورة' if _is_photo else 'ملف'} | caption='{_raw_text[:80]}'")

        # ── V79: daily zone + live MT5 screenshot channel ────────────────
        if event.chat_id in ZONE_SCREENSHOT_CHANNELS:
            # Text bulletin: remember zones and never treat the bulletin itself as an entry.
            _zone_plan_text = _parse_zone_plan(_raw_text) if _raw_text else None
            if _zone_plan_text:
                _source_ts = _time_module.time()
                if getattr(msg, "date", None):
                    try:
                        _source_ts = msg.date.timestamp()
                    except Exception:
                        pass
                _remember_zone_plan(
                    event.chat_id, _zone_plan_text,
                    source_ts=_source_ts, msg_id=_msg_id,
                    source_kind="text",
                    source_excerpt=_raw_text,
                )
                return

            # Media from this channel uses a dedicated prompt that can distinguish
            # the morning plan from a CURRENT OPEN MT5 position screenshot.
            if _is_photo or _is_doc:
                _zone_image = await _read_zone_screenshot_channel_image(
                    event, _ch_name_early
                )
                if _zone_image and _zone_image.get("kind") == "zones":
                    _source_ts = _time_module.time()
                    if getattr(msg, "date", None):
                        try:
                            _source_ts = msg.date.timestamp()
                        except Exception:
                            pass
                    _remember_zone_plan(
                        event.chat_id, _zone_image,
                        source_ts=_source_ts, msg_id=_msg_id,
                        source_kind="image",
                        source_excerpt=_raw_text,
                    )
                    return

                if _zone_image and _zone_image.get("kind") == "trade":
                    _action = _zone_image.get("action")
                    _entry = _zone_image.get("entry")
                    if _channel_has_zone_exposure(event.chat_id):
                        log.info(
                            f"⏭️ Zone screenshot ignored [{_ch_name_early}] | "
                            "channel already has an open position/pending order"
                        )
                        return
                    _matched = _match_zone_screenshot_trade(
                        event.chat_id,
                        _action,
                        _entry,
                        include_source=True,
                    )
                    if not _matched:
                        _ctx = _active_zone_plan(event.chat_id)
                        _why = "no_active_daily_zones" if not _ctx else "entry_outside_matching_zone"
                        log.warning(
                            f"⏭️ Zone screenshot ignored [{_ch_name_early}] | "
                            f"{_action} entry={_entry} reason={_why}"
                        )
                        return
                    _matched_zone = _matched["zone"]
                    if _zone_screenshot_duplicate(
                        event.chat_id, _action, _entry
                    ):
                        log.info(
                            f"⏭️ Duplicate zone screenshot [{_ch_name_early}] | "
                            f"{_action} entry={_entry}"
                        )
                        return

                    _vision_text = f"{_action} GOLD NOW {_entry}"
                    _plan_ctx = _active_zone_plan(event.chat_id) or {}
                    log.info(
                        f"📸 Zone screenshot confirmed [{_ch_name_early}] | "
                        f"{_action} open_entry={float(_entry):.2f} "
                        f"matched_zone={_matched_zone[0]:.2f}-{_matched_zone[1]:.2f} "
                        f"published_side={_matched.get('published_side')} "
                        f"direction_matched={_matched.get('direction_matched')} "
                        f"source_msg_id={_msg_id} "
                        f"plan_msg_id={_plan_ctx.get('msg_id')} "
                        f"plan_source={_plan_ctx.get('source_kind', 'unknown')} "
                        "→ normal trend/late/risk/margin gates"
                    )

                    class _ZoneFakeMsg:
                        message = _vision_text
                        caption = None
                        photo = None
                        document = None
                        sticker = None
                        media = None
                        fwd_from = None
                        edit_date = getattr(msg, "edit_date", None)
                        date = getattr(msg, "date", None)
                        id = _msg_id
                        reply_to_msg_id = None

                    msg = _ZoneFakeMsg()
                    _raw_text = _vision_text
                    _is_photo = False
                    _is_doc = False
                elif not _raw_text:
                    # Fail closed. Do not fall through to the generic image parser,
                    # which intentionally rejects terminal screenshots.
                    return

        # V85.8: reject unmistakable invite-link advertising before OCR/Vision
        # and before either paid AI parser.  Explicit trade plans and the
        # dedicated zone-screenshot path are exempt.
        _vision_cfg = set(cfg.get("vision_channels", []) or [])
        _vision_allowed_early = (not _vision_cfg) or (
            event.chat_id in _vision_cfg
        )
        if _is_high_confidence_promo(
            _raw_text,
            chat_id=event.chat_id,
            has_media=bool(_is_photo or _is_doc),
            vision_allowed=_vision_allowed_early,
        ):
            log.info(
                f"📣 PROMO_FILTER [{_ch_name_early}] | msg_id={_msg_id} "
                "invite advertisement skipped before OCR/AI"
            )
            _ledger_event(
                "promo_filtered",
                chat_id=event.chat_id,
                channel_name=_ch_name_early,
                message_id=_msg_id,
                reason_category="promo",
                reason="invite_ad_before_ocr",
                details={"preview": _raw_text[:240]},
            )
            return

        # ── تجاهل الميديا بدون نص ────────────────────────────────────────
        if _is_sticker: return
        if (_is_photo or _is_doc) and not _raw_text:
            # ── Vision API: نقرأ الإشارة من الصورة نفسها ────────────────
            # vision_channels من CONFIG: لو فاضية → كل القنوات، لو مملوءة → فقط هي
            _vision_chs = cfg.get("vision_channels", [])
            _vision_allowed = (not _vision_chs) or (event.chat_id in _vision_chs)
            if not _vision_allowed:
                log.debug(f"👁️ [{_ch_name_early}] Vision مش مفعّل لهذه القناة")
                return
            _vision_text = await _read_signal_from_image(event, _ch_name_early)
            if not _vision_text:
                return
            if is_result_message(_vision_text):
                log.info(f"👁️ Vision [{_ch_name_early}]: '{_vision_text}' ← رسالة نتيجة، تجاهل")
                return
            log.info(f"👁️ Vision [{_ch_name_early}]: '{_vision_text}'")
            # نكمل بالنص اللي Vision استخرجه
            class _FakeMsg:
                message = _vision_text
                caption = None
                photo = None; document = None; sticker = None
                media = None; fwd_from = None; edit_date = None
                date = msg.date; id = _msg_id
                reply_to_msg_id = None
            msg = _FakeMsg()
            _raw_text = _vision_text

        # ── الصور: نعالج الـ caption بس لو فيه إشارة حقيقية ────────────
        if getattr(msg, 'photo', None) or getattr(msg, 'document', None):
            _cap = (getattr(msg, 'message', '') or getattr(msg, 'caption', '') or '').strip()
            _cap_has_action = bool(re.search(
                r'\b(BUY|SELL|شراء|بيع|شرا|long|short)\b', _cap, re.IGNORECASE))
            _cap_has_price  = bool(re.search(r'\b4[0-9]{3}\.?\d*\b', _cap))
            # لو إشارة فيها action بس بدون سعر → Quick Entry
            if _cap_has_action and not _cap_has_price:
                log.info(f"📩 [{_ch_name_early}] [صورة+caption]:\n{_cap[:200]}")
            elif _cap_has_action and _cap_has_price:
                log.info(f"📩 [{_ch_name_early}] [صورة+إشارة]:\n{_cap[:200]}")
            else:
                log.debug(f"🖼️ [{_ch_name_early}] صورة شارت بدون إشارة → تجاهل")
                return
        _reply_to  = getattr(msg, 'reply_to_msg_id', None)
        # ── سجّل استلام الرسالة فوراً قبل أي فلتر ───────────────────────
        _is_media = bool(getattr(msg, 'photo', None) or getattr(msg, 'document', None))
        if _is_media:
            _txt_preview = (getattr(msg, 'message', '') or '')[:80]
            log.debug(f"📥 [{_ch_name_early}] صورة | caption='{_txt_preview}'")
        if msg.date:
            # FIX (24/6): عمر الرسالة لازم يتحسب UTC مع UTC.
            # msg.date من تيليجرام = UTC حقيقي. وقت الجهاز (time.time) = UTC حقيقي.
            # لكن _mt5_server_now() = وقت سيرفر البروكر اللي متقدّم بفرق
            # المنطقة الزمنية (EXNESS = UTC+3) → استخدامه كان بيضيف 3 ساعات
            # وهمية لعمر كل رسالة فترفض كـ"قديمة" (Channel 47 مثلاً).
            # الحل: نستخدم وقت الجهاز (UTC) دايماً لحساب العمر — ده الصح طالما
            # ساعة الجهاز مظبوطة. الـ NTP (w32tm) بيضمن إنها مظبوطة.
            # ★ FIX (6/7 — إشارة EDIT-POLL): للرسايل المعدّلة نقيس العمر من تاريخ
            # التعديل مش النشر الأصلي — القناة بتحط الإشارة بتعديل رسالة
            # قديمة، فالأصل عمره ساعات/أيام والتعديل هو الطازة.
            _eff_date = getattr(msg, "edit_date", None) or msg.date
            _msg_epoch = _eff_date.replace(tzinfo=timezone.utc).timestamp() \
                         if _eff_date.tzinfo is None else _eff_date.timestamp()
            _local_now = _time_module.time()
            msg_age = _local_now - _msg_epoch
            _limit = 600 if msg.fwd_from else 600
            if msg_age > _limit:
                log.info(f"⏭️ رسالة قديمة تجاهلت ({msg_age:.0f}s > {_limit}s) — ch:{event.chat_id}")
                return
        if msg.fwd_from:
            fwd_text = (msg.message or msg.caption or "") if hasattr(msg, 'caption') else (msg.message or "")
            # ── صورة Forwarded بدون نص → Vision ────────────────────────────
            if not fwd_text.strip() and (getattr(msg, 'photo', None) or getattr(msg, 'document', None)):
                _vision_text = await _read_signal_from_image(event, _ch_name_early)
                if not _vision_text:
                    return
                if is_result_message(_vision_text):
                    return
                log.info(f"👁️ Vision [Fwd/{_ch_name_early}]: '{_vision_text[:80]}'")
                fwd_text = _vision_text
            if not fwd_text.strip(): return
            if is_result_message(fwd_text): return
            if is_chart_screenshot(fwd_text): return
            text = fwd_text  # استخدم نص الـ forward
        else:
            text = (msg.message or msg.caption or "") if hasattr(msg, 'caption') else (msg.message or "")
        # ── Channel 18: يكتب "Buy limit XXXX" بمعنى أدنى سعر دخول — مش pending
        #    نحذف السطر ده ونعامل الرسالة كـ MARKET عادي
        _NOFLIMIT_CHANNELS = {-1001234510019}   # Channel 18
        if event.chat_id in _NOFLIMIT_CHANNELS:
            text = re.sub(
                r'(?m)^[^a-zA-Z\u0600-\u06FF\d]*(?:buy|sell)\s+limit\s+[\d.]+\s*$',
                '', text, flags=re.IGNORECASE).strip()
        # ── Channel Poisoning: نفس الإعلان من قنوات مختلفة ──────────────
        import hashlib as _hl, time as _th
        _chash = _hl.md5(text.strip().encode('utf-8', errors='replace')).hexdigest()[:16]
        _cnow  = _th.time()
        if _chash in _content_hashes:
            _prev_ch, _prev_ts = _content_hashes[_chash]
            if _cnow - _prev_ts < 1800 and _prev_ch != event.chat_id:
                _safe_ch = CHANNELS.get(event.chat_id, str(event.chat_id))
                log.debug(f"🔁 Poisoning skip — same content diff channel ({_safe_ch})")
                return
        async with _content_hashes_lock:
            _content_hashes[_chash] = (event.chat_id, _cnow)
        if len(_content_hashes) > 1000:
            _stale = [k for k,(_,ts) in list(_content_hashes.items()) if _cnow-ts > 3600]
            for k in _stale: _content_hashes.pop(k, None)
        if msg.media and isinstance(msg.media, (MessageMediaPhoto, MessageMediaDocument)):
            if isinstance(msg.media, MessageMediaDocument):
                mime = getattr(msg.media.document, "mime_type", "") or ""
                if any(t in mime for t in ["audio","video","mp3","mp4","ogg","voice"]): return
            # OCR مع timeout صارم - لو DC تاني skip مباشرة
            _msg_dc = getattr(getattr(msg.media,'document',None) or
                              getattr(msg.media,'photo',None) or
                              msg.media, 'dc_id', None)
            _main_dc = getattr(client, '_dc_id', 2)
            _other_dc = _msg_dc and _msg_dc != _main_dc

            async def _safe_ocr(_msg):
                if _other_dc:
                    # صورة على DC تاني - timeout أقصر
                    try:
                        return await asyncio.wait_for(
                            ocr_image(client, _msg), timeout=8.0)
                    except (asyncio.TimeoutError, Exception):
                        log.debug("⚠️ OCR skip — other DC timeout")
                        return ""
                try:
                    return await asyncio.wait_for(
                        ocr_image(client, _msg), timeout=15.0)
                except (asyncio.TimeoutError, Exception):
                    return ""
            if text.strip():
                try: _test_sig = parse(text, gold_sym)
                except Exception: _test_sig = None
                if not _test_sig:
                    ocr = await _safe_ocr(msg)
                    if ocr.strip() and not is_chart_screenshot(ocr): text = text + "\n" + ocr
            else:
                ocr = await _safe_ocr(msg)
                if ocr.strip(): text = text + "\n" + ocr
        if not text.strip(): return
        if len(text) > 2000:
            # Preserve the original in DLQ, then pass only a bounded trade-focused
            # window through the normal strict parser. This prevents silent loss
            # without feeding an entire promotional/analysis essay into execution.
            _long_original_len = len(text)
            dlq_write("message_too_long_original", text, ch_id=event.chat_id,
                      ch_name=_ch_name_early, extra={"length": _long_original_len})
            _long_window = _extract_long_signal_window(text, 2000)
            if not _long_window:
                log.info(
                    f"⏭️ [{_ch_name_early}] long message {_long_original_len} chars — "
                    "no executable trade window found; archived in DLQ"
                )
                return
            log.info(
                f"🧩 [{_ch_name_early}] long message {_long_original_len} chars → "
                f"safe trade window {len(_long_window)} chars"
            )
            text = _long_window
        _has_signal_labels = bool(re.search(r"\b(TP1|TP2|TP3|TP4|TP\s+\d{4}|Take Profit|Stop Loss|Entry Price|SL|Sl:|S\.L)\b", text, re.IGNORECASE))
        if is_chart_screenshot(text) and not _has_signal_labels: return
        ch_id = event.chat_id
        if ch_id not in CHANNELS: return
        ch_name = CHANNELS.get(ch_id, str(ch_id))
        # ── Channel Context ───────────────────────────────────────────────────
        _ctx = get_ch_ctx(ch_id, str(ch_name))
        _ctx.signals_total += 1
        _metrics.signals_in += 1
        get_metrics(BOT_TAG).record_signal(channel=str(ch_name))
        if _prom: _prom["signals_in"].labels(bot=BOT_TAG, channel=str(ch_name)).inc()
        if _metrics.signals_in % 50 == 0:
            log.info(_metrics.summary())
        if _zone_auto_event:
            log.info(
                f"🤖 [AUTO-ZONE] [{ch_name}] synthetic signal "
                f"(not a Telegram message):\n{text[:300]}"
            )
        else:
            log.info(f"📩 [{ch_name}]:\n{text[:300]}")
        _invalidate_reentry_context_if_needed(text, ch_id)

        # ── V54: contextual shorthand (Cascade Channel) before generic conditional ──
        _contextual = parse_contextual_channel_message(text, ch_id, gold_sym)
        if not _contextual:
            _contextual = parse_legacy_profile_message(text, ch_id, gold_sym)
        _contextual_sigs = None
        if _contextual:
            if _contextual.get("kind") == "handled":
                return
            if _contextual.get("kind") == "management":
                _cmd = _contextual.get("cmd") or {}
                # Telegram may redeliver the same update after a reconnect.  A
                # management command (especially an exit) must never be applied
                # twice to two different "latest" trades.  Message id + parsed
                # command identity blocks redelivery while still allowing an
                # edited Telegram message with changed price/content.
                _ctx_mgmt_key = (
                    "CTX_MGMT", int(ch_id), _msg_id,
                    _cmd.get("type"), _cmd.get("price"), _cmd.get("price2"),
                    _cmd.get("action"), _cmd.get("step_price"),
                    _cmd.get("target_price"), _cmd.get("reinforcements"),
                    _contextual.get("target_ticket"),
                )
                _ctx_mgmt_now = _time_module.time()
                if _ctx_mgmt_key in _recent_signals:
                    log.info(f"⏭️ Context management duplicate msg_id={_msg_id} [{ch_name}] ← تجاهل")
                    return
                _recent_signals[_ctx_mgmt_key] = _ctx_mgmt_now
                log.info(f"🧠 Context management [{ch_name}] → {_cmd}")
                _mgmt_action = str(_cmd.get("action") or "").upper()
                if _mgmt_action not in ("BUY", "SELL"):
                    _mgmt_action = str(
                        _channel_trade_context.get(ch_id, {}).get("action") or ""
                    ).upper()
                _mgmt_audit_meta = {
                    "_msg_id": _msg_id,
                    "_received_utc": datetime.utcfromtimestamp(
                        float(recv_ts)
                    ).isoformat() + "Z",
                    "_recv_epoch": float(recv_ts),
                    "_telegram_lag_ms": 0,
                    "_market_on_arrival": None,
                }
                try:
                    _mgmt_sent_dt = (
                        getattr(msg, "edit_date", None)
                        or getattr(msg, "date", None)
                    )
                    if _mgmt_sent_dt:
                        _mgmt_sent_aware = (
                            _mgmt_sent_dt.replace(tzinfo=timezone.utc)
                            if _mgmt_sent_dt.tzinfo is None
                            else _mgmt_sent_dt
                        )
                        _mgmt_sent_ts = _mgmt_sent_aware.timestamp()
                        _mgmt_audit_meta["_sent_utc"] = (
                            _mgmt_sent_aware.isoformat()
                        )
                        _mgmt_audit_meta["_telegram_lag_ms"] = max(
                            0, int((float(recv_ts) - _mgmt_sent_ts) * 1000)
                        )
                    else:
                        _mgmt_audit_meta["_sent_utc"] = "?"
                    _mgmt_tick = mt5.symbol_info_tick(gold_sym)
                    if _mgmt_tick and _mgmt_action in ("BUY", "SELL"):
                        _mgmt_arrival = (
                            _mgmt_tick.ask
                            if _mgmt_action == "BUY"
                            else _mgmt_tick.bid
                        )
                        _mgmt_audit_meta["_market_on_arrival"] = round(
                            float(_mgmt_arrival), 5
                        )
                except Exception as _mgmt_meta_exc:
                    log.debug(f"context management metadata: {_mgmt_meta_exc}")

                if _shadow_management_requires_cancel(_cmd):
                    _shadow_cancel_channel(
                        ch_id,
                        f"MANAGEMENT_{str(_cmd.get('type') or '').upper()}",
                    )
                _mgmt_exec_started = _pt.time()
                _mgmt_result = await asyncio.to_thread(
                    execute_management_cmd,
                    _cmd,
                    ch_id,
                    _contextual.get("target_ticket"),
                    _mgmt_audit_meta,
                )
                _mgmt_exec_ms = int(
                    (_pt.time() - _mgmt_exec_started) * 1000
                )
                if (
                    isinstance(_mgmt_result, dict)
                    and int(_mgmt_result.get("entries_attempted") or 0) > 0
                ):
                    _mgmt_attempted = int(
                        _mgmt_result.get("entries_attempted") or 0
                    )
                    _mgmt_succeeded = int(
                        _mgmt_result.get("entries_succeeded") or 0
                    )
                    _mgmt_total_ms = max(
                        0, int((_pt.time() - float(recv_ts)) * 1000)
                    )
                    _ctx.record_latency(_mgmt_total_ms)
                    if _mgmt_succeeded > 0:
                        _ctx.signals_exec += 1
                        _metrics.signals_exec += 1
                        get_metrics(BOT_TAG).record_execution()
                        get_metrics(BOT_TAG).record_order_latency(
                            _mgmt_exec_ms
                        )
                    if _prom:
                        _prom["signals_exec"].labels(
                            bot=BOT_TAG,
                            result="ok" if _mgmt_succeeded > 0 else "fail",
                        ).inc()
                        _prom["exec_lat"].labels(bot=BOT_TAG).observe(
                            _mgmt_exec_ms
                        )
                    log.info(
                        f"⚡ EXECUTION_AUDIT | Channel:{ch_name} | ID:{ch_id} | "
                        f"MsgID:{_msg_id} | "
                        f"Telegram→Receive:"
                        f"{_mgmt_audit_meta.get('_telegram_lag_ms', 0)}ms | "
                        f"Receive→MT5:{_mgmt_total_ms}ms | "
                        f"MT5_Order:{_mgmt_exec_ms}ms | "
                        f"Type:CONTEXT_"
                        f"{str(_mgmt_result.get('entry_command') or 'ENTRY').upper()} | "
                        f"attempted={_mgmt_attempted} "
                        f"succeeded={_mgmt_succeeded} | {_ctx.stats()}"
                    )
                return
            if _contextual.get("kind") == "signals":
                _contextual_sigs = _contextual.get("signals") or []
                log.info(f"🧠 Context signal [{ch_name}] → {_contextual_sigs}")

        # V73: channel-scoped split signal assembly.  Cache action-only intent
        # before trend filtering so a blocked first fragment can still be completed
        # safely by a later entry/SL message from the same Telegram channel.
        _split_step = _split_signal_channel_step(text, ch_id, gold_sym, _msg_id)
        if _split_step:
            if _split_step.get("kind") in ("cached", "handled"):
                return
            if _split_step.get("kind") == "signals":
                _contextual_sigs = _split_step.get("signals") or []

        # V75: hardened direction-less re-entry, scoped to configured channels.
        # It uses only a recent explicit MARKET context from the same channel and
        # still passes queue age, trend, daily loss, performance, margin and risk gates.
        if _contextual_sigs is None:
            _reentry_step = _contextual_reentry_step(text, ch_id, gold_sym, _msg_id)
            if _reentry_step:
                if _reentry_step.get("kind") == "handled":
                    return
                if _reentry_step.get("kind") == "signals":
                    _contextual_sigs = _reentry_step.get("signals") or []

        # V69 queue-expiry policy: classify only enough to distinguish urgent
        # management/update intent from a new entry.  Final parsing/execution is
        # still performed by the normal paths below.  Expired entry intent is
        # stopped before conditional/QuickEntry/AI can create an order.
        if _queue_entry_expired:
            _queue_update_candidate = _is_queue_management_or_update_candidate(text)
            if _queue_update_candidate:
                try:
                    _queue_preparsed_mgmt = parse_management_cmd(
                        text, reference_price=_context_reference_price(ch_id, gold_sym))
                except Exception as _queue_mgmt_exc:
                    log.debug(f"queue management preparse: {_queue_mgmt_exc}")
                log.warning(
                    f"🛡️ Queue age exemption [{ch_name}] | wait={queue_wait_ms}ms "
                    "management/update candidate — entry creation remains blocked"
                )
            else:
                log.warning(
                    f"⚠️ Entry signal expired in queue [{ch_name}] "
                    f"({queue_wait_ms}ms > {int(QUEUE_ENTRY_TIMEOUT_SEC*1000)}ms) ← skip"
                )
                return

        # ── صفقات معلقة من جمل شرطية ─────────────────────────────────────
        # تحقق من الـ spam أولاً قبل الـ conditional parser
        _spam_words = ['deep pullback','waterfall','monitor','make ur decision',
                       'close half','still hold','good luck','pls monitor',
                       'مش طبيعي','مصمم معا','رح يندم','لهدفنا',
                       # نتائج — مش إشارات
                       'خرجنا من الشراء','خرجنا من البيع','خرجنا ستوب',
                       'طلعنا من','رسيما طلعنا','خرجنا يشباب',
                       # spam lotsize
                       'باعلى لوت عندك','بلوت عالي','باعلي لوت',
                       'دخول الصفقة 7 مرات','دخول الصفقة 8 مرات',
                       'مرات باعلى لوت','مرات بلوت',
                       # قناة السكالب الخاصة
                       'قناة السكالب','للدخول الى قناة السكالب',
                       ]
        _is_spam_cond = any(w in text.lower() for w in _spam_words)
        _cond_keywords = (not _is_spam_cond) and re.search(
            r'(^|\s)(لو|إذا|اذا|متى|عندما|عند\s|لما\s|في حال|if\b|when\b|wait for|انتظر|انتظري)',
            text, re.IGNORECASE | re.MULTILINE)
        if _cond_keywords and not _contextual_sigs and not _queue_entry_expired:
            _tick = mt5.symbol_info_tick(gold_sym)
            _cur_price = (_tick.bid + _tick.ask) / 2 if _tick else 0
            # fallback لو MT5 ما رجعش سعر
            if not _cur_price:
                _si = mt5.symbol_info(gold_sym)
                _cur_price = _si.bid if _si else 4550.0
            _cond = parse_conditional_order(text, _cur_price) if _cur_price else None
            if _cond:
                _cond_sl = _cond.get("sl")
                # ── LIMIT Channels: قنوات متخصصة في LIMIT orders ────────────
                _LIMIT_CHANNELS = {
                    # Channel 18 اتشال من هنا — بيتعالج قبل الـ parse
                }
                _is_limit_ch = event.chat_id in _LIMIT_CHANNELS
                if _is_limit_ch:
                    # BUY LIMIT: السعر لازم أعلى من الـ limit (مش كسر تحته)
                    if _cond["action"] == "BUY" and _cur_price and _cur_price < _cond["price"]:
                        log.info(f"⏭️ Channel 18 BUY LIMIT @ {_cond['price']} — السعر كسر تحته ({_cur_price:.2f}) ← تجاهل")
                        return
                    if _cond["action"] == "SELL" and _cur_price and _cur_price > _cond["price"]:
                        log.info(f"⏭️ Channel 18 SELL LIMIT @ {_cond['price']} — السعر كسر فوقه ({_cur_price:.2f}) ← تجاهل")
                        return
                    # لو مفيش SL → نحسبه تلقائياً 15pt
                    if not _cond_sl:
                        _cond_sl = round(
                            _cond["price"] - 1.5 if _cond["action"] == "BUY"
                            else _cond["price"] + 1.5, 2)
                else:
                    # قنوات عادية: لو مفيش SL → auto SL من MAX_TRADE_LOSS
                    if not _cond_sl:
                        # نحسب auto SL بعد ما نعرف الـ entry
                        _cond_sl = None  # هيتحسب بعدين من _auto_sl_distance()
                    # لو price = current_price تقريباً → مش conditional حقيقي
                    if _cur_price and abs(_cond["price"] - _cur_price) < 0.5:
                        log.debug(f"⏭️ Conditional price = current — تجاهل")
                        return
                    # لو price بعيد جداً (> 150$) → مش هيتنفذ → تجاهل
                    if _cur_price and abs(_cond["price"] - _cur_price) > 150.0:
                        log.info(f"⏭️ Conditional بعيد جداً ({abs(_cond['price']-_cur_price):.0f}$) ← تجاهل")
                        return
                _sym_info = mt5.symbol_info(gold_sym)
                _digits   = _sym_info.digits if _sym_info else 2
                _pt       = (_sym_info.point if _sym_info else 0.01)
                if _pt > 0.05: _pt = 0.01
                _price    = round(_cond["price"], _digits)
                _lot      = LOT_SIZE
                _cond_m1 = _audit_trend(
                    gold_sym, mt5.TIMEFRAME_M1
                )
                _cond_m5 = _audit_trend(
                    gold_sym, mt5.TIMEFRAME_M5
                )
                _cond_trend = _trend_observation(
                    _cond["action"], _cond_m1, _cond_m5
                )
                _cond_group_cap = (
                    _max_loss_for_channel(event.chat_id)
                    * float(_cond_trend["risk_factor"])
                )
                # لو مفيش SL → نحسبه من سقف مخاطرة الأمر المستقل.
                if not _cond_sl:
                    # V85.14: سعر الـpending القابل للتنفيذ قد يختلف عن trigger
                    # الخام بمقدار flex=0.40. كان SL يُبنى من raw trigger، فيصبح
                    # تعزيز SELL 4077 فعلياً 4076.60 / SL 4084 = $7.40 ويُرفض.
                    # المرجع الوحيد للمخاطرة هنا هو سعر الأمر الفعلي (_price).
                    _raw_price = float(_cond.get("raw_price", _price))
                    _min_sl_dist = get_sl_distance(gold_sym)   # fallback
                    _tv = float(
                        getattr(_sym_info, "trade_tick_value", 0) or 0
                    )
                    _ts = float(
                        getattr(_sym_info, "trade_tick_size", 0) or 0
                    )
                    _risk_candidate = _risk_capped_sl_candidate(
                        _cond["action"], _price, _digits, _cond_group_cap,
                        _lot, _tv, _ts,
                    )
                    if _risk_candidate:
                        _min_sl_dist = float(_risk_candidate["distance"])
                        _cond_sl = float(_risk_candidate["sl"])
                        _planned_risk = float(_risk_candidate["risk"])
                    else:
                        _cond_sl = round(
                            _price - _min_sl_dist
                            if _cond["action"] == "BUY"
                            else _price + _min_sl_dist,
                            _digits,
                        )
                        _planned_risk = None
                    _planned_label = (
                        f"${_planned_risk:.2f}"
                        if _planned_risk is not None
                        else "broker-check"
                    )
                    log.info(
                        f"⚙️ Conditional auto SL = {_cond_sl} "
                        f"dist={_min_sl_dist:.2f} "
                        f"(risk_cap=${_cond_group_cap:.2f}) "
                        f"order_price={_price} raw_trigger={_raw_price} "
                        f"planned={_planned_label}"
                    )
                _sl       = round(float(_cond_sl), _digits)
                _sl_dist  = abs(_sl - _price)
                if not _is_limit_ch and _sl_dist < 2 * _pt:
                    log.debug(f"⏭️ Conditional SL قريب جداً — تجاهل")
                    return
                # ── تحقق ديناميكي من سعر الذهب ───────────────────────────
                # V59 كان مثبت 4000–5500؛ أول ما الذهب نزل تحت 4000 رفض 3984.4
                # رغم أنه قريب جداً من السوق. نقبل السعر القريب من السعر الحي.
                _price_valid = (1000.0 <= _price <= 10000.0)
                if _cur_price:
                    _price_valid = _price_valid and (0.75 * _cur_price <= _price <= 1.25 * _cur_price)
                if not _price_valid:
                    log.info(f"⏭️ Conditional price {_price} غير منطقي مقابل السوق {_cur_price:.2f} ← تجاهل")
                    return
                # ── dedup: مش نعمل أكثر من pending واحد لنفس القناة في 60 ثانية
                import time as _cond_tm
                _cond_key = (event.chat_id, _cond["action"], round(_price, 0))
                _now_cond = _cond_tm.time()
                if _cond_key in _recent_signals and _now_cond - _recent_signals[_cond_key] < 60:
                    log.info(f"⏭️ Conditional duplicate ({_cond['action']} @ {_price}) ← تجاهل")
                    return
                _recent_signals[_cond_key] = _now_cond
                # ── Daily Loss Check قبل الـ pending order ──────────────────
                _bypass_cond = event.chat_id in BYPASS_DAILY_LOSS
                if not _bypass_cond and not check_daily_loss():
                    log.warning(f"⏭️ Daily loss limit — لا pending orders جديدة")
                    return
                # ── تأكيد AI hybrid قبل أي أمر شرطي (الأصح والأرخص) ───────────
                # الـ regex فلتر مجاناً؛ هنا بس — على المرشّح النادر — نسأل المزود المختار
                # هل دي إشارة حقيقية؟ (يمنع الأوامر الوهمية من الرغوة/الصور المشوّشة)
                try:
                    _loop_c = asyncio.get_running_loop()
                    _claude_ok = await asyncio.wait_for(
                        _loop_c.run_in_executor(None, hybrid_ai_parse_signal, text, gold_sym, str(ch_name),
                                                     _ai_context_snapshot(event.chat_id, gold_sym)),
                        timeout=16.0)  # FIX: يغطي محاولتين (8s+6s)
                except Exception:
                    _claude_ok = None
                if not _claude_ok or not _claude_ok.get("action"):
                    log.info(f"⏭️ Conditional رفضه AI parser (مش إشارة) — {_cond['action']} @ {_price} ← تجاهل")
                    return
                if _claude_ok.get("action") != _cond["action"]:
                    log.info(f"⏭️ Conditional: AI parser شاف {_claude_ok['action']} مش {_cond['action']} ← تجاهل")
                    return
                log.info(f"✅ Conditional أكّده AI parser — {_cond['action']} @ {_price}")
                _cond_sig = {
                    "symbol": gold_sym, "action": _cond["action"],
                    "order_type": (
                        "STOP"
                        if _pending_kind_for_trigger(
                            _cond["action"],
                            _cond.get("raw_price", _price),
                            _cur_price,
                        ) == "STOP"
                        else "LIMIT"
                    ),
                    "entry": float(_price),
                    "sl": float(_sl), "tp1": _cond.get("tp1"),
                    "tp2": _cond.get("tp2"), "tp3": _cond.get("tp3"),
                    "tp4": _cond.get("tp4"),
                    "_msg_id": getattr(getattr(event, "message", None), "id", None),
                    "_sent_utc": getattr(getattr(event, "message", None), "date", None).isoformat()
                        if getattr(getattr(event, "message", None), "date", None) else None,
                    "_received_utc": datetime.utcfromtimestamp(
                        float(getattr(event, "_recv_ts", _time_module.time()))
                    ).isoformat() + "Z",
                    "_recv_epoch": float(
                        getattr(event, "_recv_ts", _time_module.time())
                    ),
                    "_telegram_lag_ms": 0,
                    "_market_on_arrival": float(_cur_price or 0) or None,
                }
                _annotate_trend_observation(
                    _cond_sig, _cond_m1, _cond_m5
                )
                _cond_group_id = _signal_group_id(
                    event.chat_id, _msg_id, text[:500]
                )
                _stamp_signal_group_budget(
                    [_cond_sig], event.chat_id, _cond_group_id
                )
                _ledger_event(
                    "actionable_signal",
                    chat_id=event.chat_id,
                    channel_name=ch_name,
                    message_id=_msg_id,
                    signal_group_id=_cond_group_id,
                    sig=_cond_sig,
                    risk_budget=_max_loss_for_channel(event.chat_id),
                    details={"path": "conditional_pending", "parsed_legs": 1},
                )
                _ledger_event(
                    "trend_observed",
                    chat_id=event.chat_id,
                    channel_name=ch_name,
                    message_id=_msg_id,
                    signal_group_id=_cond_group_id,
                    reason_category="trend_alignment",
                    reason=_cond_trend["alignment"],
                    sig=_cond_sig,
                    risk_budget=_cond_group_cap,
                    details={
                        "m1": _cond_m1,
                        "m5": _cond_m5,
                        "signal_side": _cond["action"],
                        "risk_factor": _cond_trend["risk_factor"],
                        "path": "conditional_pending",
                    },
                )
                _cond_log = (
                    log.warning
                    if _cond_trend["alignment"] == "opposed"
                    else log.info
                )
                _cond_log(
                    f"🧭 CHANNEL_PRIORITY conditional [{ch_name}] | "
                    f"{_cond['action']} M1={_cond_m1} M5={_cond_m5} "
                    f"alignment={_cond_trend['alignment'].upper()} "
                    f"signal_side=KEPT risk_cap=${_cond_group_cap:.2f}"
                )
                if event.chat_id in SHADOW_CHANNELS:
                    log.info(
                        f"👤 SHADOW conditional [{ch_name}] | "
                        f"{_cond['action']} @{_price} — no MT5 order"
                    )
                    _ledger_event(
                        "shadow_candidate",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category="shadow_policy",
                        reason="channel_in_shadow_mode",
                        sig=_cond_sig,
                    )
                    return
                _cond_pause_rem = _channel_loss_pause_remaining(event.chat_id)
                if _cond_pause_rem > 0:
                    log.warning(
                        f"⏸️ Conditional channel paused after "
                        f"{CHANNEL_LOSS_STREAK_LIMIT} losses [{ch_name}] | "
                        f"{int(_cond_pause_rem // 60)}m remaining"
                    )
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category="channel_pause",
                        reason="four_loss_pause",
                        sig=_cond_sig,
                    )
                    return
                _cond_ready = await asyncio.to_thread(
                    _mt5_trade_readiness_snapshot
                )
                if not _cond_ready.get("ready"):
                    _cond_reason = str(
                        _cond_ready.get("reason") or "mt5_not_trade_ready"
                    )
                    log.warning(
                        f"⛔ Conditional blocked: MT5 not trade-ready "
                        f"[{ch_name}] reason={_cond_reason}"
                    )
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category="mt5_trade_ready",
                        reason=_cond_reason,
                        sig=_cond_sig,
                    )
                    return
                (
                    _cond_channel_block,
                    _cond_channel_reason,
                    _cond_channel_data,
                ) = _channel_exposure_verdict(event.chat_id)
                if _cond_channel_block:
                    log.warning(
                        f"⛔ Conditional channel exposure blocked [{ch_name}] | "
                        f"open={_cond_channel_data.get('count')}/"
                        f"{_cond_channel_data.get('max_open')} "
                        f"reason={_cond_channel_reason}"
                    )
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category="channel_exposure",
                        reason=_cond_channel_reason,
                        sig=_cond_sig,
                        details=_cond_channel_data,
                    )
                    return
                _cond_cluster_block, _cond_cluster_reason, _cond_cluster_data = (
                    _source_cluster_exposure(event.chat_id)
                )
                if _cond_cluster_block:
                    log.warning(
                        f"🕸️ Conditional source-cluster blocked [{ch_name}] | "
                        f"{_cond_cluster_reason} {_cond_cluster_data}"
                    )
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category="source_cluster_exposure",
                        reason=_cond_cluster_reason,
                        sig=_cond_sig,
                        details=_cond_cluster_data,
                    )
                    return
                _cond_guard_ok, _cond_guard_reason = await asyncio.to_thread(
                    _channel_performance_gate, event.chat_id, str(ch_name)
                )
                if not _cond_guard_ok:
                    log.warning(
                        f"⛔ Conditional performance guard [{ch_name}] | "
                        f"{_cond_guard_reason}"
                    )
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category="performance_guard",
                        reason=_cond_guard_reason,
                        sig=_cond_sig,
                    )
                    return
                _cond_trade_mode = getattr(_sym_info, "trade_mode", None)
                _cond_trade_full = getattr(
                    mt5, "SYMBOL_TRADE_MODE_FULL", 4
                )
                if (
                    _sym_info is None
                    or (
                        _cond_trade_mode is not None
                        and _cond_trade_mode != _cond_trade_full
                    )
                ):
                    log.warning(
                        f"⛔ Conditional symbol not open for trading "
                        f"[{ch_name}] | mode={_cond_trade_mode}"
                    )
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category="market_state",
                        reason=f"trade_mode={_cond_trade_mode}",
                        sig=_cond_sig,
                    )
                    return
                try:
                    _cond_profit_type = (
                        mt5.ORDER_TYPE_BUY
                        if _cond["action"] == "BUY"
                        else mt5.ORDER_TYPE_SELL
                    )
                    _cond_risk = mt5.order_calc_profit(
                        _cond_profit_type, gold_sym, _lot, _price, _sl
                    )
                    _cond_risk = (
                        abs(float(_cond_risk))
                        if _cond_risk is not None else None
                    )
                    if _cond_risk is None and _sym_info:
                        _cond_tv = float(_sym_info.trade_tick_value or 0)
                        _cond_ts = float(
                            _sym_info.trade_tick_size or _sym_info.point or 0
                        )
                        if _cond_tv > 0 and _cond_ts > 0:
                            _cond_risk = (
                                abs(float(_price) - float(_sl))
                                / _cond_ts * _cond_tv * _lot
                            )
                except Exception:
                    _cond_risk = None
                if _cond_risk is None:
                    log.warning(
                        f"⛔ Conditional per-order risk unavailable [{ch_name}]"
                    )
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category="risk_budget",
                        reason="conditional_risk_unavailable",
                        sig=_cond_sig,
                    )
                    return
                _cond_risk_ok, _cond_risk_reservation, _cond_remaining = (
                    _reserve_signal_group_risk(
                        _cond_sig, event.chat_id, _cond_risk
                    )
                )
                if not _cond_risk_ok:
                    log.warning(
                        f"⛔ Conditional per-order risk blocked [{ch_name}] | "
                        f"risk=${_cond_risk:.2f} "
                        f"ceiling=${_max_loss_for_channel(event.chat_id):.2f}"
                    )
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category="risk_budget",
                        reason=(
                            f"conditional={_cond_risk:.2f}>"
                            f"remaining={_cond_remaining:.2f}"
                        ),
                        sig=_cond_sig,
                    )
                    return
                _cond_sig["_executed_risk_usd"] = round(
                    float(_cond_risk), 4
                )
                _req = {
                    "action":      mt5.TRADE_ACTION_PENDING,
                    "symbol":      gold_sym,
                    "volume":      _lot,
                    "type":        _cond["order_type"],
                    "price":       _price,
                    "sl":          _sl,
                    "tp":          0.0,
                    "deviation":   30,
                    # FIX (تدقيق 20/7): كان % 100000 بدون قاعدة 20240000 →
                    # الصفقة المتفعّلة تطلع خارج نطاق BOT_MAGIC ولو البروكر مسح
                    # الـ comment تبقى غير مرئية للـ Trailing/Active Stop/حد الخسارة
                    "magic":       get_channel_magic(event.chat_id),
                    "comment":     build_channel_comment(event.chat_id),
                    "type_time":   mt5.ORDER_TIME_GTC,
                    "type_filling": mt5.ORDER_FILLING_RETURN,
                }
                _cond_margin_ok, _cond_margin_need, _cond_margin_free = (
                    _margin_preflight(
                        gold_sym,
                        _cond["order_type"],
                        _lot,
                        _price,
                    )
                )
                if not _cond_margin_ok:
                    log.warning(
                        f"⛔ Conditional margin preflight blocked [{ch_name}] | "
                        f"required={_cond_margin_need} free={_cond_margin_free}"
                    )
                    _release_signal_group_risk(_cond_risk_reservation)
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category="margin",
                        reason="margin_preflight",
                        sig=_cond_sig,
                    )
                    return
                # Central quota applies here too. This path sends directly rather
                # than through place(), so it must reserve/release explicitly.
                if not _reserve_daily_trade_slot():
                    _used_cond, _limit_cond = _daily_trade_quota_status()
                    log.warning(
                        f"⛔ Daily entry quota reached [{BOT_TAG}] | "
                        f"{_used_cond}/{_limit_cond} — conditional order blocked"
                    )
                    _release_signal_group_risk(_cond_risk_reservation)
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category="daily_entry_quota",
                        reason=f"{_used_cond}/{_limit_cond}",
                        sig=_cond_sig,
                    )
                    return
                _cond_quota_reserved = True
                _r = None
                _cond_send_guard_reason = None
                _cond_send_guard_category = None
                try:
                    def _send_conditional_pending():
                        nonlocal _cond_send_guard_reason
                        nonlocal _cond_send_guard_category
                        with _source_cluster_admission_lock:
                            if (
                                event.chat_id not in BYPASS_DAILY_LOSS
                                and not check_daily_loss()
                            ):
                                _cond_send_guard_category = "daily_loss"
                                _cond_send_guard_reason = "daily_loss_limit"
                                return None
                            if _channel_loss_pause_remaining(event.chat_id) > 0:
                                _cond_send_guard_category = "channel_pause"
                                _cond_send_guard_reason = "four_loss_pause"
                                return None
                            ready_snapshot = _mt5_trade_readiness_snapshot()
                            if not ready_snapshot.get("ready"):
                                _cond_send_guard_category = "mt5_trade_ready"
                                _cond_send_guard_reason = str(
                                    ready_snapshot.get("reason")
                                    or "mt5_not_trade_ready"
                                )
                                return None
                            (
                                channel_blocked,
                                channel_reason,
                                _channel_details,
                            ) = _channel_exposure_verdict(event.chat_id)
                            if channel_blocked:
                                _cond_send_guard_category = (
                                    "channel_exposure"
                                )
                                _cond_send_guard_reason = channel_reason
                                return None
                            blocked, reason, _details = (
                                _source_cluster_exposure(event.chat_id)
                            )
                            if blocked:
                                _cond_send_guard_category = (
                                    "source_cluster_exposure"
                                )
                                _cond_send_guard_reason = reason
                                return None
                            result = None
                            request = dict(_req)
                            for fill_mode in (
                                    mt5.ORDER_FILLING_RETURN,
                                    mt5.ORDER_FILLING_IOC,
                                    mt5.ORDER_FILLING_FOK):
                                request["type_filling"] = fill_mode
                                result = _mt5_order_send(request)
                                if result and result.retcode in (
                                        mt5.TRADE_RETCODE_DONE,
                                        getattr(mt5, "TRADE_RETCODE_PLACED", 10008)):
                                    break
                                if result and result.retcode != 10030:
                                    break
                            return result
                    _r = await asyncio.to_thread(_send_conditional_pending)
                except Exception as _cond_send_exc:
                    log.error(f"❌ Conditional order_send exception: {_cond_send_exc}", exc_info=True)
                    _r = None
                if _r and _r.retcode in (
                        mt5.TRADE_RETCODE_DONE,
                        getattr(mt5, "TRADE_RETCODE_PLACED", 10008)):
                    _cond_quota_reserved = False  # successful order keeps the slot
                    _cond_ticket = int(getattr(_r, "order", 0) or getattr(_r, "deal", 0) or 0)
                    if _cond_ticket:
                        # Keep trigger metadata even while TP ladder is disabled;
                        # it is also used to migrate the audit row if the broker
                        # assigns a different position ticket on activation.
                        _pending_limit_tps[_cond_ticket] = {
                            "chat_id": int(event.chat_id), "symbol": gold_sym,
                            "action": _cond["action"], "entry": float(_price),
                            "sl": float(_sl),
                            "tps": [float(t) for t in [
                                _cond.get("tp1"), _cond.get("tp2"),
                                _cond.get("tp3"), _cond.get("tp4")
                            ] if t is not None],
                            "ts": _time_module.time(), "entry_type": "PENDING_CONDITIONAL",
                        }
                        try:
                            from channel_guard import register_trade_audit
                            register_trade_audit(
                                _cond_ticket, int(event.chat_id), str(ch_name), gold_sym,
                                _cond["action"], float(_price), "PENDING_CONDITIONAL",
                                _cond_sig, logger=log,
                            )
                        except Exception as _cond_audit_exc:
                            log.debug(f"conditional audit register: {_cond_audit_exc}")
                    _ledger_event(
                        "order_placed",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        sig=_cond_sig,
                        risk_budget=_cond_risk,
                        ticket=_cond_ticket or None,
                        receive_to_mt5_ms=max(
                            0, int(
                                (_time_module.time() - float(recv_ts)) * 1000
                            )
                        ),
                        details={"entry_type": "PENDING_CONDITIONAL"},
                    )
                    log.info(f"⏳ Pending {_cond['action']} {gold_sym} @ {_price} (conditional) — SL:{_sl}")
                    # ── Channel 18: ينفذ MARKET أيضاً لو في سعر market ──────
                    if _is_limit_ch:
                        _mkt_m = re.search(
                            r'(?:GOLD|XAU)\s+(?:BUY|SELL)\s+(\d{4,5}\.?\d*)',
                            text, re.IGNORECASE)
                        if _mkt_m:
                            _mkt_price = float(_mkt_m.group(1))
                            _mkt_action = _cond["action"]
                            _mkt_sig = {
                                "symbol": gold_sym, "action": _mkt_action,
                                "order_type": "MARKET", "entry": None,
                                "sl": _sl, "tp1": _cond.get("tp1"),
                                "tp2": _cond.get("tp2"), "tp3": _cond.get("tp3"),
                                "tp4": None,
                                "ch_comment": build_channel_comment(event.chat_id),
                            }
                            _mkt_result = await asyncio.to_thread(place, _mkt_sig, event.chat_id)
                            if _mkt_result:
                                log.info(f"✅ Channel 18: MARKET {_mkt_action} أيضاً (إضافة للـ LIMIT)")
                else:
                    if _cond_quota_reserved:
                        _release_daily_trade_slot()
                        _cond_quota_reserved = False
                    _release_signal_group_risk(_cond_risk_reservation)
                    log.warning(f"⚠️ Conditional order failed: {_r.retcode if _r else mt5.last_error()}")
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=_cond_group_id,
                        reason_category=(
                            _cond_send_guard_category or "broker"
                        ),
                        reason=(
                            _cond_send_guard_reason
                            or f"conditional_retcode="
                            f"{getattr(_r, 'retcode', None)}"
                        ),
                        sig=_cond_sig,
                    )
                return

        # ── V52: Arabic split continuation after Quick Entry ────────────────
        # Channels such as Cascade Channel send one idea as four messages:
        #   "شراء الذهب الان" -> "4028" -> "استوب 4020" -> "هدف 4075"
        # The first message is executed immediately.  The following messages
        # must update the same ticket, never create a second position.
        _qe_split = _quick_entry.get(event.chat_id)
        if _qe_split:
            _qe_now = _time_module.time()
            _qe_age = _qe_now - float(_qe_split.get("time", _qe_now))
            if _qe_age <= TP_ATTACH_WINDOW_SEC:
                _split_text = text.strip()
                _entry_only_m = re.fullmatch(r"[\s@]*(\d{3,5}(?:\.\d+)?)[\s]*", _split_text)
                _sl_only_m = re.search(
                    r"(?:^|\s)(?:SL|S\.?L\.?|STOP(?:\s*LOSS)?|استوب|الاستوب|ستوب|وقف(?:\s*الخسارة)?)"
                    r"[\s:=\-–—]*([0-9]{3,5}(?:\.[0-9]+)?)",
                    _split_text, re.IGNORECASE)
                _tp_only_vals = find_tps(_split_text)
                _has_split_tp = any(_tp_only_vals.get(k) for k in ("tp1", "tp2", "tp3", "tp4"))
                _looks_split_tp = bool(re.search(
                    r"(?:^|\s)(?:TP\s*\d*|Take\s*Profit|الهدف|هدف)\b",
                    _split_text, re.IGNORECASE))

                if _entry_only_m:
                    _qe_entry = float(_entry_only_m.group(1))
                    _qe_split["entry"] = _qe_entry
                    _qe_split["time"] = _qe_now  # extend window while details arrive
                    async with _partial_signals_lock:
                        _ps = _partial_signals.get(event.chat_id)
                        if _ps:
                            _ps["sig"]["entry"] = _qe_entry
                            _ps["ts"] = _qe_now
                    log.info(f"🧩 Split continuation [{ch_name}] QuickEntry #{_qe_split['ticket']} | entry={_qe_entry}")
                    return

                if _sl_only_m or (_has_split_tp and _looks_split_tp):
                    _qe_split["time"] = _qe_now  # extend window while details arrive
                    _qe_pos = mt5.positions_get(ticket=_qe_split["ticket"]) or []
                    _split_sl = float(_sl_only_m.group(1)) if _sl_only_m else None
                    _split_sig = {
                        "symbol": _qe_split.get("sym", gold_sym),
                        "action": _qe_split.get("action"),
                        "order_type": "MARKET",
                        "entry": _qe_split.get("entry"),
                        "sl": _split_sl,
                        "tp1": _tp_only_vals.get("tp1") if _has_split_tp else None,
                        "tp2": _tp_only_vals.get("tp2") if _has_split_tp else None,
                        "tp3": _tp_only_vals.get("tp3") if _has_split_tp else None,
                        "tp4": _tp_only_vals.get("tp4") if _has_split_tp else None,
                    }
                    if _split_sl is not None:
                        _qe_split["sl"] = _split_sl
                    if _has_split_tp:
                        _qe_split["tps"] = {k: _tp_only_vals.get(k) for k in ("tp1", "tp2", "tp3", "tp4")}

                    # Keep consuming details even if the first trade already closed.
                    # This prevents a later SL/TP fragment from becoming a new trade.
                    if not _qe_pos:
                        if _split_sl is not None:
                            log.info(f"🧩 Split continuation [{ch_name}] QuickEntry #{_qe_split['ticket']} closed | SL={_split_sl} saved — no new trade")
                        if _has_split_tp:
                            log.info(f"🧩 Split continuation [{ch_name}] QuickEntry #{_qe_split['ticket']} closed | TP={_tp_only_vals} saved — no new trade")
                        return

                    _split_updated = update_channel_trade(_split_sig, event.chat_id)
                    if _split_sl is not None:
                        log.info(
                            f"🧩 Split continuation [{ch_name}] QuickEntry #{_qe_split['ticket']} "
                            f"| SL={_split_sl} | updated={'YES' if _split_updated else 'NO'}")
                    if _has_split_tp:
                        log.info(
                            f"🧩 Split continuation [{ch_name}] QuickEntry #{_qe_split['ticket']} "
                            f"| TP={_tp_only_vals} | updated={'YES' if _split_updated else 'NO'}")
                    return
            else:
                _quick_entry.pop(event.chat_id, None)

        # ── V70 unified labelled update: SL-only or SL+TP in one message ──
        # Route these continuations through update_channel_trade() instead of
        # choosing one management command and silently losing the other field.
        # A live channel-owned position/order is mandatory; without one the
        # message is consumed safely and can never fall through to AI/entry logic.
        _label_ref = _context_reference_price(event.chat_id, gold_sym)
        _labeled_update = _parse_labeled_channel_update(text, reference_price=_label_ref)
        if _labeled_update:
            _reply_tickets = None
            if _reply_to and _reply_to in _signal_registry:
                _reply_reg = _signal_registry[_reply_to]
                _reply_tickets = _reply_reg.get("tickets") or _reply_reg.get("ticket")
            _label_target, _label_target_reason, _label_target_age = _select_labeled_update_target(
                event.chat_id, reply_tickets=_reply_tickets
            )
            if _label_target is None:
                _age_text = (f" age={_label_target_age:.0f}s" if _label_target_age is not None else "")
                log.info(
                    f"⏭️ Labeled update ignored [{ch_name}] | kind={_labeled_update.get('_update_kind')} "
                    f"reason={_label_target_reason}{_age_text} — explicit move/close command required"
                )
                return
            _labeled_update["action"] = _mt5_obj_action(_label_target)
            _sl_candidates = list(
                _labeled_update.get("_sl_candidates") or []
            )
            if len(_sl_candidates) > 1:
                # A zone like 4030/31 means the tighter protective edge:
                # BUY uses the higher stop, SELL uses the lower stop.
                _labeled_update["sl"] = (
                    max(_sl_candidates)
                    if _labeled_update["action"] == "BUY"
                    else min(_sl_candidates)
                )
                log.info(
                    f"🛡️ SL zone {_sl_candidates} → "
                    f"{_labeled_update['sl']} "
                    f"for {_labeled_update['action']}"
                )
            try:
                _target_entry = float(getattr(_label_target, "price_open", 0) or 0)
                if _target_entry > 0:
                    _labeled_update["entry"] = _target_entry
            except Exception:
                pass
            _tp_meta = _record_channel_tp_metadata(_labeled_update, event.chat_id)
            _updated = update_channel_trade(_labeled_update, event.chat_id)
            _tp_values = [
                _labeled_update.get(k) for k in ("tp1", "tp2", "tp3", "tp4")
                if _labeled_update.get(k)
            ]
            log.info(
                f"{'✅' if (_updated or _tp_meta) else '⚠️'} Unified channel update [{ch_name}] | "
                f"target=#{getattr(_label_target, 'ticket', '?')} source={_label_target_reason} | "
                f"SL={_labeled_update.get('sl')} applied={'YES' if _updated else 'NO'} | "
                f"TPs={_tp_values or 'none'} recorded={'YES' if _tp_meta else 'NO'} | "
                f"broker_tp={'enabled' if USE_CHANNEL_TP_LADDER else 'disabled'}"
            )
            return

        # V71 consistency guard: a compact SL-labelled message that looked like
        # a shorthand update but failed the strict unified parser must be
        # consumed here.  It cannot fall through to legacy management, AI,
        # conditional or entry parsing.
        if _is_ambiguous_labeled_sl_update(text):
            log.info(
                f"⏭️ Labeled update rejected [{ch_name}] | reason=strict_parse_failed "
                "— consumed fail-closed; use an explicit 'move SL' command for older trades"
            )
            return

        cmd = (_queue_preparsed_mgmt if _queue_preparsed_mgmt is not None else
               parse_management_cmd(text, reference_price=_context_reference_price(event.chat_id, gold_sym)))
        if cmd:
            _mgmt_key = (event.chat_id, cmd.get("type"), str(cmd.get("price","")), str(cmd.get("action","")))
            _now2 = _time_module.time()
            if _mgmt_key in _recent_signals and _now2 - _recent_signals[_mgmt_key] < 60:
                return
            _recent_signals[_mgmt_key] = _now2
            # ── Targeted Management عبر reply_to ─────────────────────────
            # لو الرسالة رد على إشارة محددة → طبّق على صفقتها بس
            _target_ticket = None
            if _reply_to and _reply_to in _signal_registry:
                _reg = _signal_registry[_reply_to]
                _target_ticket = _reg.get("tickets") or _reg.get("ticket")
                log.info(f"🎯 Mgmt [{cmd.get('type')}] → ticket(s) {_target_ticket} (reply_to #{_reply_to})")
            if _shadow_management_requires_cancel(cmd):
                _shadow_cancel_channel(
                    event.chat_id,
                    f"MANAGEMENT_{str(cmd.get('type') or '').upper()}",
                )
            await asyncio.to_thread(
                execute_management_cmd,
                cmd,
                event.chat_id,
                _target_ticket,
            )
            return

        # An expired message was allowed this far only because it looked like a
        # management/update continuation.  If neither the contextual/split nor
        # deterministic management path consumed it, fail closed: never let it
        # fall through to conditional, Quick Entry, deterministic trade parsing
        # or paid AI and accidentally create a stale order.
        if _queue_entry_expired:
            log.warning(
                f"⏭️ Expired queue item [{ch_name}] was not actionable management/update "
                f"after validation (wait={queue_wait_ms}ms) — no entry created"
            )
            return
        # ── فلتر النتائج قبل parse() لمنع "GOLD SELL HIT TP" تتنفذ كـ SELL ──
        if is_result_message(text):
            if _looks_like_explicit_trade_signal(text):
                log.warning(
                    f"⏭️ Explicit-looking message classified as result [{ch_name}] "
                    "— no order created; inspect result guard if this was a live setup"
                )
            else:
                log.debug(f"📢 [{ch_name}] نتيجة/إعلان → تجاهل قبل parse")
            return
        # ── فلتر الرسائل التسويقية التي تحتوي على "بيع" في سياق غير تجاري ──
        # "لا نبيع الأوهام" / "نكسب معاً لا لنبيع" → مش إشارة
        _promo_anti_sell = [
            'لا نبيع', 'لنبيع ال', 'نحن لا نبيع', 'نبيع الأوهام',
            'لنكسب معاً', 'نكسب معاً بوضوح', 'المصداقية هي رأس مالك',
            'رأس مالك الحقيقي', 'بصفقات خيالية',
        ]
        if any(p in text for p in _promo_anti_sell):
            log.info(f"⏭️ إعلان/ترويج — رسالة تسويقية تحتوي كلمات تداول مضللة ← تجاهل")
            return
        # ── quick_filter: فلتر سريع قبل parse (يوفر وقت المعالجة) ──────────
        if _contextual_sigs is None and not quick_filter(text):
            log.debug(f"⏭️ quick_filter: [{ch_name}] مش إشارة ← تجاهل")
            return
        sigs = _contextual_sigs if _contextual_sigs is not None else parse_multiple(text, gold_sym)
        _zone_auto_meta = getattr(event, "_zone_auto_meta", None)
        if _zone_auto_meta and sigs:
            for _zone_sig in sigs:
                _zone_sig["_zone_auto_watcher"] = True
                _zone_sig["_zone_auto_meta"] = dict(_zone_auto_meta)

        # ── V44: ربط رسالة هدف منفصلة بالإشارة السابقة من نفس القناة ─────
        # مثال قناة التعزيز:
        #   الرسالة 1: "شراء الذهب من 4009 استوب 4000"
        #   الرسالة 2: "هدف 4070"
        # الرسالة الثانية لا تحتوي BUY/SELL، لذلك نصنع منها update آمن فقط
        # عندما توجد صفقة حديثة مسجلة في _awaiting_tps لنفس channel_id.
        if ATTACH_LATE_CHANNEL_TPS and not sigs:
            _late_ctx = _awaiting_tps.get(event.chat_id)
            _tp_only = find_tps(text)
            _has_late_tp = any(_tp_only.get(k) for k in ("tp1", "tp2", "tp3", "tp4"))
            _looks_tp_only = bool(re.search(r"(?:^|\s)(?:الهدف|هدف|TP|Take\s*Profit)\b", text, re.IGNORECASE))
            if _late_ctx and _has_late_tp and _looks_tp_only:
                import time as _late_time
                if _late_time.time() - _late_ctx.get("ts", 0) <= TP_ATTACH_WINDOW_SEC:
                    sigs = [{
                        "symbol": _late_ctx.get("symbol", gold_sym),
                        "action": _late_ctx.get("action"),
                        "order_type": "MARKET",
                        "entry": _late_ctx.get("entry"),
                        "sl": None,
                        "tp1": _tp_only.get("tp1"),
                        "tp2": _tp_only.get("tp2"),
                        "tp3": _tp_only.get("tp3"),
                        "tp4": _tp_only.get("tp4"),
                        "_late_tp_only": True,
                    }]
                    log.info(f"🔗 TP continuation detected [{ch_name}] → {_tp_only}")
                else:
                    _awaiting_tps.pop(event.chat_id, None)

        # ── تعليق الأهداف المتأخرة (حل ELITE) ────────────────────────────
        # لو فيه صفقة من نفس القناة دخلت بدون أهداف، والإشارة دي بنفس الاتجاه
        # وفيها أهداف → علّقها على الصفقة المفتوحة بدل فتح صفقة جديدة.
        _await = _awaiting_tps.get(event.chat_id) if ATTACH_LATE_CHANNEL_TPS else None
        # Fallback بعد restart: _awaiting_tps بيتمسح، فلو الإشارة دي بنفس اتجاه
        # صفقة مفتوحة من نفس القناة ومالهاش أهداف مسجّلة في _trailing_state →
        # نعتبرها نفس الإشارة (تكرار/تأخير) ونعلّق الأهداف بدل دخول مكرر.
        if ATTACH_LATE_CHANNEL_TPS and not _await and sigs and sigs[0].get("order_type") == "MARKET":
            try:
                _cand0 = sigs[0]
                _ch_tag = build_channel_comment(event.chat_id)
                _dir_t = 0 if _cand0.get("action") == "BUY" else 1
                for _op in (mt5.positions_get(symbol=gold_sym) or []):
                    _same_ch = (getattr(_op, "comment", "") or "").startswith(_ch_tag)
                    _tp_state = _trailing_state.get(_op.ticket, {})
                    _no_tps = not (_tp_state.get("tps") or _tp_state.get("channel_tps_info"))
                    _recent = (_mt5_server_now() - getattr(_op, "time", 0)) < TP_ATTACH_WINDOW_SEC \
                              if getattr(_op, "time", 0) else True
                    if _op.type == _dir_t and _same_ch and _no_tps and _recent:
                        import time as _attach_t
                        _await = {"ticket": _op.ticket, "action": _cand0.get("action"),
                                  "symbol": gold_sym, "entry": _op.price_open,
                                  "ts": _attach_t.time()}
                        log.info(f"🔗 صفقة #{_op.ticket} مفتوحة بدون أهداف من نفس القناة "
                                 f"← هنعلّق الأهداف (بعد restart/تكرار)")
                        break
            except Exception as _fb_e:
                log.debug(f"attach fallback: {_fb_e}")
        if ATTACH_LATE_CHANNEL_TPS and _await and sigs:
            import time as _aw_t
            if _aw_t.time() - _await["ts"] <= TP_ATTACH_WINDOW_SEC:
                _cand = sigs[0]
                _cand_tps = [_cand.get(k) for k in ("tp1","tp2","tp3","tp4") if _cand.get(k)]
                # نفس الاتجاه + الصفقة لسه مفتوحة + فيه أهداف فعلاً
                _still = mt5.positions_get(ticket=_await["ticket"]) or []
                if (_cand.get("action") == _await["action"] and _cand_tps and _still):
                    # Keep the channel's targets as audit metadata even though
                    # production intentionally leaves broker TP disabled and
                    # lets Profit Lock/trailing own the exit.
                    _tp_meta_recorded = _record_channel_tp_metadata(_cand, event.chat_id)
                    register_trailing_tp(_await["ticket"], _cand.get("tp1"),
                                         _cand.get("tp2"), _cand.get("tp3"), _cand.get("tp4"))
                    # حدّث الـ SL كمان لو القناة بعتته (يحترم حد $12)
                    if _cand.get("sl"):
                        _upd = {"symbol": gold_sym, "action": None, "sl": _cand["sl"],
                                "tp1": None, "tp2": None, "tp3": None, "tp4": None}
                        update_channel_trade(_upd, event.chat_id)
                    log.info(f"🔗 أهداف متأخرة اتسجلت على #{_await['ticket']} "
                             f"[{ch_name}]: {_cand_tps} | "
                             f"metadata={'YES' if _tp_meta_recorded else 'NO'} | "
                             "broker TP disabled (بدل فتح صفقة جديدة)")
                    _awaiting_tps.pop(event.chat_id, None)
                    return
            else:
                _awaiting_tps.pop(event.chat_id, None)   # النافذة عدّت

        if not sigs:
            _result_kws = re.compile(
                r"(?:hit tp|tp hit|tp\d?\s+hit|fly+|flying|profit|congrat|well done|target hit|"
                r"\+\s*\d+\s*pip|\d+\s*pip.*profit|closed.*profit|profit.*closed|"
                r"تم.*هدف|الهدف.*وصل|ربحنا|🎯|💰|🏆|🎉|✈)", re.IGNORECASE)
            _skip_ai = (
                len(text.strip()) < 5 or len(text.strip().split()) < 2 or
                re.search(r"@\w+|t\.me/|واتساب|whatsapp|تواصل معنا|subscribe|اشترك|join", text, re.IGNORECASE) or
                re.search(r"^(يلا|اهو|تمام|ماشي|اوك|ok|هههه|😂|❤|🔥|👍|✅|❌|bravo|nice|well done|شكرا|thanks)$", text.strip(), re.IGNORECASE) or
                bool(_result_kws.search(text)))
            if _skip_ai:
                ai_sig = None
            else:
                loop = asyncio.get_running_loop()
                try:
                    ai_sig = await asyncio.wait_for(
                        loop.run_in_executor(None, hybrid_ai_parse_signal, text, gold_sym, str(ch_name),
                                             _ai_context_snapshot(event.chat_id, gold_sym)),
                        timeout=16.0)  # FIX: يغطي محاولتين (8s+6s) — كان 9s
                except asyncio.TimeoutError:
                    log.warning("⏰ AI parser timeout"); ai_sig = None
            if ai_sig:
                if ai_sig.get("_context_update"):
                    _remember_channel_context(event.chat_id,
                        action=ai_sig.get("action"), symbol=gold_sym,
                        reference=ai_sig.get("entry"))
                    log.info(f"🧠 AI context update [{ch_name}] — no new trade")
                    return
                if "_mgmt" in ai_sig:
                    mgmt = ai_sig["_mgmt"]; mtype = mgmt.get("type")
                    if mtype == "modify_tp" and (ai_sig.get("tp2") or ai_sig.get("tp3")):
                        update_sig = {"symbol":gold_sym,"action":None,
                                      "tp1":ai_sig.get("tp1") or mgmt.get("price"),
                                      "tp2":ai_sig.get("tp2"),"tp3":ai_sig.get("tp3"),
                                      "tp4":ai_sig.get("tp4"),"sl":None}
                        if update_channel_trade(update_sig, event.chat_id):
                            log.info("🔄 TP updated via update_channel_trade")
                        else:
                            await asyncio.to_thread(
                                execute_claude_mgmt,
                                mgmt,
                                event.chat_id,
                            )
                        return
                    if mtype == "close_all":
                        asyncio.create_task(delayed_close(event.chat_id, gold_sym))
                    else:
                        await asyncio.to_thread(
                            execute_claude_mgmt,
                            mgmt,
                            event.chat_id,
                        )
                    return
                sigs = [ai_sig]
            else:
                # ── Generic Fallback Parser — آخر محاولة ──────────────────
                # Initialize لمنع UnboundLocalError
                _has_action = False
                _has_sl     = False
                _has_tp     = False
                _cached_partial = None

                _gfb = generic_fallback_parse(text, gold_sym)
                if _gfb:
                    log.info(f"🔄 Generic Fallback triggered for [{ch_name}]")
                    sigs = [_gfb]
                else:
                    # ── Partial Signal Assembly ─────────────────────────────
                    import time as _pt2
                    _has_action = bool(re.search(r'\b(BUY|SELL|شراء|بيع)\b', text, re.IGNORECASE))
                    _has_sl = bool(re.search(r'\b(SL|sl|ستوب|stop)\b', text, re.IGNORECASE))
                    _has_tp = bool(re.search(r'\b(TP|tp|هدف|Tp)\b', text, re.IGNORECASE))
                    _cached_partial = _partial_signals.get(event.chat_id)
                    # ── TP-only update: يحدث TPs للصفقة المفتوحة ──────────
                    # "4452\nTp:4445\nTp:4440" بعد "بيع ذهب الان" → update TPs
                    if not _has_action and _has_tp and not _cached_partial:
                        _open_ch = [p for p in (mt5.positions_get() or [])
                                    if is_position_for_channel(p, event.chat_id)]
                        if _open_ch:
                            _tp_upd = find_tps(text)
                            if _tp_upd.get("tp1"):
                                _upd_sig = {"symbol":gold_sym,"action":None,
                                            "sl":None,
                                            "tp1":_tp_upd.get("tp1"),
                                            "tp2":_tp_upd.get("tp2"),
                                            "tp3":_tp_upd.get("tp3"),
                                            "tp4":_tp_upd.get("tp4")}
                                if update_channel_trade(_upd_sig, event.chat_id):
                                    log.info(f"🔄 TP-only update from [{ch_name}]: {_tp_upd}")
                                return

                if not _has_action and (_has_sl or _has_tp) and _cached_partial:
                    # إكمال إشارة ناقصة — محمية بـ Lock (double-check pattern)
                    if (_pt2.time() - _cached_partial["ts"]) < PARTIAL_SIGNAL_TTL:
                        async with _partial_signals_lock:
                            # نعيد القراءة جوا الـ Lock لضمان إن المتغير لسه موجود
                            _cached_partial = _partial_signals.get(event.chat_id)
                            if _cached_partial:
                                _base_sig = dict(_cached_partial["sig"])
                                _completion = parse(_base_sig.get("__raw_text", text) + "\n" + text, gold_sym)
                                if _completion and _completion.get("sl"):
                                    _base_sig.update({k: _completion[k] for k in ["sl","tp1","tp2","tp3","tp4"] if _completion.get(k)})
                                    _base_sig["_partial_assembled"] = True
                                    del _partial_signals[event.chat_id]
                                    sigs = [_base_sig]
                                    log.info(f"🔗 Partial assembled: {_base_sig.get('action')} {_base_sig.get('symbol')} SL={_base_sig.get('sl')}")

                if not sigs and not _has_action:
                    # مفيش signal ومفيش action → skip
                    pass
                elif not sigs:
                    # ── Quick Entry: "SELL XAU" / "BUY NOW GOLD" بدون SL/TP ──
                    _qe_action = is_quick_entry_signal(text)
                    if _qe_action:
                        # لو في صفقة مفتوحة بنفس الاتجاه من نفس القناة → تجاهل
                        _all_qpos = mt5.positions_get() or []
                        _ch_qpos  = [p for p in _all_qpos if is_position_for_channel(p, event.chat_id)]
                        _same_qdir = [p for p in _ch_qpos if (p.type==0)==(_qe_action=="BUY")]
                        if _same_qdir:
                            log.info(f"⏭️ QuickEntry — صفقة مفتوحة بالفعل ({_qe_action})")
                            return
                        # لو في quick entry pending من نفس القناة → تجاهل
                        if event.chat_id in _quick_entry:
                            log.info(f"⏭️ QuickEntry — في انتظار SL/TP من نفس القناة")
                            return
                        # خزن في partial_signals لإكمال لاحق
                        import time as _tm
                        async with _partial_signals_lock:
                            _partial_signals[event.chat_id] = {
                                "sig": {"symbol": gold_sym, "action": _qe_action,
                                        "order_type": "MARKET", "entry": None,
                                        "sl": None, "tp1": None, "__raw_text": text},
                                "ts": _tm.time()
                            }
                        # ✅ Quick Entry — نفّذ فوراً بـ auto SL (max_trade_loss)
                        # الرسالة التانية بتيجي بعد ثوان بتفاصيل SL/TP → بتحدّث الصفقة
                        _qe_m1 = _audit_trend(
                            gold_sym, mt5.TIMEFRAME_M1
                        )
                        _qe_m5 = _audit_trend(
                            gold_sym, mt5.TIMEFRAME_M5
                        )
                        _qe_trend = _trend_observation(
                            _qe_action, _qe_m1, _qe_m5
                        )
                        _qe_group_cap = (
                            _max_loss_for_channel(event.chat_id)
                            * float(_qe_trend["risk_factor"])
                        )
                        log.info(
                            f"⚡ Quick Entry {_qe_action} من {ch_name} — "
                            f"ننّفذ فوراً (SL auto ${_qe_group_cap:.2f}, "
                            f"trend={_qe_trend['alignment'].upper()})"
                        )
                        # افتح الصفقة بـ SL يحقق max_trade_loss
                        _qe_tick = mt5.symbol_info_tick(gold_sym)
                        _qe_info = mt5.symbol_info(gold_sym)
                        if _qe_tick and _qe_info:
                            _qe_pt    = _qe_info.point
                            if _qe_pt > 0.05: _qe_pt = 0.01
                            _qe_price = _qe_tick.ask if _qe_action=="BUY" else _qe_tick.bid
                            # SL distance = MAX_TRADE_LOSS / $1_per_pt
                            try:
                                _tv = _qe_info.trade_tick_value
                                _ts = _qe_info.trade_tick_size
                                _loss_per_pt = (_tv/_ts) * _qe_pt * 10 * LOT_SIZE if _tv>0 and _ts>0 else 1.0
                                _qe_dist = (_qe_group_cap / _loss_per_pt) * _qe_pt * 10 if _loss_per_pt > 0 else _qe_group_cap * _qe_pt * 100
                            except Exception:
                                _qe_dist = _qe_group_cap * _qe_pt * 100
                            _qe_sl    = round(
                                _qe_price - _qe_dist if _qe_action=="BUY"
                                else _qe_price + _qe_dist, _qe_info.digits)
                            _qe_sig = {
                                "symbol":     gold_sym,
                                "action":     _qe_action,
                                "order_type": "MARKET",
                                "entry":      None,
                                "sl":         _qe_sl,
                                "tp1":        None,
                                "tp2":        None,
                                "tp3":        None,
                                "tp4":        None,
                                "ch_comment": build_channel_comment(event.chat_id),
                                "_msg_id":     _msg_id,
                                "_recv_epoch": recv_ts,
                            }
                            _annotate_trend_observation(
                                _qe_sig, _qe_m1, _qe_m5
                            )
                            _qe_group_id = _signal_group_id(
                                event.chat_id, _msg_id, text[:500]
                            )
                            _stamp_signal_group_budget(
                                [_qe_sig], event.chat_id, _qe_group_id
                            )
                            _ledger_event(
                                "actionable_signal",
                                chat_id=event.chat_id,
                                channel_name=ch_name,
                                message_id=_msg_id,
                                signal_group_id=_qe_group_id,
                                sig=_qe_sig,
                                risk_budget=_max_loss_for_channel(event.chat_id),
                                details={"path": "quick_entry", "parsed_legs": 1},
                            )
                            _ledger_event(
                                "trend_observed",
                                chat_id=event.chat_id,
                                channel_name=ch_name,
                                message_id=_msg_id,
                                signal_group_id=_qe_group_id,
                                reason_category="trend_alignment",
                                reason=_qe_trend["alignment"],
                                sig=_qe_sig,
                                risk_budget=_qe_group_cap,
                                details={
                                    "m1": _qe_m1,
                                    "m5": _qe_m5,
                                    "signal_side": _qe_action,
                                    "risk_factor": _qe_trend["risk_factor"],
                                    "path": "quick_entry",
                                },
                            )
                            _qe_result = await asyncio.to_thread(place, _qe_sig, event.chat_id)
                            if not _qe_result:
                                _ledger_event(
                                    "entry_rejected",
                                    chat_id=event.chat_id,
                                    channel_name=ch_name,
                                    message_id=_msg_id,
                                    signal_group_id=_qe_group_id,
                                    reason_category=_qe_sig.get(
                                        "_reject_category", "execution_guard"
                                    ),
                                    reason=_qe_sig.get(
                                        "_reject_reason", "quick_entry_place_failed"
                                    ),
                                    sig=_qe_sig,
                                    details=_qe_sig.get("_reject_details"),
                                )
                            if _qe_result:
                                _qe_ticket = _qe_result.order if hasattr(_qe_result,'order') else None
                                if not _qe_ticket:
                                    _pos_after = mt5.positions_get() or []
                                    _qe_ticket = max((p.ticket for p in _pos_after if is_position_for_channel(p, event.chat_id)), default=None)
                                if _qe_ticket:
                                    _quick_entry[event.chat_id] = {
                                        "ticket": _qe_ticket,
                                        "action": _qe_action,
                                        "time":   _tm.time(),
                                        "sym":    gold_sym,
                                    }
                                    log.info(f"⚡ QuickEntry #{_qe_ticket} | {_qe_action} @ {_qe_price:.2f} | SL={_qe_sl}")
                                    await notify(f"⚡ <b>[{BOT_TAG}]</b> QuickEntry {_qe_action} {gold_sym}\n📡 {ch_name}\n⏳ انتظار SL/TP — 3 دقايق")
                        return
                _ctx.signals_spam += 1
                _metrics.record(spam=True)
                if _prom: _prom["signals_spam"].labels(bot=BOT_TAG).inc()
                log.info("🔍 No signal"); return
        # V73 central entry-intent gate. Every normal parser (deterministic,
        # fallback and AI) must prove a leading executable command. Trusted
        # channel-specific assemblers are allowed only with internal state marks.
        _intent_checked = []
        for _intent_sig in sigs:
            _allowed, _intent_reason = _entry_intent_guard(_intent_sig, text)
            if not _allowed:
                log.warning(
                    f"⛔ Entry intent rejected [{ch_name}] | parser={_intent_sig.get('action')} "
                    f"reason={_intent_reason} — analysis/commentary consumed"
                )
                _ledger_event(
                    "entry_rejected",
                    chat_id=ch_id,
                    channel_name=ch_name,
                    message_id=_msg_id,
                    reason_category="entry_intent",
                    reason=_intent_reason,
                    sig=_intent_sig,
                )
                continue
            if str(_intent_sig.get("action") or "").upper() in ("BUY", "SELL"):
                _intent_sig["_explicit_entry_intent"] = True
            _intent_checked.append(_intent_sig)
        sigs = _intent_checked
        if not sigs:
            return
        _shadow_note_explicit_signals(ch_id, sigs)
        _message_signal_group_id = _signal_group_id(
            ch_id, _msg_id, text[:500]
        )
        _ledger_event(
            "actionable_signal",
            chat_id=ch_id,
            channel_name=ch_name,
            message_id=_msg_id,
            signal_group_id=_message_signal_group_id,
            sig=sigs[0],
            risk_budget=_max_loss_for_channel(ch_id),
            details={"parsed_legs": len(sigs)},
        )

        # V74: remember the last explicit MARKET idea before trend/late/risk
        # filtering.  This is required because a legitimate original signal can
        # be skipped as late, then the channel can explicitly say "الدخول من جديد".
        for _remember_sig in sigs:
            if not _remember_sig.get("_contextual_reentry"):
                if _remember_reentry_signal_context(ch_id, _remember_sig, _msg_id):
                    break

        # ── V59 trend confirmation before serial trade_lock ──────────────
        # LIMIT orders are retest plans and bypass this market-trend gate.
        # Remember Cascade Channel's latest explicit direction before filtering so a
        # later bare "تعزيز" can still use the channel recommendation even when
        # the first order was rejected because both timeframes opposed it.
        if ch_id in CONTEXTUAL_SHORT_PRICE_CHANNELS:
            for _ctx_sig in sigs:
                _normalize_signal_symbol(_ctx_sig, gold_sym)
                _ctx_action = str(_ctx_sig.get("action") or "").upper()
                if _ctx_action not in ("BUY", "SELL"):
                    continue
                _ctx_symbol = _ctx_sig.get("symbol") or gold_sym
                _ctx_ref = _ctx_sig.get("entry")
                if not _ctx_ref:
                    _ctx_tick = mt5.symbol_info_tick(_ctx_symbol)
                    if _ctx_tick:
                        _ctx_ref = _ctx_tick.ask if _ctx_action == "BUY" else _ctx_tick.bid
                _remember_channel_context(ch_id, action=_ctx_action,
                                          symbol=_ctx_symbol, reference=_ctx_ref)
                log.info(f"🧭 Explicit channel direction remembered [{ch_name}] → {_ctx_action}")
                break

        # V85.12 channel-priority policy: M1/M5 is measured for every complete
        # channel signal (MARKET and pending) but never changes BUY↔SELL,
        # vetoes the provider, or reduces its independent $7 order ceiling.
        _trend_cache = {}
        _trend_recorded = set()
        for _base_sig in sigs:
            _normalize_signal_symbol(_base_sig, gold_sym)
            _act_t = str(_base_sig.get("action") or "").upper()
            if _act_t not in ("BUY", "SELL"):
                continue
            _sym_t = _base_sig.get("symbol") or gold_sym
            _tk_key = (_sym_t, _act_t)
            if _tk_key not in _trend_cache:
                _trend_cache[_tk_key] = (
                    _audit_trend(_sym_t, mt5.TIMEFRAME_M1),
                    _audit_trend(_sym_t, mt5.TIMEFRAME_M5),
                )
            _m1_t, _m5_t = _trend_cache[_tk_key]
            _observation = _annotate_trend_observation(
                _base_sig, _m1_t, _m5_t
            )
            _risk_cap = (
                _max_loss_for_channel(ch_id)
                * float(_observation["risk_factor"])
            )
            _log_fn = (
                log.warning
                if _observation["alignment"] == "opposed"
                else log.info
            )
            _log_fn(
                f"🧭 CHANNEL_PRIORITY [{ch_name}] {_act_t} | "
                f"M1={_m1_t} M5={_m5_t} "
                f"alignment={_observation['alignment'].upper()} "
                f"signal_side=KEPT risk_cap=${_risk_cap:.2f}"
            )
            if _tk_key not in _trend_recorded:
                _trend_recorded.add(_tk_key)
                _ledger_event(
                    "trend_observed",
                    chat_id=ch_id,
                    channel_name=ch_name,
                    message_id=_msg_id,
                    signal_group_id=_message_signal_group_id,
                    reason_category="trend_alignment",
                    reason=_observation["alignment"],
                    sig=_base_sig,
                    risk_budget=_risk_cap,
                    details={
                        "m1": _m1_t,
                        "m5": _m5_t,
                        "signal_side": _act_t,
                        "risk_factor": _observation["risk_factor"],
                    },
                )

        # Explicit quantities remain independent 0.01 tickets. Each ticket has
        # its own full channel risk ceiling; no message-level aggregate cap.
        _entry_count = _detect_entry_count(text)
        if _entry_count > 1 and len(sigs) == 1 and sigs[0].get("action"):
            _base = sigs[0]
            sigs = []
            for _idx in range(1, _entry_count + 1):
                _copy = dict(_base)
                _copy["_entry_seq"] = _idx
                _copy["_entry_count"] = _entry_count
                _copy["_explicit_multi_entry"] = True
                _copy["_explicit_additional"] = True
                sigs.append(_copy)
            log.info(
                f"✌️ Explicit quantity detected [{ch_name}] — {_entry_count} separate entries "
                f"× {LOT_SIZE:.2f} × ${_max_loss_for_channel(ch_id):.2f} each "
                f"(channel max open={MAX_TRADES_PER_CHANNEL})")

        sigs = _stamp_signal_group_budget(
            sigs, ch_id, _message_signal_group_id
        )

        async with trade_lock:
            for sig in sigs:
                if sig.get("_zone_auto_watcher"):
                    _origin = sig.get("_zone_auto_meta")
                    _origin_ok = (
                        event.chat_id in ZONE_AUTO_WATCH_CHANNELS
                        and isinstance(_origin, dict)
                        and bool(_origin.get("zone"))
                        and bool(_origin.get("bar_time"))
                        and str(_origin.get("action") or "").upper()
                            == str(sig.get("action") or "").upper()
                    )
                    if not _origin_ok:
                        log.warning(
                            f"⛔ Zone watcher provenance rejected [{ch_name}] | "
                            f"channel={event.chat_id} action={sig.get('action')} meta={_origin}"
                        )
                        continue
                    log.info(
                        f"🧾 [AUTO-ZONE] provenance verified [{ch_name}] | "
                        f"bar={_origin.get('bar_time')} zone={_origin.get('zone')} "
                        f"plan_msg_id={_origin.get('plan_msg_id')} "
                        f"plan_source={_origin.get('plan_source_kind')}"
                    )
                _normalize_signal_symbol(sig, gold_sym)
                sig["ch_comment"] = build_channel_comment(event.chat_id)
                sig["_msg_id"]    = _msg_id   # للربط بالصفقة في _signal_registry
                try:
                    _sent_dt = getattr(msg, "edit_date", None) or getattr(msg, "date", None)
                    _sent_ts = _sent_dt.timestamp() if _sent_dt else recv_ts
                    _arr_tick = mt5.symbol_info_tick(sig.get("symbol") or gold_sym)
                    _arr_px = None
                    if _arr_tick:
                        _arr_px = _arr_tick.ask if sig.get("action") == "BUY" else _arr_tick.bid
                    sig["_sent_utc"] = _sent_dt.isoformat() if _sent_dt else "?"
                    sig["_received_utc"] = datetime.utcfromtimestamp(recv_ts).isoformat()+"Z"
                    sig["_recv_epoch"] = float(recv_ts)
                    sig["_telegram_lag_ms"] = max(0, int((recv_ts-_sent_ts)*1000))
                    sig["_market_on_arrival"] = round(float(_arr_px), 5) if _arr_px else None
                except Exception as _meta_e:
                    log.debug(f"signal metadata: {_meta_e}")
                # FIX (25/6): إشارة MARKET بـ action واضح بس بدون entry/sl/tp
                # (زي "Buy gold now" من Channel 41 / قناة التعزيز) كانت validate()
                # بتمسح الـ action بتاعتها وتعتبرها "تحليل فني" فترفض place() بصمت
                # (MT5=0ms, مفيش صفقة). نحطّ _force عشان تتنفّذ فوراً بـ Auto SL،
                # والرسالة التانية (التفاصيل) بتعدّل الصفقة عبر _awaiting_tps.
                if (sig.get("order_type") == "MARKET" and sig.get("action")
                        and not sig.get("entry") and not sig.get("sl")
                        and not any(sig.get(k) for k in ("tp1","tp2","tp3","tp4"))):
                    if sig.get("_explicit_entry_intent") and (
                            is_quick_entry_signal(text) == sig.get("action") or
                            sig.get("_contextual_reentry")):
                        sig["_force"] = True
                    else:
                        log.warning(f"⛔ Data-less entry blocked at execution gate [{ch_name}]")
                        continue
                log.info(f"📊 {sig}")
                if is_edited:
                    all_pos = mt5.positions_get() or []
                    ch_pos  = [p for p in all_pos if is_position_for_channel(p, event.chat_id)]
                    opposite = [p for p in ch_pos if (p.type==0 and sig.get("action")=="SELL") or (p.type==1 and sig.get("action")=="BUY")]
                    if opposite:
                        for _p in opposite:
                            _r, _closed_ok = await asyncio.to_thread(
                                _close_position_now, _p, event.chat_id, "EDIT_CLOSE")
                            if _closed_ok:
                                log.info(f"✅ EDIT_CLOSE #{_p.ticket}")
                            else:
                                log.warning(
                                    f"⚠️ EDIT_CLOSE failed #{_p.ticket} | "
                                    f"retcode={getattr(_r, 'retcode', None)}"
                                )
                # ── Rate Limit per channel ─────────────────────────────────────────
                if not _check_rate_limit(
                    event.chat_id, _message_signal_group_id
                ):
                    continue

                # النسخة الحالية Local-only — مفيش نشر Redis / publish في المسار ده.

                # ── SHA1 Fingerprint Deduplication ─────────────────────────────────
                # قناة التعزيز/no-cooldown يعتمد على Telegram msg_id، لذلك لا نمنع
                # رسالة جديدة لمجرد أن السعر/النص تكرر.
                _allow_additional = bool(sig.get("_contextual_entry") or sig.get("_explicit_additional") or event.chat_id in NO_COOLDOWN_CHANNELS)
                _has_details = sig.get("entry") or sig.get("sl") or sig.get("tp1")
                if _has_details and not _allow_additional and not is_edited:
                    _fhash_skip = _is_duplicate_sig(
                        sig.get("symbol",""), sig.get("action",""),
                        sig.get("entry"), sig.get("sl"), sig.get("tp1"))
                    if _fhash_skip:
                        continue

                if not is_edited and is_duplicate_signal(event.chat_id, sig.get("action",""), sig.get("symbol",""), sig.get("entry"), allow_additional=_allow_additional):
                    if sig.get("sl") or sig.get("tp1"):
                        if update_channel_trade(sig, event.chat_id): log.info("🔄 رسالة تفاصيل — SL/TP اتحدثوا")
                        else: log.info("⏭️ إشارة مكررة — Update فشل")
                    else: log.info("⏭️ إشارة مكررة")
                    await notify(f"⏭️ <b>[{BOT_TAG}]</b> إشارة مكررة\n{sig.get('action','')}/{sig.get('symbol','')} من {ch_name}")
                    continue
                # ── QuickEntry: الرسالة الكاملة هي تفاصيل للصفقة المختصرة ──
                if event.chat_id in _quick_entry and (sig.get("sl") or sig.get("tp1")):
                    _qe = _quick_entry[event.chat_id]
                    _qe_age = _time_module.time() - float(_qe.get("time", _time_module.time()))
                    if sig.get("action") == _qe["action"] and _qe_age <= TP_ATTACH_WINDOW_SEC:
                        _qe_pos = mt5.positions_get(ticket=_qe["ticket"]) or []
                        if not _qe_pos:
                            # الصفقة المختصرة اتقفلت قبل وصول التفاصيل؛ ممنوع فتح صفقة ثانية
                            _quick_entry.pop(event.chat_id, None)
                            async with _partial_signals_lock:
                                _partial_signals.pop(event.chat_id, None)
                            log.info(
                                f"⏭️ QuickEntry #{_qe['ticket']} اتقفلت قبل وصول التفاصيل "
                                f"({_qe_age:.0f}s) — تم ربط الرسالة ومنع صفقة ثانية"
                            )
                            await notify(
                                f"⏭️ <b>[{BOT_TAG}]</b> تفاصيل QuickEntry وصلت بعد إغلاق الصفقة\n"
                                f"📡 {ch_name} — لم يتم فتح صفقة ثانية"
                            )
                            continue
                        # الصفقة ما زالت مفتوحة: حدّث SL/TP فقط ولا تفتح Ticket جديد
                        if sig.get("sl") and sig.get("entry"):
                            sig["sl"] = fix_sl_direction(sig["action"], sig["entry"], sig["sl"])
                        _updated = update_channel_trade(sig, event.chat_id)
                        if _updated:
                            _quick_entry.pop(event.chat_id, None)
                            async with _partial_signals_lock:
                                _partial_signals.pop(event.chat_id, None)
                            log.info(f"⚡ QuickEntry #{_qe['ticket']} — SL/TP اتحدثوا ✅ بدون صفقة جديدة")
                            await notify(f"⚡ <b>[{BOT_TAG}]</b> QuickEntry #{_qe['ticket']} — SL/TP اتحدثوا\nSL:{sig.get('sl')} TP:{sig.get('tp1')}")
                        else:
                            # وجود الصفقة مع فشل التحديث لا يبرر مضاعفة الدخول
                            log.warning(f"⚠️ QuickEntry #{_qe['ticket']} — تحديث SL/TP فشل، تم منع فتح صفقة ثانية")
                        continue
                if update_channel_trade(sig, event.chat_id):
                    log.info("🔄 Trade updated instead of opening new"); continue
                _all_pos = mt5.positions_get() or []
                _ch_pos  = [p for p in _all_pos if is_position_for_channel(p, event.chat_id)]
                # V85.12: do not block a fresh same-channel/same-direction
                # shorthand merely because another position is still at risk.
                # It may be an intentional reinforcement. Message-id,
                # fingerprint, in-flight and channel-exposure guards remain.
                _bypass = event.chat_id in BYPASS_DAILY_LOSS
                if not _bypass and not check_daily_loss():
                    log.warning("⏭️ Daily loss limit — لا صفقات جديدة")
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=sig.get("_signal_group_id"),
                        reason_category="daily_loss",
                        reason="daily_loss_limit",
                        sig=sig,
                    )
                    break
                # ── فحص جودة الإشارة ──────────────────────────────────────────
                # لو مفيش SL ولا TP ولا entry + في لينك تليجرام → إعلان مش إشارة
                if (bool(re.search(r't\.me/|telegram\.me/', text, re.IGNORECASE))
                        and not sig.get("sl")
                        and not sig.get("tp1")
                        and not sig.get("entry")):
                    log.info("⏭️ إعلان/ترويج — مفيش SL أو TP في الرسالة ← تجاهل")
                    _ledger_event(
                        "promo_filtered",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=sig.get("_signal_group_id"),
                        reason_category="promo",
                        reason="late_quality_gate_link_without_trade_details",
                        sig=sig,
                    )
                    continue
                # V85 late-entry policy. Ordinary channels retain V57 exactly:
                # <=$1.50 MARKET; $1.50..$3 safe LIMIT; >$3 skip. A channel
                # profile may extend only the LIMIT-retest window and can require
                # that TP1 has not already traded. It never extends MARKET chase.
                _sig_entry = sig.get("entry")
                if (_sig_entry and sig.get("order_type") == "MARKET"):
                    _tick_now = mt5.symbol_info_tick(sig.get("symbol") or gold_sym)
                    if _tick_now:
                        _is_sell    = sig.get("action") == "SELL"
                        _cur        = _tick_now.bid if _is_sell else _tick_now.ask
                        _late = _late_entry_plan(sig, event.chat_id, _cur)
                        if _late.get("decision") == "LIMIT":
                            sig["order_type"] = "LIMIT"
                            sig["entry"] = _late["entry"]
                            sig["_late_retest"] = True
                            if _late.get("profiled"):
                                sig["_channel_late_retest"] = True
                                sig["_cap_sl_to_risk_budget"] = bool(
                                    _late.get("cap_sl_to_budget")
                                )
                                sig["_late_retest_ttl_min"] = float(PENDING_ORDER_TTL_MIN)
                                log.info(
                                    f"🕰️ Channel late entry → LIMIT retest [{ch_name}] | "
                                    f"market={_cur:.2f} entry={sig['entry']:.2f} "
                                    f"dist={_late['distance']:.2f}$ max={_late['max_retest_distance']:.2f}$ "
                                    f"ttl={PENDING_ORDER_TTL_MIN:g}m risk_cap=${_max_loss_for_channel(event.chat_id):.2f}"
                                )
                            else:
                                log.info(
                                    f"🕰️ Late entry → LIMIT retest [{ch_name}] | "
                                    f"market={_cur:.2f} entry={sig['entry']:.2f} "
                                    f"dist={_late['distance']:.2f}$"
                                )
                        elif _late.get("decision") == "SKIP":
                            if _late.get("reason") == "tp1_reached":
                                log.info(
                                    f"⏭️ Channel retest skipped [{ch_name}] | market={_cur:.2f} "
                                    f"TP1={_late.get('tp1'):.2f} already reached — no stale pending"
                                )
                            elif _late.get("reason") == "unsafe_limit_direction":
                                log.info(
                                    f"⏭️ Late signal cannot form safe LIMIT retest [{ch_name}] | "
                                    f"market={_cur:.2f} zone={_late['zone_min']:.2f}-{_late['zone_max']:.2f} ← تجاهل"
                                )
                            else:
                                log.info(
                                    f"⏭️ Late signal skipped [{ch_name}] | market={_cur:.2f} "
                                    f"zone={_late['zone_min']:.2f}-{_late['zone_max']:.2f} "
                                    f"dist={_late['distance']:.2f}$ > {_late.get('max_retest_distance', LATE_ENTRY_RETEST_MAX_DISTANCE):.2f}$"
                                )
                            _ledger_event(
                                "entry_rejected",
                                chat_id=event.chat_id,
                                channel_name=ch_name,
                                message_id=_msg_id,
                                signal_group_id=sig.get("_signal_group_id"),
                                reason_category="late_entry",
                                reason=str(_late.get("reason") or "late_skip"),
                                sig=sig,
                                details={
                                    "market": _cur,
                                    "distance": _late.get("distance"),
                                },
                            )
                            continue
                # تجاوز حد القناة للـ VIP channels
                vip_channels = cfg.get("vip_channels", set())
                if len(_ch_pos) >= MAX_TRADES_PER_CHANNEL and event.chat_id not in vip_channels:
                    log.info(f"⏭️ الحد الأقصى للقناة ({MAX_TRADES_PER_CHANNEL}) — تم تجاهل signal")
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=sig.get("_signal_group_id"),
                        reason_category="channel_exposure",
                        reason=f"channel_max_open={MAX_TRADES_PER_CHANNEL}",
                        sig=sig,
                    )
                    continue
                loop = asyncio.get_running_loop()
                # ── Execution Idempotency — exec_id فريد ──────────────────────
                _exec_id = make_exec_id(
                    event.chat_id, sig.get("action",""),
                    sig.get("symbol",""), sig.get("entry"),
                    sig.get("sl"), sig.get("tp1"),
                    msg_id=(f"{_msg_id}:{sig.get('_entry_seq')}" if sig.get("_explicit_multi_entry") else _msg_id))
                # ── Redis Execution Guard (double-check) ─────────────────────
                try:
                    _bus = _redis_bus if (_redis_bus and _redis_bus.available) else None
                    if _bus and not _bus.guard_execution(_exec_id, ttl_sec=30):
                        log.info(f"⏭️ Redis guard: duplicate execution blocked {_exec_id}")
                        continue
                except Exception as _rge: log.debug(f"redis guard: {_rge}")

                if _pqueue:
                    _is_new = _pqueue.persist(
                        _exec_id, event.chat_id, str(ch_name), sig,
                        text[:300], priority=5, recv_ts=recv_ts)
                    if not _is_new:
                        log.info(f"⏭️ Idempotent skip — exec_id={_exec_id} status=DONE")
                        continue
                    _pqueue.mark(_exec_id, "IN_PROGRESS")

                # ── Circuit Breaker ────────────────────────────────────────────
                if not _circuit_breaker.allow():
                    log.warning("🔴 Execution skipped — Circuit Breaker OPEN")
                    if _pqueue: _pqueue.mark(_exec_id, "PENDING")
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=sig.get("_signal_group_id"),
                        reason_category="circuit_breaker",
                        reason="circuit_breaker_open",
                        sig=sig,
                    )
                    continue
                # ── V54 Channel Cooldown: قناة التعزيز=0، باقي القنوات=200s ──────
                _cool_key = (event.chat_id, sig.get("action",""))
                _cool_limit = 0 if (event.chat_id in NO_COOLDOWN_CHANNELS
                    or sig.get("_explicit_multi_entry")
                    or sig.get("_contextual_reentry")
                    or (sig.get("_explicit_additional") and EXPLICIT_ADDITIONAL_BYPASS_COOLDOWN)) else CH_EXEC_COOLDOWN_SEC
                _cool_ts  = _ch_exec_cooldown.get(_cool_key, 0)
                _cool_elapsed = _pt.time() - _cool_ts
                if _cool_limit > 0 and _cool_elapsed < _cool_limit:
                    # ── Bypass: لو إشارة جديدة بعد 8 دقايق وبـ SL/entry مختلف ──
                    _prev_sig = _ch_exec_cooldown.get((_cool_key, "sig"), {})
                    _prev_sl  = _prev_sig.get("sl")
                    _prev_ent = _prev_sig.get("entry")
                    _new_sl   = sig.get("sl")
                    _new_ent  = sig.get("entry")
                    _sl_diff  = _new_sl  and _prev_sl  and abs(_new_sl  - _prev_sl)  > 1.0
                    _en_diff  = _new_ent and _prev_ent and abs(_new_ent - _prev_ent) > 1.0
                    _bypass   = _cool_elapsed > 480 and (_sl_diff or _en_diff)  # 8 دقايق
                    if not _bypass:
                        _cool_rem = int(_cool_limit - _cool_elapsed)
                        # لو فيه SL أو TP في الإشارة → حاول تحدث الصفقة المفتوحة
                        if sig.get("sl") or sig.get("tp1"):
                            if update_channel_trade(sig, event.chat_id):
                                log.info(f"🔄 Cooldown update [{_ch_name_early}] — SL/TP اتحدثوا")
                            else:
                                log.info(f"⏳ Channel cooldown [{_ch_name_early}] — {_cool_rem}s متبقي ← تجاهل")
                        else:
                            log.info(f"⏳ Channel cooldown [{_ch_name_early}] — {_cool_rem}s متبقي ← تجاهل")
                        _ledger_event(
                            "entry_rejected",
                            chat_id=event.chat_id,
                            channel_name=ch_name,
                            message_id=_msg_id,
                            signal_group_id=sig.get("_signal_group_id"),
                            reason_category="cooldown",
                            reason=f"channel_cooldown_remaining={_cool_rem}s",
                            sig=sig,
                        )
                        continue
                    log.info(f"✅ Cooldown bypass [{_ch_name_early}] — إشارة جديدة بعد {int(_cool_elapsed)}s")
                _guard_ok, _guard_reason = await asyncio.to_thread(
                    _channel_performance_gate, event.chat_id, str(ch_name))
                if not _guard_ok:
                    log.warning(f"⛔ AUTO-PAUSE | Channel:{ch_name} | ID:{event.chat_id} | {_guard_reason}")
                    if _pqueue: _pqueue.mark(_exec_id, "BLOCKED_PERFORMANCE")
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=sig.get("_signal_group_id"),
                        reason_category="performance_guard",
                        reason=_guard_reason,
                        sig=sig,
                    )
                    continue
                if event.chat_id in SHADOW_CHANNELS:
                    log.info(
                        f"👤 SHADOW candidate [{ch_name}] | "
                        f"{sig.get('action')} {sig.get('symbol')} "
                        f"group={sig.get('_signal_group_id')} — no MT5 order"
                    )
                    if _pqueue:
                        _pqueue.mark(_exec_id, "SHADOW")
                    _ledger_event(
                        "shadow_candidate",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=sig.get("_signal_group_id"),
                        reason_category="shadow_policy",
                        reason="channel_in_shadow_mode",
                        sig=sig,
                        risk_budget=sig.get("_signal_total_risk_budget"),
                    )
                    continue
                _exec_start = _pt.time()
                _ch_exec_cooldown[_cool_key] = _pt.time()  # سجّل قبل التنفيذ
                _ch_exec_cooldown[(_cool_key, "sig")] = sig  # احفظ الـ sig للـ bypass check
                r_place = await loop.run_in_executor(None, place, sig, event.chat_id)
                if not r_place:
                    _ch_exec_cooldown.pop(_cool_key, None)  # لو فشل → امسح الـ cooldown
                _exec_ms  = int((_pt.time() - _exec_start) * 1000)
                _total_ms = int((_pt.time() - recv_ts) * 1000)
                _ctx.record_latency(_total_ms)
                if r_place:
                    _ctx.signals_exec += 1
                    _metrics.signals_exec += 1
                if _prom:
                    _prom["signals_exec"].labels(bot=BOT_TAG,
                        result="ok" if r_place else "fail").inc()
                    _prom["exec_lat"].labels(bot=BOT_TAG).observe(_exec_ms)
                    _prom["queue_wait"].labels(bot=BOT_TAG).observe(
                        int((_pt.time() - recv_ts - _exec_ms/1000) * 1000))
                # Mark persistent queue
                if _pqueue:
                    _pqueue.mark(_exec_id, "DONE" if r_place else "FAILED")
                if r_place:
                    # ── V44: احفظ الصفقة الحديثة لربط TP/SL المرسل برسالة لاحقة ──
                    # نحدد أحدث position لنفس القناة والاتجاه بعد نجاح التنفيذ.
                    try:
                        _dir_type = 0 if sig.get("action") == "BUY" else 1
                        _ch_positions = [
                            p for p in (mt5.positions_get(symbol=sig.get("symbol") or gold_sym) or [])
                            if p.type == _dir_type and is_position_for_channel(p, event.chat_id)
                        ]
                        if _ch_positions:
                            _newest = max(_ch_positions, key=lambda p: getattr(p, "time", 0))
                            import time as _await_time
                            _awaiting_tps[event.chat_id] = {
                                "ticket": _newest.ticket,
                                "action": sig.get("action"),
                                "symbol": _newest.symbol,
                                "entry": _newest.price_open,
                                "ts": _await_time.time(),
                            }
                            _remember_channel_context(
                                event.chat_id, action=sig.get("action"), symbol=_newest.symbol,
                                reference=sig.get("entry") or _newest.price_open,
                                last_ticket=_newest.ticket)
                            # General parser handles BUY GOLD NOW before the legacy
                            # QuickEntry branch. Register it here so later split
                            # SL/TP/short-price messages still bind to this ticket.
                            if sig.get("_force") and not sig.get("sl") and not any(
                                    sig.get(k) for k in ("tp1", "tp2", "tp3", "tp4")):
                                _quick_entry[event.chat_id] = {
                                    "ticket": _newest.ticket, "action": sig.get("action"),
                                    "time": _await_time.time(), "sym": _newest.symbol,
                                    "entry": sig.get("entry") or _newest.price_open,
                                    "msg_id": _msg_id,
                                }
                                log.info(f"⚡ QuickEntry link registered #{_newest.ticket} [{ch_name}] via general parser")
                            log.info(f"🧩 Awaiting continuation [{ch_name}] #{_newest.ticket} لمدة {TP_ATTACH_WINDOW_SEC}s")
                    except Exception as _await_e:
                        log.debug(f"awaiting continuation register: {_await_e}")

                    # ── Fix: تحديث الـ metrics بالـ latency الحقيقي ──────────
                    get_metrics(BOT_TAG).record_order_latency(_exec_ms)
                    get_metrics(BOT_TAG).record_execution()
                    # ── Auto Cascade: لقنوات cascade فقط ────────────────────
                    _cascade_chs = cfg.get("cascade_channels", set())
                    if (AUTO_CASCADE_ENABLED and event.chat_id in _cascade_chs
                            and event.chat_id not in _cascade_tasks):
                        _c_pips   = cfg.get("cascade_pips",   25)
                        _c_levels = cfg.get("cascade_levels",  4)
                        _c_tp     = cfg.get("cascade_tp_pips", 35)
                        _c_action = sig.get("action", "BUY")
                        log.info(f"🔁 Cascade START [{ch_name}] | {_c_action} | {_c_pips}pip × {_c_levels} TP:{_c_tp}pip")
                        _cascade_tasks[event.chat_id] = asyncio.create_task(
                            cascade_monitor(event.chat_id, gold_sym,
                                            _c_action, _c_pips, _c_levels,
                                            {**sig, "entry": None},
                                            tp_pips=_c_tp))
                else:
                    get_metrics(BOT_TAG).record_order(success=False, latency_ms=_exec_ms)
                    _ledger_event(
                        "entry_rejected",
                        chat_id=event.chat_id,
                        channel_name=ch_name,
                        message_id=_msg_id,
                        signal_group_id=sig.get("_signal_group_id"),
                        reason_category=sig.get(
                            "_reject_category", "execution_guard"
                        ),
                        reason=sig.get("_reject_reason", "place_failed"),
                        sig=sig,
                        details=sig.get("_reject_details"),
                        receive_to_mt5_ms=_total_ms,
                    )
                log.info(f"⚡ EXECUTION_AUDIT | Channel:{ch_name} | ID:{event.chat_id} | "
                         f"Telegram→Receive:{sig.get('_telegram_lag_ms',0)}ms | Receive→MT5:{_total_ms}ms | "
                         f"MT5_Order:{_exec_ms}ms | Type:{sig.get('order_type','MARKET')} | {_ctx.stats()}")
                if r_place:
                    await asyncio.sleep(1)
                    await notify(f"✅ <b>[{BOT_TAG}]</b> {sig['action']} {sig['symbol']}\nTP:{sig.get('tp1','Auto')} SL:{sig.get('sl','Auto')}\n📡 {ch_name}")

    asyncio.create_task(_restart_task(monitor_closed_trades,        "monitor_closed_trades"))
    asyncio.create_task(_restart_task(monitor_trailing_stop,        "monitor_trailing_stop"))
    if SHADOW_REENTRY_ENABLED:
        asyncio.create_task(
            _restart_task(
                monitor_shadow_reentries,
                "monitor_shadow_reentries",
            )
        )

    # تم تعطيل catch_up الدوري: تشغيله من 7 عمليات كان يضغط Telegram
    # ويزيد احتمال تعارض حالة التحديثات. Telethon auto_reconnect كافٍ.
    asyncio.create_task(_restart_task(cleanup_caches,                "cleanup_caches"))
    asyncio.create_task(_restart_task(daily_report_loop,            "daily_report"))
    asyncio.create_task(_restart_task(monitor_pending_orders,       "monitor_pending_orders"))
    asyncio.create_task(_restart_task(write_open_positions,         "write_open_positions"))
    asyncio.create_task(_restart_task(monitor_quick_entry_timeout,  "monitor_quick_entry_timeout"))
    if PIVOT_CHANNELS:
        asyncio.create_task(_restart_task(monitor_pivots, "monitor_pivots"))
    # ← سجّل _process_signal فور تعريفها قبل تشغيل الـ worker
    globals()['_process_signal_fn'] = _process_signal
    log.info("✅ _process_signal_fn registered")
    if ZONE_AUTO_WATCH_CHANNELS:
        asyncio.create_task(
            _restart_task(monitor_zone_rejections, "zone_rejection_watcher")
        )

    # V68: ordered concurrency. One dispatcher creates bounded processing tasks;
    # the complete pipeline is serialized per Telegram channel, while unrelated
    # channels run concurrently. This avoids both queue expiry and continuation
    # messages overtaking their parent signal.
    asyncio.create_task(_restart_task(signal_queue_dispatcher, "signal_queue_dispatcher"))
    log.info(
        f"🧵 Signal scheduler | concurrency={_signal_concurrency} "
        f"ordering=per-channel-arrival backlog_limit={QUEUE_MAX_SIZE} "
        f"entry_timeout={QUEUE_ENTRY_TIMEOUT_SEC:g}s management_expiry=telegram_age_only"
    )
    # ── FIX (تدقيق 20/7): المهمتان كانتا مُعرَّفتين ولا تُشغَّلان أبداً ──────
    # edit_poller: التقاط إشارات القنوات اللي بتنشر بتعديل رسالة (EDIT-POLL) —
    #   بيتفعّل فقط لو edit_poll_ids موجودة في CONFIG (موجودة فعلاً في Exness).
    # silence_watch: كاشف موت تيار التحديثات — البديل الموثّق لإزالة catch_up
    #   الدوري (تعليق سطر 7481). للتعطيل: SILENCE_WATCH_ENABLED=0 في .env
    # حارس: edit_poller بيرجع فوراً لو القايمة فاضية — تسجيله مع _restart_task
    # بدون الشرط ده = حلقة إعادة تشغيل فورية (CPU 100%) على البوتات بدون edit_poll_ids
    if EDIT_POLL_IDS:
        asyncio.create_task(_restart_task(edit_poller, "edit_poller"))
    else:
        log.debug("✏️ Edit Poller غير مفعّل — لا توجد edit_poll_ids في CONFIG")
    if _env_int("SILENCE_WATCH_ENABLED", 1):
        asyncio.create_task(_restart_task(silence_watch, "silence_watch"))
    asyncio.create_task(_restart_task(_pqueue_cleanup,               "pqueue_cleanup"))
    asyncio.create_task(_restart_task(_mt5_health_watchdog,         "mt5_health"))
    asyncio.create_task(_restart_task(
        lambda: metrics_reporter(BOT_TAG, 300), "metrics_reporter"))
    asyncio.create_task(_restart_task(_monitor_alerts,               "monitor_alerts"))
    asyncio.create_task(_restart_task(_watch_dynamic_channels,       "watch_dynamic_channels"))
    asyncio.create_task(_restart_task(_update_prometheus_gauges,    "prometheus_gauges"))
    # monitor_trailing_tp محذوف — TP=None دايماً، Trailing SL هو اللي يقفل
    asyncio.create_task(_restart_task(keepalive_monitor, "keepalive_monitor"))
    asyncio.create_task(_restart_task(heartbeat_writer, "heartbeat_writer"))
    _dh = globals().get("_history_deferred")
    if _dh: asyncio.create_task(_dh())
    log.info("🔗 Client running — waiting for messages...")
    try:
        # Stable v17 lifecycle: start listening immediately.
        # No startup catch_up and no silence watcher that mutates update state.
        await client.run_until_disconnected()
    finally:
        globals()["_periodic_hb_active"] = False
        log.info("⚠️ Connection lost / shutting down")
        # ── Graceful shutdown: حفظ state + إلغاء tasks + إغلاق MT5 ──
        # بيشتغل على Ctrl+C أو فقدان الاتصال. ملاحظة: stop_all.bat بيعمل
        # hard-kill (wmic) فمش هيوصل هنا — بس مفيد للإيقاف اليدوي/النظيف
        if _graceful_shutdown is not None:
            try:
                await _graceful_shutdown(save_fn=_save_trailing_state, mt5_module=mt5)
            except Exception as _ge:
                log.debug(f"⚠️ graceful_shutdown: {_ge}")
        else:
            try: _save_trailing_state()
            except Exception: pass
    try: client.session.close()
    except Exception as _e: log.debug(f"⚠️ suppressed: {_e}")
    try: await client.disconnect()
    except Exception as _e: log.debug(f"⚠️ suppressed: {_e}")


# ════════════════════════════════════════════════════════════════════════════
# Entry Point
# ════════════════════════════════════════════════════════════════════════════


async def write_open_positions():
    """اكتب snapshot ذري للصفقات المفتوحة كل 3 ثوانٍ للداشبورد."""
    import json as _json
    from pathlib import Path
    _out = Path(__file__).parent / f"open_positions_{BOT_TAG}.json"
    _tmp = _out.with_name(f".{_out.name}.{os.getpid()}.tmp")

    def _atomic_snapshot_write(payload: dict) -> None:
        """لا تسمح للداشبورد بقراءة JSON نصف مكتوب."""
        _tmp.write_text(
            _json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(_tmp, _out)

    while True:
        try:
            _positions_raw = mt5.positions_get()
            _mt5_ok = _positions_raw is not None
            positions = _positions_raw or []
            data = []
            for p in positions:
                _comment = getattr(p, "comment", "") or ""
                # استخرج اسم القناة من الـ comment (EXNESS10025 → اسم القناة)
                _ch_name = ""
                _ch_suffix = re.sub(r'^[A-Z]+', '', _comment)  # 15431
                _identity_source = CHANNEL_LABELS or CHANNELS
                if _ch_suffix.isdigit() and _identity_source:
                    _sfx_int = int(_ch_suffix)
                    for _cid, _cname in _identity_source.items():
                        if abs(_cid) % 100000 == _sfx_int:
                            _ch_name = _cname
                            break
                data.append({
                    "ticket":  p.ticket,
                    "action":  "BUY" if p.type == 0 else "SELL",
                    "symbol":  p.symbol,
                    "entry":   round(p.price_open, 3),
                    "sl":      round(p.sl, 3),
                    "tp":      round(p.tp, 3),
                    "profit":  round(p.profit, 2),
                    "volume":  p.volume,
                    "comment": _comment,
                    "channel": _ch_name,  # ← اسم القناة
                    "bot":     BOT_TAG,
                    "time":    datetime.fromtimestamp(p.time).strftime("%H:%M"),
                    "open_time_epoch": int(getattr(p, "time", 0) or 0),
                })
            _now_epoch = _time_module.time()
            _payload = {
                "schema": 2,
                "bot": BOT_TAG,
                "updated_epoch": _now_epoch,
                "updated_at": datetime.fromtimestamp(_now_epoch).isoformat(
                    timespec="seconds"
                ),
                "mt5_ok": _mt5_ok,
                "mt5_error": None if _mt5_ok else str(mt5.last_error()),
                "positions": data,
            }
            await asyncio.to_thread(_atomic_snapshot_write, _payload)
        except Exception as e:
            log.debug(f"write_open_positions error: {e}")
            try:
                if _tmp.exists():
                    _tmp.unlink()
            except Exception:
                pass
        await asyncio.sleep(3)

async def cleanup_caches():
    """تنظيف دوري للـ caches كل 5 دقايق"""
    import time as _tc
    while True:
        await asyncio.sleep(300)  # كل 5 دقايق
        try:
            now = _tc.time()
            # تنظيف _signal_registry (أقدم من ساعتين)
            old_keys = [k for k,v in list(_signal_registry.items())
                        if now - v.get("ts", now) > 7200]
            for k in old_keys: _signal_registry.pop(k, None)
            # تنظيف _partial_signals (أقدم من 5 دقايق)
            old_ps = [k for k,v in list(_partial_signals.items())
                      if now - v.get("ts", now) > 300]
            for k in old_ps: _partial_signals.pop(k, None)
            # تنظيف _quick_entry (أقدم من ساعة)
            old_qe = [k for k,v in list(_quick_entry.items())
                      if now - v.get("time", now) > 3600]
            for k in old_qe: _quick_entry.pop(k, None)
            old_split = [k for k,v in list(_split_signal_state.items())
                         if now - float(v.get("ts", now) or now) > TP_ATTACH_WINDOW_SEC]
            for k in old_split: _split_signal_state.pop(k, None)
            old_reentry = [k for k,v in list(_reentry_signal_context.items())
                           if now - float(v.get("ts", now) or now) > max(60.0, REENTRY_CONTEXT_TTL_SEC)]
            for k in old_reentry: _reentry_signal_context.pop(k, None)
            # تنظيف _awaiting_tps (النافذة عدّت أو الصفقة اتقفلت)
            for k, v in list(_awaiting_tps.items()):
                _expired = now - v.get("ts", now) > TP_ATTACH_WINDOW_SEC
                _closed = not (mt5.positions_get(ticket=v.get("ticket")) or [])
                if _expired or _closed:
                    _awaiting_tps.pop(k, None)
            # Channel quality: إعادة ضبط كل ساعة
            for cid, q in list(_ch_quality.items()):
                if now - q.get("ts", now) > 3600:
                    _ch_quality.pop(cid, None)
                    _silenced_channels.discard(cid)
            # FIX: تنظيف _ch_exec_cooldown — الـ timestamps القديمة و
            # سجلات (key,"sig") اللي ماكنش ليها أي تنظيف (تسريب ذاكرة)
            for ck, cv in list(_ch_exec_cooldown.items()):
                if isinstance(cv, (int, float)):
                    if now - cv > CH_EXEC_COOLDOWN_SEC * 2:
                        _ch_exec_cooldown.pop(ck, None)
                        _ch_exec_cooldown.pop((ck, "sig"), None)
                elif isinstance(ck, tuple) and len(ck) == 2 and ck[1] == "sig":
                    # سجل sig يتيم (الـ timestamp بتاعه اتشال) → احذفه
                    if ck[0] not in _ch_exec_cooldown:
                        _ch_exec_cooldown.pop(ck, None)
            if old_keys or old_ps or old_qe:
                log.debug(f"🧹 Cache cleanup: reg={len(old_keys)} partial={len(old_ps)} qe={len(old_qe)}")
        except Exception as _ce:
            log.debug(f"cleanup_caches: {_ce}")



def run_bot(cfg, channels):
    """
    الاستدعاء من كل بوت:
        from core_bot import run_bot
        run_bot(CONFIG, CHANNELS)
    """
    global BOT_TAG, MT5_LOGIN, MT5_PASSWORD, MT5_SERVER, MT5_PATHS
    global LOT_SIZE, MAX_TRADES, MAX_DAILY_LOSS, MAX_TRADES_PER_CHANNEL, PENDING_ORDER_TTL_MIN, LABELED_UPDATE_MAX_AGE_SEC
    global CHANNELS, CHANNEL_LABELS, log, ALLOWED_SYMBOLS, BYPASS_DAILY_LOSS, VIP_CHANNELS, GOLD_ONLY, MAX_RISK_PCT, SYMBOL_ALIASES, MAX_TRADE_LOSS
    global PREFERRED_GOLD_SYMBOL, CH_EXEC_COOLDOWN_SEC, NO_COOLDOWN_CHANNELS, CONTEXTUAL_SHORT_PRICE_CHANNELS, SPLIT_SIGNAL_CHANNELS, CONTEXTUAL_REENTRY_CHANNELS, REENTRY_CONTEXT_TTL_SEC, _CHANNEL_CONTEXT_FILE
    global ZONE_SCREENSHOT_CHANNELS, ZONE_SCREENSHOT_CONTEXT_TTL_SEC, ZONE_SCREENSHOT_MATCH_TOLERANCE, ZONE_SCREENSHOT_TZ_OFFSET_HOURS, _ZONE_SCREENSHOT_CONTEXT_FILE
    global ZONE_AUTO_WATCH_CHANNELS, ZONE_CONFIRMATION_ONLY_CHANNELS, ZONE_AUTO_WATCH_INTERVAL_SEC, ZONE_AUTO_MIN_PENETRATION, ZONE_AUTO_MIN_BODY, ZONE_AUTO_MAX_CANDLE_RANGE, ZONE_AUTO_MAX_ENTRY_DISTANCE, ZONE_AUTO_BREAKOUT_BUFFER, ZONE_AUTO_RETRY_SEC
    global AGAIN_ENTRY_CHANNELS, PIVOT_CHANNELS, TREND_FILTER_BYPASS_CHANNELS, STRICT_TREND_CHANNELS, SHADOW_CHANNELS, SOURCE_EXPOSURE_CLUSTERS, _SOURCE_CLUSTER_BY_CHANNEL, EXPLICIT_ADDITIONAL_BYPASS_COOLDOWN, PIVOT_CONFIRM_SEC
    global STRONG_CHANNELS, NORMAL_MAX_TRADE_LOSS, STRONG_MAX_TRADE_LOSS, CHANNEL_MAX_TRADE_LOSS, CHANNEL_ACTIVE_STOP_PROFILES, CHANNEL_LATE_RETEST_PROFILES
    global CHANNEL_LOSS_STREAK_LIMIT, CHANNEL_LOSS_PAUSE_HOURS, TREND_CONFIRM_SEC
    global LATE_ENTRY_MARKET_MAX_DISTANCE, LATE_ENTRY_RETEST_MAX_DISTANCE, AUTO_CASCADE_ENABLED, MARGIN_RETRY_COOLDOWN_SEC
    global ACTIVE_STOP_USD, ACTIVE_STOP_TRIGGER_USD, ACTIVE_STOP_MIN_AGE, ACTIVE_STOP_CHANNEL_SL_RATIO, ACTIVE_STOP_CONFIRM_RATIO, ACTIVE_STOP_HARD_RATIO, ACTIVE_STOP_CONFIRM_SEC, ACTIVE_STOP_FALLBACK_USD, COUNTER_TREND_LOT_FACTOR, COUNTER_TREND_RISK_FACTOR, ACTIVE_STOP_DEVIATION
    global SHADOW_REENTRY_ENABLED, SHADOW_REENTRY_TRIAL_DAYS
    global SHADOW_REENTRY_POLICY_ID
    global SHADOW_REENTRY_MIN_PROFIT_USD, SHADOW_REENTRY_MAX_PROFIT_USD
    global SHADOW_REENTRY_RECLAIM_USD, SHADOW_REENTRY_ARM_TTL_SEC
    global SHADOW_REENTRY_EVAL_SEC, SHADOW_REENTRY_RISK_USD
    global SHADOW_REENTRY_MAX_RESULTS, _SHADOW_REENTRY_FILE

    BOT_TAG              = cfg["tag"]

    # ── Robust single-instance lock لكل بوت ───────────────────────────────
    # يتحقق أن الـ PID يخص python.exe الذي يشغّل نفس ملف البوت فعلًا.
    # يمنع false positives عند إعادة Windows استخدام PID لعملية conhost.exe
    # أو لبوت مختلف، ويدعم تنظيف ملفات PID القديمة تلقائيًا.
    import os as _os, sys as _sys
    from process_lock import acquire_lock as _acquire_bot_lock
    _run_dir = pathlib.Path(__file__).resolve().parent / "run"
    _run_dir.mkdir(parents=True, exist_ok=True)
    _pid_file = _run_dir / f"bot_{BOT_TAG}.pid"
    _script_path = _os.path.abspath(_sys.argv[0])
    _locked, _existing_proc = _acquire_bot_lock(_pid_file, _script_path, BOT_TAG)
    if not _locked:
        _existing_pid = getattr(_existing_proc, "pid", "?")
        print(f"❌ {BOT_TAG} بالفعل شغال فعليًا (PID {_existing_pid}) — تم منع نسخة مكررة")
        return

    # تحديث مسارات الملفات بعد معرفة BOT_TAG — يمنع Race Condition بين البوتات
    global _DEDUP_FILE, _STATE_FILE, _DAILY_LOSS_FILE, _DAILY_REALIZED_FILE, _CHANNEL_PAUSE_FILE, _DAILY_TRADE_QUOTA_FILE
    _DEDUP_FILE       = pathlib.Path(f"signal_cache_{BOT_TAG}.json")
    _STATE_FILE       = pathlib.Path(f"trailing_state_{BOT_TAG}.json")
    _SHADOW_REENTRY_FILE = pathlib.Path(
        f"shadow_reentry_{BOT_TAG}.json"
    )
    _DAILY_LOSS_FILE  = pathlib.Path(f"daily_loss_{BOT_TAG}.json")  # per-bot
    _load_daily_loss_state()   # ← استرجاع daily loss state من الـ disk
    _DAILY_REALIZED_FILE = pathlib.Path(f"daily_realized_{BOT_TAG}.json")  # per-bot
    _load_daily_realized()     # ← استرجاع الإجمالي المحقّق اليومي من الـ disk
    _CHANNEL_PAUSE_FILE = pathlib.Path(f"channel_loss_pause_{BOT_TAG}.json")
    _load_channel_loss_pauses()
    _DAILY_TRADE_QUOTA_FILE = pathlib.Path(f"daily_trade_quota_{BOT_TAG}.json")
    # FIX (تدقيق 20/7): ملف تدقيق الصفقات كان مشترك بين الـ7 عمليات →
    # سباق read-modify-write + تصادم أرقام التذاكر بين البروكرات. per-bot الآن.
    try:
        import channel_guard as _cg_mod
        _cg_mod.configure_audit_file(BOT_TAG)
    except Exception as _cg_e:
        print(f"channel_guard configure: {_cg_e}")
    global EDIT_POLL_IDS
    EDIT_POLL_IDS        = list(cfg.get("edit_poll_ids", []) or [])
    # ── نبضة الإقلاع (6/7 — من لوج دبح الـ5 بوتات بعد الاتصال) ──────────
    # مرحلة الإقلاع (اتصال + تاريخ 7 أيام + reconcile + catch-up) شغل تقيل
    # متسلسل بيسبق بدء مهمة النبضة الدورية — على سيرفر بطيء بيعدي 120ث
    # فالـ watchdog بيدبح بوت شغّال. الحل: thread منفصلة (مش معتمدة على
    # الـ event loop) تنبض كل 20ث، وتكتب حالة MT5 الحقيقية: connecting قبل
    # التوثيق وmt5_ready بعد التحقق الصريح من الحساب.
    import threading as _thr, json as _hj, time as _ht
    _startup_hb_stop = _thr.Event()
    globals()["_startup_hb_stop"] = _startup_hb_stop
    def _startup_hb():
        while not _startup_hb_stop.is_set():
            if not globals().get("_periodic_hb_active", False):
                _write_hb_atomic(cfg['tag'],
                    _hj.dumps({
                        "ts": _ht.time(), "bot": cfg['tag'],
                        "process_alive": True,
                        # Startup liveness is not proof that trading is ready.
                        # It yields completely once the periodic live probe is
                        # active, preventing alternating heartbeat states.
                        "ok": True,
                        "mt5_authenticated": bool(_mt5_authenticated),
                        "mt5_trade_ready": False,
                        "state": (
                            "starting_services" if _mt5_authenticated
                            else "connecting_mt5"
                        ),
                        "trade_reason": "startup_probe_pending",
                        "mt5_login": int(MT5_LOGIN or 0)
                            if _mt5_authenticated else None,
                    }))
            _startup_hb_stop.wait(20)
    _thr.Thread(target=_startup_hb, daemon=True, name="startup_hb").start()
    MT5_LOGIN            = cfg["login"]
    MT5_PASSWORD         = cfg["password"]
    MT5_SERVER           = cfg["server"]
    # ── فحص الباسورد عند الإقلاع (3/7) ─────────────────────────────────
    # لو مفتاح الباسورد ناقص من الـ .env، الاتصال هيفشل بـ"-6 Authorization
    # failed" وهتضطر تدخل يدوي في التيرمينال كل ريستارت. بدل الفشل الغامض،
    # نطبع رسالة واضحة باسم المفتاح الناقص بالظبط.
    if not MT5_PASSWORD:
        log.error(
            f"🚨 [{BOT_TAG}] الباسورد فاضي! مفتاح {BOT_TAG}_PASSWORD مش موجود "
            f"(أو فاضي) في ملف .env جنب البوت.\n"
            f"   → ضيف السطر: {BOT_TAG}_PASSWORD=الباسورد_بتاع_MT5\n"
            f"   → من غيره: هتضطر تسجّل دخول يدوي في التيرمينال بعد كل ريستارت "
            f"(-6 Authorization failed)")
    MT5_PATHS            = cfg["mt5_paths"]
    # V56 Safety Mode: اللوت يأتي من إعداد كل بوت، ومقفول حالياً عند 0.01.
    try:
        LOT_SIZE = min(float(cfg.get("lot_size", 0.01) or 0.01), 0.01)
    except (TypeError, ValueError):
        LOT_SIZE = 0.01
    try:
        MAX_TRADES = max(0, int(float(cfg.get("max_trades", 25) or 0)))
    except (TypeError, ValueError):
        MAX_TRADES = 25
    _load_daily_trade_quota()  # load after the configured limit is known
    MAX_DAILY_LOSS       = cfg.get("max_daily_loss", MAX_DAILY_LOSS)
    MAX_TRADES_PER_CHANNEL = cfg.get("max_trades_per_channel", 3)
    try:
        PENDING_ORDER_TTL_MIN = max(
            0.5, float(cfg.get("pending_order_ttl_min", PENDING_ORDER_TTL_MIN))
        )
    except (TypeError, ValueError):
        PENDING_ORDER_TTL_MIN = max(0.5, float(PENDING_ORDER_TTL_MIN))
    try:
        LABELED_UPDATE_MAX_AGE_SEC = max(60.0, float(
            cfg.get("labeled_update_max_age_sec", LABELED_UPDATE_MAX_AGE_SEC)
        ))
    except (TypeError, ValueError):
        LABELED_UPDATE_MAX_AGE_SEC = 2700.0
    MAX_RISK_PCT           = cfg.get("risk_pct", 1.0)  # 1% default
    MAX_TRADE_LOSS         = float(cfg.get("max_trade_loss", 7.0))
    NORMAL_MAX_TRADE_LOSS  = float(cfg.get("normal_max_trade_loss", MAX_TRADE_LOSS))
    STRONG_MAX_TRADE_LOSS  = float(cfg.get("strong_max_trade_loss", 7.0))
    STRONG_CHANNELS        = set(cfg.get("strong_channels", set()) or set())
    CHANNEL_MAX_TRADE_LOSS = {
        int(k): max(0.10, float(v)) for k, v in
        dict(cfg.get("channel_max_trade_loss", {}) or {}).items()
    }
    CHANNEL_ACTIVE_STOP_PROFILES = {
        int(k): dict(v or {}) for k, v in
        dict(cfg.get("channel_active_stop_profiles", {}) or {}).items()
    }
    CHANNEL_LOSS_STREAK_LIMIT = max(1, int(cfg.get("channel_loss_streak_limit", 4)))
    CHANNEL_LOSS_PAUSE_HOURS = float(cfg.get("channel_loss_pause_hours", 2.0))
    TREND_CONFIRM_SEC      = float(cfg.get("trend_confirm_sec", 20.0))
    LATE_ENTRY_MARKET_MAX_DISTANCE = float(cfg.get("late_entry_market_max_distance", 1.5))
    LATE_ENTRY_RETEST_MAX_DISTANCE = float(cfg.get("late_entry_retest_max_distance", 3.0))
    CHANNEL_LATE_RETEST_PROFILES = {}
    for _cid, _raw_profile in dict(
        cfg.get("channel_late_retest_profiles", {}) or {}
    ).items():
        try:
            _profile = dict(_raw_profile or {})
            CHANNEL_LATE_RETEST_PROFILES[int(_cid)] = {
                "max_distance": max(
                    float(LATE_ENTRY_RETEST_MAX_DISTANCE),
                    float(_profile.get("max_distance", LATE_ENTRY_RETEST_MAX_DISTANCE)),
                ),
                "require_tp1_not_reached": bool(
                    _profile.get("require_tp1_not_reached", True)
                ),
                "cap_sl_to_budget": bool(_profile.get("cap_sl_to_budget", False)),
            }
        except (TypeError, ValueError):
            continue
    AUTO_CASCADE_ENABLED   = bool(cfg.get("auto_cascade_enabled", False))
    MARGIN_RETRY_COOLDOWN_SEC = max(60.0, float(cfg.get("margin_retry_cooldown_sec", MARGIN_RETRY_COOLDOWN_SEC)))
    ACTIVE_STOP_USD        = cfg.get("active_stop_usd", ACTIVE_STOP_USD)
    ACTIVE_STOP_TRIGGER_USD = cfg.get("active_stop_trigger_usd", ACTIVE_STOP_TRIGGER_USD)
    # V47: لا نسمح لأي .env أو CONFIG قديم (مثل 5 ثوانٍ) بكسر مهلة الـ8 دقائق.
    _cfg_active_stop_age = cfg.get("active_stop_min_age", ACTIVE_STOP_MIN_AGE)
    try:
        _cfg_active_stop_age = float(_cfg_active_stop_age)
    except (TypeError, ValueError):
        _cfg_active_stop_age = ACTIVE_STOP_MIN_AGE_FLOOR
    ACTIVE_STOP_MIN_AGE = max(ACTIVE_STOP_MIN_AGE_FLOOR, _cfg_active_stop_age)
    ACTIVE_STOP_CHANNEL_SL_RATIO = cfg.get("active_stop_channel_sl_ratio", ACTIVE_STOP_CHANNEL_SL_RATIO)
    ACTIVE_STOP_CONFIRM_RATIO = cfg.get("active_stop_confirm_ratio", ACTIVE_STOP_CONFIRM_RATIO)
    ACTIVE_STOP_HARD_RATIO = cfg.get("active_stop_hard_ratio", ACTIVE_STOP_HARD_RATIO)
    ACTIVE_STOP_CONFIRM_SEC = cfg.get("active_stop_confirm_sec", ACTIVE_STOP_CONFIRM_SEC)
    ACTIVE_STOP_FALLBACK_USD = cfg.get("active_stop_fallback_usd", ACTIVE_STOP_FALLBACK_USD)
    COUNTER_TREND_LOT_FACTOR = cfg.get("counter_trend_lot_factor", COUNTER_TREND_LOT_FACTOR)
    COUNTER_TREND_RISK_FACTOR = min(
        1.0,
        max(
            0.05,
            float(
                cfg.get(
                    "counter_trend_risk_factor",
                    COUNTER_TREND_RISK_FACTOR,
                )
            ),
        ),
    )
    _shadow_enabled_raw = cfg.get("shadow_reentry_enabled", False)
    SHADOW_REENTRY_ENABLED = (
        str(_shadow_enabled_raw).strip().lower()
        in ("1", "true", "yes", "on")
        if isinstance(_shadow_enabled_raw, str)
        else bool(_shadow_enabled_raw)
    )
    SHADOW_REENTRY_POLICY_ID = str(
        cfg.get("shadow_reentry_policy_id", "LEGACY") or "LEGACY"
    ).strip()[:80]
    try:
        SHADOW_REENTRY_TRIAL_DAYS = max(
            0.01, float(cfg.get("shadow_reentry_trial_days", 3.0))
        )
        SHADOW_REENTRY_MIN_PROFIT_USD = max(
            0.0,
            float(cfg.get("shadow_reentry_min_profit_usd", 0.0)),
        )
        SHADOW_REENTRY_MAX_PROFIT_USD = max(
            SHADOW_REENTRY_MIN_PROFIT_USD + 0.01,
            float(cfg.get("shadow_reentry_max_profit_usd", 1.0)),
        )
        SHADOW_REENTRY_RECLAIM_USD = max(
            0.01, float(cfg.get("shadow_reentry_reclaim_usd", 0.35))
        )
        SHADOW_REENTRY_ARM_TTL_SEC = max(
            60.0, float(cfg.get("shadow_reentry_arm_ttl_sec", 300.0))
        )
        SHADOW_REENTRY_EVAL_SEC = max(
            60.0, float(cfg.get("shadow_reentry_eval_sec", 1800.0))
        )
        SHADOW_REENTRY_RISK_USD = max(
            0.10, float(cfg.get("shadow_reentry_risk_usd", 7.0))
        )
        SHADOW_REENTRY_MAX_RESULTS = max(
            50, int(cfg.get("shadow_reentry_max_results", 500))
        )
    except (TypeError, ValueError):
        SHADOW_REENTRY_TRIAL_DAYS = 3.0
        SHADOW_REENTRY_MIN_PROFIT_USD = 0.0
        SHADOW_REENTRY_MAX_PROFIT_USD = 1.0
        SHADOW_REENTRY_RECLAIM_USD = 0.35
        SHADOW_REENTRY_ARM_TTL_SEC = 300.0
        SHADOW_REENTRY_EVAL_SEC = 1800.0
        SHADOW_REENTRY_RISK_USD = 7.0
        SHADOW_REENTRY_MAX_RESULTS = 500
    ACTIVE_STOP_DEVIATION  = cfg.get("active_stop_deviation", ACTIVE_STOP_DEVIATION)
    global BLEED_BLOCK_USD
    BLEED_BLOCK_USD        = cfg.get("bleed_block_usd", 10.0)  # 🛡️ فلتر النزيف
    ALLOWED_SYMBOLS      = cfg.get("allowed_symbols", None)
    GOLD_ONLY            = cfg.get("gold_only", False)
    BYPASS_DAILY_LOSS   = set(cfg.get("bypass_daily_loss", set()))
    VIP_CHANNELS        = set(cfg.get("vip_channels", set()) or set())
    PREFERRED_GOLD_SYMBOL = cfg.get("gold_symbol") or None
    CH_EXEC_COOLDOWN_SEC = int(cfg.get("channel_cooldown_sec", 200))
    NO_COOLDOWN_CHANNELS = set(cfg.get("no_cooldown_channels", set()) or set())
    CONTEXTUAL_SHORT_PRICE_CHANNELS = set(cfg.get("contextual_short_price_channels", set()) or set())
    SPLIT_SIGNAL_CHANNELS = set(cfg.get("split_signal_channels", set()) or set())
    CONTEXTUAL_REENTRY_CHANNELS = set(cfg.get("contextual_reentry_channels", set()) or set())
    try:
        REENTRY_CONTEXT_TTL_SEC = max(60.0, float(cfg.get("contextual_reentry_ttl_sec", REENTRY_CONTEXT_TTL_SEC)))
    except (TypeError, ValueError):
        REENTRY_CONTEXT_TTL_SEC = 1800.0

    ZONE_SCREENSHOT_CHANNELS = set(cfg.get("zone_screenshot_channels", set()) or set())
    try:
        ZONE_SCREENSHOT_CONTEXT_TTL_SEC = max(
            300.0, float(cfg.get(
                "zone_screenshot_context_ttl_sec",
                ZONE_SCREENSHOT_CONTEXT_TTL_SEC,
            ))
        )
    except (TypeError, ValueError):
        ZONE_SCREENSHOT_CONTEXT_TTL_SEC = 86400.0
    try:
        ZONE_SCREENSHOT_MATCH_TOLERANCE = max(
            0.0, float(cfg.get(
                "zone_screenshot_match_tolerance",
                ZONE_SCREENSHOT_MATCH_TOLERANCE,
            ))
        )
    except (TypeError, ValueError):
        ZONE_SCREENSHOT_MATCH_TOLERANCE = 0.75
    try:
        ZONE_SCREENSHOT_TZ_OFFSET_HOURS = float(cfg.get(
            "zone_screenshot_timezone_offset_hours",
            ZONE_SCREENSHOT_TZ_OFFSET_HOURS,
        ))
    except (TypeError, ValueError):
        ZONE_SCREENSHOT_TZ_OFFSET_HOURS = 3.0

    ZONE_CONFIRMATION_ONLY_CHANNELS = set(
        cfg.get("zone_confirmation_only_channels", set()) or set()
    )
    _configured_zone_auto_watch = set(
        cfg.get("zone_auto_watch_channels", set()) or set()
    )
    _blocked_zone_auto_overlap = (
        _configured_zone_auto_watch & ZONE_CONFIRMATION_ONLY_CHANNELS
    )
    ZONE_AUTO_WATCH_CHANNELS = _effective_zone_auto_watch_channels(
        _configured_zone_auto_watch,
        ZONE_CONFIRMATION_ONLY_CHANNELS,
    )
    try:
        ZONE_AUTO_WATCH_INTERVAL_SEC = max(
            0.5, float(cfg.get("zone_auto_watch_interval_sec", ZONE_AUTO_WATCH_INTERVAL_SEC))
        )
        ZONE_AUTO_MIN_PENETRATION = max(
            0.0, float(cfg.get("zone_auto_min_penetration", ZONE_AUTO_MIN_PENETRATION))
        )
        ZONE_AUTO_MIN_BODY = max(
            0.0, float(cfg.get("zone_auto_min_body", ZONE_AUTO_MIN_BODY))
        )
        ZONE_AUTO_MAX_CANDLE_RANGE = max(
            ZONE_AUTO_MIN_BODY,
            float(cfg.get("zone_auto_max_candle_range", ZONE_AUTO_MAX_CANDLE_RANGE)),
        )
        ZONE_AUTO_MAX_ENTRY_DISTANCE = max(
            0.0, float(cfg.get("zone_auto_max_entry_distance", ZONE_AUTO_MAX_ENTRY_DISTANCE))
        )
        ZONE_AUTO_BREAKOUT_BUFFER = max(
            0.0, float(cfg.get("zone_auto_breakout_buffer", ZONE_AUTO_BREAKOUT_BUFFER))
        )
        ZONE_AUTO_RETRY_SEC = max(
            60.0, float(cfg.get("zone_auto_retry_sec", ZONE_AUTO_RETRY_SEC))
        )
    except (TypeError, ValueError):
        ZONE_AUTO_WATCH_INTERVAL_SEC = 1.0
        ZONE_AUTO_MIN_PENETRATION = 0.20
        ZONE_AUTO_MIN_BODY = 0.25
        ZONE_AUTO_MAX_CANDLE_RANGE = 6.0
        ZONE_AUTO_MAX_ENTRY_DISTANCE = 1.50
        ZONE_AUTO_BREAKOUT_BUFFER = 0.20
        ZONE_AUTO_RETRY_SEC = 1800.0

    AGAIN_ENTRY_CHANNELS = set(cfg.get("again_entry_channels", set()) or set())
    PIVOT_CHANNELS = set(cfg.get("pivot_channels", set()) or set())
    TREND_FILTER_BYPASS_CHANNELS = set(cfg.get("trend_filter_bypass_channels", set()) or set())
    STRICT_TREND_CHANNELS = set(cfg.get("strict_trend_channels", set()) or set())
    SHADOW_CHANNELS = set(cfg.get("shadow_channels", set()) or set())
    SOURCE_EXPOSURE_CLUSTERS, _SOURCE_CLUSTER_BY_CHANNEL = (
        _configure_source_exposure_clusters(
            cfg.get("source_exposure_clusters", []) or []
        )
    )
    # A channel cannot be both bypassed and strict; explicit bypass wins only when
    # the operator configured both accidentally.
    STRICT_TREND_CHANNELS.difference_update(TREND_FILTER_BYPASS_CHANNELS)
    EXPLICIT_ADDITIONAL_BYPASS_COOLDOWN = bool(cfg.get("explicit_additional_bypass_cooldown", False))
    PIVOT_CONFIRM_SEC = float(cfg.get("pivot_confirm_sec", 120.0))
    _CHANNEL_CONTEXT_FILE = pathlib.Path(f"channel_context_{BOT_TAG}.json")
    _ZONE_SCREENSHOT_CONTEXT_FILE = pathlib.Path(
        f"zone_screenshot_context_{BOT_TAG}.json"
    )
    CHANNELS             = channels

    CHANNEL_LABELS = dict(cfg.get("channel_labels", {}) or {})
    CHANNEL_LABELS.update(CHANNELS)
    # Setup logging
    from logging.handlers import RotatingFileHandler as _RFH
    _rfh = _RFH(cfg["log_file"], maxBytes=10*1024*1024, backupCount=3, encoding="utf-8")
    _watchdog_child = os.environ.get("MYBOT_WATCHDOG_CHILD", "").strip() == "1"
    _console_handlers = [_rfh]
    _console_guard_ok = bool(
        getattr(_CONSOLE_GUARD, "protected", False)
        and getattr(_CONSOLE_GUARD, "console_attached", False)
    )
    if not _watchdog_child and (os.name != "nt" or _console_guard_ok):
        _console_handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=_console_handlers,
        force=True
    )
    log = logging.getLogger(cfg["name"])
    if _watchdog_child:
        log.info(
            f"🖥️ Console freeze protection [{BOT_TAG}] | "
            "mode=watchdog_detached output=file"
        )
    elif os.name == "nt" and _console_guard_ok:
        log.info(
            f"🖥️ Console freeze protection [{BOT_TAG}] | "
            f"mode={getattr(_CONSOLE_GUARD, 'reason', 'quick_edit_disabled')}"
        )
    elif os.name == "nt":
        log.warning(
            f"⚠️ Console freeze protection [{BOT_TAG}] | "
            f"mode=file_only reason={getattr(_CONSOLE_GUARD, 'reason', 'unavailable')}"
        )
    if _weekly_ledger is not None:
        try:
            _ledger_path = _weekly_ledger.configure(BOT_TAG, CHANNEL_LABELS)
            if _ledger_path:
                log.info(
                    f"📚 Weekly channel ledger [{BOT_TAG}] | "
                    f"file={_ledger_path.name} grouping=signal "
                    "evaluation=continuous trend+outcome review_only"
                )
            else:
                log.warning(
                    f"⚠️ Weekly channel ledger [{BOT_TAG}] unavailable; "
                    "trading continues"
                )
        except Exception as _ledger_cfg_exc:
            log.warning(
                f"⚠️ Weekly channel ledger [{BOT_TAG}] init failed: "
                f"{_ledger_cfg_exc}; trading continues"
            )
    log.info(
        f"🚀 MYBOT core [{BOT_TAG}] | version={__version__} "
        f"daily_entry_limit={MAX_TRADES if MAX_TRADES > 0 else 'unlimited'}"
    )
    log.info(
        f"🛡️ Active Stop config [{BOT_TAG}] | min_age={ACTIVE_STOP_MIN_AGE:.0f}s "
        f"warn={ACTIVE_STOP_CHANNEL_SL_RATIO:.0%} confirm={ACTIVE_STOP_CONFIRM_RATIO:.0%}/{ACTIVE_STOP_CONFIRM_SEC:.0f}s hard={ACTIVE_STOP_HARD_RATIO:.0%} fallback=${ACTIVE_STOP_FALLBACK_USD:.2f} "
        f"base_lot={LOT_SIZE:.2f} "
        f"counter_trend_lot_factor={COUNTER_TREND_LOT_FACTOR:.2f} "
        f"counter_trend_risk_factor={COUNTER_TREND_RISK_FACTOR:.2f} "
        f"cooldown={CH_EXEC_COOLDOWN_SEC}s no_cooldown={sorted(NO_COOLDOWN_CHANNELS)} "
        f"again={sorted(AGAIN_ENTRY_CHANNELS)} pivot={sorted(PIVOT_CHANNELS)} "
        f"trend_bypass={sorted(TREND_FILTER_BYPASS_CHANNELS)} "
        f"trend_watchlist={sorted(STRICT_TREND_CHANNELS)} | "
        f"risk_normal=${NORMAL_MAX_TRADE_LOSS:.2f} risk_strong=${STRONG_MAX_TRADE_LOSS:.2f} "
        f"risk_overrides={CHANNEL_MAX_TRADE_LOSS} active_profiles={sorted(CHANNEL_ACTIVE_STOP_PROFILES)} "
        f"late_retest_profiles={CHANNEL_LATE_RETEST_PROFILES} "
        f"daily_loss_fail_closed={DAILY_LOSS_FAIL_CLOSED} "
        f"strong_channels={sorted(STRONG_CHANNELS)} loss_pause={CHANNEL_LOSS_STREAK_LIMIT}loss/{CHANNEL_LOSS_PAUSE_HOURS:g}h "
        f"trend_confirm={TREND_CONFIRM_SEC:g}s late={LATE_ENTRY_MARKET_MAX_DISTANCE:g}/{LATE_ENTRY_RETEST_MAX_DISTANCE:g} "
        f"auto_cascade={AUTO_CASCADE_ENABLED} pending_ttl={PENDING_ORDER_TTL_MIN:g}m "
        f"labeled_update_max_age={LABELED_UPDATE_MAX_AGE_SEC/60:g}m "
        f"split_channels={sorted(SPLIT_SIGNAL_CHANNELS)} "
        f"reentry_channels={sorted(CONTEXTUAL_REENTRY_CHANNELS)} reentry_ttl={REENTRY_CONTEXT_TTL_SEC/60:g}m "
        f"zone_screenshot_channels={sorted(ZONE_SCREENSHOT_CHANNELS)} "
        f"zone_ttl={ZONE_SCREENSHOT_CONTEXT_TTL_SEC/3600:g}h "
        f"zone_match_tol={ZONE_SCREENSHOT_MATCH_TOLERANCE:g} "
        f"zone_confirmation_only={sorted(ZONE_CONFIRMATION_ONLY_CHANNELS)} "
        f"zone_auto_watch={sorted(ZONE_AUTO_WATCH_CHANNELS)} "
        f"zone_auto_retry={ZONE_AUTO_RETRY_SEC/60:g}m "
        f"margin_cooldown={MARGIN_RETRY_COOLDOWN_SEC:g}s "
        f"shadow_channels={sorted(SHADOW_CHANNELS)} "
        f"shadow_reentry={'ON' if SHADOW_REENTRY_ENABLED else 'OFF'}"
        f"/{SHADOW_REENTRY_TRIAL_DAYS:g}d "
        f"shadow_policy={SHADOW_REENTRY_POLICY_ID} "
        f"profit_window=(${SHADOW_REENTRY_MIN_PROFIT_USD:.2f},"
        f"${SHADOW_REENTRY_MAX_PROFIT_USD:.2f}) "
        f"reclaim=${SHADOW_REENTRY_RECLAIM_USD:.2f} "
        f"shadow_risk=${SHADOW_REENTRY_RISK_USD:.2f} mode=NO_ORDER "
        f"source_clusters={[{'name': c['name'], 'channels': sorted(c['channels']), 'max_open': c['max_open']} for c in SOURCE_EXPOSURE_CLUSTERS]}"
    )
    if _blocked_zone_auto_overlap:
        log.warning(
            f"🔒 [AUTO-ZONE] startup safety override [{BOT_TAG}] | "
            f"removed confirmation-only channels="
            f"{sorted(_blocked_zone_auto_overlap)}"
        )
    if "risk_pct" in cfg:
        log.info(
            f"ℹ️ risk_pct={MAX_RISK_PCT} retained for compatibility but not used; "
            f"execution remains fixed-lot capped at {LOT_SIZE:.2f}"
        )
    _providers = _ai_provider_order()
    log.info(
        f"🧠 AI parser [{BOT_TAG}] | deterministic=first provider={AI_PARSER_PROVIDER} "
        f"available={_providers or ['none']} openai_model={OPENAI_PARSER_MODEL} "
        f"anthropic_model={ANTHROPIC_PARSER_MODEL} failover={AI_PARSER_FAILOVER} validation=strict "
        f"openai_429_cooldown={OPENAI_429_COOLDOWN_SEC}s"
    )
    log.info(
        f"🖼️ OCR [{BOT_TAG}] | available={TESSERACT_AVAILABLE} "
        f"path={TESSERACT_CMD or 'missing — run INSTALL_TESSERACT_OCR.ps1'}"
    )

    # تحميل الـ duplicate cache و trailing state من الملف
    _load_zone_screenshot_context()
    if _zone_screenshot_context:
        log.info(
            f"🗺️ Loaded {len(_zone_screenshot_context)} active daily zone context(s)"
        )
    _load_dedup_cache()
    _load_trailing_state()
    _load_channel_trade_context()
    _load_shadow_reentry_state()
    if SHADOW_REENTRY_ENABLED:
        _ensure_shadow_reentry_trial_started()
    log.info(f"📋 Loaded {len(_recent_signals)} cached signals, {len(_trailing_state)} trailing states, "
             f"{len(_channel_trade_context)} channel contexts and "
             f"{len(_shadow_reentry_state.get('items') or {})} shadow re-entry observation(s) from disk")

    import time
    while True:
        try:
            asyncio.run(main(cfg))
            log.info("🔄 Restarting in 5s...")
            time.sleep(5)
        except KeyboardInterrupt:
            log.info("🛑 Bot stopped by user")
            break
        except Exception as e:
            err_str = str(e)
            import re as _re
            fw = _re.search(r"wait of (\d+) seconds", err_str)
            if fw:
                wait_sec = int(fw.group(1))
                log.warning(f"⏳ FloodWait: {wait_sec//3600}h {(wait_sec%3600)//60}m")
                waited = 0
                while waited < wait_sec:
                    chunk = min(600, wait_sec - waited)
                    time.sleep(chunk)
                    waited += chunk
                    remaining = wait_sec - waited
                    if remaining > 0: log.info(f"⏳ FloodWait: متبقي {remaining//60} دقيقة...")
                log.info("✅ FloodWait انتهى"); continue
            log.error(f"💥 CRASH: {e}\n{traceback.format_exc()}")
            log.info("🔄 Restarting in 30 seconds...")
            time.sleep(30)
