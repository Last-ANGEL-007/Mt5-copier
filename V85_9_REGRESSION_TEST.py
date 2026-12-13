# -*- coding: utf-8 -*-
"""Focused V85.9 console-freeze regression checks; no live services."""

import ast
import pathlib

from console_guard import (
    ENABLE_EXTENDED_FLAGS,
    ENABLE_QUICK_EDIT_MODE,
    ConsoleGuardResult,
    disable_quick_edit,
)


ROOT = pathlib.Path(__file__).resolve().parent
CORE_SOURCE = (ROOT / "core_bot.py").read_text(encoding="utf-8")
WATCHDOG_SOURCE = (ROOT / "watchdog.py").read_text(encoding="utf-8")
WATCHDOG_TREE = ast.parse(
    WATCHDOG_SOURCE,
    filename=str(ROOT / "watchdog.py"),
)


class _FakeKernel32:
    def __init__(
        self,
        mode=ENABLE_QUICK_EDIT_MODE | 0x0001,
        handle=123,
        get_mode_ok=True,
        set_mode_ok=True,
    ):
        self.mode = mode
        self.handle = handle
        self.get_mode_ok = get_mode_ok
        self.set_mode_ok = set_mode_ok
        self.applied_mode = None

    def GetStdHandle(self, _which):
        return self.handle

    def GetConsoleMode(self, _handle, mode_pointer):
        if not self.get_mode_ok:
            return 0
        mode_pointer._obj.value = self.mode
        return 1

    def SetConsoleMode(self, _handle, mode):
        self.applied_mode = int(mode)
        return int(self.set_mode_ok)


def test_quick_edit_is_disabled_and_other_flags_survive():
    kernel32 = _FakeKernel32()
    result = disable_quick_edit(
        kernel32=kernel32,
        platform_name="nt",
    )
    assert isinstance(result, ConsoleGuardResult)
    assert result.protected
    assert result.console_attached
    assert result.reason == "quick_edit_disabled"
    assert kernel32.applied_mode & ENABLE_EXTENDED_FLAGS
    assert not kernel32.applied_mode & ENABLE_QUICK_EDIT_MODE
    assert kernel32.applied_mode & 0x0001


def test_console_guard_failure_is_safe_and_visible():
    failed = disable_quick_edit(
        kernel32=_FakeKernel32(set_mode_ok=False),
        platform_name="nt",
    )
    assert failed.attempted
    assert not failed.protected
    assert failed.reason.startswith("set_console_mode_failed:")

    no_console = disable_quick_edit(
        kernel32=_FakeKernel32(handle=0),
        platform_name="nt",
    )
    assert no_console.protected
    assert not no_console.console_attached
    assert no_console.reason == "no_console"


def test_core_uses_file_only_logging_for_watchdog_children():
    assert '__version__ = "FINAL175-V85.' in CORE_SOURCE
    assert "_CONSOLE_GUARD = _disable_quick_edit()" in CORE_SOURCE
    assert 'os.environ.get("MYBOT_WATCHDOG_CHILD"' in CORE_SOURCE
    assert "if not _watchdog_child" in CORE_SOURCE
    assert "handlers=_console_handlers" in CORE_SOURCE
    assert "mode=watchdog_detached output=file" in CORE_SOURCE


def test_watchdog_children_never_inherit_shared_console():
    start_bot = next(
        node
        for node in WATCHDOG_TREE.body
        if isinstance(node, ast.FunctionDef) and node.name == "start_bot"
    )
    popen_call = next(
        node
        for node in ast.walk(start_bot)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "Popen"
    )
    keywords = {keyword.arg for keyword in popen_call.keywords}
    assert {
        "stdin",
        "stdout",
        "stderr",
        "env",
        "creationflags",
        "close_fds",
    } <= keywords
    assert "stdin=subprocess.DEVNULL" in WATCHDOG_SOURCE
    assert "stderr=subprocess.STDOUT" in WATCHDOG_SOURCE
    assert 'child_env["MYBOT_WATCHDOG_CHILD"] = "1"' in WATCHDOG_SOURCE
    assert 'getattr(subprocess, "CREATE_NO_WINDOW", 0)' in WATCHDOG_SOURCE


def test_watchdog_console_writes_are_asynchronous():
    assert "CONSOLE_GUARD = disable_quick_edit()" in WATCHDOG_SOURCE
    assert "QueueHandler(_console_queue)" in WATCHDOG_SOURCE
    assert "QueueListener(" in WATCHDOG_SOURCE
    assert "_console_listener.start()" in WATCHDOG_SOURCE
    assert "log.addHandler(_file_handler)" in WATCHDOG_SOURCE
    assert "log.addHandler(_console_queue_handler)" in WATCHDOG_SOURCE


def test_launcher_does_not_depend_on_invalid_mode_command():
    launcher = (ROOT / "start_mybot.bat").read_text(encoding="utf-8")
    assert "QUICKEDIT=off" not in launcher.upper()
    assert "python watchdog.py" in launcher


def main():
    tests = [
        test_quick_edit_is_disabled_and_other_flags_survive,
        test_console_guard_failure_is_safe_and_visible,
        test_core_uses_file_only_logging_for_watchdog_children,
        test_watchdog_children_never_inherit_shared_console,
        test_watchdog_console_writes_are_asynchronous,
        test_launcher_does_not_depend_on_invalid_mode_command,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"PASS: {len(tests)} focused V85.9 regression groups")


if __name__ == "__main__":
    main()
