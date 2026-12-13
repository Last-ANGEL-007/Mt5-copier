# -*- coding: utf-8 -*-
"""Focused V85.11 context-entry regression checks; no live services."""

import ast
import pathlib
import re
import time
import unicodedata
from types import SimpleNamespace

from health_metrics import HealthMetrics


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

    def error(self, message, *args, **kwargs):
        self.warnings.append(str(message))

    def debug(self, *args, **kwargs):
        pass


def test_release_version():
    assert (
        '__version__ = "FINAL175-V85.18-CASCADE-LIFECYCLE"'
        in CORE_SOURCE
    )
    assert "def _strict_trend_gate_decision(" not in CORE_SOURCE
    assert "def _trend_gate_decision(" not in CORE_SOURCE
    assert CORE_SOURCE.count("_parse_explicit_channel_cascade(") == 3
    assert 'globals().get("_parse_explicit_channel_cascade")' not in CORE_SOURCE


def test_reinforcement_requires_an_explicit_command():
    ns = {"re": re}
    _load_functions(["_is_explicit_reinforce_command"], ns)
    is_command = ns["_is_explicit_reinforce_command"]

    accepted = (
        "تعزيز",
        "تعزيز الآن",
        "عزز شراء الآن",
        "خد تعزيز",
        "ادخل تعزيز بيع",
        "شراء كمان",
        "دخول كمان",
        "مرة تانية شراء",
    )
    for text in accepted:
        assert is_command(text), text

    rejected = (
        # Exact live false positive from 2026-07-29.
        "عمتا احنا اول دخول هتلاقي وهتلاقي اول دخول ف اي تعزيز",
        "الهدف موجود في أي تعزيز",
        "التعزيز كل 25 بيب 3 مرات",
        "لو في تعزيز هنقول",
        "نتيجة صفقة التعزيز كانت ممتازة",
    )
    for text in rejected:
        assert not is_command(text), text


def test_ai_cannot_reintroduce_prose_reinforcement():
    allowed_node = next(
        node for node in CORE_TREE.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name)
            and target.id == "_AI_ALLOWED_MGMT"
            for target in node.targets
        )
    )
    allowed_mgmt = ast.literal_eval(allowed_node.value)
    assert "cascade" not in allowed_mgmt
    assert "start_cascade" not in allowed_mgmt

    ns = {
        "re": re,
        "unicodedata": unicodedata,
        "log": _Log(),
        "_AI_ALLOWED_MGMT": allowed_mgmt,
        "_complete_short_price": lambda value, _reference: value,
    }
    _load_functions(
        [
            "_sanitize_ai_parser_text",
            "_is_explicit_reinforce_command",
            "_ai_complete_price",
            "_normalize_ai_parser_result",
        ],
        ns,
    )
    parsed = {
        "type": "management",
        "mgmt_type": "reinforce",
        "action": "BUY",
        "confidence": 0.99,
        "reason": "reinforcement mentioned",
    }
    normalize = ns["_normalize_ai_parser_result"]
    safe_ctx = {
        "last_action": "BUY",
        "reference": 4005.0,
        "market_price": 4005.0,
    }

    assert normalize(
        parsed,
        "openai",
        "XAUUSD.vnw",
        safe_ctx,
        True,
        "عمتا احنا اول دخول هتلاقي وهتلاقي اول دخول ف اي تعزيز",
    ) is None

    explicit = normalize(
        parsed,
        "openai",
        "XAUUSD.vnw",
        safe_ctx,
        True,
        "تعزيز الآن",
    )
    assert explicit["_mgmt"]["type"] == "reinforce"
    assert explicit["_mgmt"]["action"] == "BUY"

    ai_cascade = dict(parsed, mgmt_type="cascade")
    assert normalize(
        ai_cascade,
        "openai",
        "XAUUSD.vnw",
        safe_ctx,
        True,
        "التعزيز كل 30 بيب 4 مستويات",
    ) is None
    assert any(
        "unsupported type='cascade'" in item
        for item in ns["log"].warnings
    )


