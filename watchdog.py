"""
============================================================
  watchdog.py — MYBOT FINAL175
  يشغل البوتات السبعة كـ subprocesses منفصلة
  ويعيد تشغيل أي بوت وقع تلقائياً
============================================================

طريقة التشغيل:
    cd C:/MYBOT
    python watchdog.py

إيقاف الكل:
    Ctrl+C مرة واحدة
============================================================

"""

import subprocess
import sys
import os
import time
import logging
import signal
import threading
import queue
import re
from datetime import datetime
from logging.handlers import QueueHandler, QueueListener

from console_guard import disable_quick_edit
from process_lock import ManagedProcess, acquire_lock, find_valid_owner, remove_stale_lock

# Prevent a mouse selection in the Watchdog CMD window from suspending console
# writes. The asynchronous console handler below is a second line of defense.
CONSOLE_GUARD = disable_quick_edit()

# ── Config ──────────────────────────────────────────────────────────────────
MYBOT_DIR = os.path.dirname(os.path.abspath(__file__))
PYTHON    = sys.executable   # نفس الـ Python اللي شغّل الـ watchdog

BOTS = [
    {"name": "Exness",      "tag": "EXNESS",      "file": "bot_exness.py"},
    {"name": "Valetax",     "tag": "VALETAX",     "file": "bot_valetax.py"},
    {"name": "Vantage",     "tag": "VANTAGE",     "file": "bot_vantage.py"},
    {"name": "Xlence",      "tag": "XLENCE",      "file": "bot_xlence.py"},
    {"name": "SupremeFX",   "tag": "SUPREMEFX",   "file": "bot_supremefx.py"},
    {"name": "Weltrade",    "tag": "WELTRADE",    "file": "bot_weltrade.py"},
    {"name": "JustMarkets", "tag": "JUSTMARKETS", "file": "bot_justmarkets.py"},
]

RESTART_DELAY       = 10    # ثواني قبل ما نعيد تشغيل بوت وقع
HEALTH_INTERVAL     = 60    # ثواني بين كل فحص وتاني
MIN_UPTIME          = 30    # لو البوت وقع قبل 30 ثانية → انتظر أكتر
MAX_RESTARTS_HOUR   = 10    # أقصى عدد restarts في الساعة
MAX_BACKOFF         = 300   # أقصى انتظار 5 دقايق

# ── Logging ─────────────────────────────────────────────────────────────────
# File logging remains synchronous and authoritative. Console output is queued
# on a daemon thread, so a blocked Windows console can never stop monitoring.
_log_formatter = logging.Formatter("%(asctime)s [WATCHDOG] %(message)s")
_file_handler = logging.FileHandler("log_watchdog.txt", encoding="utf-8")
_file_handler.setFormatter(_log_formatter)
_console_queue = queue.SimpleQueue()
_console_queue_handler = QueueHandler(_console_queue)
_console_stream_handler = logging.StreamHandler()
_console_stream_handler.setFormatter(_log_formatter)
_console_listener = QueueListener(
    _console_queue,
    _console_stream_handler,
    respect_handler_level=True,
)
_console_listener.start()
log = logging.getLogger("watchdog")
log.setLevel(logging.INFO)
log.propagate = False
log.addHandler(_file_handler)
log.addHandler(_console_queue_handler)

if CONSOLE_GUARD.protected:
    log.info(
        f"🖥️ Console freeze protection active | mode={CONSOLE_GUARD.reason}"
    )
else:
    log.warning(
        f"⚠️ QuickEdit API guard unavailable | reason={CONSOLE_GUARD.reason}; "
        "watchdog console remains asynchronous"
    )

# ── State ────────────────────────────────────────────────────────────────────
processes      = {}    # {name: subprocess.Popen}
start_times    = {}    # {name: float}  — وقت آخر تشغيل
restart_counts = {}    # {name: [timestamps]}  — لحساب restarts/hour
stop_event     = threading.Event()
_live_log_thread = None


# ── Safe live Telegram display ──────────────────────────────────────────────
# Bot stdout stays detached from the Watchdog console. Instead, this mirror
# tails the authoritative per-bot log files and forwards only Telegram receipt
# entries to the asynchronous console queue. A selected/frozen CMD window can
# therefore delay display, but can never suspend a bot or the monitor loop.
_LIVE_MESSAGE_MARKERS = (
    "📩 [",
    "📥 [",
    "📸 Zone screenshot confirmed",
)
_LOG_ENTRY_START = re.compile(
    r"^\d{4}-\d{2}-\d{2} "
    r"\d{2}:\d{2}:\d{2},\d{3} "
    r"\[(?:DEBUG|INFO|WARNING|ERROR|CRITICAL)\] "
)


