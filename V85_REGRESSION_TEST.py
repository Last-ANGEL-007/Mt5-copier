# -*- coding: utf-8 -*-
"""Deterministic V85.11 checks; never connects to Telegram or a live MT5."""

import ast
import asyncio as real_asyncio
import pathlib
import re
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
    assert '[AUTO-ZONE] [{ch_name}] synthetic signal' in CORE_SOURCE
    assert 'Extended retest SL capped' in CORE_SOURCE
    assert '_late_retest_sl_cap_enabled(sig, chat_id)' in CORE_SOURCE
    assert 'daily_loss_fail_closed={DAILY_LOSS_FAIL_CLOSED}' in CORE_SOURCE
    assert '_age = _position_age_for_protection(_age_now, _p_time)' in CORE_SOURCE
    assert 'if _age < 0 or _age > 86400:' not in CORE_SOURCE
    assert '_tp_meta_recorded = _record_channel_tp_metadata(_cand, event.chat_id)' in CORE_SOURCE
    assert '_tp_state.get("tps") or _tp_state.get("channel_tps_info")' in CORE_SOURCE
    assert 'Protected pending SL update rejected' in CORE_SOURCE
    assert 'return _mt5_explicit_login(_mt5_tmo, _rt.sleep)' in CORE_SOURCE
    assert 'explicit_auth=OK' in CORE_SOURCE
    assert 'الأمر مرفوض fail-closed' in CORE_SOURCE
    assert '"process_alive": True' in CORE_SOURCE
    assert '"ok": _ready' not in CORE_SOURCE
    assert '"ok": True' in CORE_SOURCE
    assert '"mt5_trade_ready": _ready' in CORE_SOURCE
    assert '"state": "trade_ready" if _ready else _snapshot.get("reason")' in CORE_SOURCE
    assert 'if not globals().get("_periodic_hb_active", False):' in CORE_SOURCE
    assert 'globals()["_periodic_hb_active"] = False' in CORE_SOURCE
    assert 'r"\\b(BUY|SELL)NOW\\b"' in CORE_SOURCE

    connect_node = next(
        node for node in CORE_TREE.body
        if isinstance(node, ast.FunctionDef) and node.name == "connect_mt5"
    )
    init_calls = [
        node for node in ast.walk(connect_node)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name) and node.func.id == "_mt5_tmo"
        and node.args and isinstance(node.args[0], ast.Attribute)
        and node.args[0].attr == "initialize"
    ]
    assert len(init_calls) == 1
    assert {kw.arg for kw in init_calls[0].keywords} == {"path", "timeout"}
    assert not ({"login", "password", "server"} &
                {kw.arg for kw in init_calls[0].keywords})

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
        assert constants["max_trade_loss"] == 7.0, bot_path.name
        assert constants["normal_max_trade_loss"] == 7.0, bot_path.name
        assert constants["strong_max_trade_loss"] == 7.0, bot_path.name
        if bot_path.name in {"bot_exness.py", "bot_valetax.py"}:
            assert constants["max_trades"] == 0, bot_path.name
        else:
            assert constants["max_trades"] == 25, bot_path.name
        if bot_path.name == "bot_exness.py":
            assert constants["max_daily_loss"] == 100.0, bot_path.name
        if bot_path.name == "bot_valetax.py":
            assert constants["max_daily_loss"] == 50.0, bot_path.name

    bot_source = BOT_PATH.read_text(encoding="utf-8")
    assert '"performance_policy_version": "V85_17_CHANNEL_EVIDENCE_REEVAL"' in bot_source
    assert "daily_entry_limit={MAX_TRADES if MAX_TRADES > 0 else 'unlimited'}" in CORE_SOURCE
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
    confirmation_only_channels = ast.literal_eval(
        exness_values["zone_confirmation_only_channels"]
    )
    risk_overrides = ast.literal_eval(exness_values["channel_max_trade_loss"])
    retest_profiles = ast.literal_eval(exness_values["channel_late_retest_profiles"])
    assert strict_channels == set()
    assert confirmation_only_channels == set()
    assert not auto_watch_channels
    assert risk_overrides == {}
    assert ast.literal_eval(exness_values["pending_order_ttl_min"]) == 5.0
    assert retest_profiles == {}


def test_selected_bots_daily_quota_are_unlimited():
    # The persisted historical counter may still contain (for example) 17
    # entries. With MAX_TRADES=0 every normal/pivot/re-entry/conditional path
    # must bypass the daily quota without mutating or reserving that counter.
    unlimited = {
        "MAX_TRADES": 0,
        "_daily_trade_quota_count": 17,
    }
    _load_functions(
        ["_reserve_daily_trade_slot", "_release_daily_trade_slot"], unlimited
    )
    for _ in range(100):
        assert unlimited["_reserve_daily_trade_slot"]() is True
    unlimited["_release_daily_trade_slot"]()
    assert unlimited["_daily_trade_quota_count"] == 17

    # The common core still enforces a positive limit for the other five bots.
    capped = {
        "MAX_TRADES": 25,
        "_daily_trade_quota_count": 25,
        "_state_lock": __import__("threading").RLock(),
        "_reset_daily_trade_quota_unlocked": lambda: None,
        "_write_daily_trade_quota_unlocked": lambda: None,
    }
    _load_functions(["_reserve_daily_trade_slot"], capped)
    assert capped["_reserve_daily_trade_slot"]() is False


