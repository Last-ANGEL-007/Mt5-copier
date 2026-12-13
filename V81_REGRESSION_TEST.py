# -*- coding: utf-8 -*-
"""Deterministic V81 checks; never connects to Telegram or MetaTrader 5."""

import ast
import asyncio as real_asyncio
import pathlib
import tempfile
import time as real_time
from datetime import datetime, timezone
from types import SimpleNamespace


ROOT = pathlib.Path(__file__).resolve().parent
CORE_PATH = ROOT / "core_bot.py"
BOT_PATH = ROOT / "bot_exness.py"
CORE_SOURCE = CORE_PATH.read_text(encoding="utf-8")
CORE_TREE = ast.parse(CORE_SOURCE, filename=str(CORE_PATH))


def _load_functions(names, namespace):
    wanted = set(names)
    nodes = [
        node for node in CORE_TREE.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in wanted
    ]
    found = {node.name for node in nodes}
    missing = wanted - found
    assert not missing, f"missing functions: {sorted(missing)}"
    module = ast.Module(body=nodes, type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, str(CORE_PATH), "exec"), namespace)
    return namespace


class _LogCapture:
    def __init__(self):
        self.infos = []
        self.warnings = []
        self.debugs = []

    def info(self, message, *args, **kwargs):
        self.infos.append(str(message))

    def warning(self, message, *args, **kwargs):
        self.warnings.append(str(message))

    def debug(self, message, *args, **kwargs):
        self.debugs.append(str(message))


def test_compile_and_release_invariants():
    for path in sorted(ROOT.glob("*.py")):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")

    assert '__version__ = "FINAL175-V85.18-CASCADE-LIFECYCLE"' in CORE_SOURCE
    assert 'pathlib.Path("zone_screenshot_context.json")' not in CORE_SOURCE
    assert '_ZONE_SCREENSHOT_CONTEXT_FILE = None' in CORE_SOURCE
    assert 'f"zone_screenshot_context_{BOT_TAG}.json"' in CORE_SOURCE
    assert 'class _ZoneAutoEvent:\n                    chat_id = chat_id' not in CORE_SOURCE
    assert 'Zone rejection watcher cycle failed' in CORE_SOURCE
    assert '[AUTO-ZONE] provenance verified' in CORE_SOURCE

    for bot_path in sorted(ROOT.glob("bot_*.py")):
        tree = ast.parse(bot_path.read_text(encoding="utf-8"), filename=str(bot_path))
        config_node = next(
            node.value for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "CONFIG"
                    for target in node.targets)
        )
        constants = {
            key.value: value.value
            for key, value in zip(config_node.keys, config_node.values)
            if isinstance(key, ast.Constant) and isinstance(value, ast.Constant)
        }
        assert constants["lot_size"] == 0.01, bot_path.name
        assert constants["channel_loss_streak_limit"] == 4, bot_path.name
        assert constants["channel_loss_pause_hours"] == 2.0, bot_path.name
        assert constants["max_trades_per_channel"] == 3, bot_path.name

    bot_source = BOT_PATH.read_text(encoding="utf-8")
    assert '"performance_policy_version": "V85_17_CHANNEL_EVIDENCE_REEVAL"' in bot_source
    exness_tree = ast.parse(bot_source, filename=str(BOT_PATH))
    exness_config = next(
        node.value for node in exness_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "CONFIG"
                for target in node.targets)
    )
    exness_values = {
        key.value: value
        for key, value in zip(exness_config.keys, exness_config.values)
        if isinstance(key, ast.Constant)
    }
    strict_channels = ast.literal_eval(exness_values["strict_trend_channels"])
    auto_watch_channels = ast.literal_eval(exness_values["zone_auto_watch_channels"])
    confirmation_only = ast.literal_eval(
        exness_values["zone_confirmation_only_channels"]
    )
    risk_overrides = ast.literal_eval(exness_values["channel_max_trade_loss"])
    assert strict_channels == set()
    assert not auto_watch_channels
    assert confirmation_only == set()
    assert risk_overrides == {}


