# -*- coding: utf-8 -*-
"""
mt5_supervisor.py — لوحة مراقبة حيّة لبوتات MYBOT
تشغيل: python mt5_supervisor.py

بيقرا ملفات النبضة heartbeat_{TAG}.json (البوت بيكتبها كل 15 ثانية)
ويطبع حالة كل بوت بشكل دوري في النافذة. مش بيقفل ولا بيعيد تشغيل —
ده شغل الـ watchdog. ده مجرد عرض للحالة + تنبيه عند توقف النبضة.
"""
import asyncio, json, os, sys, time, pathlib
import logging, logging.handlers

# ── إخراج فوري بلا تخزين مؤقت ──────────────────────────────────────────────
# مهم على ويندوز: من غير ده ممكن النافذة تفضل فاضية والكلام محبوس في الـ buffer
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    HAS_PSUTIL = False

MYBOT_DIR = os.path.dirname(os.path.abspath(__file__))

# ── عتبات الحالة (بالثواني) ───────────────────────────────────────────────
STALE_AFTER  = 45     # أكتر من كده = نبضة متأخرة (البوت بيكتب كل 15 ثانية)
DEAD_AFTER   = 120    # أكتر من كده = ميت (الـ watchdog بيعيد التشغيل عند 120)
STATUS_EVERY = 30     # نطبع لوحة الحالة كل كام ثانية
MEM_WARN_MB  = 500    # تنبيه لو ذاكرة البوت عدّت الحد ده

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.handlers.RotatingFileHandler(
            os.path.join(MYBOT_DIR, "log_supervisor.txt"),
            maxBytes=5 * 1024 * 1024, backupCount=2, encoding="utf-8"),
    ],
)
logger = logging.getLogger("Supervisor")


class BotState:
    """حالة بوت واحد — بتتحدّث من ملف النبضة heartbeat_{tag}.json"""

    def __init__(self, tag: str):
        self.tag        = tag
        self.hb_file    = pathlib.Path(MYBOT_DIR) / f"heartbeat_{tag}.json"
        self.started_at = time.time()
        self.dead_since = None     # وقت دخوله حالة الموت (للتنبيه مرة واحدة)
        self.mem_warned = False    # اتنبّهنا قبل كده على الذاكرة؟

    def heartbeat_age(self):
        """عمر آخر نبضة بالثواني، أو None لو مفيش ملف لسه."""
        if not self.hb_file.exists():
            return None
        try:
            ts = json.loads(self.hb_file.read_text()).get("ts", 0)
            self._last_good_ts = ts   # v24.1: نفتكر آخر نبضة سليمة
            return max(0.0, time.time() - ts)
        except Exception:
            # v24.1: فشل قراءة عابر (سباق كتابة/قفل ويندوز لحظي) — نحسب من
            # آخر نبضة سليمة بدل الإعلان الكاذب "لا توجد نبضة" بالترفرف.
            _lg = getattr(self, "_last_good_ts", None)
            if _lg:
                return max(0.0, time.time() - _lg)
            return None

    def status(self):
        """يرجّع (رمز، نص) للعرض، ويطلق تنبيه مرة واحدة عند توقف النبضة."""
        age    = self.heartbeat_age()
        # مهلة إقلاع: أول فترة بعد بدء المراقبة مانحكمش بالموت
        warmup = (time.time() - self.started_at) < DEAD_AFTER

        if age is None:
            return ("⏳", "بانتظار النبضة") if warmup else ("🛑", "لا توجد نبضة")
        if age <= STALE_AFTER:
            self.dead_since = None
            return ("✅", f"{age:.0f}ث")
        if age <= DEAD_AFTER:
            return ("⚠️", f"{age:.0f}ث")
        # ميت — تنبيه مرة واحدة لكل توقف
        if self.dead_since is None:
            self.dead_since = time.time()
            logger.warning(f"[{self.tag}] 🛑 النبضة متوقفة منذ {age:.0f}ث — "
                           f"الـ watchdog المفروض يعيد تشغيله")
        return ("🛑", f"{age:.0f}ث")

    def check_memory(self):
        """تنبيه مرة واحدة لو ذاكرة عملية البوت عدّت الحد."""
        if not HAS_PSUTIL:
            return
        try:
            needle = f"bot_{self.tag.lower()}"
            for p in psutil.process_iter(["name", "cmdline", "memory_info"]):
                if "python" not in (p.info.get("name") or "").lower():
                    continue
                if needle in " ".join(p.info.get("cmdline") or []).lower():
                    mb = p.info["memory_info"].rss / 1024 / 1024
                    if mb > MEM_WARN_MB and not self.mem_warned:
                        self.mem_warned = True
                        logger.warning(f"[{self.tag}] ⚠️ الذاكرة {mb:.0f}MB "
                                       f"> {MEM_WARN_MB}MB")
                    elif mb <= MEM_WARN_MB:
                        self.mem_warned = False
                    return
        except Exception:
            return


async def run_all(bots):
    logger.info("=" * 60)
    logger.info("  MYBOT — لوحة مراقبة الحالة")
    logger.info(f"  البوتات: {', '.join(bots)}")
    logger.info(f"  تحديث كل {STATUS_EVERY}ث · متأخر بعد {STALE_AFTER}ث · "
                f"ميت بعد {DEAD_AFTER}ث")
    logger.info("=" * 60)

    states = [BotState(t) for t in bots]
    while True:
        parts, dead = [], 0
        for s in states:
            icon, txt = s.status()
            if icon == "🛑":
                dead += 1
            s.check_memory()
            parts.append(f"{s.tag} {icon} {txt}")

        line = "الحالة │ " + "  │  ".join(parts)
        if dead:
            logger.warning(line + f"   ← {dead} متوقف")
        else:
            logger.info(line)

        try:
            await asyncio.sleep(STATUS_EVERY)
        except asyncio.CancelledError:
            break


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--bots", nargs="+",
                   default=["EXNESS", "VALETAX", "VANTAGE", "XLENCE",
                            "SUPREMEFX", "WELTRADE", "JUSTMARKETS"])
    args = p.parse_args()
    try:
        asyncio.run(run_all(args.bots))
    except KeyboardInterrupt:
        logger.info("تم إيقاف المراقب بواسطة المستخدم.")