def test_explicit_mt5_login_and_account_ownership():
    class FakeMT5:
        def __init__(self, login=10000002, connected=True, login_ok=True):
            self.expected_account = login
            self.connected = connected
            self.login_ok = login_ok
            self.initialize_calls = []
            self.login_calls = []
            self.shutdown_calls = 0

        def shutdown(self):
            self.shutdown_calls += 1
            return True

        def initialize(self, **kwargs):
            self.initialize_calls.append(dict(kwargs))
            return True

        def login(self, **kwargs):
            self.login_calls.append(dict(kwargs))
            return self.login_ok

        def account_info(self):
            return SimpleNamespace(
                login=self.expected_account,
                balance=7.17,
                server="Broker-Live",
            )

        def terminal_info(self):
            return SimpleNamespace(connected=self.connected, trade_allowed=True)

        def last_error(self):
            return (1, "Success") if self.login_ok else (-6, "Authorization failed")

    fake = FakeMT5()
    log = _LogCapture()
    ns = {
        "mt5": fake,
        "os": SimpleNamespace(path=SimpleNamespace(exists=lambda _path: True)),
        "MT5_LOGIN": 10000002,
        "MT5_PASSWORD": "test-password",
        "MT5_SERVER": "Broker-Live",
        "MT5_PATHS": [r"C:\Program Files\JustMarkets MetaTrader 5\terminal64.exe"],
        "BOT_TAG": "JUSTMARKETS",
        "_mt5_authenticated": False,
        "_write_hb_atomic": lambda *_args, **_kwargs: None,
        "get_metrics": lambda _tag: SimpleNamespace(record_reconnect=lambda: None),
        "_prom": {},
        "log": log,
    }
    _load_functions(
        ["_mt5_session_verdict", "_mt5_explicit_login", "connect_mt5"], ns
    )

    assert ns["connect_mt5"]() is True
    assert ns["_mt5_authenticated"] is True
    assert fake.initialize_calls == [{
        "path": r"C:\Program Files\JustMarkets MetaTrader 5\terminal64.exe",
        "timeout": 60000,
    }]
    assert len(fake.login_calls) == 1
    assert fake.login_calls[0] == {
        "login": 10000002,
        "password": "test-password",
        "server": "Broker-Live",
        "timeout": 60000,
    }
    assert any("explicit_auth=OK" in item for item in log.infos)
    assert all("test-password" not in item for item in
               (log.infos + log.warnings + log.debugs))

    verdict = ns["_mt5_session_verdict"]
    good_account = SimpleNamespace(login=10000002)
    good_terminal = SimpleNamespace(connected=True)
    assert verdict(10000002, good_account, good_terminal) == (True, "ready")
    assert verdict(10000002, None, good_terminal) == (False, "account_info_missing")
    assert verdict(10000002, SimpleNamespace(login=7), good_terminal) == (
        False, "account_mismatch:7")
    assert verdict(10000002, good_account, SimpleNamespace(connected=False)) == (
        False, "terminal_disconnected")

    def direct_call(fn, _timeout, _label, **kwargs):
        return fn(**kwargs)

    sleeps = []
    ns["mt5"] = FakeMT5(login=900000002)
    result = ns["_mt5_explicit_login"](direct_call, sleeps.append)
    assert result[0] is False and result[3] == "account_mismatch:900000002"
    assert sleeps == [1, 1, 1, 1, 1]

    ns["mt5"] = FakeMT5(login_ok=False)
    result = ns["_mt5_explicit_login"](direct_call, sleeps.append)
    assert result == (False, None, None, "login_failed")

    ns["MT5_PASSWORD"] = ""
    no_password_mt5 = FakeMT5()
    ns["mt5"] = no_password_mt5
    result = ns["_mt5_explicit_login"](direct_call, sleeps.append)
    assert result == (False, None, None, "password_missing")
    assert no_password_mt5.login_calls == []


def test_fused_now_commands_bypass_labeled_update_router():
    ns = {
        "re": re,
        "is_result_message": lambda _text: False,
        "_LABELED_SL_VALUE_LINK": r"\s*",
    }
    _load_functions(
        [
            "_normalize_trade_command_typos",
            "_strip_trade_command_prefix",
            "_line_trade_command_action",
            "_looks_like_explicit_trade_signal",
            "_is_ambiguous_labeled_sl_update",
            "_is_queue_management_or_update_candidate",
        ],
        ns,
    )

    buy = "BUYNOW 4120\nSL 4108\nTP 4136 4150 4170 4200 4250 OPEN"
    sell = "SELLNOW 4091\nSL 4103\nTP 4082 4070 4045"

    assert ns["_normalize_trade_command_typos"](buy).startswith("BUY NOW 4120")
    assert ns["_normalize_trade_command_typos"](sell).startswith("SELL NOW 4091")
    assert ns["_line_trade_command_action"](buy, allow_details=True) == "BUY"
    assert ns["_line_trade_command_action"](sell, allow_details=True) == "SELL"
    assert ns["_looks_like_explicit_trade_signal"](buy) is True
    assert ns["_looks_like_explicit_trade_signal"](sell) is True
    assert ns["_is_ambiguous_labeled_sl_update"](buy) is False
    assert ns["_is_ambiguous_labeled_sl_update"](sell) is False
    assert ns["_is_queue_management_or_update_candidate"](buy) is False
    assert ns["_is_queue_management_or_update_candidate"](sell) is False

    # Existing guarded continuations remain guarded.
    assert ns["_is_ambiguous_labeled_sl_update"]("SL 4108\nTP 4136") is True

    # Token normalization alone cannot make prose executable: the command
    # still has to begin a message line.
    prose = "The word BUYNOW 4120 is only an example\nSL 4108\nTP 4136"
    assert ns["_line_trade_command_action"](prose, allow_details=True) is None


def test_active_stop_negative_age_guard():
    ns = {}
    _load_functions(["_position_age_for_protection"], ns)
    age = ns["_position_age_for_protection"]

    # Exact live failure: MT5's position time was four seconds ahead of the
    # latest tick. V81-V85 converted this to 999s and bypassed the 480s gate.
    assert age(1000.0, 1004.0) == 0.0
    assert age(1000.0, 0.0) == 0.0
    assert age("bad", 1000.0) == 0.0
    assert age(1479.0, 1000.0) == 479.0
    assert age(1480.0, 1000.0) == 480.0
    assert age(200000.0, 1000.0) == 86400.0

    min_age = 480.0
    assert age(1000.0, 1004.0) < min_age
    assert age(1479.0, 1000.0) < min_age
    assert age(1480.0, 1000.0) >= min_age