def _live_message_payload(entry: str, bot_tag: str):
    """Return a bounded Watchdog-console payload for a Telegram log entry."""
    text = str(entry or "").rstrip()
    if not text or not any(marker in text for marker in _LIVE_MESSAGE_MARKERS):
        return None
    text = _LOG_ENTRY_START.sub("", text, count=1)
    if len(text) > 1200:
        text = text[:1197].rstrip() + "..."
    return f"📨 [{bot_tag}] {text}"


def _emit_console_only(message: str, level=logging.INFO):
    """Queue a display record without duplicating it in log_watchdog.txt."""
    try:
        record = log.makeRecord(
            log.name,
            level,
            __file__,
            0,
            str(message),
            (),
            None,
        )
        _console_queue.put_nowait(record)
    except Exception:
        pass


def _flush_live_entry(state: dict, bot_tag: str):
    lines = state.get("pending") or []
    state["pending"] = []
    state["pending_since"] = 0.0
    if not lines:
        return
    payload = _live_message_payload("".join(lines), bot_tag)
    if payload:
        _emit_console_only(payload)


def _live_log_mirror_loop():
    """Tail new Telegram entries from all bot logs without blocking trading."""
    states = {}
    for bot in BOTS:
        path = os.path.join(
            MYBOT_DIR, f"log_{bot['tag'].lower()}.txt"
        )
        try:
            initial_stat = os.stat(path)
            initial_offset = initial_stat.st_size
            initial_identity = (
                initial_stat.st_dev,
                initial_stat.st_ino,
            )
        except (FileNotFoundError, PermissionError, OSError):
            initial_offset = 0
            initial_identity = None
        states[bot["tag"]] = {
            "path": path,
            "offset": initial_offset,
            "identity": initial_identity,
            "partial_bytes": b"",
            "pending": [],
            "pending_since": 0.0,
        }

    while not stop_event.is_set():
        now = time.monotonic()
        for bot_tag, state in states.items():
            path = state["path"]
            try:
                path_stat = os.stat(path)
                path_identity = (path_stat.st_dev, path_stat.st_ino)
                rotated = (
                    state.get("identity") not in (None, path_identity)
                    or path_stat.st_size < int(state.get("offset") or 0)
                )
                if rotated:
                    _flush_live_entry(state, bot_tag)
                    state["offset"] = 0
                    state["partial_bytes"] = b""
                state["identity"] = path_identity

                if path_stat.st_size > int(state.get("offset") or 0):
                    # Open/read/close on every short poll. Keeping a log open can
                    # block RotatingFileHandler.rename on Windows.
                    with open(path, "rb") as source:
                        source.seek(int(state.get("offset") or 0))
                        chunk = source.read()
                        state["offset"] = source.tell()
                    data = bytes(state.get("partial_bytes") or b"") + chunk
                    complete_lines = data.split(b"\n")
                    state["partial_bytes"] = complete_lines.pop()
                    for raw_line in complete_lines:
                        line = (raw_line + b"\n").decode(
                            "utf-8",
                            errors="replace",
                        )
                        if _LOG_ENTRY_START.match(line):
                            _flush_live_entry(state, bot_tag)
                            state["pending"] = [line]
                            state["pending_since"] = now
                        elif state.get("pending"):
                            state["pending"].append(line)
                            state["pending_since"] = now

                if (
                    state.get("pending")
                    and now - float(state.get("pending_since") or now) >= 0.35
                ):
                    _flush_live_entry(state, bot_tag)
            except (FileNotFoundError, PermissionError, OSError, ValueError):
                state["identity"] = None

        stop_event.wait(0.20)

    for bot_tag, state in states.items():
        _flush_live_entry(state, bot_tag)


def _start_live_log_mirror():
    global _live_log_thread
    if _live_log_thread is not None and _live_log_thread.is_alive():
        return
    _live_log_thread = threading.Thread(
        target=_live_log_mirror_loop,
        name="watchdog-live-telegram",
        daemon=True,
    )
    _live_log_thread.start()
    log.info(
        "📺 Safe live Telegram display active | "
        "source=per-bot logs console=async"
    )


