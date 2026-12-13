# -*- coding: utf-8 -*-
"""Focused V85.8 regression checks with no Telegram or live MT5 access."""

import ast
import json
import os
import pathlib
import re
import tempfile
import threading
import time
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


class _Log:
    def __init__(self):
        self.infos = []
        self.warnings = []

    def info(self, message, *args, **kwargs):
        self.infos.append(str(message))

    def warning(self, message, *args, **kwargs):
        self.warnings.append(str(message))

    def debug(self, *args, **kwargs):
        pass


def test_trailing_action_and_limit_typo_parsing():
    ns = {"re": re, "log": _Log()}
    _load_functions(
        [
            "_normalize_trade_command_typos",
            "_strip_trade_command_prefix",
            "_line_trade_command_action",
            "_extract_leading_limit_entry",
            "find_entry_range",
            "find_entry",
        ],
        ns,
    )
    live = "XAUUSD 4035 sell / SL 4042 / TP 4025"
    assert ns["_line_trade_command_action"](live) == "SELL"
    assert ns["find_entry"](live) == 4035.0

    normalized = ns["_normalize_trade_command_typos"](
        "BUY LEMEET 3968\nSL 3957\nTP 3985"
    )
    assert "BUY LIMIT 3968" in normalized
    assert ns["_extract_leading_limit_entry"](normalized, "BUY") == 3968.0

    prose = "Example: XAUUSD may reach 4035 then traders could sell"
    assert ns["_line_trade_command_action"](prose) is None


def test_conditional_stop_vs_limit_direction():
    mt5 = SimpleNamespace(
        ORDER_TYPE_BUY_LIMIT=2,
        ORDER_TYPE_SELL_LIMIT=3,
        ORDER_TYPE_BUY_STOP=4,
        ORDER_TYPE_SELL_STOP=5,
    )
    ns = {
        "re": re,
        "mt5": mt5,
        "find_tps": lambda _text: {},
    }
    _load_functions(
        ["_pending_kind_for_trigger", "parse_conditional_order"], ns
    )
    buy_stop = ns["parse_conditional_order"](
        "عند 4031 فعل صفقة شراء", 4030.15
    )
    assert buy_stop["action"] == "BUY"
    assert buy_stop["order_type"] == mt5.ORDER_TYPE_BUY_STOP

    buy_limit = ns["parse_conditional_order"](
        "عند 4029 فعل صفقة شراء", 4030.15
    )
    assert buy_limit["order_type"] == mt5.ORDER_TYPE_BUY_LIMIT

    sell_stop = ns["parse_conditional_order"](
        "عند 4029 فعل صفقة بيع", 4030.15
    )
    assert sell_stop["order_type"] == mt5.ORDER_TYPE_SELL_STOP


def test_targeted_multi_entry_close_is_deferred():
    tick = SimpleNamespace(bid=4030.0, ask=4030.2)
    ns = {
        "re": re,
        "mt5": SimpleNamespace(
            symbol_info_tick=lambda _symbol: tick
        ),
        "get_gold_symbol": lambda: "XAUUSDm",
        "_looks_like_explicit_trade_signal": lambda _text: False,
        "_is_ambiguous_labeled_sl_update": lambda _text: False,
    }
    _load_functions(
        ["_complete_short_price", "parse_management_cmd"], ns
    )
    cmd = ns["parse_management_cmd"](
        "اقفل 22/23 ف 4030", reference_price=4025.0
    )
    assert cmd == {
        "type": "close_entries_at",
        "entries": [4022.0, 4023.0],
        "price": 4030.0,
    }
    assert "close_entries_at" in CORE_SOURCE
    assert "cmd.get(\"entries\")" in CORE_SOURCE


def test_rate_limit_counts_one_signal_group():
    log = _Log()
    ns = {
        "_ch_rate": {},
        "CH_RATE_MAX": 5,
        "CH_RATE_WINDOW": 60,
        "log": log,
    }
    _load_functions(["_check_rate_limit"], ns)

    for _ in range(8):
        assert ns["_check_rate_limit"](-1001, "telegram-message-1")
    assert len(ns["_ch_rate"][-1001]) == 1

    for index in range(2, 6):
        assert ns["_check_rate_limit"](-1001, f"telegram-message-{index}")
    assert len(ns["_ch_rate"][-1001]) == 5
    assert not ns["_check_rate_limit"](-1001, "telegram-message-6")


