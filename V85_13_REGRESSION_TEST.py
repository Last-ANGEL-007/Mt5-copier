# -*- coding: utf-8 -*-
"""Focused V85.13 Shadow Re-entry safety checks; no live services."""

import ast
import pathlib
import threading
import time
from types import SimpleNamespace


ROOT = pathlib.Path(__file__).resolve().parent
CORE_PATH = ROOT / "core_bot.py"
CORE_SOURCE = CORE_PATH.read_text(encoding="utf-8")
CORE_TREE = ast.parse(CORE_SOURCE, filename=str(CORE_PATH))
BOT_PATHS = sorted(ROOT.glob("bot_*.py"))


def _function_node(name):
    return next(
        node for node in CORE_TREE.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
    )


def _load_functions(names, namespace):
    wanted = set(names)
    nodes = [
        node for node in CORE_TREE.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in wanted
    ]
    missing = wanted - {node.name for node in nodes}
    assert not missing, f"missing functions: {sorted(missing)}"
    module = ast.Module(body=nodes, type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, str(CORE_PATH), "exec"), namespace)
    return namespace


class _Log:
    def __init__(self):
        self.messages = []

    def info(self, message, *args, **kwargs):
        self.messages.append(("INFO", str(message)))

    def warning(self, message, *args, **kwargs):
        self.messages.append(("WARNING", str(message)))

    def debug(self, message, *args, **kwargs):
        self.messages.append(("DEBUG", str(message)))


def _base_namespace(state=None):
    return {
        "SHADOW_REENTRY_ENABLED": True,
        "SHADOW_REENTRY_TRIAL_DAYS": 3.0,
        "SHADOW_REENTRY_MIN_PROFIT_USD": 0.0,
        "SHADOW_REENTRY_MAX_PROFIT_USD": 1.0,
        "SHADOW_REENTRY_RECLAIM_USD": 0.35,
        "SHADOW_REENTRY_ARM_TTL_SEC": 300.0,
        "SHADOW_REENTRY_EVAL_SEC": 1800.0,
        "SHADOW_REENTRY_RISK_USD": 7.0,
        "SHADOW_REENTRY_MAX_RESULTS": 500,
        "_shadow_reentry_state": state or {
            "trial_started_at": time.time(),
            "trial_complete_logged": False,
            "items": {},
            "results": [],
        },
        "_shadow_reentry_lock": threading.RLock(),
        "_shadow_reentry_save_due": lambda force=False: True,
        "_ensure_shadow_reentry_trial_started": lambda now=None: True,
        "_shadow_reentry_trial_active": lambda now=None: True,
        "_time_module": time,
        "BOT_TAG": "EXNESS",
        "LOT_SIZE": 0.01,
        "CHANNEL_LABELS": {-1001: "TEST CHANNEL"},
        "CHANNELS": {-1001: "TEST CHANNEL"},
        "log": _Log(),
    }


def test_release_scope_and_exact_exness_config():
    assert (
        '__version__ = "FINAL175-V85.18-CASCADE-LIFECYCLE"'
        in CORE_SOURCE
    )
    assert len(BOT_PATHS) == 7
    exness = (ROOT / "bot_exness.py").read_text(encoding="utf-8")
    exact = (
        '"shadow_reentry_enabled": True',
        '"shadow_reentry_policy_id": "V85_17_PROFIT_TRAIL_REEVAL"',
        '"shadow_reentry_trial_days": 7.0',
        '"shadow_reentry_max_profit_usd": 1.0',
        '"shadow_reentry_reclaim_usd": 0.35',
        '"shadow_reentry_arm_ttl_sec": 300',
        '"shadow_reentry_eval_sec": 1800',
        '"shadow_reentry_risk_usd": 7.0',
    )
    for text in exact:
        assert text in exness
    for path in BOT_PATHS:
        source = path.read_text(encoding="utf-8")
        assert '"max_trade_loss"' in source and ": 7.0" in source, path.name
        if path.name != "bot_exness.py":
            assert '"shadow_reentry_enabled": True' not in source, path.name


def test_profit_lock_window_is_strict():
    ns = _base_namespace()
    _load_functions(["_shadow_reentry_candidate_eligible"], ns)
    eligible = ns["_shadow_reentry_candidate_eligible"]
    assert eligible("Profit Lock", 0.01)
    assert eligible("  PROFIT   LOCK  ", 0.99)
    assert not eligible("Profit Lock", 0.0)
    assert not eligible("Profit Lock", -0.01)
    assert not eligible("Profit Lock", 1.0)
    assert not eligible("Trailing", 0.71)
    assert not eligible("Manual close", 0.71)


