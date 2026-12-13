from __future__ import annotations

import importlib.util
import json
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path


HERE = Path(__file__).resolve().parent
# The suite is published at repository root, but also remains runnable from an
# audit-bundle parent that contains a nested MYBOT directory.
PROJECT_ROOT = (
    HERE / "MYBOT"
    if (HERE / "MYBOT" / "mt5_dashboard.py").exists()
    else HERE
)
MODULE_PATH = PROJECT_ROOT / "mt5_dashboard.py"
spec = importlib.util.spec_from_file_location("dashboard_v8515", MODULE_PATH)
dashboard = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(dashboard)


def closed_line(ticket: int, pnl: float, stamp: str, channel: str = "Channel 47") -> str:
    result = "WIN" if pnl > 0 else "LOSS" if pnl < 0 else "BE"
    emoji = "✅" if pnl > 0 else "❌" if pnl < 0 else "➖"
    pnl_text = f"+${pnl:.2f}" if pnl >= 0 else f"$-{abs(pnl):.2f}"
    return (
        f"{stamp},123 [INFO] {emoji} CLOSED #{ticket} | BUY XAUUSD | "
        f"Entry:4000.0 | PnL:{pnl_text} | {result} | CH:{channel} "
        f"[ID:-1001] | OpenTime:{stamp} | CloseTime:{stamp}\n"
    )


