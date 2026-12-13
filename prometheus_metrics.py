"""
prometheus_metrics.py — Unified Prometheus Metrics
pip install prometheus_client

تشغيل:
  from prometheus_metrics import start_metrics_server
  start_metrics_server(port=8000)

متابعة:
  http://localhost:8000/metrics
"""

try:
    from prometheus_client import (
        Counter, Gauge, Histogram, start_http_server
    )
    HAS_PROMETHEUS = True
except ImportError:
    HAS_PROMETHEUS = False

import logging
log = logging.getLogger("prometheus_metrics")


def _noop(*a, **k): return None


if HAS_PROMETHEUS:
    # ── Counters ──────────────────────────────────────────────────────────
    orders_sent     = Counter("orders_sent_total",     "Total orders sent")
    orders_failed   = Counter("orders_failed_total",   "Total failed orders")
    sl_updates      = Counter("sl_updates_total",      "Total SL updates")
    mt5_reconnects  = Counter("mt5_reconnects_total",  "Total MT5 reconnects")
    worker_crashes  = Counter("worker_crashes_total",  "Total worker crashes")
    signals_total   = Counter("signals_total",         "Total signals received")
    signals_exec    = Counter("signals_executed_total","Total signals executed")
    dlq_writes      = Counter("dlq_writes_total",      "Dead letter queue writes")
    cb_trips        = Counter("circuit_breaker_trips_total", "Circuit breaker trips")

    # ── Gauges ───────────────────────────────────────────────────────────
    active_positions = Gauge("active_positions",  "Current open positions")
    queue_size       = Gauge("queue_size",         "Signal queue size")
    mt5_alive        = Gauge("mt5_alive",          "MT5 health (1=alive)")
    daily_pnl        = Gauge("daily_pnl_usd",      "Today P&L in USD")
    balance          = Gauge("balance_usd",         "Account balance")

    # ── Histograms ───────────────────────────────────────────────────────
    execution_latency = Histogram(
        "execution_latency_ms",
        "Order execution latency",
        buckets=[50, 100, 200, 500, 1000, 3000, 10000])

    parse_latency = Histogram(
        "parse_latency_ms",
        "Signal parse latency",
        buckets=[50, 100, 200, 500, 1000, 5000])

else:
    # Stub objects لو prometheus_client مش موجود
    class _Stub:
        def inc(self, *a, **k): pass
        def set(self, *a, **k): pass
        def observe(self, *a, **k): pass

    orders_sent = orders_failed = sl_updates = mt5_reconnects = _Stub()
    worker_crashes = signals_total = signals_exec = dlq_writes = _Stub()
    cb_trips = active_positions = queue_size = mt5_alive = _Stub()
    daily_pnl = balance = execution_latency = parse_latency = _Stub()


def start_metrics_server(port: int = 8000):
    if not HAS_PROMETHEUS:
        log.warning("⚠️ prometheus_client مش موجود — pip install prometheus_client")
        return
    try:
        start_http_server(port)
        log.info(f"📊 Prometheus metrics: http://localhost:{port}/metrics")
    except Exception as e:
        log.error(f"❌ Prometheus start failed: {e}")