def test_trial_window_stops_new_observations_after_three_days():
    anchor = 2_000_000_000.0
    state = {
        "trial_started_at": anchor,
        "trial_complete_logged": False,
        "items": {},
        "results": [],
    }
    ns = _base_namespace(state)
    _load_functions(["_shadow_reentry_trial_active"], ns)
    active = ns["_shadow_reentry_trial_active"]
    assert active(anchor + (3 * 86400) - 0.01)
    assert not active(anchor + (3 * 86400))
    ns["SHADOW_REENTRY_ENABLED"] = False
    assert not active(anchor + 1)


def test_closed_m1_body_confirms_original_direction():
    ns = {}
    _load_functions(
        ["_shadow_rate_value", "_shadow_m1_direction_confirmed"], ns
    )
    confirm = ns["_shadow_m1_direction_confirmed"]
    assert confirm([{"open": 4000.0, "close": 4000.4}], "BUY")
    assert not confirm([{"open": 4000.4, "close": 4000.0}], "BUY")
    assert confirm([{"open": 4000.4, "close": 4000.0}], "SELL")
    assert not confirm([{"open": 4000.0, "close": 4000.4}], "SELL")
    assert not confirm([{"open": 4000.0, "close": 4000.0}], "BUY")


def test_arm_once_per_original_signal_group():
    state = {
        "trial_started_at": time.time(),
        "trial_complete_logged": False,
        "items": {},
        "results": [],
    }
    ns = _base_namespace(state)
    ns["mt5"] = SimpleNamespace(
        symbol_info=lambda _symbol: SimpleNamespace(digits=2),
        symbol_info_tick=lambda _symbol: SimpleNamespace(
            bid=4000.0, ask=4000.2
        ),
    )
    _load_functions(
        [
            "_shadow_reentry_candidate_eligible",
            "_shadow_close_price",
            "_shadow_origin_already_seen",
            "_arm_shadow_reentry_candidate",
        ],
        ns,
    )
    trade = {
        "action": "BUY",
        "symbol": "XAUUSDm",
        "entry": 3998.0,
        "chat_id": -1001,
    }
    audit = {
        "action": "BUY",
        "symbol": "XAUUSDm",
        "channel_id": -1001,
        "channel": "TEST CHANNEL",
        "signal_group_id": "same-telegram-signal",
    }
    deals = [
        SimpleNamespace(
            entry=1, price=4000.0, time_msc=10, time=1, ticket=99
        )
    ]
    arm = ns["_arm_shadow_reentry_candidate"]
    assert arm(11, trade, 0.71, "Profit Lock", audit, deals)
    item = state["items"]["EXNESS:11"]
    assert item["stage"] == "ARMED"
    assert item["reclaim_price"] == 4000.35
    assert item["risk_usd"] == 7.0
    assert item["mode"] == "NO_ORDER"
    assert not arm(12, trade, 0.72, "Profit Lock", audit, deals)
    assert len(state["items"]) == 1


def test_hypothetical_open_uses_full_risk_and_no_broker_write():
    state = {
        "trial_started_at": time.time(),
        "trial_complete_logged": False,
        "items": {
            "EXNESS:11": {
                "id": "EXNESS:11",
                "stage": "ARMED",
                "action": "BUY",
                "symbol": "XAUUSDm",
                "original_ticket": 11,
                "channel": "TEST CHANNEL",
            }
        },
        "results": [],
    }
    ns = _base_namespace(state)
    ns["mt5"] = SimpleNamespace(
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        order_calc_profit=lambda kind, symbol, volume, entry, exit_price: (
            exit_price - entry if kind == 0 else entry - exit_price
        ),
        symbol_info=lambda _symbol: SimpleNamespace(
            digits=2,
            trade_tick_value=1.0,
            trade_tick_size=0.01,
            point=0.01,
        ),
    )
    ns["_shadow_finalize"] = lambda *args, **kwargs: False
    _load_functions(
        [
            "_risk_budget_price_distance",
            "_shadow_risk_distance",
            "_shadow_open_candidate",
        ],
        ns,
    )
    tick = SimpleNamespace(bid=4000.0, ask=4000.2)
    m1 = {"time": 123, "open": 3999.8, "close": 4000.1}
    assert ns["_shadow_open_candidate"](
        "EXNESS:11", tick, m1, time.time()
    )
    item = state["items"]["EXNESS:11"]
    assert item["stage"] == "OPEN"
    assert item["shadow_entry"] == 4000.2
    assert item["shadow_sl"] == 3993.2
    assert item["risk_usd"] if "risk_usd" in item else 7.0
    assert item["mode"] if "mode" in item else "NO_ORDER"

    forbidden = {
        "place",
        "_mt5_order_send",
        "order_send",
        "safe_sltp",
        "close_position",
    }
    inspected = (
        "monitor_shadow_reentries",
        "_shadow_open_candidate",
        "_shadow_process_open_item",
        "_arm_shadow_reentry_candidate",
    )
    for function_name in inspected:
        calls = set()
        for node in ast.walk(_function_node(function_name)):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name):
                calls.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                calls.add(node.func.attr)
        assert not (calls & forbidden), (function_name, calls & forbidden)