def test_channel_priority_keeps_side_and_scales_opposed_risk():
    ns = {
        "COUNTER_TREND_RISK_FACTOR": 1.00,
        "BOT_TAG": "EXNESS",
        "hashlib": __import__("hashlib"),
        "_max_loss_for_channel": lambda _chat_id: 7.0,
    }
    _load_functions(
        [
            "_trend_relation",
            "_trend_observation",
            "_annotate_trend_observation",
            "_stamp_signal_group_budget",
        ],
        ns,
    )
    opposed = {"action": "BUY"}
    observation = ns["_annotate_trend_observation"](
        opposed, "BEARISH", "BEARISH"
    )
    assert opposed["action"] == "BUY"
    assert observation["alignment"] == "opposed"
    assert observation["risk_factor"] == 1.00
    ns["_stamp_signal_group_budget"]([opposed], -1001, "opposed")
    assert opposed["_signal_total_risk_budget"] == 7.0
    assert opposed["_channel_risk_ceiling"] == 7.0

    aligned = {"action": "SELL"}
    ns["_annotate_trend_observation"](
        aligned, "BEARISH", "BEARISH"
    )
    ns["_stamp_signal_group_budget"]([aligned], -1001, "aligned")
    assert aligned["_signal_total_risk_budget"] == 7.0

    assert "Strict execution trend blocked" not in CORE_SOURCE
    assert "CHANNEL_PRIORITY execution" in CORE_SOURCE


def test_telegram_recovery_lease_is_serialized_and_recoverable():
    with tempfile.TemporaryDirectory() as tmp:
        lease_path = pathlib.Path(tmp) / "freshness.lock"
        ns = {
            "os": os,
            "json": json,
            "pathlib": pathlib,
            "_time_module": time,
            "BOT_TAG": "EXNESS",
            "_TELEGRAM_FRESHNESS_LEASE_FILE": lease_path,
        }
        _load_functions(
            [
                "_acquire_telegram_recovery_lease",
                "_release_telegram_recovery_lease",
            ],
            ns,
        )
        first = ns["_acquire_telegram_recovery_lease"](
            now=100.0, lease_file=lease_path
        )
        assert first
        assert (
            ns["_acquire_telegram_recovery_lease"](
                now=101.0, lease_file=lease_path
            )
            is None
        )
        assert not ns["_release_telegram_recovery_lease"](
            "wrong-token", lease_file=lease_path
        )
        assert ns["_release_telegram_recovery_lease"](
            first, lease_file=lease_path
        )

        lease_path.write_text(
            json.dumps({"token": "dead", "ts": 1.0}),
            encoding="utf-8",
        )
        replacement = ns["_acquire_telegram_recovery_lease"](
            now=200.0, stale_after=90.0, lease_file=lease_path
        )
        assert replacement and replacement != "dead"
        assert ns["_release_telegram_recovery_lease"](
            replacement, lease_file=lease_path
        )


def test_freshness_health_and_management_offload_are_wired():
    assert "TELEGRAM_FRESHNESS active" in CORE_SOURCE
    assert "event_loop_gap" in CORE_SOURCE
    assert "telegram_freshness_recovery.lock" in CORE_SOURCE
    assert CORE_SOURCE.count(
        "await asyncio.to_thread(\n                    execute_management_cmd"
    ) >= 1
    assert "telegram_freshness" in (
        ROOT / "watchdog.py"
    ).read_text(encoding="utf-8")


def test_weekly_ledger_reports_channel_trend_alignment():
    import channel_weekly_ledger as ledger

    original = os.getcwd()
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        try:
            ledger.configure("EXNESS", {-1001: "Channel A"})
            for group, alignment in (
                ("a", "aligned"),
                ("b", "opposed"),
                ("c", "opposed"),
            ):
                ledger.record(
                    "actionable_signal",
                    chat_id=-1001,
                    signal_group_id=group,
                )
                ledger.record(
                    "trend_observed",
                    chat_id=-1001,
                    signal_group_id=group,
                    reason_category="trend_alignment",
                    reason=alignment,
                )
            row = ledger.build_report(7)[0]
            assert row["trend_aligned"] == 1
            assert row["trend_opposed"] == 2
            assert row["trend_opposed_pct"] == 66.7
            formatted = ledger.format_report(7)
            assert "trend=A1/M0/O2/N0" in formatted
            assert "opp=66.7%" in formatted
        finally:
            ledger._DB_PATH = None
            os.chdir(original)


def main():
    tests = [
        test_trailing_action_and_limit_typo_parsing,
        test_conditional_stop_vs_limit_direction,
        test_targeted_multi_entry_close_is_deferred,
        test_rate_limit_counts_one_signal_group,
        test_channel_priority_keeps_side_and_scales_opposed_risk,
        test_telegram_recovery_lease_is_serialized_and_recoverable,
        test_freshness_health_and_management_offload_are_wired,
        test_weekly_ledger_reports_channel_trend_alignment,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} focused V85.8 regression groups")


if __name__ == "__main__":
    main()