def test_example_channel_multiline_tp_and_spread_sl_continuations():
    tp_ns = {"re": re}
    _load_functions(["find_tps"], tp_ns)
    find_tps = tp_ns["find_tps"]

    # Exact live EXAMPLE-CHANNEL layout: the TP header is alone and all targets are bare
    # prices on the following lines.  The entry and SL must not be mistaken for
    # targets before continuation mode begins.
    live_message = (
        "XAUUSD BUY NOW 4157\n"
        "Sl 4156.1\n"
        "Tp\n"
        "4162\n"
        "4170\n"
        "4175"
    )
    assert find_tps(live_message) == {
        "tp1": 4162.0, "tp2": 4170.0, "tp3": 4175.0, "tp4": None,
    }
    assert find_tps("TP\nOPEN") == {
        "tp1": None, "tp2": None, "tp3": None, "tp4": None,
    }
    assert find_tps("TP\n4162\nSL 4156.1") == {
        "tp1": 4162.0, "tp2": None, "tp3": None, "tp4": None,
    }

    link_node = next(
        node for node in CORE_TREE.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name)
                and target.id == "_LABELED_SL_VALUE_LINK"
                for target in node.targets)
    )
    labeled_ns = {
        "re": re,
        "_LABELED_SL_VALUE_LINK": ast.literal_eval(link_node.value),
        "_complete_short_price": lambda value, _reference: value,
        "find_tps": find_tps,
    }
    _load_functions(
        ["_normalize_trade_command_typos", "is_result_message",
         "_looks_like_explicit_trade_signal",
         "_is_ambiguous_labeled_sl_update", "_extract_labeled_sl_value",
         "_parse_labeled_channel_update"], labeled_ns
    )
    is_labeled = labeled_ns["_is_ambiguous_labeled_sl_update"]
    extract_sl = labeled_ns["_extract_labeled_sl_value"]
    parse_labeled = labeled_ns["_parse_labeled_channel_update"]

    assert is_labeled("استوبك بالاسبريد 4156.5") is True
    assert extract_sl("استوبك بالاسبريد 4156.5") == 4156.5
    parsed = parse_labeled("استوبك بالاسبريد 4156.5", reference_price=4158.0)
    assert parsed and parsed["sl"] == 4156.5
    assert parsed["_update_kind"] == "sl_only"
    assert is_labeled("XAUUSD BUY NOW 4157\nSL 4156.1") is False

    guard_ns = {}
    _load_functions(["_protected_stop_update"], guard_ns)
    protect = guard_ns["_protected_stop_update"]
    assert protect("BUY", 4156.1, 4156.5) == (4156.5, "tightened")
    assert protect("BUY", 4156.5, 4155.5) == (4156.5, "loosen_rejected")
    assert protect("SELL", 4158.0, 4157.5) == (4157.5, "tightened")
    assert protect("SELL", 4157.5, 4158.5) == (4157.5, "loosen_rejected")
    assert protect("BUY", 0.0, 4156.1) == (4156.1, "initial")

    pending_order = SimpleNamespace(
        ticket=88001, price_open=4157.0, sl=4156.5, symbol="XAUUSDm",
        volume_initial=0.01, volume_current=0.01,
    )
    pending_modifications = []
    pending_log = _LogCapture()

    def modify_pending(_order, sl=None, tp=None):
        pending_modifications.append((sl, tp))
        return SimpleNamespace(retcode=10009), True

    pending_ns = {
        "mt5": SimpleNamespace(
            orders_get=lambda: [pending_order],
            ORDER_TYPE_BUY=0,
            ORDER_TYPE_SELL=1,
            order_calc_profit=lambda *args, **kwargs: -1.0,
        ),
        "is_position_for_channel": lambda _order, _chat_id: True,
        "_mt5_obj_action": lambda _order: "BUY",
        "_match_channel_items_by_entry": lambda items, entry, tolerance=1.5: list(items),
        "_max_loss_for_channel": lambda _chat_id: 3.0,
        "_pending_limit_tps": {},
        "_time_module": real_time,
        "_modify_pending_order": modify_pending,
        "LOT_SIZE": 0.01,
        "USE_CHANNEL_TP_LADDER": False,
        "log": pending_log,
    }
    _load_functions(
        ["_protected_stop_update", "_update_channel_pending"], pending_ns
    )
    pending_update = pending_ns["_update_channel_pending"]
    assert pending_update(
        {"action": "BUY", "entry": 4157.0, "sl": 4155.5},
        -1001234510037,
    ) is False
    assert pending_modifications == []
    assert any("loosening forbidden" in item for item in pending_log.warnings)
    assert pending_update(
        {"action": "BUY", "entry": 4157.0, "sl": 4156.7},
        -1001234510037,
    ) is True
    assert pending_modifications == [(4156.7, None)]

    position = SimpleNamespace(
        ticket=900000003, type=0, symbol="XAUUSDm", sl=4156.5, tp=0.0,
        volume=0.01, price_open=4157.0,
    )
    position_modifications = []
    position_log = _LogCapture()

    def safe_sltp(_symbol, _ticket, sl, tp):
        position_modifications.append((sl, tp))
        return SimpleNamespace(retcode=10009)

    position_ns = {
        "mt5": SimpleNamespace(
            positions_get=lambda: [position],
            symbol_info_tick=lambda _symbol: SimpleNamespace(bid=4158.0, ask=4158.2),
            symbol_info=lambda _symbol: SimpleNamespace(point=0.01, trade_stops_level=0),
            order_calc_profit=lambda *args, **kwargs: -1.0,
            ORDER_TYPE_BUY=0,
            ORDER_TYPE_SELL=1,
            TRADE_RETCODE_DONE=10009,
            last_error=lambda: (0, "ok"),
        ),
        "is_position_for_channel": lambda _position, _chat_id: True,
        "_match_channel_items_by_entry": lambda items, entry, tolerance=2.0: list(items),
        "validate": lambda _sig: None,
        "_max_loss_for_channel": lambda _chat_id: 3.0,
        "USE_CHANNEL_TP_LADDER": False,
        "_trailing_state": {},
        "register_trailing_tp": lambda *args, **kwargs: None,
        "safe_sltp": safe_sltp,
        "log": position_log,
    }
    _load_functions(
        ["_protected_stop_update", "_update_channel_positions"], position_ns
    )
    position_update = position_ns["_update_channel_positions"]
    assert position_update(
        {"action": "BUY", "entry": None, "sl": 4155.5,
         "tp1": None, "tp2": None, "tp3": None, "tp4": None},
        -1001234510037,
    ) is False
    assert position_modifications == []
    assert any("loosening forbidden" in item for item in position_log.warnings)
    assert position_update(
        {"action": "BUY", "entry": None, "sl": 4156.7,
         "tp1": None, "tp2": None, "tp3": None, "tp4": None},
        -1001234510037,
    ) is True
    assert position_modifications == [(4156.7, None)]

    # Production disables broker TP while retaining delayed targets as virtual
    # trailing markers and separate audit metadata.
    position = SimpleNamespace(ticket=900000003, type=0, price_open=4157.0)
    trailing_state = {}
    metadata_ns = {
        "mt5": SimpleNamespace(positions_get=lambda *args, **kwargs: [position]),
        "is_position_for_channel": lambda _position, _chat_id: True,
        "_mt5_obj_action": lambda _position: "BUY",
        "_match_channel_items_by_entry": lambda items, entry, tolerance=2.0: list(items),
        "_trailing_state": trailing_state,
        "_time_module": real_time,
        "_save_trailing_state": lambda: None,
        "USE_CHANNEL_TP_LADDER": False,
        "USE_VIRTUAL_TP_TRAILING": True,
        "log": _LogCapture(),
    }
    _load_functions(
        ["_record_channel_tp_metadata", "register_trailing_tp"], metadata_ns
    )
    assert metadata_ns["_record_channel_tp_metadata"](
        {"action": "BUY", "entry": 4157.0,
         "tp1": 4162.0, "tp2": 4170.0, "tp3": 4175.0, "tp4": None},
        -1001234510037,
    ) is True
    metadata_ns["register_trailing_tp"](
        position.ticket, 4162.0, 4170.0, 4175.0, None
    )
    assert trailing_state[position.ticket]["channel_tps_info"] == [4162.0, 4170.0, 4175.0]
    assert trailing_state[position.ticket]["tps"] == [4162.0, 4170.0, 4175.0]
    assert trailing_state[position.ticket]["idx"] == 0