def test_rejection_evaluator_regressions():
    ns = {
        "ZONE_AUTO_MIN_PENETRATION": 0.20,
        "ZONE_AUTO_MIN_BODY": 0.25,
        "ZONE_AUTO_MAX_CANDLE_RANGE": 6.0,
        "ZONE_AUTO_MAX_ENTRY_DISTANCE": 1.50,
        "ZONE_AUTO_BREAKOUT_BUFFER": 0.20,
    }
    _load_functions(
        [
            "_zone_key",
            "_zone_is_broken",
            "_zone_is_zero_width",
            "_evaluate_zone_rejection",
        ],
        ns,
    )
    evaluate = ns["_evaluate_zone_rejection"]

    sell_ctx = {"sell": [[4039.0, 4044.0]], "buy": [], "broken_zones": []}
    sell_bar = {"time": 1000, "open": 4040.0, "high": 4041.0,
                "low": 4038.4, "close": 4038.8}
    result = evaluate(sell_ctx, sell_bar, 4038.7, 4038.9)
    assert result["candidate"] and result["candidate"]["action"] == "SELL"

    buy_ctx = {"sell": [], "buy": [[3983.0, 3990.0]], "broken_zones": []}
    buy_bar = {"time": 1060, "open": 3989.4, "high": 3991.2,
               "low": 3989.0, "close": 3990.8}
    result = evaluate(buy_ctx, buy_bar, 3990.7, 3990.9)
    assert result["candidate"] and result["candidate"]["action"] == "BUY"

    touch_bar = {"time": 1120, "open": 4040.0, "high": 4041.0,
                 "low": 4039.2, "close": 4039.5}
    assert evaluate(sell_ctx, touch_bar, 4039.4, 4039.6)["candidate"] is None

    news_bar = {"time": 1180, "open": 4040.0, "high": 4041.0,
                "low": 4033.0, "close": 4038.8}
    assert evaluate(sell_ctx, news_bar, 4038.7, 4038.9)["candidate"] is None

    broken_bar = {"time": 1240, "open": 4043.0, "high": 4046.0,
                  "low": 4042.0, "close": 4045.0}
    result = evaluate(sell_ctx, broken_bar, 4045.0, 4045.2)
    assert result["candidate"] is None
    assert result["breaks"] and result["breaks"][0][0] == "SELL"


def test_zone_context_round_trip_is_per_bot():
    log = _LogCapture()
    chat_id = -1001234510011
    now = real_time.time()
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        context_file = root / "zone_screenshot_context_EXNESS.json"
        shared_file = root / "zone_screenshot_context.json"
        ns = {
            "pathlib": pathlib,
            "json": __import__("json"),
            "os": __import__("os"),
            "_time_module": real_time,
            "datetime": datetime,
            "timezone": timezone,
            "ZONE_SCREENSHOT_TZ_OFFSET_HOURS": 3.0,
            "ZONE_SCREENSHOT_CONTEXT_TTL_SEC": 86400.0,
            "ZONE_SCREENSHOT_CHANNELS": {chat_id},
            "_ZONE_SCREENSHOT_CONTEXT_FILE": context_file,
            "_zone_screenshot_context": {},
            "log": log,
        }
        _load_functions(
            ["_zone_context_day", "_save_zone_screenshot_context",
             "_load_zone_screenshot_context"], ns
        )
        expected = {
            "day": ns["_zone_context_day"](now),
            "ts": now,
            "msg_id": 321,
            "sell": [[4039.0, 4044.0]],
            "buy": [[3983.0, 3990.0]],
        }
        ns["_zone_screenshot_context"][chat_id] = dict(expected)
        assert ns["_save_zone_screenshot_context"]() is True
        assert context_file.exists()
        assert not shared_file.exists()
        ns["_zone_screenshot_context"].clear()
        ns["_load_zone_screenshot_context"]()
        assert ns["_zone_screenshot_context"][chat_id]["msg_id"] == 321


def test_exposure_failure_is_visible_and_rate_limited():
    log = _LogCapture()

    class FakeMT5:
        @staticmethod
        def positions_get():
            return None

        @staticmethod
        def orders_get():
            return []

        @staticmethod
        def last_error():
            return (-1, "simulated lookup failure")

    ns = {
        "_time_module": real_time,
        "_zone_auto_warning_ts": {},
        "log": log,
        "mt5": FakeMT5(),
        "CHANNELS": {7: "Zone Test"},
        "_mt5_obj_action": lambda obj: "BUY",
        "is_position_for_channel": lambda obj, chat_id: True,
    }
    _load_functions(["_zone_watcher_warning", "_channel_has_zone_exposure"], ns)
    exposure = ns["_channel_has_zone_exposure"]
    assert exposure(7) is False
    assert exposure(7) is False
    assert len(log.warnings) == 1
    assert "failed-open" in log.warnings[0]


