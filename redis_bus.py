"""
redis_bus.py — MYBOT Redis Message Bus
──────────────────────────────────────
وسيط الرسائل بين:
  Telegram Listener → Redis Stream → Parser Workers → Execution Workers

Features:
  ✅ Redis Streams (XADD/XREAD)
  ✅ Consumer Groups (لو فيه أكتر من worker)
  ✅ Automatic ACK + Dead Letter
  ✅ Fallback to SQLite Queue لو Redis مش موجود
  ✅ Per-bot streams
"""

import json, time, logging, os
from typing import Optional, Dict, Any

log = logging.getLogger("mybot.redis_bus")

# ── Stream names ───────────────────────────────────────────────────────────────
def stream_raw(bot_tag: str)    -> str: return f"mybot:raw:{bot_tag}"
def stream_parsed(bot_tag: str) -> str: return f"mybot:parsed:{bot_tag}"
def stream_dlq(bot_tag: str)    -> str: return f"mybot:dlq:{bot_tag}"

CONSUMER_GROUP_PARSER = "parsers"
CONSUMER_GROUP_EXEC   = "executors"

# ──────────────────────────────────────────────────────────────────────────────
class RedisBus:
    """
    Redis Streams wrapper مع fallback تلقائي لـ SQLite
    """
    def __init__(self, host="localhost", port=6379, db=0,
                 password: Optional[str] = None):
        self._r = None
        self._available = False
        try:
            try:
                import redis as _redis
            except ImportError:
                # FIX (نقطة 10): مكنش ينفع نثبّت redis وقت التشغيل (كان ممكن يعلّق
                # البوت أو يفشل بدون إنترنت أو يغيّر بيئة السيرفر فجأة). دلوقتي:
                # نحذّر ونفصل Redis بأمان — البوت يكمّل في الوضع المحلي (local).
                # لتفعيل Redis: pip install redis (مرة واحدة، يدوي، قبل التشغيل).
                log.warning("⚠️ مكتبة redis مش متثبّتة — Redis متعطّل (الوضع المحلي شغّال عادي). "
                            "للتفعيل: pip install redis")
                self._available = False
                self._r = None
                return
            self._r = _redis.Redis(host=host, port=port, db=db,
                                   password=password, decode_responses=True,
                                   socket_connect_timeout=3,
                                   socket_timeout=5)
            self._r.ping()
            self._available = True
            log.info(f"✅ Redis connected: {host}:{port}")
        except Exception as e:
            log.warning(f"⚠️ Redis unavailable ({e}) — using SQLite fallback")

    @property
    def available(self) -> bool:
        return self._available

    def ensure_groups(self, bot_tag: str):
        """إنشاء Consumer Groups لو مش موجودة"""
        if not self._available: return
        for stream, group in [
            (stream_raw(bot_tag),    CONSUMER_GROUP_PARSER),
            (stream_parsed(bot_tag), CONSUMER_GROUP_EXEC),
        ]:
            try:
                self._r.xgroup_create(stream, group, id='0', mkstream=True)
            except Exception as e:
                if "BUSYGROUP" not in str(e):
                    log.debug(f"group create: {e}")

    # ── Publisher ──────────────────────────────────────────────────────────────
    def publish_raw(self, bot_tag: str, ch_id: int, ch_name: str,
                    text: str, is_edited: bool, recv_ts: float,
                    priority: int = 5) -> Optional[str]:
        """
        Telegram Listener يستدعيها فوراً — لا parsing هنا
        يرجع message_id من Redis
        """
        if not self._available: return None
        try:
            # تحقق إن Redis يدعم Streams (5.0+)
            if not getattr(self, '_streams_ok', None):
                try:
                    info = self._r.info('server')
                    ver = info.get('redis_version','0')
                    self._streams_ok = tuple(int(x) for x in ver.split('.')[:2]) >= (5, 0)
                except Exception:
                    self._streams_ok = False
            if not self._streams_ok:
                log.debug("Redis Streams not supported — local queue mode")
                return None
            msg_id = self._r.xadd(
                stream_raw(bot_tag),
                {
                    "bot":       bot_tag,
                    "ch_id":     ch_id,
                    "ch_name":   ch_name,
                    "text":      text[:1000],
                    "is_edited": "1" if is_edited else "0",
                    "recv_ts":   recv_ts,
                    "priority":  priority,
                },
                maxlen=5000,   # احتفظ بآخر 5000 رسالة
            )
            log.debug(f"Redis publish raw: {msg_id} | {ch_name}")
            return msg_id
        except Exception as e:
            log.warning(f"⚠️ Redis publish error: {e}")
            return None

    def publish_parsed(self, bot_tag: str, sig: dict,
                       raw_msg_id: str, recv_ts: float) -> Optional[str]:
        """Parser Worker يستدعيها بعد parsing ناجح"""
        if not self._available: return None
        try:
            msg_id = self._r.xadd(
                stream_parsed(bot_tag),
                {
                    "bot":        bot_tag,
                    "sig":        json.dumps(sig),
                    "raw_msg_id": raw_msg_id,
                    "recv_ts":    recv_ts,
                    "parse_ts":   time.time(),
                },
                maxlen=2000,
            )
            return msg_id
        except Exception as e:
            log.warning(f"⚠️ Redis publish_parsed: {e}")
            return None

    def publish_dlq(self, bot_tag: str, reason: str,
                    data: dict, raw_msg_id: str = "?"):
        """Dead Letter — رسائل فشل parsing أو execution"""
        if not self._available: return
        try:
            self._r.xadd(
                stream_dlq(bot_tag),
                {
                    "bot":     bot_tag,
                    "reason":  reason,
                    "data":    json.dumps(data)[:2000],
                    "raw_id":  raw_msg_id,
                    "ts":      time.time(),
                },
                maxlen=1000,
            )
        except Exception as e:
            log.debug(f"DLQ write: {e}")

    # ── Consumer ───────────────────────────────────────────────────────────────
    def read_raw(self, bot_tag: str, consumer_id: str = "w1",
                 count: int = 10, block_ms: int = 1000) -> list:
        """Parser Worker يقرأ من raw stream"""
        return self._read_group(
            stream_raw(bot_tag), CONSUMER_GROUP_PARSER,
            consumer_id, count, block_ms)

    def read_parsed(self, bot_tag: str, consumer_id: str = "w1",
                    count: int = 10, block_ms: int = 1000) -> list:
        """Execution Worker يقرأ من parsed stream"""
        return self._read_group(
            stream_parsed(bot_tag), CONSUMER_GROUP_EXEC,
            consumer_id, count, block_ms)

    def _read_group(self, stream, group, consumer_id,
                    count, block_ms) -> list:
        if not self._available: return []
        try:
            result = self._r.xreadgroup(
                group, consumer_id, {stream: ">"},
                count=count, block=block_ms)
            if not result: return []
            return result[0][1]  # [(msg_id, {fields}), ...]
        except Exception as e:
            log.debug(f"read_group: {e}")
            return []

    def ack(self, bot_tag: str, stream_type: str,
            msg_id: str):
        """تأكيد معالجة الرسالة — يمنع إعادة المعالجة"""
        if not self._available: return
        stream = (stream_raw(bot_tag) if stream_type == "raw"
                  else stream_parsed(bot_tag))
        group  = (CONSUMER_GROUP_PARSER if stream_type == "raw"
                  else CONSUMER_GROUP_EXEC)
        try:
            self._r.xack(stream, group, msg_id)
        except Exception as e:
            log.debug(f"ack: {e}")

    # ── Metrics ────────────────────────────────────────────────────────────────
    def queue_lengths(self, bot_tag: str) -> Dict[str, int]:
        """حجم كل stream"""
        if not self._available: return {}
        try:
            return {
                "raw":    self._r.xlen(stream_raw(bot_tag)),
                "parsed": self._r.xlen(stream_parsed(bot_tag)),
                "dlq":    self._r.xlen(stream_dlq(bot_tag)),
            }
        except Exception as _e:
            return {}

    def pending_counts(self, bot_tag: str) -> Dict[str, int]:
        """رسايل في process ولم يتم الـ ACK عليها"""
        if not self._available: return {}
        try:
            raw = self._r.xpending(
                stream_raw(bot_tag), CONSUMER_GROUP_PARSER)
            parsed = self._r.xpending(
                stream_parsed(bot_tag), CONSUMER_GROUP_EXEC)
            return {
                "raw_pending":    raw.get("pending", 0) if raw else 0,
                "parsed_pending": parsed.get("pending", 0) if parsed else 0,
            }
        except Exception as _e:
            return {}


    def guard_execution(self, exec_id: str, ttl_sec: int = 30) -> bool:
        """
        True = مسموح بالتنفيذ (لم يُنفَّذ بعد)
        False = مكرر (تم تنفيذه في الـ TTL الأخير)
        """
        if not self._available: return True
        try:
            key = f"exec_guard:{exec_id}"
            result = self._r.set(key, 1, nx=True, ex=ttl_sec)
            return result is not None
        except Exception as _ge:
            log.debug(f"guard_execution: {_ge}")
            return True  # لو Redis فشل → اسمح بالتنفيذ


