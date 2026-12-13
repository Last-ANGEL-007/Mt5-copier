# -*- coding: utf-8 -*-
"""Focused V85.17 channel-evidence and Shadow policy checks."""

import ast
import json
import os
import pathlib
import tempfile
import threading

import channel_weekly_ledger as ledger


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
        self.lines = []

    def info(self, message, *args, **kwargs):
        self.lines.append(str(message))

    def warning(self, message, *args, **kwargs):
        self.lines.append(str(message))


def _record_group(channel_id, name, index, alignment, pnl):
    group = f"{channel_id}:{index}"
    signal = {
        "action": "BUY",
        "symbol": "XAUUSDm",
        "entry": 4000.0,
        "sl": 3993.0,
        "_signal_group_id": group,
    }
    assert ledger.record(
        "actionable_signal",
        chat_id=channel_id,
        channel_name=name,
        message_id=index,
        signal_group_id=group,
        sig=signal,
        risk_budget=7.0,
    )
    assert ledger.record(
        "trend_observed",
        chat_id=channel_id,
        channel_name=name,
        message_id=index,
        signal_group_id=group,
        reason_category="trend_alignment",
        reason=alignment,
        sig=signal,
    )
    assert ledger.record(
        "trade_closed",
        chat_id=channel_id,
        channel_name=name,
        message_id=index,
        signal_group_id=group,
        sig=signal,
        risk_budget=7.0,
        ticket=100_000 + index + abs(channel_id),
        pnl=pnl,
    )