def _run_watcher_once(previous_bar):
    chat_id = -1001234510011
    bar = {"time": 1060, "open": 4040.0, "high": 4041.0,
           "low": 4038.4, "close": 4038.8}
    queued = []
    attempts = []
    exposure_calls = []
    log = _LogCapture()

    class AsyncFacade:
        CancelledError = real_asyncio.CancelledError
        QueueFull = real_asyncio.QueueFull

        def __init__(self):
            self.sleeps = 0

        async def sleep(self, _seconds):
            self.sleeps += 1
            if self.sleeps > 1:
                raise real_asyncio.CancelledError

    class FakeMT5:
        TIMEFRAME_M1 = 1

        def __init__(self):
            self.rate_calls = 0

        def copy_rates_from_pos(self, *_args):
            self.rate_calls += 1
            return [bar]

        @staticmethod
        def symbol_info_tick(_symbol):
            return SimpleNamespace(bid=4038.7, ask=4038.9)

        @staticmethod
        def last_error():
            return (0, "ok")

    fake_mt5 = FakeMT5()
    facade = AsyncFacade()
    ns = {
        "asyncio": facade,
        "PREFERRED_GOLD_SYMBOL": "XAUUSD",
        "ZONE_AUTO_WATCH_CHANNELS": {chat_id},
        "ZONE_CONFIRMATION_ONLY_CHANNELS": set(),
        "ZONE_AUTO_WATCH_INTERVAL_SEC": 1.0,
        "ZONE_AUTO_MIN_BODY": 0.25,
        "ZONE_AUTO_MIN_PENETRATION": 0.20,
        "ZONE_AUTO_MAX_ENTRY_DISTANCE": 1.50,
        "CHANNELS": {chat_id: "Channel 10"},
        "get_gold_symbol": lambda: "XAUUSD",
        "_zone_auto_last_bar": {chat_id: previous_bar},
        "_active_zone_plan": lambda _cid: {"sell": [[4039.0, 4044.0]]},
        "_channel_has_zone_exposure": lambda cid: exposure_calls.append(cid) or False,
        "_zone_watcher_warning": lambda *args, **kwargs: None,
        "_evaluate_zone_rejection": lambda *_args: {
            "candidate": {
                "action": "SELL",
                "zone": [4039.0, 4044.0],
                "entry": 4038.7,
                "bar_time": 1060,
                "bar": dict(bar),
            },
            "breaks": [],
        },
        "_zone_mark_broken": lambda *args, **kwargs: None,
        "_zone_auto_attempt_allowed": lambda *args, **kwargs: True,
        "_zone_auto_mark_attempt": lambda *args, **kwargs: attempts.append(args) or True,
        "_enqueue_signal": lambda priority, event, edited: queued.append(
            (priority, event, edited)
        ),
        "_time_module": real_time,
        "datetime": datetime,
        "timezone": timezone,
        "mt5": fake_mt5,
        "log": log,
    }
    _load_functions(["monitor_zone_rejections"], ns)

    async def runner():
        try:
            await ns["monitor_zone_rejections"]()
        except real_asyncio.CancelledError:
            pass

    real_asyncio.run(runner())
    return queued, attempts, exposure_calls, fake_mt5, log


def test_live_watcher_event_reaches_queue():
    queued, attempts, exposure_calls, fake_mt5, log = _run_watcher_once(1000)
    assert fake_mt5.rate_calls == 1
    assert exposure_calls == [-1001234510011]
    assert len(queued) == 1
    priority, event, edited = queued[0]
    assert priority == 0 and edited is False
    assert event.chat_id == -1001234510011
    assert event.message.message == "SELL GOLD NOW 4038.70"
    assert event._zone_auto_meta["action"] == "SELL"
    assert event._zone_auto_meta["bar_time"] == 1060
    assert len(attempts) == 1
    assert any("[AUTO-ZONE] rejection confirmed" in item for item in log.infos)


def test_exposure_lookup_skipped_between_closed_bars():
    queued, attempts, exposure_calls, fake_mt5, _log = _run_watcher_once(1060)
    assert fake_mt5.rate_calls == 1
    assert exposure_calls == []
    assert queued == [] and attempts == []


def main():
    tests = [
        test_compile_and_release_invariants,
        test_rejection_evaluator_regressions,
        test_zone_context_round_trip_is_per_bot,
        test_exposure_failure_is_visible_and_rate_limited,
        test_live_watcher_event_reaches_queue,
        test_exposure_lookup_skipped_between_closed_bars,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} V81 regression groups")


if __name__ == "__main__":
    main()