def test_rejection_evaluator_regressions():
    ns = {
        "ZONE_AUTO_MIN_PENETRATION": 0.20,
        "ZONE_AUTO_MIN_BODY": 0.25,
        "ZONE_AUTO_MAX_CANDLE_RANGE": 6.0,
        "ZONE_AUTO_MAX_ENTRY_DISTANCE": 1.50,
        "ZONE_AUTO_BREAKOUT_BUFFER": 0.20,
    }
    _load_functions(
        ["_zone_key", "_zone_is_zero_width", "_zone_is_broken",
         "_evaluate_zone_rejection"], ns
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


def test_zero_width_level_invalidation_regression():
    ns = {
        "ZONE_AUTO_MIN_PENETRATION": 0.20,
        "ZONE_AUTO_MIN_BODY": 0.25,
        "ZONE_AUTO_MAX_CANDLE_RANGE": 6.0,
        "ZONE_AUTO_MAX_ENTRY_DISTANCE": 1.50,
        "ZONE_AUTO_BREAKOUT_BUFFER": 0.20,
    }
    _load_functions(
        ["_zone_key", "_zone_is_zero_width", "_zone_is_broken",
         "_evaluate_zone_rejection"], ns
    )
    evaluate = ns["_evaluate_zone_rejection"]
    ctx = {
        "sell": [[4066.66, 4066.66]],
        "buy": [[4088.88, 4088.88]],
        "broken_zones": [],
    }

    # Exact live V82 plan: wherever price starts, a LEVEL must not be marked
    # broken merely because it has no far edge.
    for idx, price in enumerate((4075.0, 4060.0, 4095.0), start=1):
        bar = {
            "time": 2000 + idx * 60,
            "open": price,
            "high": price + 0.5,
            "low": price - 0.5,
            "close": price + 0.1,
        }
        assert evaluate(ctx, bar, price, price + 0.2)["breaks"] == []

    # V82/V84 may already have written bogus broken keys to disk. V85 ignores
    # those stale keys for a single LEVEL and still accepts a proper rejection.
    stale = dict(ctx)
    stale["broken_zones"] = [
        ns["_zone_key"]("SELL", [4066.66, 4066.66]),
        ns["_zone_key"]("BUY", [4088.88, 4088.88]),
    ]
    sell_bar = {
        "time": 2300, "open": 4066.90, "high": 4067.10,
        "low": 4066.20, "close": 4066.40,
    }
    result = evaluate(stale, sell_bar, 4066.30, 4066.50)
    assert result["breaks"] == []
    assert result["candidate"] and result["candidate"]["action"] == "SELL"

    buy_bar = {
        "time": 2360, "open": 4088.50, "high": 4089.40,
        "low": 4088.40, "close": 4089.10,
    }
    result = evaluate(stale, buy_bar, 4089.00, 4089.20)
    assert result["breaks"] == []
    assert result["candidate"] and result["candidate"]["action"] == "BUY"


def test_extended_extended_retest_policy():
    retest_channel = -1001234510053
    ns = {
        "LATE_ENTRY_MARKET_MAX_DISTANCE": 1.5,
        "LATE_ENTRY_RETEST_MAX_DISTANCE": 3.0,
        "CHANNEL_LATE_RETEST_PROFILES": {
            retest_channel: {
                "max_distance": 20.0,
                "require_tp1_not_reached": True,
                "cap_sl_to_budget": True,
            }
        },
    }
    _load_functions(
        ["_risk_budget_price_distance", "_risk_capped_sl_candidate",
         "_late_entry_plan",
         "_late_retest_sl_cap_enabled"], ns
    )
    decide = ns["_late_entry_plan"]

    live_a = {
        "action": "BUY", "order_type": "MARKET", "entry": 4081.0,
        "sl": 4073.0, "tp1": 4090.0,
    }
    plan = decide(live_a, retest_channel, 4087.49)
    assert plan["decision"] == "LIMIT" and plan["entry"] == 4081.0
    assert plan["profiled"] is True and plan["cap_sl_to_budget"] is True

    live_b = {
        "action": "BUY", "order_type": "MARKET", "entry": 4091.0,
        "sl": 4081.0, "tp1": 4096.0,
    }
    plan = decide(live_b, retest_channel, 4095.82)
    assert plan["decision"] == "LIMIT" and plan["entry"] == 4091.0

    # The two missed live examples whose first target had already traded must
    # not leave a stale pending order behind.
    tp_hit_a = {
        "action": "BUY", "order_type": "MARKET", "entry": 4080.0,
        "sl": 4072.0, "tp1": 4094.0,
    }
    plan = decide(tp_hit_a, retest_channel, 4094.18)
    assert plan["decision"] == "SKIP" and plan["reason"] == "tp1_reached"
    tp_hit_b = {
        "action": "BUY", "order_type": "MARKET", "entry": 4090.0,
        "sl": 4080.0, "tp1": 4102.0,
    }
    plan = decide(tp_hit_b, retest_channel, 4107.92)
    assert plan["decision"] == "SKIP" and plan["reason"] == "tp1_reached"

    too_far = {
        "action": "BUY", "order_type": "MARKET", "entry": 4000.0,
        "sl": 3990.0, "tp1": 4100.0,
    }
    plan = decide(too_far, retest_channel, 4020.01)
    assert plan["decision"] == "SKIP" and plan["reason"] == "distance_exceeded"

    # Ordinary channels preserve the exact legacy 1.5/3.0 thresholds.
    ordinary = {
        "action": "BUY", "order_type": "MARKET", "entry": 4081.0,
        "sl": 4075.0, "tp1": 4100.0,
    }
    assert decide(ordinary, 123, 4082.50)["decision"] == "MARKET"
    assert decide(ordinary, 123, 4084.00)["decision"] == "LIMIT"
    assert decide(ordinary, 123, 4084.01)["decision"] == "SKIP"

    # XAUUSD 0.01 lot and a standard $1 tick value produce a five-dollar
    # price distance for a hard $5 loss budget.
    distance = ns["_risk_budget_price_distance"](5.0, 0.01, 1.0, 0.01)
    assert abs(distance - 5.0) < 1e-9
    cap = ns["_risk_capped_sl_candidate"](
        "BUY", 4081.0, 2, 5.0, 0.01, 1.0, 0.01
    )
    assert cap and cap["sl"] == 4076.0 and abs(cap["risk"] - 5.0) < 1e-9
    cap = ns["_risk_capped_sl_candidate"](
        "SELL", 4066.0, 2, 5.0, 0.01, 1.0, 0.01
    )
    assert cap and cap["sl"] == 4071.0 and abs(cap["risk"] - 5.0) < 1e-9
    assert ns["_risk_capped_sl_candidate"](
        "BUY", 4081.0, 2, 5.0, 0.01, 0.0, 0.01
    ) is None

    authorized = dict(live_a, order_type="LIMIT")
    authorized["_channel_late_retest"] = True
    authorized["_cap_sl_to_risk_budget"] = True
    can_cap = ns["_late_retest_sl_cap_enabled"]
    assert can_cap(authorized, retest_channel) is True
    assert can_cap(authorized, 123) is False
    assert can_cap(live_a, retest_channel) is False


def test_live_smart_level_bulletin_parser():
    ns = {"re": __import__("re"), "unicodedata": __import__("unicodedata")}
    _load_functions(["_parse_zone_plan"], ns)
    parse_plan = ns["_parse_zone_plan"]

    live_message = """Community 🤍
⠀
🟢SMART Buy Level- TOKYO
🚀4088.88

🔻 SMART Sell Level TOKYO
🔻4066.66

🚀 الدخول يكون
من المستوي الشرائي إما باختراق أو رفض
من المستوى البيعي إما كسر أو رفض
والصبر من أفضل القرارات.

🛑💹هدفك و وقف خسارتك و إدارة رأس مالك مسؤوليتك
"""
    plan = parse_plan(live_message)
    assert plan == {
        "sell": [[4066.66, 4066.66]],
        "buy": [[4088.88, 4088.88]],
    }

    # An edited/compacted Telegram rendering must parse identically.
    compact = live_message.replace("\nمن المستوي", " من المستوي")
    assert parse_plan(compact) == plan

    # Preserve V79/V80 range bulletins exactly.
    range_plan = parse_plan(
        "SMART SELL ZONE\n4039-4044\nSMART BUY ZONE\n3983-3990"
    )
    assert range_plan == {
        "sell": [[4039.0, 4044.0]],
        "buy": [[3983.0, 3990.0]],
    }

    # Only the first price after a LEVEL header is a level; later target-like
    # values cannot silently become extra zones.
    one_side = parse_plan("SMART BUY LEVEL\n4088.88\nTARGET 4095\nTARGET 4100")
    assert one_side == {"sell": [], "buy": [[4088.88, 4088.88]]}
    assert parse_plan("SMART BUY ZONE\nTARGET 4095") is None
    assert parse_plan("BUY NOW 4088.88") is None


def test_confirmation_only_policy_and_plan_provenance():
    channel = -1001234510011
    other_channel = -1001234510001
    log = _LogCapture()
    fixed_ts = 1784811300.0
    active_contexts = {}
    ns = {
        "_time_module": SimpleNamespace(time=lambda: fixed_ts),
        "datetime": datetime,
        "timezone": timezone,
        "ZONE_SCREENSHOT_TZ_OFFSET_HOURS": 3.0,
        "ZONE_SCREENSHOT_MATCH_TOLERANCE": 0.75,
        "ZONE_SCREENSHOT_CHANNELS": {channel},
        "ZONE_CONFIRMATION_ONLY_CHANNELS": {channel},
        "CHANNELS": {channel: "Channel 10"},
        "_zone_screenshot_context": {},
        "_zone_auto_last_bar": {},
        "_save_zone_screenshot_context": lambda: True,
        "_active_zone_plan": lambda chat_id: active_contexts.get(chat_id),
        "log": log,
    }
    _load_functions(
        [
            "_zone_context_day",
            "_remember_zone_plan",
            "_effective_zone_auto_watch_channels",
            "_match_zone_screenshot_trade",
        ],
        ns,
    )

    effective = ns["_effective_zone_auto_watch_channels"](
        {channel, other_channel},
        {channel},
    )
    assert effective == {other_channel}

    ctx = ns["_remember_zone_plan"](
        channel,
        {"sell": [[4104.44, 4104.44]], "buy": [[4129.99, 4129.99]]},
        source_ts=fixed_ts,
        msg_id=6650,
        source_kind="image",
        source_excerpt="يلا نيويورك\nوعنا حفلة أخبار",
    )
    assert ctx["msg_id"] == 6650
    assert ctx["source_kind"] == "image"
    assert ctx["source_excerpt"] == "يلا نيويورك وعنا حفلة أخبار"
    active_contexts[channel] = ctx
    active_contexts[other_channel] = ctx

    # Exact 23/7 morning case: the channel's verified BUY 4104.13 came from
    # its published SELL liquidity level 4104.44. Confirmation-only mode must
    # accept the live position without inventing the direction from the label.
    morning = ns["_match_zone_screenshot_trade"](
        channel, "BUY", 4104.13, include_source=True
    )
    assert morning == {
        "zone": [4104.44, 4104.44],
        "published_side": "SELL",
        "direction_matched": False,
    }

    # Exact afternoon case remains a same-direction match.
    ctx["sell"] = [[4066.66, 4066.66]]
    afternoon = ns["_match_zone_screenshot_trade"](
        channel, "SELL", 4066.23, include_source=True
    )
    assert afternoon == {
        "zone": [4066.66, 4066.66],
        "published_side": "SELL",
        "direction_matched": True,
    }

    # Other zone channels preserve the original direction-specific matching.
    assert ns["_match_zone_screenshot_trade"](
        other_channel, "BUY", 4066.23
    ) is None
    assert any(
        "source=image msg_id=6650" in item
        and "caption='يلا نيويورك وعنا حفلة أخبار'" in item
        for item in log.infos
    )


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


def _run_watcher_once(
    previous_bar,
    resolved_symbols=None,
    unavailable_symbols=None,
    confirmation_only_channels=None,
):
    chat_id = -1001234510011
    bar = {"time": 1060, "open": 4040.0, "high": 4041.0,
           "low": 4038.4, "close": 4038.8}
    queued = []
    attempts = []
    exposure_calls = []
    log = _LogCapture()
    symbol_values = list(
        ["XAUUSDm"] if resolved_symbols is None else resolved_symbols
    )
    unavailable = set(unavailable_symbols or set())

    def resolve_gold_symbol():
        if len(symbol_values) > 1:
            return symbol_values.pop(0)
        return symbol_values[0] if symbol_values else None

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
            self.rate_symbols = []

        def copy_rates_from_pos(self, symbol, *_args):
            self.rate_calls += 1
            self.rate_symbols.append(symbol)
            if symbol in unavailable:
                return None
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
        "get_gold_symbol": resolve_gold_symbol,
        "ZONE_AUTO_WATCH_CHANNELS": {chat_id},
        "ZONE_CONFIRMATION_ONLY_CHANNELS": set(
            confirmation_only_channels or set()
        ),
        "ZONE_AUTO_WATCH_INTERVAL_SEC": 1.0,
        "ZONE_AUTO_MIN_BODY": 0.25,
        "ZONE_AUTO_MIN_PENETRATION": 0.20,
        "ZONE_AUTO_MAX_ENTRY_DISTANCE": 1.50,
        "CHANNELS": {chat_id: "Channel 10"},
        "_zone_auto_last_bar": {chat_id: previous_bar},
        "_active_zone_plan": lambda _cid: {"sell": [[4039.0, 4044.0]]},
        "_channel_has_zone_exposure": lambda cid: exposure_calls.append(cid) or False,
        "_zone_watcher_warning": lambda _key, message: log.warning(message),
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
    assert fake_mt5.rate_symbols == ["XAUUSDm"]
    assert exposure_calls == [-1001234510011]
    assert len(queued) == 1
    priority, event, edited = queued[0]
    assert priority == 0 and edited is False
    assert event.chat_id == -1001234510011
    assert event.message.message == "SELL GOLD NOW 4038.70"
    assert event._zone_auto_meta["action"] == "SELL"
    assert event._zone_auto_meta["bar_time"] == 1060
    assert len(attempts) == 1
    assert any("symbol=XAUUSDm" in item for item in log.infos)
    assert any("[AUTO-ZONE] rejection confirmed" in item for item in log.infos)


def test_confirmation_only_watcher_is_blocked_defensively():
    channel = -1001234510011
    queued, attempts, exposure_calls, fake_mt5, log = _run_watcher_once(
        1000,
        confirmation_only_channels={channel},
    )
    assert fake_mt5.rate_calls == 0
    assert queued == [] and attempts == [] and exposure_calls == []
    assert any(
        "[AUTO-ZONE] blocked [Channel 10]" in item
        for item in log.warnings
    )


def test_live_watcher_never_falls_back_to_unsuffixed_symbol():
    _queued, _attempts, _exposure_calls, fake_mt5, _log = _run_watcher_once(1060)
    assert fake_mt5.rate_symbols == ["XAUUSDm"]
    monitor_node = next(
        node for node in CORE_TREE.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "monitor_zone_rejections"
    )
    monitor_source = ast.get_source_segment(CORE_SOURCE, monitor_node) or ""
    assert "PREFERRED_GOLD_SYMBOL or \"XAUUSD\"" not in monitor_source


def test_live_watcher_refreshes_symbol_and_retries_same_cycle():
    _queued, _attempts, _exposure_calls, fake_mt5, log = _run_watcher_once(
        1060,
        resolved_symbols=["XAUUSD", "XAUUSDm"],
        unavailable_symbols={"XAUUSD"},
    )
    assert fake_mt5.rate_symbols == ["XAUUSD", "XAUUSDm"]
    assert any("old=XAUUSD new=XAUUSDm" in item for item in log.warnings)


def test_live_watcher_missing_symbol_fails_closed():
    queued, attempts, exposure_calls, fake_mt5, log = _run_watcher_once(
        1000,
        resolved_symbols=[],
    )
    assert fake_mt5.rate_calls == 0
    assert queued == [] and attempts == [] and exposure_calls == []
    assert any("symbol unavailable" in item for item in log.warnings)


def test_exposure_lookup_skipped_between_closed_bars():
    queued, attempts, exposure_calls, fake_mt5, _log = _run_watcher_once(1060)
    assert fake_mt5.rate_calls == 1
    assert exposure_calls == []
    assert queued == [] and attempts == []


def test_v857_operator_policy_and_new_exness_channel():
    exness_source = (ROOT / "bot_exness.py").read_text(encoding="utf-8")
    exness_tree = ast.parse(exness_source)
    channels_node = next(
        node.value for node in exness_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "CHANNELS"
                for target in node.targets)
    )
    config_node = next(
        node.value for node in exness_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "CONFIG"
                for target in node.targets)
    )
    channels = ast.literal_eval(channels_node)
    values = {
        key.value: value
        for key, value in zip(config_node.keys, config_node.values)
        if isinstance(key, ast.Constant)
    }
    assert channels == {}
    assert ast.literal_eval(values["channel_max_trade_loss"]) == {}
    assert ast.literal_eval(values["strict_trend_channels"]) == set()
    assert ast.literal_eval(values["shadow_channels"]) == set()
    assert ast.literal_eval(values["source_exposure_clusters"]) == []

    valetax_tree = ast.parse(
        (ROOT / "bot_valetax.py").read_text(encoding="utf-8")
    )
    valetax_config = next(
        node.value for node in valetax_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "CONFIG"
                for target in node.targets)
    )
    valetax_values = {
        key.value: value
        for key, value in zip(valetax_config.keys, valetax_config.values)
        if isinstance(key, ast.Constant)
    }
    assert ast.literal_eval(valetax_values["max_trades"]) == 0
    assert ast.literal_eval(valetax_values["max_daily_loss"]) == 50.0
    assert ast.literal_eval(valetax_values["bypass_daily_loss"]) == set()

    vantage_source = (ROOT / "bot_vantage.py").read_text(encoding="utf-8")
    just_source = (ROOT / "bot_justmarkets.py").read_text(encoding="utf-8")
    assert "CHANNELS = {" in vantage_source
    assert "CHANNELS = {" in just_source
    assert '"shadow_channels"' not in vantage_source
    assert '"shadow_channels"' not in just_source