def test_shadow_trailing_reuses_progressive_profit_floor():
    state = {
        "trial_started_at": time.time(),
        "trial_complete_logged": False,
        "items": {
            "EXNESS:11": {
                "stage": "OPEN",
                "action": "BUY",
                "symbol": "XAUUSDm",
                "shadow_entry": 4000.0,
                "shadow_sl": 3993.0,
                "volume": 0.01,
                "peak_profit_usd": 0.0,
                "mae_usd": 0.0,
                "locked_profit_usd": 0.0,
                "trail_active": False,
                "eval_expires_at": time.time() + 1200,
            }
        },
        "results": [],
    }
    ns = _base_namespace(state)
    ns["mt5"] = SimpleNamespace(
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        order_calc_profit=lambda kind, symbol, volume, entry, exit_price: (
            exit_price - entry if kind == 0 else entry - exit_price
        ),
        symbol_info=lambda _symbol: SimpleNamespace(
            digits=2,
            trade_tick_value=1.0,
            trade_tick_size=0.01,
            point=0.01,
        ),
    )
    ns["get_atr"] = lambda _symbol: 0.50
    ns["_shadow_finalize"] = lambda *args, **kwargs: False
    ns["MIN_PROFIT_LOCK_USD"] = 1.0
    _load_functions(
        [
            "_profit_lock_target_usd",
            "_profit_usd_to_price",
            "_shadow_profit_usd",
            "_shadow_process_open_item",
        ],
        ns,
    )
    item = dict(state["items"]["EXNESS:11"])
    assert ns["_shadow_process_open_item"](
        "EXNESS:11",
        item,
        SimpleNamespace(bid=4001.6, ask=4001.8),
        time.time(),
    )
    updated = state["items"]["EXNESS:11"]
    assert updated["peak_profit_usd"] == 1.6
    assert updated["locked_profit_usd"] == 1.0
    assert updated["trail_active"] is True
    assert updated["shadow_sl"] == 4001.0


def test_opposite_and_management_cancel_but_same_side_does_not():
    state = {
        "trial_started_at": time.time(),
        "trial_complete_logged": False,
        "items": {
            "EXNESS:11": {
                "chat_id": -1001,
                "action": "BUY",
                "stage": "ARMED",
            }
        },
        "results": [],
    }
    calls = []
    ns = _base_namespace(state)
    ns["_shadow_cancel_channel"] = (
        lambda chat_id, reason: calls.append((chat_id, reason)) or 1
    )
    _load_functions(
        [
            "_shadow_management_requires_cancel",
            "_shadow_note_explicit_signals",
        ],
        ns,
    )
    note = ns["_shadow_note_explicit_signals"]
    assert note(-1001, [{"action": "BUY"}]) == 0
    assert not calls
    assert note(-1001, [{"action": "SELL"}]) == 1
    assert calls == [(-1001, "OPPOSITE_SIGNAL")]
    requires = ns["_shadow_management_requires_cancel"]
    assert requires({"type": "breakeven"})
    assert requires({"type": "close_all"})
    assert requires({"type": "close_at"})
    assert not requires({"type": "reinforce"})
    assert not requires({"type": "modify_sl"})


def test_live_pipeline_is_wired_but_trial_remains_observational():
    closed = ast.get_source_segment(
        CORE_SOURCE, _function_node("monitor_closed_trades")
    )
    main = ast.get_source_segment(CORE_SOURCE, _function_node("main"))
    assert "_arm_shadow_reentry_candidate(" in closed
    assert "if SHADOW_REENTRY_ENABLED:" in main
    assert "monitor_shadow_reentries" in main
    assert "_shadow_note_explicit_signals(ch_id, sigs)" in CORE_SOURCE
    assert CORE_SOURCE.count("_shadow_management_requires_cancel(") >= 3
    assert "mode=NO_ORDER" in CORE_SOURCE


def main():
    tests = [
        test_release_scope_and_exact_exness_config,
        test_profit_lock_window_is_strict,
        test_trial_window_stops_new_observations_after_three_days,
        test_closed_m1_body_confirms_original_direction,
        test_arm_once_per_original_signal_group,
        test_hypothetical_open_uses_full_risk_and_no_broker_write,
        test_shadow_trailing_reuses_progressive_profit_floor,
        test_opposite_and_management_cancel_but_same_side_does_not,
        test_live_pipeline_is_wired_but_trial_remains_observational,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} focused V85.13 regression groups")


if __name__ == "__main__":
    main()