class DashboardV8515Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = dashboard.BOT_DIR
        self.old_bots = dashboard.BOTS
        self.old_token = dashboard.TOKEN
        dashboard.BOT_DIR = Path(self.tmp.name)
        dashboard.BOTS = [{"tag": "XLENCE", "log": "log_xlence.txt"}]
        dashboard.clear_runtime_caches()

    def tearDown(self):
        dashboard.BOT_DIR = self.old_dir
        dashboard.BOTS = self.old_bots
        dashboard.TOKEN = self.old_token
        dashboard.clear_runtime_caches()
        self.tmp.cleanup()

    def test_trade_before_more_than_5000_noise_lines_is_not_lost(self):
        path = dashboard.BOT_DIR / "log_xlence.txt"
        path.write_text(
            closed_line(101, -4.93, "2026-07-31 11:13:02")
            + "".join(
                f"2026-07-31 12:00:{i % 60:02d},000 [INFO] noise {i}\n"
                for i in range(7000)
            ),
            encoding="utf-8",
        )
        data = dashboard.parse_log("XLENCE", path.name, "2026-07-31")
        self.assertEqual([t["ticket"] for t in data["trades"]], ["101"])
        self.assertEqual(data["net"], -4.93)

    def test_midnight_rollover_refreshes_without_restart(self):
        path = dashboard.BOT_DIR / "log_xlence.txt"
        path.write_text(
            closed_line(111, 1.0, "2026-07-30 23:59:58")
            + closed_line(112, -2.0, "2026-07-31 00:00:03"),
            encoding="utf-8",
        )
        current_day = ["2026-07-30"]
        original_today = dashboard._today
        dashboard._today = lambda: current_day[0]
        try:
            first = dashboard.get_all_data()
            self.assertEqual(first["date"], "2026-07-30")
            self.assertEqual([t["ticket"] for t in first["closed_trades"]], ["111"])
            current_day[0] = "2026-07-31"
            second = dashboard.get_all_data()
            self.assertEqual(second["date"], "2026-07-31")
            self.assertEqual([t["ticket"] for t in second["closed_trades"]], ["112"])
        finally:
            dashboard._today = original_today

    def test_rotated_log_and_incremental_append_are_merged(self):
        current = dashboard.BOT_DIR / "log_xlence.txt"
        rotated = dashboard.BOT_DIR / "log_xlence.txt.1"
        rotated.write_text(closed_line(201, -7.0, "2026-07-31 09:00:00"), encoding="utf-8")
        current.write_text(closed_line(202, 1.9, "2026-07-31 10:00:00"), encoding="utf-8")
        first = dashboard.parse_log("XLENCE", current.name, "2026-07-31")
        self.assertEqual({t["ticket"] for t in first["trades"]}, {"201", "202"})
        with current.open("a", encoding="utf-8") as stream:
            stream.write(closed_line(203, 0.69, "2026-07-31 11:00:00"))
        second = dashboard.parse_log("XLENCE", current.name, "2026-07-31")
        self.assertEqual({t["ticket"] for t in second["trades"]}, {"201", "202", "203"})

    def test_sqlite_ledger_supplies_trade_missing_from_log(self):
        path = dashboard.BOT_DIR / "channel_weekly_ledger_XLENCE.sqlite3"
        stamp = time.mktime(time.strptime("2026-07-31 13:22:00", "%Y-%m-%d %H:%M:%S"))
        with sqlite3.connect(path) as conn:
            conn.execute(
                """CREATE TABLE events (
                    id INTEGER PRIMARY KEY, ts REAL, bot_tag TEXT, channel_name TEXT,
                    action TEXT, symbol TEXT, entry REAL, ticket INTEGER, pnl REAL,
                    details_json TEXT, event_type TEXT
                )"""
            )
            conn.execute(
                "INSERT INTO events VALUES (1,?,?,?,?,?,?,?,?,?,?)",
                (stamp, "XLENCE", "Ledger Channel", "SELL", "XAUUSD", 4050.0,
                 301, 2.5, json.dumps({"outcome": "WIN"}), "trade_closed"),
            )
        data = dashboard.parse_log("XLENCE", "missing.txt", "2026-07-31")
        self.assertEqual(len(data["trades"]), 1)
        self.assertEqual(data["trades"][0]["ticket"], "301")
        self.assertEqual(data["source"], "ledger")

    def test_partial_snapshot_keeps_last_good_positions(self):
        path = dashboard.BOT_DIR / "open_positions_XLENCE.json"
        now = time.time()
        path.write_text(
            json.dumps({
                "schema": 2, "updated_epoch": now, "mt5_ok": True,
                "positions": [{"ticket": 401, "bot": "XLENCE", "profit": 1.0}],
            }),
            encoding="utf-8",
        )
        rows, status = dashboard.get_open_positions()
        self.assertEqual(rows[0]["ticket"], 401)
        self.assertEqual(status[0]["state"], "FRESH")
        path.write_text("{partial", encoding="utf-8")
        rows, status = dashboard.get_open_positions()
        self.assertEqual(rows[0]["ticket"], 401)
        self.assertTrue(rows[0]["snapshot_stale"])
        self.assertEqual(status[0]["state"], "STALE")

    def test_loopback_is_allowed_without_token(self):
        dashboard.TOKEN = "test-token"
        handler = object.__new__(dashboard.Handler)
        handler.client_address = ("127.0.0.1", 12345)
        handler.path = "/"
        handler.headers = {}
        self.assertTrue(handler._auth_ok())

    def test_live_http_health_on_localhost(self):
        dashboard.TOKEN = "test-token"
        server = dashboard.DashboardServer(("127.0.0.1", 0), dashboard.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{server.server_port}/api/health", timeout=3
            ) as response:
                payload = json.loads(response.read().decode("utf-8"))
            self.assertTrue(payload["ok"])
            self.assertIn("V85.18", payload["version"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_html_refreshes_in_three_seconds_and_has_no_100_trade_cutoff(self):
        html = (PROJECT_ROOT / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn("setInterval(refresh,3000)", html)
        self.assertNotIn("slice(-100)", html)
        self.assertIn("closed_trades", html)

    def test_core_uses_atomic_schema_v2_snapshot(self):
        core = (PROJECT_ROOT / "core_bot.py").read_text(encoding="utf-8")
        self.assertIn('"schema": 2', core)
        self.assertIn("os.replace(_tmp, _out)", core)
        self.assertIn("await asyncio.sleep(3)", core)


if __name__ == "__main__":
    unittest.main(verbosity=2)