def test_signal_group_aggregate_risk_reservations():
    ns = {
        "BOT_TAG": "EXNESS",
        "hashlib": __import__("hashlib"),
        "_time_module": real_time,
        "_signal_group_risk_state": {},
        "_signal_group_risk_lock": __import__("threading").RLock(),
        "_max_loss_for_channel": lambda _chat_id: 7.0,
    }
    _load_functions(
        [
            "_stamp_signal_group_budget",
            "_signal_risk_budget",
            "_signal_group_remaining",
            "_reserve_signal_group_risk",
            "_release_signal_group_risk",
        ],
        ns,
    )
    signals = [{"action": "BUY"}, {"action": "BUY"}]
    ns["_stamp_signal_group_budget"](signals, -1001, "group-a")
    assert signals[0]["_signal_total_risk_budget"] == 14.0
    assert signals[0]["_signal_leg_risk_budget"] == 7.0
    assert ns["_signal_risk_budget"](signals[0], -1001) == 7.0

    ok1, _reservation1, remaining1 = ns["_reserve_signal_group_risk"](
        signals[0], -1001, 7.0
    )
    ok2, reservation2, remaining2 = ns["_reserve_signal_group_risk"](
        signals[1], -1001, 7.0
    )
    ok3, _reservation3, remaining3 = ns["_reserve_signal_group_risk"](
        signals[1], -1001, 7.02
    )
    assert ok1 and ok2 and not ok3
    assert remaining1 == 0.0 and remaining2 == 0.0 and remaining3 == 0.0
    ns["_release_signal_group_risk"](reservation2)
    assert ns["_signal_group_remaining"](signals[0], -1001) == 7.0
    ns["_release_signal_group_risk"](_reservation1)
    assert ns["_signal_group_risk_state"] == {}

    whole = [{"action": "SELL"}, {"action": "SELL"}]
    ns["_stamp_signal_group_budget"](whole, -1001, "group-b")
    ok_whole, _res_whole, rem_whole = ns["_reserve_signal_group_risk"](
        whole[0], -1001, 7.0
    )
    ok_extra, _res_extra, rem_extra = ns["_reserve_signal_group_risk"](
        whole[1], -1001, 0.01
    )
    assert ok_whole and rem_whole == 0.0
    assert ok_extra and rem_extra == 6.99

    strict = [{"action": "BUY"}, {"action": "BUY"}]
    ns["_stamp_signal_group_budget"](strict, -1001, "group-c")
    ok_strict, _strict_res, _ = ns["_reserve_signal_group_risk"](
        strict[0], -1001, 3.5
    )
    over_strict, _over_res, _ = ns["_reserve_signal_group_risk"](
        strict[1], -1001, 7.02
    )
    assert ok_strict and not over_strict

    unverified = {"action": "BUY"}
    over_single, _none, _ = ns["_reserve_signal_group_risk"](
        unverified, -1001, 7.02
    )
    assert not over_single

    import random
    rng = random.Random(857)
    for case in range(1000):
        ns["_signal_group_risk_state"].clear()
        legs = [{"action": "BUY"} for _ in range(rng.randint(1, 5))]
        ns["_stamp_signal_group_budget"](legs, -1001, f"fuzz-{case}")
        accepted = 0.0
        for leg in legs:
            requested = rng.uniform(0.01, 8.0)
            ok, _reservation, _remaining = ns["_reserve_signal_group_risk"](
                leg, -1001, requested
            )
            if ok:
                accepted += requested
                assert requested <= 7.01
        assert accepted <= (7.01 * len(legs))