def test_release_policy_is_a_clean_seven_day_no_order_trial():
    assert '__version__ = "FINAL175-V85.18-CASCADE-LIFECYCLE"' in CORE_SOURCE
    exness = (ROOT / "bot_exness.py").read_text(encoding="utf-8")
    assert '"shadow_reentry_policy_id": "V85_17_PROFIT_TRAIL_REEVAL"' in exness
    assert '"shadow_reentry_trial_days": 7.0' in exness
    assert '"shadow_reentry_risk_usd": 7.0' in exness
    assert "mode=NO_ORDER" in CORE_SOURCE

    # Reproduce the transitive NO_ORDER proof from source, rather than checking
    # only the four public Shadow entry points. Walk every module-level helper
    # reachable from those roots and reject any broker-write primitive.
    functions = {
        node.name: node
        for node in CORE_TREE.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    calls_by_function = {}
    observed_calls = {}
    for name, node in functions.items():
        internal = set()
        observed = set()
        for child in ast.walk(node):
            if not isinstance(child, ast.Call):
                continue
            if isinstance(child.func, ast.Name):
                called = child.func.id
            elif isinstance(child.func, ast.Attribute):
                called = child.func.attr
            else:
                continue
            observed.add(called)
            if called in functions:
                internal.add(called)
        calls_by_function[name] = internal
        observed_calls[name] = observed

    roots = {
        "monitor_shadow_reentries",
        "_shadow_open_candidate",
        "_shadow_process_open_item",
        "_arm_shadow_reentry_candidate",
    }
    reachable = set()
    pending = list(roots)
    while pending:
        name = pending.pop()
        if name in reachable:
            continue
        assert name in functions, name
        reachable.add(name)
        pending.extend(calls_by_function[name] - reachable)

    forbidden = {
        "_mt5_order_send",
        "order_send",
        "place",
        "place_order",
        "execute_trade",
        "safe_sltp",
        "close_position",
    }
    violations = {
        name: sorted(observed_calls[name] & forbidden)
        for name in reachable
        if observed_calls[name] & forbidden
    }
    assert len(reachable) == 23, sorted(reachable)
    assert not violations, violations


def test_legacy_shadow_state_resets_instead_of_contaminating_new_trial():
    log = _Log()
    with tempfile.TemporaryDirectory() as tmp:
        state_path = pathlib.Path(tmp) / "shadow.json"
        state_path.write_text(
            json.dumps({
                "schema": 1,
                "policy_id": "LEGACY",
                "trial_started_at": 123.0,
                "trial_complete_logged": True,
                "items": {"old": {"stage": "OPEN"}},
                "results": [{"result_pnl": -7.0}],
            }),
            encoding="utf-8",
        )
        namespace = {
            "json": json,
            "SHADOW_REENTRY_POLICY_ID": "V85_17_PROFIT_TRAIL_REEVAL",
            "SHADOW_REENTRY_MAX_RESULTS": 500,
            "_SHADOW_REENTRY_FILE": state_path,
            "_shadow_reentry_lock": threading.RLock(),
            "_shadow_reentry_state": {},
            "BOT_TAG": "EXNESS",
            "log": log,
        }
        _load_functions(
            ["_shadow_reentry_default_state", "_load_shadow_reentry_state"],
            namespace,
        )
        loaded = namespace["_load_shadow_reentry_state"]()
        assert loaded["policy_id"] == "V85_17_PROFIT_TRAIL_REEVAL"
        assert loaded["trial_started_at"] == 0.0
        assert loaded["items"] == {}
        assert loaded["results"] == []
        assert any("SHADOW_REENTRY_TRIAL_RESET" in line for line in log.lines)


def test_channel_filter_combines_real_outcomes_with_trend_direction():
    old_cwd = os.getcwd()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            channels = {
                -101: "BAD OPPOSITE",
                -102: "PROFITABLE CONTRARIAN",
                -103: "BAD ALIGNED",
            }
            assert ledger.configure("TEST", channels)

            # 12 groups: 3 small wins, 9 losses, every signal against both M1/M5.
            for index in range(12):
                _record_group(
                    -101, channels[-101], index, "opposed",
                    1.0 if index < 3 else -1.2,
                )

            # Being counter-trend is not sufficient for removal when it works.
            for index in range(12):
                _record_group(
                    -102, channels[-102], 100 + index, "opposed",
                    1.5 if index < 9 else -1.0,
                )

            # Bad realised edge, but not a direction problem: Shadow review only.
            for index in range(12):
                _record_group(
                    -103, channels[-103], 200 + index, "aligned",
                    1.0 if index < 3 else -1.2,
                )

            rows = {row["channel_id"]: row for row in ledger.build_report(7)}
            bad = rows[-101]
            assert bad["closed_groups"] == 12
            assert bad["losses"] == 9 and bad["wins"] == 3
            assert bad["trend_opposed_pct"] == 100.0
            assert bad["opposed_loss_rate"] == 75.0
            assert bad["opposed_net_pnl"] < 0
            assert bad["decision"] == "REMOVE_CANDIDATE"

            profitable = rows[-102]
            assert profitable["net_pnl"] > 0
            assert profitable["trend_opposed_pct"] == 100.0
            assert profitable["decision"] == "PROFITABLE_CONTRARIAN"

            aligned_bad = rows[-103]
            assert aligned_bad["decision"] == "SHADOW_CANDIDATE"

            compact = ledger.format_filter_report(7)
            assert "BAD OPPOSITE" in compact
            assert "BAD ALIGNED" in compact
            assert "PROFITABLE CONTRARIAN" not in compact
            assert "no channel is removed or paused" in compact
    finally:
        os.chdir(old_cwd)


def test_multi_ticket_signal_is_scored_as_one_group():
    old_cwd = os.getcwd()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            assert ledger.configure("GROUP", {-201: "TWO LEGS"})
            group = "telegram-message-1"
            for ticket, pnl in ((1, 1.0), (2, -0.4)):
                assert ledger.record(
                    "trade_closed",
                    chat_id=-201,
                    channel_name="TWO LEGS",
                    signal_group_id=group,
                    ticket=ticket,
                    pnl=pnl,
                    risk_budget=7.0,
                    sig={"action": "SELL", "symbol": "XAUUSDm"},
                )
            row = ledger.build_report(7)[0]
            assert row["closed_orders"] == 2
            assert row["closed_groups"] == 1
            assert row["wins"] == 1
            assert row["net_pnl"] == 0.60
    finally:
        os.chdir(old_cwd)


def test_evaluation_is_continuous_reporting_not_an_auto_delete_gate():
    ledger_source = (ROOT / "channel_weekly_ledger.py").read_text(
        encoding="utf-8"
    )
    assert "format_filter_report" in CORE_SOURCE
    assert "evaluation=continuous trend+outcome review_only" in CORE_SOURCE
    assert "no automatic channel mutation" in ledger_source
    assert "REMOVE_CANDIDATE" in ledger_source
    assert "SHADOW_CANDIDATE" in ledger_source
    assert "_shadow_ledger(\n            \"shadow_reentry_result\"" in CORE_SOURCE


def main():
    tests = [
        test_release_policy_is_a_clean_seven_day_no_order_trial,
        test_legacy_shadow_state_resets_instead_of_contaminating_new_trial,
        test_channel_filter_combines_real_outcomes_with_trend_direction,
        test_multi_ticket_signal_is_scored_as_one_group,
        test_evaluation_is_continuous_reporting_not_an_auto_delete_gate,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} focused V85.17 regression groups")


if __name__ == "__main__":
    main()
