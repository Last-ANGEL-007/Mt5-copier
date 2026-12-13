"""
worker_parser.py — MYBOT Parser Worker (معطّل)
───────────────────────────────────────────────
⛔ Workers disabled in this local-only build.
   Do not use worker_parser.py / worker_executor.py.
   استخدم: python watchdog.py

(محفوظ كمرجع فقط لو رجعنا لوضع publish/Redis مستقبلاً.)
"""

import argparse, asyncio, json, logging, os, sys, time
import pathlib
from pathlib import Path

# إضافة مسار البوت
sys.path.insert(0, str(Path(__file__).parent))

from redis_bus import get_bus
from dotenv import load_dotenv
load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [PARSER-%(name)s] %(message)s")
log = logging.getLogger("worker")


def _parse_signal_sync(text: str, gold_sym: str, ch_name: str) -> dict | None:
    """استدعاء claude_parse_signal من core_bot"""
    try:
        from core_bot import claude_parse_signal
        return claude_parse_signal(text, gold_sym, ch_name)
    except Exception as e:
        log.warning(f"parse error: {e}")
        return None


async def run_parser(bot_tag: str, worker_id: str, gold_sym: str = "XAUUSD"):
    bus = get_bus()
    if not bus.available:
        log.error("❌ Redis unavailable — parser worker cannot start")
        return

    bus.ensure_groups(bot_tag)
    log.info(f"🔄 Parser Worker [{worker_id}] started for {bot_tag}")

    loop = asyncio.get_running_loop()

    import json as _wphb_j
    _wphb_file = pathlib.Path(f"heartbeat_parser_{bot_tag}_{worker_id}.json")

    while True:
        try:
            # Heartbeat
            _wphb_file.write_text(_wphb_j.dumps({
                "ts": time.time(), "bot": bot_tag,
                "worker": worker_id, "type": "parser"
            }))
            messages = bus.read_raw(bot_tag, consumer_id=worker_id,
                                    count=5, block_ms=2000)
            for msg_id, fields in messages:
                recv_ts  = float(fields.get("recv_ts", time.time()))
                text     = fields.get("text", "")
                ch_name  = fields.get("ch_name", "?")
                ch_id    = fields.get("ch_id", "0")
                is_edit  = fields.get("is_edited", "0") == "1"

                # Staleness check — تجاهل إشارات قديمة
                age_ms = int((time.time() - recv_ts) * 1000)
                if age_ms > 30_000:
                    log.warning(f"⏭️ Stale in parser queue: {age_ms}ms — skip")
                    bus.ack(bot_tag, "raw", msg_id)
                    continue

                t_parse = time.time()
                log.info(f"📝 Parsing: [{ch_name}] text={text[:80]}")

                # Parse في thread منفصل
                sig = await asyncio.wait_for(
                    loop.run_in_executor(
                        None, _parse_signal_sync, text, gold_sym, ch_name),
                    timeout=10.0)

                parse_ms = int((time.time() - t_parse) * 1000)

                if sig:
                    sig["_meta"] = {
                        "ch_id":    ch_id,
                        "ch_name":  ch_name,
                        "is_edited": is_edit,
                        "parse_ms": parse_ms,
                    }
                    pub_id = bus.publish_parsed(bot_tag, sig,
                                                raw_msg_id=msg_id,
                                                recv_ts=recv_ts)
                    log.info(f"✅ Parsed → {sig.get('action','?')} "
                             f"{sig.get('symbol','?')} @ {sig.get('entry','?')} "
                             f"({parse_ms}ms) → {pub_id}")
                else:
                    bus.publish_dlq(bot_tag, "no_signal",
                                    {"text": text[:300], "ch": ch_name},
                                    raw_msg_id=msg_id)

                bus.ack(bot_tag, "raw", msg_id)

        except asyncio.TimeoutError:
            log.warning("⏰ Parse timeout — skipping")
        except Exception as e:
            log.error(f"parser worker error: {e}")
            await asyncio.sleep(2)


if __name__ == "__main__":
    raise SystemExit("⛔ الـ workers معطّلين في النسخة local-only. استخدم: python watchdog.py")
    p = argparse.ArgumentParser()
    p.add_argument("--bot",       required=True,  help="BOT_TAG e.g. EXNESS")
    p.add_argument("--worker-id", default="w1",   help="Worker ID")
    p.add_argument("--gold-sym",  default="XAUUSD")
    args = p.parse_args()

    asyncio.run(run_parser(args.bot, args.worker_id, args.gold_sym))