def test_signal_group_risk_restores_only_live_tickets():
    import os
    import threading
    import channel_guard

    original = os.getcwd()
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        try:
            channel_guard.configure_audit_file("EXNESS")
            base_sig = {
                "_signal_group_id": "restart-group",
                "_signal_total_risk_budget": 3.0,
                "_executed_risk_usd": 1.5,
            }
            channel_guard.register_trade_audit(
                101, -1, "Channel A", "XAUUSD", "BUY", 4100.0,
                "MARKET", dict(base_sig),
            )
            channel_guard.register_trade_audit(
                102, -1, "Channel A", "XAUUSD", "BUY", 4101.0,
                "MARKET", dict(base_sig),
            )
            usage = channel_guard.open_signal_group_risk_usage({101})
            assert usage == {
                "restart-group": {"used": 1.5, "total": 3.0}
            }

            ns = {
                "BOT_TAG": "EXNESS",
                "log": _LogCapture(),
                "_time_module": real_time,
                "_signal_group_risk_state": {},
                "_signal_group_risk_lock": threading.RLock(),
            }
            _load_functions(["_restore_open_signal_group_risk"], ns)
            assert ns["_restore_open_signal_group_risk"]({101}) is True
            assert ns["_signal_group_risk_state"] == {}
            assert any(
                "shared_group_cap=OFF" in item
                for item in ns["log"].infos
            )
        finally:
            channel_guard.configure_audit_file("TEST_RESET")
            os.chdir(original)


