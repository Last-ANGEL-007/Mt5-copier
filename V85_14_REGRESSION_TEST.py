# -*- coding: utf-8 -*-
"""Focused V85.14 channel-reinforcement checks; no live services."""

import ast
import pathlib
import re
from types import SimpleNamespace


ROOT = pathlib.Path(__file__).resolve().parent
CORE_PATH = ROOT / "core_bot.py"
CORE_SOURCE = CORE_PATH.read_text(encoding="utf-8")
CORE_TREE = ast.parse(CORE_SOURCE, filename=str(CORE_PATH))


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


def _conditional_namespace():
    mt5 = SimpleNamespace(
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        ORDER_TYPE_BUY_LIMIT=2,
        ORDER_TYPE_SELL_LIMIT=3,
        ORDER_TYPE_BUY_STOP=4,
        ORDER_TYPE_SELL_STOP=5,
    )
    namespace = {
        "re": re,
        "mt5": mt5,
        "find_tps": lambda _text: {},
    }
    return _load_functions(
        ["_pending_kind_for_trigger", "parse_conditional_order"],
        namespace,
    )


def _risk_namespace():
    namespace = {"_max_loss_for_channel": lambda _chat_id: 7.0}
    return _load_functions(
        [
            "_risk_budget_price_distance",
            "_risk_capped_sl_candidate",
            "_reserve_signal_group_risk",
        ],
        namespace,
    )


def test_release_version_and_valetax_reinforcement_policy():
    assert (
        '__version__ = "FINAL175-V85.18-CASCADE-LIFECYCLE"'
        in CORE_SOURCE
    )
    valetax = (ROOT / "bot_valetax.py").read_text(encoding="utf-8")
    assert "V85.14 channel reinforcement" in valetax
    assert '"max_trade_loss"      : 7.0' in valetax
    assert '"channel_max_trade_loss": {' in valetax
    assert '"vip_channels"' in valetax
    assert '"no_cooldown_channels"' in valetax


def test_live_sell_4077_reinforcement_keeps_exact_seven_dollar_risk():
    parse = _conditional_namespace()["parse_conditional_order"]
    parsed = parse(
        "لو وصل 4077 هناخد كمان صفقه بيع",
        current_price=4075.0,
    )
    assert parsed["action"] == "SELL"
    assert parsed["raw_price"] == 4077.0
    assert parsed["price"] == 4076.6
    assert parsed["order_type"] == 3

    candidate = _risk_namespace()["_risk_capped_sl_candidate"](
        "SELL", parsed["price"], 2, 7.0, 0.01, 1.0, 0.01
    )
    assert candidate is not None
    assert candidate["sl"] == 4083.6
    assert round(candidate["risk"], 8) == 7.0


def test_buy_reinforcement_uses_executable_price_too():
    parse = _conditional_namespace()["parse_conditional_order"]
    parsed = parse(
        "لو وصل 4070 هناخد كمان صفقة شراء",
        current_price=4075.0,
    )
    assert parsed["action"] == "BUY"
    assert parsed["raw_price"] == 4070.0
    assert parsed["price"] == 4070.4
    assert parsed["order_type"] == 2

    candidate = _risk_namespace()["_risk_capped_sl_candidate"](
        "BUY", parsed["price"], 2, 7.0, 0.01, 1.0, 0.01
    )
    assert candidate is not None
    assert candidate["sl"] == 4063.4
    assert round(candidate["risk"], 8) == 7.0


def test_conditional_path_references_order_price_not_raw_trigger():
    start = CORE_SOURCE.index("# V85.14: سعر الـpending")
    end = CORE_SOURCE.index("_sl       = round(float(_cond_sl)", start)
    block = CORE_SOURCE[start:end]
    assert (
        '_cond["action"], _price, _digits, _cond_group_cap'
        in block
    )
    assert "raw_trigger={_raw_price}" in block
    assert "_raw_price - _min_sl_dist" not in block
    assert "_raw_price + _min_sl_dist" not in block


def test_per_order_guard_accepts_seven_and_rejects_real_overrisk():
    reserve = _risk_namespace()["_reserve_signal_group_risk"]
    accepted, reservation, remaining = reserve({}, -1001234510007, 7.0)
    assert accepted and reservation is None and remaining == 0.0
    rejected, reservation, remaining = reserve(
        {}, -1001234510007, 7.40
    )
    assert not rejected and reservation is None and remaining == 0.0


def main():
    tests = [
        test_release_version_and_valetax_reinforcement_policy,
        test_live_sell_4077_reinforcement_keeps_exact_seven_dollar_risk,
        test_buy_reinforcement_uses_executable_price_too,
        test_conditional_path_references_order_price_not_raw_trigger,
        test_per_order_guard_accepts_seven_and_rejects_real_overrisk,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} focused V85.14 regression groups")


if __name__ == "__main__":
    main()