# ════════════════════════════════════════════════════════════════════════════
def start_bot(bot: dict) -> ManagedProcess:
    """يشغّل البوت أو يتبنّى نسخة حقيقية موجودة بدل عمل restart loop."""
    name = bot["name"]
    tag = bot["tag"]
    script = os.path.join(MYBOT_DIR, bot["file"])
    pid_file = os.path.join(MYBOT_DIR, "run", f"bot_{tag}.pid")

    # لو فيه بوت حقيقي شغال بنفس السكربت، تبنّاه ولا تفتح نسخة ثانية.
    existing = find_valid_owner(pid_file, script)
    if existing is not None:
        start_times[name] = time.time()
        log.info(f"♻️  {name} adopted existing process (PID {existing.pid})")
        return ManagedProcess.from_psutil(existing, script)

    # أي PID file لا يخص نفس python script يعتبر stale ويُحذف تلقائيًا.
    if remove_stale_lock(pid_file, script):
        log.warning(f"🧹 {name}: stale/wrong PID lock removed automatically")

    # Never let seven trading event loops share the Watchdog console handle.
    # Each bot keeps its normal structured log file; early prints/tracebacks go
    # to a small per-bot raw console log for diagnostics.
    child_env = os.environ.copy()
    child_env["MYBOT_WATCHDOG_CHILD"] = "1"
    child_env.setdefault("PYTHONIOENCODING", "utf-8")
    child_env.setdefault("PYTHONUTF8", "1")
    console_log_path = os.path.join(
        MYBOT_DIR, f"log_{tag.lower()}_console.txt"
    )
    creation_flags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if os.name == "nt"
        else 0
    )
    with open(console_log_path, "ab", buffering=0) as console_output:
        popen = subprocess.Popen(
            [PYTHON, script],
            cwd=MYBOT_DIR,
            stdin=subprocess.DEVNULL,
            stdout=console_output,
            stderr=subprocess.STDOUT,
            env=child_env,
            creationflags=creation_flags,
            close_fds=True,
        )
    proc = ManagedProcess.from_popen(popen, script)
    start_times[name] = time.time()
    log.info(f"▶️  {name} started (PID {proc.pid})")
    return proc


def stop_bot(name: str):
    """يوقف بوت بشكل نظيف"""
    proc = processes.get(name)
    if not proc: return
    try:
        proc.terminate()
        proc.wait(timeout=10)
        log.info(f"⏹️  {name} stopped")
    except subprocess.TimeoutExpired:
        proc.kill()
        log.warning(f"🔪 {name} force-killed")
    except Exception as e:
        log.warning(f"⚠️ stop {name}: {e}")


def monitor_loop():
    """
    الـ loop الرئيسي — non-blocking:
    بيـ tick كل TICK ثانية، وبيجدول إعادة التشغيل (مش بيعمل sleep حاجب)
    عشان سقوط/تعليق بوت واحد ماـيوقفش مراقبة باقي البوتات.
    """
    import json as _wj
    HEARTBEAT_TIMEOUT = 120  # لو البوت مش بعت heartbeat في 2 دقيقة → restart
    TICK = 5                 # فحص خفيف كل 5s (غير حاجب)
    next_restart = {}        # {name: ts الموعد المجدول لإعادة التشغيل}
    _last_health = 0.0

    while not stop_event.is_set():
        loop_now = time.time()
        telegram_health = {}
        for bot in BOTS:
            name = bot["name"]
            tag  = bot["tag"]
            proc = processes.get(name)

            # هل البوت شغال على مستوى الـ process؟
            if proc and proc.poll() is None:
                # ── Heartbeat Check — فقط لو البوت شغال أكتر من 3 دقايق ──────
                bot_uptime = time.time() - start_times.get(name, time.time())
                hb_file = os.path.join(MYBOT_DIR, f"heartbeat_{tag}.json")
                if bot_uptime > 180 and os.path.exists(hb_file):
                    try:
                        hb = _wj.loads(open(hb_file).read())
                        hb_age = time.time() - hb.get("ts", time.time())
                        telegram_health[name] = str(
                            hb.get("telegram_freshness") or "UNKNOWN"
                        ).upper()
                        if hb_age > HEARTBEAT_TIMEOUT:
                            log.error(
                                f"💀 {name} alive لكن معلق! "
                                f"آخر heartbeat منذ {hb_age:.0f}s > {HEARTBEAT_TIMEOUT}s — forcing restart")
                            try: proc.kill()
                            except Exception as _ke: log.debug(f"kill: {_ke}")
                            processes[name] = None
                            start_times.pop(name, None)
                    except Exception as _he:
                        log.debug(f"heartbeat read {name}: {_he}")

                # ── Worker Heartbeat Check (parser + executor) ────────────────
                # لو worker_parser أو worker_executor ماتوا → البوت الرئيسي مش هيعرف
                for wtype in ("parser", "executor"):
                    # ابحث عن أي heartbeat للـ worker ده
                    import glob
                    wfiles = glob.glob(
                        os.path.join(MYBOT_DIR, f"heartbeat_{wtype}_{tag}_*.json"))
                    for wf in wfiles:
                        try:
                            whb = _wj.loads(open(wf).read())
                            whb_age = time.time() - whb.get("ts", time.time())
                            wid = whb.get("worker", "?")
                            if whb_age > HEARTBEAT_TIMEOUT * 2:  # أطول للـ workers
                                log.warning(
                                    f"⚠️ Worker {wtype.upper()} [{wid}] لـ {name} "
                                    f"مش شغال! آخر heartbeat: {whb_age:.0f}s")
                        except Exception as _we:
                            log.debug(f"worker hb {wf}: {_we}")

                continue  # شغال تمام

            # ── البوت وقع أو مش موجود ─────────────────────────────────────────
            now_ts = loop_now
            sched  = next_restart.get(name)

            # (1) فيه إعادة تشغيل مجدولة لسه ماجتش → استنى (من غير حجب باقي البوتات)
            if sched is not None and now_ts < sched:
                continue

            # (2) حان وقت إعادة التشغيل المجدولة
            if sched is not None and now_ts >= sched:
                next_restart.pop(name, None)
                if not stop_event.is_set():
                    processes[name] = start_bot(bot)
                continue

            # (3) أول اكتشاف للسقوط → احسب الـ backoff وجدول إعادة التشغيل
            exit_code = proc.poll() if proc else None
            uptime    = now_ts - start_times.get(name, 0)
            if exit_code is not None:
                log.warning(f"💥 {name} exited (code={exit_code}, uptime={uptime:.0f}s)")

            restart_counts.setdefault(name, [])
            restart_counts[name] = [t for t in restart_counts[name] if now_ts - t < 3600]
            restarts_this_hour   = len(restart_counts[name])

            if restarts_this_hour >= MAX_RESTARTS_HOUR:
                log.error(f"🚨 {name} crashed {restarts_this_hour}x/hour — SUSPENDED for 10 min!")
                next_restart[name]   = now_ts + 600   # تعليق غير حاجب
                restart_counts[name] = []             # reset counter
                continue

            delay = min(RESTART_DELAY * (2 ** min(restarts_this_hour, 5)), MAX_BACKOFF)
            if uptime < MIN_UPTIME:
                delay = max(delay, 60)
            log.info(f"🔄 {name} restart scheduled in {delay}s (attempt {restarts_this_hour+1}/hour)")
            restart_counts[name].append(now_ts)
            next_restart[name] = now_ts + delay       # جدولة غير حاجبة

        # Health report كل HEALTH_INTERVAL (مش كل tick)
        if loop_now - _last_health >= HEALTH_INTERVAL:
            running = [n for n, p in processes.items() if p is not None and p.poll() is None]
            stale = [
                f"{name}:{state}"
                for name, state in telegram_health.items()
                if state in ("STALE", "RECOVERING")
            ]
            telegram_text = (
                f" | Telegram freshness ⚠️ {stale}"
                if stale
                else " | Telegram freshness OK"
            )
            log.info(
                f"💓 Health: {len(running)}/{len(BOTS)} bots running — "
                f"{running}{telegram_text}"
            )
            _last_health = loop_now

        stop_event.wait(TICK)


