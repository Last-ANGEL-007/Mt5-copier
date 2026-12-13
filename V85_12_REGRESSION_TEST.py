# -*- coding: utf-8 -*-
"""Focused V85.12 policy, breakeven and trailing checks; no live services."""

import ast
import hashlib
import pathlib
import re
import time
from types import SimpleNamespace


ROOT = pathlib.Path(__file__).resolve().parent
CORE_PATH = ROOT / "core_bot.py"
CORE_SOURCE = CORE_PATH.read_text(encoding="utf-8")
CORE_TREE = ast.parse(CORE_SOURCE, filename=str(CORE_PATH))
BOT_PATHS = sorted(ROOT.glob("bot_*.py"))


def _load_functions(names, namespace):
    wanted = set(names)
    nodes = [
        node
        for node in CORE_TREE.body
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

    def error(self, message, *args, **kwargs):
        self.messages.append(("ERROR", str(message)))

    def debug(self, message, *args, **kwargs):
        self.messages.append(("DEBUG", str(message)))


def test_release_and_all_bot_configs_pin_full_risk():
    assert (
        '__version__ = "FINAL175-V85.18-CASCADE-LIFECYCLE"'
        in CORE_SOURCE
    )
    assert len(BOT_PATHS) == 7
    for path in BOT_PATHS:
        source = path.read_text(encoding="utf-8")
        assert '"max_trade_loss"' in source and ": 7.0" in source, path.name
        assert '"counter_trend_lot_factor": 1.0' in source, path.name
        assert '"counter_trend_risk_factor": 1.0' in source, path.name
    exness = (ROOT / "bot_exness.py").read_text(encoding="utf-8")
    assert '"late_entry_market_max_distance": 0.5' in exness


def test_full_risk_has_no_message_or_cross_ticket_aggregate_cap():
    namespace = {
        "hashlib": hashlib,
        "BOT_TAG": "TEST",
        "_max_loss_for_channel": lambda _chat_id: 7.0,
    }
    _load_functions(
        [
            "_stamp_signal_group_budget",
            "_signal_risk_budget",
            "_signal_group_remaining",
            "_reserve_signal_group_risk",
        ],
        namespace,
    )
    entries = [
        {"action": "BUY", "_trend_risk_factor": 0.5}
        for _ in range(5)
    ]
    stamped = namespace["_stamp_signal_group_budget"](
        entries, -1001, "one-message"
    )
    assert len(stamped) == 5
    assert all(item["_signal_leg_risk_budget"] == 7.0 for item in stamped)
    assert all(item["_signal_total_risk_budget"] == 35.0 for item in stamped)
    assert all(namespace["_signal_risk_budget"](item, -1001) == 7.0
               for item in stamped)

    # Repeated reservations against the same message/group stay independent.
    for item in stamped:
        ok, reservation, remaining = namespace["_reserve_signal_group_risk"](
            item, -1001, 7.0
        )
        assert ok and reservation is None and remaining == 0.0
    assert namespace["_signal_group_remaining"](stamped[0], -1001) == 7.0


def test_fully_opposed_trend_keeps_full_factor():
    namespace = {"COUNTER_TREND_RISK_FACTOR": 1.0}
    _load_functions(["_trend_relation", "_trend_observation"], namespace)
    result = namespace["_trend_observation"]("BUY", "BEARISH", "BEARISH")
    assert result["alignment"] == "opposed"
    assert result["risk_factor"] == 1.0


def test_close_at_entry_live_wording_and_typo():
    namespace = {"re": re}
    _load_functions(["_is_close_at_entry_breakeven_phrase"], namespace)
    detect = namespace["_is_close_at_entry_breakeven_phrase"]
    accepted = (
        "قفل على الدخول",
        "قفل عله الدخول",
        "اقفل علي سعر الدخول",
        "اغلق الصفقة عند نقطة الدخول",
        "close at entry",
        "exit at breakeven",
    )
    rejected = (
        "اقفل الصفقة حالا",
        "قفل السوق",
        "الدخول من جديد",
        "نتائج الدخول ممتازة",
    )
    for text in accepted:
        assert detect(text), text
    for text in rejected:
        assert not detect(text), text

    parse_namespace = {
        "re": re,
        "_looks_like_explicit_trade_signal": lambda _text: False,
        "_is_ambiguous_labeled_sl_update": lambda _text: False,
        "_is_close_at_entry_breakeven_phrase": detect,
    }
    _load_functions(["parse_management_cmd"], parse_namespace)
    for text in accepted:
        assert parse_namespace["parse_management_cmd"](text) == {
            "type": "breakeven"
        }, text

    # The dedicated branch must precede every generic close-price branch.
    dedicated = CORE_SOURCE.index(
        'globals().get(\n        "_is_close_at_entry_breakeven_phrase"'
    )
    generic = CORE_SOURCE.index("_targeted_entries = re.search", dedicated)
    assert dedicated < generic


def test_breakeven_profitable_moves_sl_to_entry_and_clears_tp():
    calls = []
    state = {77: {
        "breakeven_exit_at_entry": True,
        "breakeven_exit_price": 3999.0,
        "breakeven_exit_pending": True,
    }}
    mt5 = SimpleNamespace(
        TRADE_RETCODE_DONE=10009,
        TRADE_RETCODE_NO_CHANGES=10025,
        symbol_info=lambda _symbol: SimpleNamespace(
            point=0.01, digits=2, trade_stops_level=0
        ),
        symbol_info_tick=lambda _symbol: SimpleNamespace(
            bid=4002.0, ask=4002.2
        ),
    )

    def safe_sltp(symbol, ticket, sl, tp, allow_explicit_tp=False):
        calls.append((symbol, ticket, sl, tp, allow_explicit_tp))
        return SimpleNamespace(retcode=10009)

    namespace = {
        "mt5": mt5,
        "safe_sltp": safe_sltp,
        "_trailing_state": state,
        "_save_trailing_state": lambda: None,
        "_time_module": time,
        "log": _Log(),
    }
    _load_functions(
        ["_safe_breakeven_target", "_apply_breakeven_instruction"],
        namespace,
    )
    position = SimpleNamespace(
        symbol="XAUUSDm", ticket=77, type=0, price_open=4000.0,
        sl=3993.0, tp=4010.0,
    )
    ok, mode, target = namespace["_apply_breakeven_instruction"](position)
    assert ok and mode == "sl_at_entry" and target == 4000.0
    assert calls == [("XAUUSDm", 77, 4000.0, 0.0, True)]
    assert "breakeven_exit_at_entry" not in state[77]


def test_breakeven_losing_arms_persistent_tp_at_entry():
    calls = []
    state = {}
    mt5 = SimpleNamespace(
        TRADE_RETCODE_DONE=10009,
        TRADE_RETCODE_NO_CHANGES=10025,
        symbol_info=lambda _symbol: SimpleNamespace(
            point=0.01, digits=2, trade_stops_level=0
        ),
        symbol_info_tick=lambda _symbol: SimpleNamespace(
            bid=4001.8, ask=4002.0
        ),
    )

    def safe_sltp(symbol, ticket, sl, tp, allow_explicit_tp=False):
        calls.append((symbol, ticket, sl, tp, allow_explicit_tp))
        return SimpleNamespace(retcode=10009)

    namespace = {
        "mt5": mt5,
        "safe_sltp": safe_sltp,
        "_trailing_state": state,
        "_save_trailing_state": lambda: None,
        "_time_module": time,
        "log": _Log(),
    }
    _load_functions(
        ["_safe_breakeven_target", "_apply_breakeven_instruction"],
        namespace,
    )
    position = SimpleNamespace(
        symbol="XAUUSDm", ticket=88, type=1, price_open=4000.0,
        sl=4007.0, tp=0.0,
    )
    ok, mode, target = namespace["_apply_breakeven_instruction"](position)
    assert ok and mode == "tp_at_entry" and target == 4000.0
    assert calls == [("XAUUSDm", 88, 4007.0, 4000.0, True)]
    assert state[88]["breakeven_exit_at_entry"] is True
    assert state[88]["breakeven_exit_pending"] is False
    assert state[88]["breakeven_exit_price"] == 4000.0


def test_breakeven_broker_rejection_is_persisted_for_retry():
    state = {}
    mt5 = SimpleNamespace(
        TRADE_RETCODE_DONE=10009,
        TRADE_RETCODE_NO_CHANGES=10025,
        symbol_info=lambda _symbol: SimpleNamespace(
            point=0.01, digits=2, trade_stops_level=0
        ),
        symbol_info_tick=lambda _symbol: SimpleNamespace(
            bid=3999.98, ask=4000.0
        ),
    )
    namespace = {
        "mt5": mt5,
        "safe_sltp": lambda *_args, **_kwargs: SimpleNamespace(retcode=10016),
        "_trailing_state": state,
        "_save_trailing_state": lambda: None,
        "_time_module": time,
        "log": _Log(),
    }
    _load_functions(
        ["_safe_breakeven_target", "_apply_breakeven_instruction"],
        namespace,
    )
    position = SimpleNamespace(
        symbol="XAUUSDm", ticket=99, type=0, price_open=4000.0,
        sl=3993.0, tp=0.0,
    )
    ok, mode, target = namespace["_apply_breakeven_instruction"](position)
    assert not ok and mode == "tp_pending" and target == 4000.0
    assert state[99]["breakeven_exit_at_entry"] is True
    assert state[99]["breakeven_exit_pending"] is True
    assert "will retry from trailing monitor" in "\n".join(
        message for _, message in namespace["log"].messages
    )


def test_same_channel_reinforcement_is_not_blocked_by_source_cluster():
    current, other = -1001, -1002
    same_position = SimpleNamespace(ticket=11, owner=current)
    namespace = {
        "_SOURCE_CLUSTER_BY_CHANNEL": {
            current: {
                "name": "COPY_FAMILY",
                "channels": {current, other},
                "max_open": 1,
            },
            other: {
                "name": "COPY_FAMILY",
                "channels": {current, other},
                "max_open": 1,
            },
        },
        "mt5": SimpleNamespace(
            positions_get=lambda: [same_position],
            orders_get=lambda: [],
        ),
        "is_position_for_channel": (
            lambda obj, channel_id: obj.owner == channel_id
        ),
    }
    _load_functions(["_source_cluster_exposure"], namespace)
    verdict = namespace["_source_cluster_exposure"]
    blocked_same, _, details_same = verdict(current)
    blocked_other, _, details_other = verdict(other)
    assert not blocked_same
    assert len(details_same["same_channel_open"]) == 1
    assert blocked_other
    assert len(details_other["other_channel_open"]) == 1
    assert "صفقة مفتوحة بنفس الاتجاه — تم تجاهل signal جديد" not in CORE_SOURCE


def test_trailing_progressive_floors_and_price_conversion():
    namespace = {"MIN_PROFIT_LOCK_USD": 1.0}
    _load_functions(
        ["_profit_lock_target_usd", "_profit_usd_to_price"],
        namespace,
    )
    target = namespace["_profit_lock_target_usd"]
    convert = namespace["_profit_usd_to_price"]
    assert target(1.49) == 0.0
    assert target(1.60) == 1.0
    assert target(3.00) == 1.65
    assert target(5.00) == 3.25
    assert convert(4000.0, True, 1.65, 0.01, 1.0, 0.01, 2) == 4001.65
    assert convert(4000.0, False, 1.65, 0.01, 1.0, 0.01, 2) == 3998.35

    # Verify the two independent floors and monotonic tightening directions.
    assert "ATR_TRAIL_MULT       = 2.0" in CORE_SOURCE
    assert "new_sl = round(max(_sl_plock, _sl_atr), digits)" in CORE_SOURCE
    assert "new_sl = round(min(_sl_plock, _sl_atr), digits)" in CORE_SOURCE
    assert "USE_CHANNEL_TP_LADDER = False" in CORE_SOURCE
    assert "USE_VIRTUAL_TP_TRAILING = True" in CORE_SOURCE
    assert "Breakeven TP retry pending" in CORE_SOURCE


def main():
    tests = [
        test_release_and_all_bot_configs_pin_full_risk,
        test_full_risk_has_no_message_or_cross_ticket_aggregate_cap,
        test_fully_opposed_trend_keeps_full_factor,
        test_close_at_entry_live_wording_and_typo,
        test_breakeven_profitable_moves_sl_to_entry_and_clears_tp,
        test_breakeven_losing_arms_persistent_tp_at_entry,
        test_breakeven_broker_rejection_is_persisted_for_retry,
        test_same_channel_reinforcement_is_not_blocked_by_source_cluster,
        test_trailing_progressive_floors_and_price_conversion,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} focused V85.12 regression groups")


if __name__ == "__main__":
    main()