def test_legacy_profile_rejects_live_prose_but_keeps_real_commands():
    channel_id = -1001234510007
    ns = {
        "re": re,
        "_parse_pivot_summary": lambda *_args: False,
        "AGAIN_ENTRY_CHANNELS": set(),
        "CONTEXTUAL_SHORT_PRICE_CHANNELS": {channel_id},
        "_channel_trade_context": {channel_id: {"action": "BUY"}},
        "_context_reference_price": lambda *_args: 4005.0,
        "_remember_channel_context": lambda *_args, **_kwargs: None,
    }
    _load_functions(
        [
            "_detect_entry_count",
            "_is_explicit_reinforce_command",
            "_parse_explicit_channel_cascade",
            "parse_legacy_profile_message",
        ],
        ns,
    )
    parse_legacy = ns["parse_legacy_profile_message"]

    assert parse_legacy(
        "عمتا احنا اول دخول هتلاقي وهتلاقي اول دخول ف اي تعزيز",
        channel_id,
        "XAUUSD.vnw",
    ) is None

    explicit = parse_legacy(
        "تعزيز شراء الآن",
        channel_id,
        "XAUUSD.vnw",
    )
    assert explicit == {
        "kind": "management",
        "cmd": {"type": "reinforce", "action": "BUY", "count": 1},
    }

    cascade = parse_legacy(
        "التعزيز كل 25 بيب 3 مرات",
        channel_id,
        "XAUUSD.vnw",
    )
    assert cascade["cmd"]["type"] == "start_cascade"
    assert cascade["cmd"]["pips"] == 25
    assert cascade["cmd"]["levels"] == 3

    full_plan = parse_legacy(
        """
        لو استوبك انضرب
        بيع جديد بتعزيز
        كل نزول ف الذهب 30 بيب بتاخد صفقه وتتقفل عند 40 بيب
        هتسيب اول صفقه من تحت مطوله معانا
        التعزيز 4 مستوايات
        """,
        channel_id,
        "XAUUSD.vnw",
    )
    command = full_plan["cmd"]
    assert command["type"] == "start_cascade"
    assert command["action"] == "SELL"
    assert command["step_price"] == 3.0
    assert command["target_price"] == 4.0
    assert command["reinforcements"] == 4
    assert command["open_base"] is True
    assert command["keep_base_runner"] is True

    strict_parser = ns["_parse_explicit_channel_cascade"]
    assert strict_parser("التعزيز 4 مستويات") is None
    assert strict_parser("المهم عندي التعزيزات دي مع الاتجاه") is None

    quoted_plan = """
        بيع جديد بتعزيز
        كل نزول ف الذهب 30 بيب بتاخد صفقه وتتقفل عند 40 بيب
        هتسيب اول صفقه من تحت مطوله معانا
        التعزيز 4 مستوايات
    """
    blocked_contexts = (
        "مثال تعليمي فقط لا تنفذ:\n" + quoted_plan,
        "رسالة قديمة للشرح فقط:\n" + quoted_plan,
        "نتيجة الخطة كلها كسبت:\n" + quoted_plan,
        "إلغاء الخطة دي، لا تدخل:\n" + quoted_plan,
        "Educational example, do not execute:\n" + quoted_plan,
    )
    for blocked in blocked_contexts:
        assert strict_parser(blocked) is None, blocked


def test_source_first_arabic_now_entry_is_deterministic():
    touched = []
    channel_id = -1001234510007
    ns = {
        "re": re,
        "_time_module": time,
        "CONTEXTUAL_SHORT_PRICE_CHANNELS": {channel_id},
        "_channel_trade_context": {
            channel_id: {"action": "BUY", "ts": time.time()}
        },
        "_latest_channel_target": lambda _chat_id, action=None: None,
        "_mt5_obj_action": lambda _item: None,
        "_context_reference_price": lambda _chat_id, _symbol, _action=None: 4005.0,
        "_remember_channel_context": (
            lambda chat_id, action=None, symbol=None, reference=None,
                   last_ticket=None: touched.append(
                       (chat_id, action, symbol, reference)
                   )
        ),
        "parse_management_cmd": lambda *_args, **_kwargs: None,
        "CHANNELS": {channel_id: "Channel 6"},
        "mt5": SimpleNamespace(symbol_info_tick=lambda _symbol: None),
    }
    _load_functions(
        [
            "_parse_explicit_channel_cascade",
            "parse_contextual_channel_message",
        ],
        ns,
    )
    parse_context = ns["parse_contextual_channel_message"]

    buy = parse_context(
        "شراء الذهب الان من 4000", channel_id, "XAUUSD.vnw"
    )
    assert buy["kind"] == "signals"
    assert buy["signals"] == [{
        "symbol": "XAUUSD.vnw",
        "action": "BUY",
        "order_type": "MARKET",
        "entry": 4000.0,
        "sl": None,
        "tp1": None,
        "tp2": None,
        "tp3": None,
        "tp4": None,
        "_contextual_entry": True,
        "_explicit_entry_intent": True,
        "_legacy_reason": "CASCADE_SOURCE_FIRST_NOW",
    }]
    assert touched[-1] == (
        channel_id, "BUY", "XAUUSD.vnw", 4000.0
    )

    sell = parse_context(
        "بيع الذهب الآن من 4010", channel_id, "XAUUSD.vnw"
    )
    assert sell["signals"][0]["action"] == "SELL"
    assert sell["signals"][0]["entry"] == 4010.0