def shutdown(signum=None, frame=None):
    """إيقاف كل البوتات بشكل نظيف"""
    log.info("🛑 Shutdown signal received — stopping all bots...")
    stop_event.set()
    for name in list(processes.keys()):
        stop_bot(name)
    log.info("✅ All bots stopped. Watchdog exiting.")
    sys.exit(0)


# ════════════════════════════════════════════════════════════════════════════
def main():
    log.info("=" * 60)
    log.info(f"  MYBOT Watchdog — FINAL175")
    log.info(f"  Dir   : {MYBOT_DIR}")
    log.info(f"  Python: {PYTHON}")
    log.info(f"  Bots  : {[b['name'] for b in BOTS]}")
    log.info("=" * 60)
    _start_live_log_mirror()

    # Ctrl+C → shutdown نظيف
    signal.signal(signal.SIGINT,  shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    # ابدأ كل البوتات
    for bot in BOTS:
        processes[bot["name"]] = start_bot(bot)
        # v27: فاصل 20ث بين كل بوت (كان 3ث) — على 2 كور، إطلاق الـ7 مع بعض
        # (تيليجرام + تيرمينال + تاريخ لكل واحد) كان بيثبّت الـ CPU على 100%
        # ويرجّع تجمدات الـ MT5. التتابع بيوزّع الحمل: إقلاع كامل ~2.5 دقيقة
        # بس مستقر — أحسن من إقلاع "سريع" بيخنق نفسه.
        time.sleep(20)

    log.info("✅ All bots launched — monitoring started")

    # Monitor loop
    monitor_loop()


if __name__ == "__main__":
    # Robust watchdog lock: PID reuse لا يمنع التشغيل بالغلط.
    _PID_FILE = os.path.join(MYBOT_DIR, "watchdog.pid")
    _locked, _existing = acquire_lock(_PID_FILE, os.path.abspath(__file__), "WATCHDOG")
    if not _locked:
        print(f"❌ Watchdog بالفعل شغّال فعليًا (PID {getattr(_existing, 'pid', '?')})")
        sys.exit(1)
    main()