def test_promo_filter_is_early_and_signal_safe():
    def leading(text, allow_details=True):
        first = str(text).strip().upper()
        if first.startswith(("BUY", "GOLD BUY", "XAUUSD BUY")):
            return "BUY"
        if first.startswith(("SELL", "GOLD SELL", "XAUUSD SELL")):
            return "SELL"
        return None

    ns = {
        "re": re,
        "ZONE_SCREENSHOT_CHANNELS": {-1001234510011},
        "_line_trade_command_action": leading,
        "is_quick_entry_signal": lambda _text: None,
    }
    _load_functions(["_is_high_confidence_promo"], ns)
    is_promo = ns["_is_high_confidence_promo"]

    assert is_promo(
        "العدد محدود، احجز مكانك وانضم للقناة الخاصة\n"
        "https://t.me/example_channel"
    )
    assert is_promo(
        "JOIN OUR FREE VIP CHANNEL https://t.me/example_channel",
        has_media=True,
        vision_allowed=True,
    )
    assert not is_promo(
        "SELL GOLD LIMIT 4120\nSL 4130\nTP 4105\nhttps://t.me/example_channel"
    )
    assert not is_promo(
        "خطة اليوم https://t.me/example_channel",
        chat_id=-1001234510011,
        has_media=True,
        vision_allowed=True,
    )


