# -*- coding: utf-8 -*-
"""Focused V85.18 Cascade Channel lifecycle and hard-$7 regression checks."""

import ast
import pathlib
import re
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
    def info(self, *_args, **_kwargs):
        pass

    def warning(self, *_args, **_kwargs):
        pass

    def error(self, *_args, **_kwargs):
        pass

    def debug(self, *_args, **_kwargs):
        pass


def _context_parser_namespace(channel_id, cascade_state=None):
    updates = []
    ns = {
        "re": re,
        "log": _Log(),
        "_time_module": time,
        "CONTEXTUAL_SHORT_PRICE_CHANNELS": {channel_id},
        "_channel_trade_context": {
            channel_id: {"action": "BUY", "ts": time.time()}
        },
        "_latest_channel_target": lambda _cid, action=None: None,
        "_mt5_obj_action": lambda _item: None,
        "_context_reference_price": lambda *_args: 4026.0,
        "_complete_short_price": lambda value, reference: (
            int(float(reference) // 100) * 100 + float(value)
        ),
        "_remember_channel_context": lambda *_args, **_kwargs: None,
        "_get_explicit_cascade_context": (
            lambda _cid, touch=False: cascade_state
        ),
        "_update_explicit_cascade_reference": (
            lambda cid, reference, **kwargs: updates.append(
                (cid, reference, kwargs)
            ) or bool(cascade_state)
        ),
        "parse_management_cmd": lambda *_args, **_kwargs: None,
        "CHANNELS": {channel_id: "Channel 6"},
        "mt5": SimpleNamespace(symbol_info_tick=lambda _symbol: None),
    }
    _load_functions(
        [
            "_normalize_trade_command_typos",
            "_detect_entry_count",
            "_is_explicit_reinforce_command",
            "_parse_explicit_channel_cascade",
            "parse_contextual_channel_message",
        ],
        ns,
    )
    return ns, updates


def test_exact_live_command_sequence_parses_deterministically():
    channel_id = -1001234510007
    state = {
        "action": "BUY",
        "target_price": 4.0,
        "expires_at": time.time() + 3600,
    }
    ns, updates = _context_parser_namespace(channel_id, state)
    parse = ns["parse_contextual_channel_message"]

    first = parse("يلا اذخل اول تعزيز", channel_id, "XAUUSD.vnw")
    assert first == {
        "kind": "management",
        "cmd": {
            "type": "reinforce",
            "action": "BUY",
            "count": 1,
            "_cascade_manual": True,
        },
    }

    targeted = parse(
        "صفقه 4021 تتقفل ف 27/28", channel_id, "XAUUSD.vnw"
    )
    assert targeted["cmd"]["type"] == "close_entry_at"
    assert targeted["cmd"]["entry"] == 4021.0
    assert targeted["cmd"]["price"] == 4027.0
    assert targeted["cmd"]["_target_zone"] == [4027.0, 4028.0]

    # A status line alone never opens/closes anything.
    assert parse("وصل بالفعل 27", channel_id, "XAUUSD.vnw") is None

    restated = parse(
        "دخولنا من 4026 طبعا زي ما حكتلك كل 30 بيب "
        "وهيبقا 4 دخولات كل 30 بيب ارتفاع تاخد صفقه",
        channel_id,
        "XAUUSD.vnw",
    )
    assert restated == {"kind": "handled"}
    assert updates[-1] == (
        channel_id,
        4026.0,
        {"step_price": 3.0, "additions_goal": 4},
    )


def test_cascade_close_and_reentry_commands_are_plan_scoped():
    channel_id = -1001234510007
    state = {"action": "BUY", "expires_at": time.time() + 3600}
    ns, _ = _context_parser_namespace(channel_id, state)
    parse = ns["parse_contextual_channel_message"]

    reentry = parse(
        "الدخولات اللي اتقفلت اللي هي التعزيزات تدخلها تاني",
        channel_id,
        "XAUUSD.vnw",
    )
    assert reentry["cmd"]["type"] == "reenter_closed_cascade_reinforcements"

    close_now = parse(
        "اقفل التعزيزات وسيب الاساسيه",
        channel_id,
        "XAUUSD.vnw",
    )
    assert close_now["cmd"] == {
        "type": "close_cascade_reinforcements",
        "keep_entry": None,
    }

    close_at = parse(
        "وتقفل الدخولات كلها ف 4040 وتسيب الاساسيه فقط",
        channel_id,
        "XAUUSD.vnw",
    )
    assert close_at["cmd"] == {
        "type": "close_cascade_reinforcements_at",
        "price": 4040.0,
    }

    keep_4040 = parse(
        "السعر الان 4041 رسمي تقفل مل التعزيزات وتسيب 4040",
        channel_id,
        "XAUUSD.vnw",
    )
    assert keep_4040["cmd"] == {
        "type": "close_cascade_reinforcements",
        "keep_entry": 4040.0,
    }


def test_compact_sl_zone_and_move_sl_wording():
    ns = {
        "re": re,
        "_LABELED_SL_VALUE_LINK": (
            r"\s*(?:(?:عند|على|TO|AT|=|:|@|→|-|–|—)\s*)?"
        ),
        "_normalize_trade_command_typos": lambda value: value,
        "_looks_like_explicit_trade_signal": lambda _value: False,
        "is_result_message": lambda _value: False,
        "find_tps": lambda _value: {
            "tp1": None, "tp2": None, "tp3": None, "tp4": None
        },
        "_complete_short_price": lambda value, ref: (
            int(ref // 100) * 100 + float(value)
        ),
    }
    _load_functions(
        [
            "_is_ambiguous_labeled_sl_update",
            "_extract_labeled_sl_value",
            "_extract_labeled_sl_values",
            "_parse_labeled_channel_update",
        ],
        ns,
    )
    parsed = ns["_parse_labeled_channel_update"](
        "استوبك 4030/31", reference_price=4037.0
    )
    assert parsed["sl"] == 4030.0
    assert parsed["_sl_candidates"] == [4030.0, 4031.0]

    mgmt_ns = {
        "re": re,
        "_looks_like_explicit_trade_signal": lambda _value: False,
        "_is_ambiguous_labeled_sl_update": lambda _value: False,
        "get_gold_symbol": lambda: "XAUUSD.vnw",
        "mt5": SimpleNamespace(
            symbol_info_tick=lambda _symbol: SimpleNamespace(
                bid=4037.0, ask=4037.2
            )
        ),
        "_complete_short_price": lambda value, reference: value,
    }
    _load_functions(["parse_management_cmd"], mgmt_ns)
    assert mgmt_ns["parse_management_cmd"](
        "حرك استوبك ل 4028 والسبب الامريكي",
        reference_price=4037.0,
    ) == {"type": "modify_sl", "price": 4028.0}

    # AI alias reaches the same guarded execution type.
    assert 'if mgmt_type == "move_sl":' in CORE_SOURCE


def test_last_entry_zone_uses_one_market_order_near_broker_edge():
    channel_id = -1001234510007
    ns, _ = _context_parser_namespace(channel_id, None)
    parse = ns["parse_contextual_channel_message"]
    signal = parse(
        "معاك دخول اخر من 37/36", channel_id, "XAUUSD.vnw"
    )["signals"][0]
    assert signal["entry"] == 4037.0
    assert signal["_entry_zone_low"] == 4036.0
    assert signal["_entry_zone_high"] == 4037.0
    assert signal["_entry_zone_one_order"] is True

    info = SimpleNamespace(point=0.01, trade_stops_level=20)
    mt5 = SimpleNamespace(
        symbol_info_tick=lambda _symbol: SimpleNamespace(
            ask=4037.15, bid=4036.59
        ),
        symbol_info=lambda _symbol: info,
    )
    policy_ns = {
        "mt5": mt5,
        "log": _Log(),
        "CHANNEL_LABELS": {channel_id: "Channel 6"},
        "CHANNELS": {},
    }
    _load_functions(["_apply_retest_zone_arrival_policy"], policy_ns)
    assert policy_ns["_apply_retest_zone_arrival_policy"](
        signal, channel_id
    ) is True
    assert signal["order_type"] == "MARKET"


def test_actual_fill_reanchors_the_full_seven_dollar_cap():
    ns = {}
    _load_functions(
        ["_risk_budget_price_distance", "_risk_capped_sl_candidate",
         "_post_fill_risk_cap_plan"],
        ns,
    )
    plan = ns["_post_fill_risk_cap_plan"](
        "BUY", 4028.82, 4021.49, 2, 7.0, 0.01, 1.0, 0.01
    )
    assert plan["sl"] == 4021.82
    assert abs(plan["risk"] - 7.0) < 1e-9

    tighter = ns["_post_fill_risk_cap_plan"](
        "BUY", 4028.82, 4023.00, 2, 7.0, 0.01, 1.0, 0.01
    )
    assert tighter["sl"] == 4023.0  # never loosen a safer channel stop
    assert tighter["risk"] < 7.0

    sell = ns["_post_fill_risk_cap_plan"](
        "SELL", 4077.50, 4084.90, 2, 7.0, 0.01, 1.0, 0.01
    )
    assert sell["sl"] == 4084.50
    assert abs(sell["risk"] - 7.0) < 1e-9

    sl_updates = []
    info = SimpleNamespace(
        digits=2,
        point=0.01,
        trade_stops_level=0,
        trade_tick_value=1.0,
        trade_tick_size=0.01,
    )
    mt5 = SimpleNamespace(
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        TRADE_RETCODE_DONE=10009,
        TRADE_RETCODE_NO_CHANGES=10025,
        symbol_info=lambda _symbol: info,
        symbol_info_tick=lambda _symbol: SimpleNamespace(
            bid=4028.70, ask=4028.82
        ),
        order_calc_profit=lambda _typ, _symbol, _volume, start, end: (
            end - start
        ),
    )
    ns.update({
        "mt5": mt5,
        "log": _Log(),
        "safe_sltp": lambda _symbol, _ticket, sl, _tp: (
            sl_updates.append(sl)
            or SimpleNamespace(retcode=mt5.TRADE_RETCODE_DONE)
        ),
        "_close_position_now": lambda *_args, **_kwargs: (None, False),
    })
    _load_functions(["_enforce_post_fill_risk_cap"], ns)
    live = ns["_enforce_post_fill_risk_cap"](
        SimpleNamespace(
            ticket=900000001,
            symbol="XAUUSD.vnw",
            price_open=4028.82,
            sl=4021.49,
            tp=0.0,
            volume=0.01,
        ),
        "BUY",
        7.0,
        chat_id=-1001234510007,
    )
    assert live["ok"] is True
    assert live["sl"] == 4021.82
    assert sl_updates == [4021.82]


def test_manual_first_reinforcement_gets_plan_target_and_full_risk():
    channel_id = -1001234510007
    positions = []
    registrations = []
    state = {
        "action": "BUY",
        "symbol": "XAUUSD.vnw",
        "target_price": 4.0,
        "additions_goal": 4,
        "additions_opened": 0,
        "expires_at": time.time() + 3600,
    }
    mt5 = SimpleNamespace(
        positions_get=lambda: list(positions),
        orders_get=lambda: [],
        symbol_info=lambda _symbol: SimpleNamespace(digits=2),
    )

    def place(signal, chat_id=None):
        positions.append(SimpleNamespace(
            ticket=7001,
            time=time.time(),
            type=0,
            symbol=signal["symbol"],
            price_open=4021.0,
            sl=4014.0,
        ))
        return True

    def register(_cid, ticket, entry, target, **kwargs):
        registrations.append((ticket, entry, target, kwargs))
        state["additions_opened"] += 1
        return True

    ns = {
        "mt5": mt5,
        "log": _Log(),
        "_channel_trade_context": {channel_id: {"action": "BUY"}},
        "_get_explicit_cascade_context": lambda *_args, **_kwargs: state,
        "_channel_direction_positions": (
            lambda _cid, _symbol, _action: list(positions)
        ),
        "_register_cascade_reinforcement": register,
        "_cascade_target_price": lambda action, entry, distance, digits=2: (
            round(entry + distance, digits)
            if action == "BUY" else round(entry - distance, digits)
        ),
        "_mt5_obj_action": lambda item: "BUY" if item.type == 0 else "SELL",
        "get_gold_symbol": lambda: "XAUUSD.vnw",
        "build_channel_comment": lambda _cid: "VALETAX10007",
        "_signal_group_id": lambda *_args: "manual-group",
        "_stamp_signal_group_budget": lambda signals, *_args: signals,
        "place": place,
    }
    _load_functions(["execute_management_cmd"], ns)
    result = ns["execute_management_cmd"](
        {
            "type": "reinforce",
            "action": "BUY",
            "count": 1,
            "_cascade_manual": True,
        },
        chat_id=channel_id,
        audit_meta={"_msg_id": 991},
    )
    assert result["entries_succeeded"] == 1
    assert result["signal_group_id"] == "manual-group"
    assert registrations == [
        (7001, 4021.0, 4025.0, {"source": "MANUAL"})
    ]


def test_base_selector_never_closes_the_runner():
    positions = [
        SimpleNamespace(ticket=1, time=10, price_open=4040.0),
        SimpleNamespace(ticket=2, time=20, price_open=4037.0),
        SimpleNamespace(ticket=3, time=30, price_open=4034.0),
    ]
    ns = {
        "_match_channel_items_by_entry": lambda items, entry, tolerance=1.25: [
            item for item in items if abs(item.price_open - entry) <= tolerance
        ]
    }
    _load_functions(["_select_cascade_reinforcement_positions"], ns)
    extras, base = ns["_select_cascade_reinforcement_positions"](
        positions, {"base_ticket": 1}
    )
    assert base.ticket == 1
    assert [item.ticket for item in extras] == [2, 3]

    extras, base = ns["_select_cascade_reinforcement_positions"](
        positions, None, keep_entry=4040.0
    )
    assert base.ticket == 1
    assert [item.ticket for item in extras] == [2, 3]


def test_risk_policy_remains_independent_per_order():
    assert "MAX_TRADE_LOSS       = 7.0" in CORE_SOURCE
    assert "NORMAL_MAX_TRADE_LOSS = 7.0" in CORE_SOURCE
    assert "STRONG_MAX_TRADE_LOSS = 7.0" in CORE_SOURCE
    assert "shared_group_cap=OFF" in CORE_SOURCE
    assert "_enforce_post_fill_risk_cap(" in CORE_SOURCE
    assert '"risk_budget": float(_max_loss)' in CORE_SOURCE


def test_literal_globals_get_targets_exist_and_direct_calls_keep_fallbacks():
    """Every literal dynamic lookup resolves, and PR #7 keeps old fallbacks."""
    module_defined = set()

    def assigned_names(target):
        if isinstance(target, ast.Name):
            return {target.id}
        if isinstance(target, (ast.Tuple, ast.List)):
            result = set()
            for item in target.elts:
                result.update(assigned_names(item))
            return result
        return set()

    for node in CORE_TREE.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            module_defined.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                module_defined.update(assigned_names(target))
        elif isinstance(node, ast.Import):
            module_defined.update(
                alias.asname or alias.name.split(".")[0] for alias in node.names
            )
        elif isinstance(node, ast.ImportFrom):
            module_defined.update(alias.asname or alias.name for alias in node.names)

    literal_registrations = set()
    literal_gets = []
    for node in ast.walk(CORE_TREE):
        # globals()["name"] = value
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "globals"
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
            and isinstance(node.ctx, ast.Store)
        ):
            literal_registrations.add(node.slice.value)

        # globals().get/setdefault("name", ...)
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Call)
            and isinstance(node.func.value.func, ast.Name)
            and node.func.value.func.id == "globals"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            continue
        name = node.args[0].value
        if node.func.attr == "get":
            literal_gets.append((node.lineno, name))
        elif node.func.attr == "setdefault":
            literal_registrations.add(name)

    available = module_defined | literal_registrations
    missing = [(line, name) for line, name in literal_gets if name not in available]
    assert not missing, f"unresolved literal globals().get targets: {missing}"

    # The two critical helpers must now be statically visible direct calls.
    dynamic_names = {name for _, name in literal_gets}
    assert "_extract_labeled_sl_values" not in dynamic_names
    assert "_update_explicit_cascade_reference" not in dynamic_names
    direct_calls = {
        name: sum(
            1 for node in ast.walk(CORE_TREE)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == name
        )
        for name in (
            "_extract_labeled_sl_values",
            "_update_explicit_cascade_reference",
        )
    }
    assert direct_calls == {
        "_extract_labeled_sl_values": 1,
        "_update_explicit_cascade_reference": 1,
    }

    # Preserve the intentional single-value fallback when the newer helper is
    # absent from an isolated parser namespace.
    fallback_ns = {
        "re": re,
        "_LABELED_SL_VALUE_LINK": (
            r"\s*(?:(?:عند|على|TO|AT|=|:|@|→|-|–|—)\s*)?"
        ),
        "_is_ambiguous_labeled_sl_update": lambda _value: True,
        "_extract_labeled_sl_value": lambda _value: 4030.0,
        "find_tps": lambda _value: {
            "tp1": None, "tp2": None, "tp3": None, "tp4": None,
        },
        "_complete_short_price": lambda value, _reference: value,
    }
    _load_functions(["_parse_labeled_channel_update"], fallback_ns)
    parsed = fallback_ns["_parse_labeled_channel_update"](
        "استوبك 4030", reference_price=4037.0
    )
    assert parsed["sl"] == 4030.0
    assert "_sl_candidates" not in parsed

    # Preserve the old no-op behavior when an isolated contextual parser does
    # not load the later cascade geometry helper.
    channel_id = -1001234510007
    state = {
        "action": "BUY",
        "target_price": 4.0,
        "expires_at": time.time() + 3600,
    }
    context_ns, updates = _context_parser_namespace(channel_id, state)
    context_ns.pop("_update_explicit_cascade_reference")
    result = context_ns["parse_contextual_channel_message"](
        "دخولنا من 4026 كل 30 بيب وهيبقا 4 دخولات",
        channel_id,
        "XAUUSD.vnw",
    )
    assert result == {"kind": "handled"}
    assert updates == []


def main():
    tests = [
        test_exact_live_command_sequence_parses_deterministically,
        test_cascade_close_and_reentry_commands_are_plan_scoped,
        test_compact_sl_zone_and_move_sl_wording,
        test_last_entry_zone_uses_one_market_order_near_broker_edge,
        test_actual_fill_reanchors_the_full_seven_dollar_cap,
        test_manual_first_reinforcement_gets_plan_target_and_full_risk,
        test_base_selector_never_closes_the_runner,
        test_risk_policy_remains_independent_per_order,
        test_literal_globals_get_targets_exist_and_direct_calls_keep_fallbacks,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} focused V85.18 regression groups")


if __name__ == "__main__":
    main()