# ── SQLite Fallback Queue (لو Redis مش موجود) ──────────────────────────────────
class _SQLiteFallbackBus:
    """
    Fallback حقيقي بـ SQLite لما Redis مش متاح.
    يُستخدم تلقائياً من get_bus() لو Redis فشل.
    """
    def __init__(self, db_path: str = "mybot_fallback.db"):
        import sqlite3
        self._db_path = db_path
        self._available = True
        con = sqlite3.connect(db_path)
        con.execute("""CREATE TABLE IF NOT EXISTS queue (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            bot_tag  TEXT,
            stream   TEXT,
            data     TEXT,
            ts       REAL,
            acked    INTEGER DEFAULT 0
        )""")
        con.commit(); con.close()
        log.info(f"📦 SQLite fallback queue: {db_path}")

    @property
    def available(self) -> bool: return self._available

    def ensure_groups(self, bot_tag: str): pass  # SQLite مش بيحتاج groups

    def publish_raw(self, bot_tag, ch_id, ch_name, text, is_edited, recv_ts, priority=5):
        return self._insert(bot_tag, "raw", json.dumps({
            "ch_id": ch_id, "ch_name": ch_name, "text": text[:1000],
            "is_edited": "1" if is_edited else "0", "recv_ts": recv_ts}))

    def publish_parsed(self, bot_tag, sig, raw_msg_id, recv_ts):
        return self._insert(bot_tag, "parsed", json.dumps({"sig": json.dumps(sig), "recv_ts": recv_ts}))

    def publish_dlq(self, bot_tag, reason, data, raw_msg_id="?"):
        self._insert(bot_tag, "dlq", json.dumps({"reason": reason, "data": data}))

    def read_raw(self, bot_tag, consumer_id="w1", count=10, block_ms=1000):
        return self._read(bot_tag, "raw", count)

    def read_parsed(self, bot_tag, consumer_id="w1", count=10, block_ms=1000):
        return self._read(bot_tag, "parsed", count)

    def ack(self, bot_tag, stream_type, msg_id):
        try:
            import sqlite3
            con = sqlite3.connect(self._db_path)
            con.execute("UPDATE queue SET acked=1 WHERE id=?", (msg_id,))
            con.commit(); con.close()
        except Exception as e:
            log.debug(f"SQLite ack: {e}")

    def guard_execution(self, exec_id, ttl_sec=30): return True

    def queue_lengths(self, bot_tag): return {}
    def pending_counts(self, bot_tag): return {}

    def _insert(self, bot_tag, stream, data):
        try:
            import sqlite3
            con = sqlite3.connect(self._db_path)
            cur = con.execute(
                "INSERT INTO queue (bot_tag,stream,data,ts) VALUES (?,?,?,?)",
                (bot_tag, stream, data, time.time()))
            row_id = cur.lastrowid
            # ── Cap: زي maxlen في Redis — امنع نمو الـ DB بلا حدود ──
            # (مفيش consumer للـ workers في الوضع monolithic → لازم تقليم)
            con.execute(
                "DELETE FROM queue WHERE bot_tag=? AND stream=? AND id <= ?",
                (bot_tag, stream, row_id - 5000))
            con.commit(); con.close()
            return str(row_id)
        except Exception as e:
            log.debug(f"SQLite insert: {e}"); return None

    def _read(self, bot_tag, stream, count):
        try:
            import sqlite3
            con = sqlite3.connect(self._db_path)
            rows = con.execute(
                "SELECT id,data FROM queue WHERE bot_tag=? AND stream=? AND acked=0 "
                "ORDER BY id LIMIT ?", (bot_tag, stream, count)).fetchall()
            con.close()
            return [(str(r[0]), json.loads(r[1])) for r in rows]
        except Exception as e:
            log.debug(f"SQLite read: {e}"); return []

# ── Singleton ──────────────────────────────────────────────────────────────────
_bus = None

def get_bus():
    global _bus
    if _bus is None:
        candidate = RedisBus(
            host    = os.getenv("REDIS_HOST", "localhost"),
            port    = int(os.getenv("REDIS_PORT", "6379")),
            password= os.getenv("REDIS_PASSWORD", None),
        )
        if candidate.available:
            _bus = candidate
        else:
            log.warning("⚠️ Redis unavailable — falling back to SQLite queue")
            _bus = _SQLiteFallbackBus()
    return _bus