def test_trade_ready_health_verdict():
    ns = {}
    _load_functions(
        ["_mt5_session_verdict", "_mt5_trade_ready_verdict"], ns
    )
    verdict = ns["_mt5_trade_ready_verdict"]
    account = SimpleNamespace(
        login=7, trade_allowed=True, trade_expert=True
    )
    terminal = SimpleNamespace(
        connected=True, trade_allowed=True, tradeapi_disabled=False
    )
    assert verdict(7, account, terminal) == (True, "trade_ready")
    assert verdict(
        7, account,
        SimpleNamespace(
            connected=True, trade_allowed=False, tradeapi_disabled=False
        ),
    ) == (False, "terminal_autotrading_disabled")
    assert verdict(
        7,
        SimpleNamespace(login=7, trade_allowed=False, trade_expert=True),
        terminal,
    ) == (False, "account_trading_disabled")


def test_source_cluster_exposure_is_fail_closed():
    cluster_raw = [{
        "name": "shared",
        "channels": {-1, -2, -3, -4},
        "max_open": 1,
    }]
    positions = [SimpleNamespace(ticket=88, owner=-2)]
    ns = {
        "mt5": SimpleNamespace(
            positions_get=lambda: tuple(positions),
            orders_get=lambda: (),
        ),
        "_SOURCE_CLUSTER_BY_CHANNEL": {},
        "VIP_CHANNELS": set(),
        "MAX_TRADES_PER_CHANNEL": 3,
        "is_position_for_channel": (
            lambda obj, channel_id: getattr(obj, "owner", None) == channel_id
        ),
    }
    _load_functions(
        [
            "_configure_source_exposure_clusters",
            "_source_cluster_exposure",
            "_channel_exposure_verdict",
        ],
        ns,
    )
    _clusters, index = ns["_configure_source_exposure_clusters"](cluster_raw)
    ns["_SOURCE_CLUSTER_BY_CHANNEL"] = index
    blocked, reason, details = ns["_source_cluster_exposure"](-1)
    assert blocked and reason == "cluster_exposure_limit"
    assert details["count"] == 1 and details["max_open"] == 1
    ns["mt5"] = SimpleNamespace(
        positions_get=lambda: None,
        orders_get=lambda: (),
    )
    blocked, reason, _details = ns["_source_cluster_exposure"](-1)
    assert blocked and reason == "mt5_exposure_read_failed"
    blocked, reason, details = ns["_channel_exposure_verdict"](-1)
    assert blocked and reason == "mt5_exposure_read_failed"
    assert details["max_open"] == 3


def test_weekly_sqlite_ledger_groups_by_signal():
    import os
    import channel_weekly_ledger as ledger

    original = os.getcwd()
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        try:
            path = ledger.configure("EXNESS", {-1: "Channel A"})
            assert path and path.name == "channel_weekly_ledger_EXNESS.sqlite3"
            assert ledger.record(
                "message_received", chat_id=-1, message_id=10
            )
            assert ledger.record(
                "actionable_signal", chat_id=-1, message_id=10,
                signal_group_id="g1", sig={"action": "BUY", "symbol": "XAUUSD"},
            )
            assert ledger.record(
                "order_placed", chat_id=-1, message_id=10,
                signal_group_id="g1", ticket=101, risk_budget=1.5,
            )
            assert ledger.record(
                "order_placed", chat_id=-1, message_id=10,
                signal_group_id="g1", ticket=102, risk_budget=1.5,
            )
            assert ledger.record(
                "trade_closed", chat_id=-1, signal_group_id="g1",
                ticket=101, pnl=1.5, risk_budget=1.5,
                r_multiple=1.0, mfe=2.0, mae=0.5,
            )
            report = ledger.build_report(7)
            assert len(report) == 1
            row = report[0]
            assert row["signal_groups"] == 1
            assert row["executed_groups"] == 1
            assert row["orders"] == 2
            assert row["closed_orders"] == 1
            assert row["closed_groups"] == 1
            assert row["net_pnl"] == 1.5
            assert row["avg_r"] == 1.0
        finally:
            ledger._DB_PATH = None
            os.chdir(original)


def test_weekly_report_notification_is_chunked():
    sent = []

    async def fake_notify(message):
        sent.append(message)

    ns = {"notify": fake_notify}
    _load_functions(["_notify_chunked"], ns)
    message = "\n".join(
        f"channel-{index} " + ("x" * 30)
        for index in range(8)
    )
    real_asyncio.run(ns["_notify_chunked"](message, max_chars=80))
    assert len(sent) > 1
    assert all(len(chunk) <= 80 for chunk in sent)
    assert "".join(sent).replace("\n", "") == message.replace("\n", "")


def main():
    tests = [
        test_compile_and_release_invariants,
        test_selected_bots_daily_quota_are_unlimited,
        test_explicit_mt5_login_and_account_ownership,
        test_fused_now_commands_bypass_labeled_update_router,
        test_active_stop_negative_age_guard,
        test_example_channel_multiline_tp_and_spread_sl_continuations,
        test_rejection_evaluator_regressions,
        test_zero_width_level_invalidation_regression,
        test_extended_extended_retest_policy,
        test_live_smart_level_bulletin_parser,
        test_confirmation_only_policy_and_plan_provenance,
        test_zone_context_round_trip_is_per_bot,
        test_exposure_failure_is_visible_and_rate_limited,
        test_live_watcher_event_reaches_queue,
        test_confirmation_only_watcher_is_blocked_defensively,
        test_live_watcher_never_falls_back_to_unsuffixed_symbol,
        test_live_watcher_refreshes_symbol_and_retries_same_cycle,
        test_live_watcher_missing_symbol_fails_closed,
        test_exposure_lookup_skipped_between_closed_bars,
        test_v857_operator_policy_and_new_exness_channel,
        test_signal_group_aggregate_risk_reservations,
        test_signal_group_risk_restores_only_live_tickets,
        test_promo_filter_is_early_and_signal_safe,
        test_trade_ready_health_verdict,
        test_source_cluster_exposure_is_fail_closed,
        test_weekly_sqlite_ledger_groups_by_signal,
        test_weekly_report_notification_is_chunked,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} V85.11 regression groups")


if __name__ == "__main__":
    main()
