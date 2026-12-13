"""
health_metrics.py — MYBOT Health Metrics Layer
يسجل كل مقاييس الأداء في الوقت الفعلي
"""
import time
import json
import asyncio
import pathlib
from collections import defaultdict
from typing import Optional


class HealthMetrics:
    """
    Central metrics collector للبوت
    Thread-safe | JSON export | rolling averages
    """
    def __init__(self, bot_tag: str):
        self.bot_tag   = bot_tag
        self._start_ts = time.time()

        # ── Counters ──────────────────────────────────────────────────────
        self.orders_sent       = 0
        self.orders_failed     = 0
        self.orders_rejected   = 0   # retcode غير DONE
        self.sl_updates        = 0
        self.sl_failures       = 0
        self.reconnects        = 0
        self.worker_crashes    = 0
        self.signals_received  = 0
        self.signals_executed  = 0
        self.signals_spam      = 0
        self.signals_duplicate = 0
        self.dlq_writes        = 0
        self.cb_trips          = 0   # circuit breaker trips

        # ── Latency tracking (ms) ─────────────────────────────────────────
        self._exec_latencies   = []   # آخر 100 تنفيذ
        self._sl_latencies     = []
        self._queue_lags       = []
        self._parse_latencies  = []

        # ── Per-channel stats ─────────────────────────────────────────────
        self.channel_signals: dict = defaultdict(int)
        self.channel_errors:  dict = defaultdict(int)

    # ── Record methods ────────────────────────────────────────────────────
    def record_order(self, success: bool, latency_ms: float = 0,
                     retcode: int = 0):
        if success:
            self.orders_sent += 1
        else:
            self.orders_failed += 1
            if retcode and retcode not in (10004, 10006):  # not requote/busy
                self.orders_rejected += 1
        if latency_ms:
            self._exec_latencies = self._exec_latencies[-99:] + [latency_ms]

    def record_order_latency(self, latency_ms: float = 0):
        """Update execution latency without counting a second order."""
        if latency_ms:
            self._exec_latencies = self._exec_latencies[-99:] + [latency_ms]

    def record_sl_update(self, success: bool, latency_ms: float = 0):
        if success:
            self.sl_updates += 1
        else:
            self.sl_failures += 1
        if latency_ms:
            self._sl_latencies = self._sl_latencies[-99:] + [latency_ms]

    def record_signal(self, channel: str = "",
                      executed: bool = False,
                      spam: bool = False,
                      duplicate: bool = False,
                      queue_lag_ms: float = 0,
                      parse_ms: float = 0):
        self.signals_received += 1
        if executed:  self.signals_executed  += 1
        if spam:      self.signals_spam      += 1
        if duplicate: self.signals_duplicate += 1
        if channel:   self.channel_signals[channel] += 1
        if queue_lag_ms:
            self._queue_lags = self._queue_lags[-99:] + [queue_lag_ms]
        if parse_ms:
            self._parse_latencies = self._parse_latencies[-99:] + [parse_ms]

    def record_execution(self):
        """Mark an already-received Telegram signal as executed.

        ``record_signal(..., executed=True)`` also increments the receive count,
        so calling it after the initial receipt double-counts one message.
        """
        self.signals_executed += 1

    def record_reconnect(self):
        self.reconnects += 1

    def record_worker_crash(self, worker_name: str = ""):
        self.worker_crashes += 1

    def record_cb_trip(self):
        self.cb_trips += 1

    def record_dlq(self):
        self.dlq_writes += 1

    # ── Averages ──────────────────────────────────────────────────────────
    @staticmethod
    def _avg(lst): return round(sum(lst)/len(lst), 1) if lst else 0.0
    @staticmethod
    def _p99(lst):
        if not lst: return 0.0
        s = sorted(lst)
        return round(s[min(int(len(s)*0.99), len(s)-1)], 1)

    @property
    def exec_latency_avg(self) -> float: return self._avg(self._exec_latencies)
    @property
    def exec_latency_p99(self) -> float: return self._p99(self._exec_latencies)
    @property
    def queue_lag_avg(self)   -> float: return self._avg(self._queue_lags)
    @property
    def parse_latency_avg(self) -> float: return self._avg(self._parse_latencies)

    # ── Summary ───────────────────────────────────────────────────────────
    def summary(self) -> str:
        uptime = int(time.time() - self._start_ts)
        h, m   = uptime//3600, (uptime%3600)//60
        return (
            f"📊 [{self.bot_tag}] uptime={h}h{m}m | "
            f"signals={self.signals_received} exec={self.signals_executed} "
            f"spam={self.signals_spam} dup={self.signals_duplicate} | "
            f"orders={self.orders_sent} fail={self.orders_failed} | "
            f"sl_ok={self.sl_updates} sl_fail={self.sl_failures} | "
            f"reconnects={self.reconnects} cb={self.cb_trips} "
            f"crashes={self.worker_crashes} | "
            f"lat_avg={self.exec_latency_avg}ms "
            f"lat_p99={self.exec_latency_p99}ms "
            f"queue={self.queue_lag_avg}ms"
        )

    def to_dict(self) -> dict:
        return {
            "bot":              self.bot_tag,
            "ts":               time.time(),
            "uptime_sec":       int(time.time() - self._start_ts),
            "orders_sent":      self.orders_sent,
            "orders_failed":    self.orders_failed,
            "orders_rejected":  self.orders_rejected,
            "sl_updates":       self.sl_updates,
            "sl_failures":      self.sl_failures,
            "reconnects":       self.reconnects,
            "worker_crashes":   self.worker_crashes,
            "signals_received": self.signals_received,
            "signals_executed": self.signals_executed,
            "signals_spam":     self.signals_spam,
            "signals_duplicate":self.signals_duplicate,
            "dlq_writes":       self.dlq_writes,
            "cb_trips":         self.cb_trips,
            "exec_lat_avg_ms":  self.exec_latency_avg,
            "exec_lat_p99_ms":  self.exec_latency_p99,
            "queue_lag_avg_ms": self.queue_lag_avg,
            "parse_lat_avg_ms": self.parse_latency_avg,
            "top_channels":     dict(
                sorted(self.channel_signals.items(),
                       key=lambda x: x[1], reverse=True)[:5]),
        }

    def export_json(self, path: Optional[str] = None) -> str:
        data  = json.dumps(self.to_dict(), ensure_ascii=False, indent=2)
        fpath = path or f"metrics_{self.bot_tag}.json"
        try:
            pathlib.Path(fpath).write_text(data, encoding="utf-8")
        except Exception as _e:
            pass
        return data


# ── Singleton per bot ─────────────────────────────────────────────────────
_metrics_instance: Optional[HealthMetrics] = None

def get_metrics(bot_tag: str = "") -> HealthMetrics:
    global _metrics_instance
    if _metrics_instance is None:
        _metrics_instance = HealthMetrics(bot_tag)
    return _metrics_instance


async def metrics_reporter(bot_tag: str, interval: int = 300):
    """يطبع summary كل 5 دقايق ويحفظ JSON"""
    import logging
    log = logging.getLogger(f"metrics.{bot_tag}")
    while True:
        await asyncio.sleep(interval)
        m = get_metrics(bot_tag)
        log.info(m.summary())
        m.export_json()
