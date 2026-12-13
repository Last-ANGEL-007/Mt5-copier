"""
worker_executor.py — MYBOT Execution Worker (معطّل)
─────────────────────────────────────────────────────
⛔ Workers disabled in this local-only build.
   Do not use worker_parser.py / worker_executor.py.
   استخدم: python watchdog.py

(محفوظ كمرجع فقط لو رجعنا لوضع publish/Redis مستقبلاً.)
"""

import argparse, asyncio, json, logging, os, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from redis_bus import get_bus
from dotenv import load_dotenv
load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [EXEC-%(name)s] %(message)s")
log = logging.getLogger("executor")


def _init_mt5_for_bot(bot_tag: str) -> bool:
    """يحمّل config البوت ويتصل بـ MT5"""
    try:
        bot_module = f"bot_{bot_tag.lower()}"
        import importlib
        mod = importlib.import_module(bot_module)
        import core_bot
        # FIX: كان بيحط CONFIG/CHANNELS بس — لكن connect_mt5() و place()
        # بيقروا من الـ globals (MT5_LOGIN/PASSWORD/SERVER/PATHS/LOT_SIZE...)
        # اللي كانت بتفضل فاضية → الاتصال كان بيفشل دايماً بـ "path not found"
        cfg = mod.CONFIG
        core_bot.CONFIG       = cfg
        core_bot.CHANNELS     = mod.CHANNELS
        core_bot.BOT_TAG      = cfg["tag"]
        core_bot.MT5_LOGIN    = cfg["login"]
        core_bot.MT5_PASSWORD = cfg["password"]
        core_bot.MT5_SERVER   = cfg["server"]
        core_bot.MT5_PATHS    = cfg["mt5_paths"]
        core_bot.LOT_SIZE     = cfg.get("lot_size", 0.01)
        core_bot.MAX_TRADES   = cfg.get("max_trades", 25)
        core_bot.MAX_DAILY_LOSS = cfg.get("max_daily_loss", 50.0)
        core_bot.MAX_TRADES_PER_CHANNEL = cfg.get("max_trades_per_channel", 3)
        core_bot.MAX_RISK_PCT   = cfg.get("risk_pct", 1.0)
        core_bot.MAX_TRADE_LOSS = cfg.get("max_trade_loss", 15.0)
        core_bot.ALLOWED_SYMBOLS = cfg.get("allowed_symbols", None)
        core_bot.GOLD_ONLY       = cfg.get("gold_only", False)
        core_bot.COMMENT_TO_CHANNEL = core_bot.build_comment_to_channel_map()
        return core_bot.connect_mt5()
    except Exception as e:
        log.error(f"MT5 init error: {e}")
        return False


def _execute_signal(sig: dict, ch_id: int) -> bool:
    """تنفيذ الصفقة على MT5"""
    try:
        from core_bot import place
        return bool(place(sig, ch_id))
    except Exception as e:
        log.error(f"execution error: {e}")
        return False


async def run_executor(bot_tag: str, worker_id: str = "w1"):
    bus = get_bus()
    if not bus.available:
        log.error("❌ Redis unavailable — executor cannot start")
        return

    bus.ensure_groups(bot_tag)

    if not _init_mt5_for_bot(bot_tag):
        log.error(f"❌ MT5 connect failed for {bot_tag}")
        return

    log.info(f"⚡ Executor Worker [{worker_id}] started for {bot_tag}")
    loop = asyncio.get_running_loop()

    # circuit breaker بسيط
    failures = []

    import json as _wehb_j
    _wehb_file = Path(f"heartbeat_executor_{bot_tag}_{worker_id}.json")

    while True:
        try:
            # Heartbeat
            _wehb_file.write_text(_wehb_j.dumps({
                "ts": time.time(), "bot": bot_tag,
                "worker": worker_id, "type": "executor"
            }))
            messages = bus.read_parsed(bot_tag, consumer_id=worker_id,
                                       count=3, block_ms=2000)
            for msg_id, fields in messages:
                recv_ts  = float(fields.get("recv_ts", time.time()))
                parse_ts = float(fields.get("parse_ts", time.time()))

                # Staleness check
                total_age_ms = int((time.time() - recv_ts) * 1000)
                if total_age_ms > 30_000:
                    log.warning(f"⏭️ Stale in exec queue: {total_age_ms}ms")
                    bus.ack(bot_tag, "parsed", msg_id)
                    continue

                try:
                    sig  = json.loads(fields.get("sig", "{}"))
                    meta = sig.pop("_meta", {})
                    ch_id = int(meta.get("ch_id", 0))
                except Exception as _je:
                    log.warning(f"sig parse: {_je}")
                    bus.ack(bot_tag, "parsed", msg_id)
                    continue

                # Circuit breaker
                now = time.time()
                failures = [t for t in failures if now - t < 30]
                if len(failures) >= 5:
                    log.error("🔴 Executor circuit breaker — pausing 60s")
                    await asyncio.sleep(60)
                    failures = []
                    continue

                t_exec = time.time()
                log.info(f"⚡ Executing: {sig.get('action','?')} "
                         f"{sig.get('symbol','?')} @ {sig.get('entry','?')}")

                result = await loop.run_in_executor(
                    None, _execute_signal, sig, ch_id)

                exec_ms = int((time.time() - t_exec) * 1000)

                if result:
                    log.info(f"✅ Executed in {exec_ms}ms | "
                             f"queue→exec={total_age_ms}ms")
                else:
                    log.warning(f"❌ Execution failed ({exec_ms}ms)")
                    failures.append(time.time())
                    bus.publish_dlq(bot_tag, "exec_failed",
                                    {"sig": sig, "bot": bot_tag},
                                    raw_msg_id=msg_id)

                bus.ack(bot_tag, "parsed", msg_id)

        except Exception as e:
            log.error(f"executor error: {e}")
            await asyncio.sleep(2)


if __name__ == "__main__":
    raise SystemExit("⛔ الـ workers معطّلين في النسخة local-only. استخدم: python watchdog.py")
    p = argparse.ArgumentParser()
    p.add_argument("--bot",       required=True, help="BOT_TAG e.g. EXNESS")
    p.add_argument("--worker-id", default="w1")
    args = p.parse_args()
    asyncio.run(run_executor(args.bot, args.worker_id))
