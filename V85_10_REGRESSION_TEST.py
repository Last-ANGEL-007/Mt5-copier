# -*- coding: utf-8 -*-
"""Safe live-Watchdog checks retained for the current release; no live services."""

import ast
import os
import pathlib
import re
import tempfile
import threading
import time


ROOT = pathlib.Path(__file__).resolve().parent
CORE_SOURCE = (ROOT / "core_bot.py").read_text(encoding="utf-8")
WATCHDOG_PATH = ROOT / "watchdog.py"
WATCHDOG_SOURCE = WATCHDOG_PATH.read_text(encoding="utf-8")
WATCHDOG_TREE = ast.parse(WATCHDOG_SOURCE, filename=str(WATCHDOG_PATH))


def _load_watchdog_functions(names, namespace):
    wanted = set(names)
    nodes = [
        item
        for item in WATCHDOG_TREE.body
        if isinstance(item, ast.FunctionDef) and item.name in wanted
    ]
    assert {node.name for node in nodes} == wanted
    module = ast.Module(body=nodes, type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, str(WATCHDOG_PATH), "exec"), namespace)
    return namespace


def test_release_version():
    assert (
        '__version__ = "FINAL175-V85.18-CASCADE-LIFECYCLE"'
        in CORE_SOURCE
    )


def test_multiline_telegram_entry_becomes_bounded_live_payload():
    markers = ("📩 [", "📥 [", "📸 Zone screenshot confirmed")
    entry_start = re.compile(
        r"^\d{4}-\d{2}-\d{2} "
        r"\d{2}:\d{2}:\d{2},\d{3} "
        r"\[(?:DEBUG|INFO|WARNING|ERROR|CRITICAL)\] "
    )
    namespace = _load_watchdog_functions(
        ["_live_message_payload"],
        {
            "_LIVE_MESSAGE_MARKERS": markers,
            "_LOG_ENTRY_START": entry_start,
        },
    )
    payload_fn = namespace["_live_message_payload"]
    payload = payload_fn(
        "2026-07-29 03:53:53,922 [INFO] 📩 [Channel 30]:\n"
        "XAUUSD BUY NOW 4022\nSL 4009\nTP 4035\n",
        "EXNESS",
    )
    assert payload == (
        "📨 [EXNESS] 📩 [Channel 30]:\n"
        "XAUUSD BUY NOW 4022\nSL 4009\nTP 4035"
    )
    assert payload_fn(
        "2026-07-29 03:54:00,000 [INFO] 💓 Keepalive OK",
        "EXNESS",
    ) is None


def test_live_mirror_reads_only_new_multiline_entries():
    markers = ("📩 [", "📥 [", "📸 Zone screenshot confirmed")
    entry_start = re.compile(
        r"^\d{4}-\d{2}-\d{2} "
        r"\d{2}:\d{2}:\d{2},\d{3} "
        r"\[(?:DEBUG|INFO|WARNING|ERROR|CRITICAL)\] "
    )
    captured = []
    stopped = threading.Event()
    with tempfile.TemporaryDirectory() as tmp:
        log_path = pathlib.Path(tmp) / "log_exness.txt"
        log_path.write_text(
            "2026-07-29 03:00:00,000 [INFO] 📩 [OLD]:\nskip me\n",
            encoding="utf-8",
        )
        namespace = {
            "os": os,
            "time": time,
            "BOTS": [{"tag": "EXNESS"}],
            "MYBOT_DIR": tmp,
            "stop_event": stopped,
            "_LIVE_MESSAGE_MARKERS": markers,
            "_LOG_ENTRY_START": entry_start,
            "_emit_console_only": captured.append,
        }
        _load_watchdog_functions(
            [
                "_live_message_payload",
                "_flush_live_entry",
                "_live_log_mirror_loop",
            ],
            namespace,
        )
        worker = threading.Thread(
            target=namespace["_live_log_mirror_loop"],
            daemon=True,
        )
        worker.start()
        time.sleep(0.25)
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(
                "2026-07-29 03:53:53,922 [INFO] 📩 [Channel 30]:\n"
                "XAUUSD BUY NOW 4022\nSL 4009\n"
            )
            stream.flush()
        deadline = time.time() + 2.0
        while not captured and time.time() < deadline:
            time.sleep(0.05)
        stopped.set()
        worker.join(timeout=2.0)

    assert captured == [
        "📨 [EXNESS] 📩 [Channel 30]:\n"
        "XAUUSD BUY NOW 4022\nSL 4009"
    ]


def test_live_mirror_preserves_console_isolation():
    assert "f\"log_{bot['tag'].lower()}.txt\"" in WATCHDOG_SOURCE
    assert "_console_queue.put_nowait(record)" in WATCHDOG_SOURCE
    assert "log.addHandler(_file_handler)" in WATCHDOG_SOURCE
    assert "stdin=subprocess.DEVNULL" in WATCHDOG_SOURCE
    assert "stdout=console_output" in WATCHDOG_SOURCE
    assert 'child_env["MYBOT_WATCHDOG_CHILD"] = "1"' in WATCHDOG_SOURCE


def test_live_mirror_is_daemonized_and_rotation_aware():
    assert 'name="watchdog-live-telegram"' in WATCHDOG_SOURCE
    assert "daemon=True" in WATCHDOG_SOURCE
    assert 'with open(path, "rb") as source' in WATCHDOG_SOURCE
    assert 'path_stat.st_size < int(state.get("offset") or 0)' in WATCHDOG_SOURCE
    assert "block RotatingFileHandler.rename on Windows" in WATCHDOG_SOURCE
    assert "_start_live_log_mirror()" in WATCHDOG_SOURCE
    assert "source=per-bot logs console=async" in WATCHDOG_SOURCE


def main():
    tests = [
        test_release_version,
        test_multiline_telegram_entry_becomes_bounded_live_payload,
        test_live_mirror_reads_only_new_multiline_entries,
        test_live_mirror_preserves_console_isolation,
        test_live_mirror_is_daemonized_and_rotation_aware,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} focused V85.10 regression groups")


if __name__ == "__main__":
    main()
