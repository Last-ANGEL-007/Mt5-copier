# -*- coding: utf-8 -*-
"""Focused V85.16 fixed-risk / +$1 virtual-TP trailing checks."""

import ast
import pathlib


ROOT = pathlib.Path(__file__).resolve().parent
CORE_PATH = ROOT / "core_bot.py"
CORE_SOURCE = CORE_PATH.read_text(encoding="utf-8")
CORE_TREE = ast.parse(CORE_SOURCE, filename=str(CORE_PATH))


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
        self.items = []

    def info(self, message, *args, **kwargs):
        self.items.append(str(message))


def test_release_and_all_bots_pin_new_active_stop_policy():
    assert '__version__ = "FINAL175-V85.18-CASCADE-LIFECYCLE"' in CORE_SOURCE
    for path in sorted(ROOT.glob("bot_*.py")):
        text = path.read_text(encoding="utf-8")
        assert '"max_trade_loss"      : 7.0' in text or '"max_trade_loss": 7.0' in text
        assert '"active_stop_channel_sl_ratio": 0.75' in text
        assert '"active_stop_confirm_ratio": 0.90' in text
        assert '"active_stop_hard_ratio": 0.97' in text
        assert '"active_stop_confirm_sec": 60' in text
        assert '"active_stop_fallback_usd": 7.0' in text


def test_xlence_reference_risk_is_not_compounded_after_hard_move():
    ns = _load_functions(["_active_stop_reference_snapshot"], {})
    snapshot = ns["_active_stop_reference_snapshot"]
    state = {}

    ref_sl, ref_risk, frozen, changed = snapshot(
        state, 4066.05, True, 4060.00, 0.01, 1.0, 0.01
    )
    assert ref_sl == 4060.0
    assert round(ref_risk, 2) == 6.05
    assert not frozen and changed

    hard_sl = round(4066.05 - (4066.05 - 4060.0) * 0.97, 2)
    assert hard_sl == 4060.18
    state["active_stop_reference_frozen"] = True
    state["active_stop_hard_sl"] = hard_sl

    ref_sl2, ref_risk2, frozen2, _ = snapshot(
        state, 4066.05, True, hard_sl, 0.01, 1.0, 0.01
    )
    assert frozen2
    assert ref_sl2 == 4060.0
    assert round(ref_risk2, 2) == 6.05
    assert round(ref_risk2 * 0.75, 2) == 4.54
    assert round(ref_risk2 * 0.90, 2) == 5.45
    assert round(ref_risk2 * 0.97, 2) == 5.87
    assert round(ref_risk2 * 0.90 * 0.90, 2) == 4.90
    assert round(ref_risk2 * 0.97, 2) != round(ref_risk2 * 0.90 * 0.90, 2)


def test_profit_lock_has_no_automatic_breakeven_stage():
    ns = {"MIN_PROFIT_LOCK_USD": 1.0}
    _load_functions(["_profit_lock_target_usd", "_profit_usd_to_price"], ns)
    target = ns["_profit_lock_target_usd"]
    price = ns["_profit_usd_to_price"]

    assert target(1.49) == 0.0
    assert target(1.50) == 1.0
    assert target(1.60) == 1.0
    assert target(2.40) == 1.08
    assert target(3.00) == 1.65
    assert target(5.00) == 3.25
    assert price(4000.0, True, 1.0, 0.01, 1.0, 0.01, 2) == 4001.0
    assert price(4000.0, False, 1.0, 0.01, 1.0, 0.01, 2) == 3999.0


def test_channel_targets_are_virtual_markers_not_broker_tp():
    state = {}
    log = _Log()
    ns = {
        "USE_VIRTUAL_TP_TRAILING": True,
        "_trailing_state": state,
        "_save_trailing_state": lambda: True,
        "log": log,
    }
    _load_functions(["register_trailing_tp"], ns)
    ns["register_trailing_tp"](7380180, 4068.0, 4071.0, 4075.0, 4080.0)
    assert state[7380180]["tps"] == [4068.0, 4071.0, 4075.0, 4080.0]
    assert state[7380180]["idx"] == 0
    assert any("TP1=no close" in line for line in log.items)
    assert "USE_CHANNEL_TP_LADDER = False" in CORE_SOURCE
    assert "USE_VIRTUAL_TP_TRAILING = True" in CORE_SOURCE
    assert "TP1=no close; +$1 Profit Lock / trailing only" in CORE_SOURCE


def test_tp1_arms_trailing_but_contains_no_exit_call():
    start = CORE_SOURCE.index("# ── TP ladder and adaptive profit guard")
    end = CORE_SOURCE.index("# Automatic floor:", start)
    tp_block = CORE_SOURCE[start:end]
    assert "NO CLOSE; +$1 Profit Lock / trailing continues until reversal" in tp_block
    assert "_trail_activated_global[tk] = True" in tp_block
    assert "close_position(" not in tp_block
    assert "TP1_SECURE_USD       = MIN_PROFIT_LOCK_USD" in CORE_SOURCE
    assert "_trail_floor_ready = _profit_usd >=" in CORE_SOURCE


def test_active_stop_reference_is_persisted_and_frozen_on_hard_protection():
    assert 'state["active_stop_reference_sl"] = reference_sl' in CORE_SOURCE
    assert 'state["active_stop_reference_risk_usd"] = reference_risk' in CORE_SOURCE
    assert '_as_state["active_stop_reference_frozen"] = True' in CORE_SOURCE
    assert 'f"fixed entry SL risk ${_full_sl_loss:.2f}"' in CORE_SOURCE


def main():
    tests = [
        test_release_and_all_bots_pin_new_active_stop_policy,
        test_xlence_reference_risk_is_not_compounded_after_hard_move,
        test_profit_lock_has_no_automatic_breakeven_stage,
        test_channel_targets_are_virtual_markers_not_broker_tp,
        test_tp1_arms_trailing_but_contains_no_exit_call,
        test_active_stop_reference_is_persisted_and_frozen_on_hard_protection,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} focused V85.16 regression groups")


if __name__ == "__main__":
    main()