def test_context_reinforce_carries_telegram_audit_metadata():
    placed = []
    group_calls = []
    channel_id = -1001234510007
    mt5 = SimpleNamespace(
        positions_get=lambda: [],
        orders_get=lambda: [],
    )

    def _group_id(chat_id, message_id, text):
        group_calls.append((chat_id, message_id, text))
        return "group-v85-11"

    def _stamp_budget(signals, _chat_id, group_id):
        for index, signal in enumerate(signals, start=1):
            signal["_signal_group_id"] = group_id
            signal["_signal_group_size"] = len(signals)
            signal["_signal_group_seq"] = index
        return signals

    ns = {
        "mt5": mt5,
        "log": _Log(),
        "_channel_trade_context": {channel_id: {"action": "BUY"}},
        "_mt5_obj_action": lambda item: (
            "BUY" if getattr(item, "type", 0) == 0 else "SELL"
        ),
        "get_gold_symbol": lambda: "XAUUSD.vnw",
        "build_channel_comment": lambda _chat_id: "VALETAX19507",
        "_signal_group_id": _group_id,
        "_stamp_signal_group_budget": _stamp_budget,
        "place": lambda signal, chat_id=None: (
            placed.append((signal, chat_id)) or True
        ),
    }
    _load_functions(["execute_management_cmd"], ns)
    audit_meta = {
        "_msg_id": 777,
        "_sent_utc": "2026-07-29T14:30:07+00:00",
        "_received_utc": "2026-07-29T14:30:07.997000Z",
        "_recv_epoch": 1785335407.997,
        "_telegram_lag_ms": 997,
        "_market_on_arrival": 4005.14,
    }
    result = ns["execute_management_cmd"](
        {"type": "reinforce", "action": "BUY", "count": 1},
        chat_id=channel_id,
        audit_meta=audit_meta,
    )

    assert result == {
        "entry_command": "reinforce",
        "entries_attempted": 1,
        "entries_succeeded": 1,
        "action": "BUY",
        "order_type": "MARKET",
        "signal_group_id": "group-v85-11",
    }
    assert group_calls == [
        (channel_id, 777, "REINFORCE:BUY:1")
    ]
    assert len(placed) == 1
    signal, placed_channel = placed[0]
    assert placed_channel == channel_id
    for key, value in audit_meta.items():
        assert signal[key] == value
    assert signal["_signal_group_id"] == "group-v85-11"


def test_execution_counter_does_not_double_count_receipts():
    metrics = HealthMetrics("VALETAX")
    metrics.record_signal(channel="Channel 6")
    metrics.record_execution()
    metrics.record_order(success=True)
    metrics.record_order_latency(875)
    assert metrics.signals_received == 1
    assert metrics.signals_executed == 1
    assert metrics.orders_sent == 1
    assert metrics.exec_latency_avg == 875

    # Both normal entries and direct context entries use the same counter API.
    assert CORE_SOURCE.count(
        "get_metrics(BOT_TAG).record_execution()"
    ) >= 2
    assert "get_metrics(BOT_TAG).record_order_latency(_exec_ms)" in CORE_SOURCE
    assert "Type:CONTEXT_" in CORE_SOURCE
    assert "_mgmt_audit_meta" in CORE_SOURCE


def main():
    tests = [
        test_release_version,
        test_reinforcement_requires_an_explicit_command,
        test_ai_cannot_reintroduce_prose_reinforcement,
        test_legacy_profile_rejects_live_prose_but_keeps_real_commands,
        test_source_first_arabic_now_entry_is_deterministic,
        test_context_reinforce_carries_telegram_audit_metadata,
        test_execution_counter_does_not_double_count_receipts,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} focused V85.11 regression groups")


if __name__ == "__main__":
    main()
