# -*- coding: utf-8 -*-
"""Windows console safety helpers.

QuickEdit/selection mode can suspend writes to a classic Windows console.
For an event-driven trading process that can stall Telegram handling and the
watchdog even though the Python processes are still alive.  This module keeps
the Windows-specific API call small, testable, and fail-safe.
"""

from dataclasses import dataclass
import os
from typing import Optional


STD_INPUT_HANDLE = -10
ENABLE_QUICK_EDIT_MODE = 0x0040
ENABLE_EXTENDED_FLAGS = 0x0080


@dataclass(frozen=True)
class ConsoleGuardResult:
    attempted: bool
    protected: bool
    console_attached: bool
    reason: str
    previous_mode: Optional[int] = None
    current_mode: Optional[int] = None


def disable_quick_edit(kernel32=None, platform_name=None) -> ConsoleGuardResult:
    """Disable Windows QuickEdit without ever blocking process startup.

    ``kernel32`` and ``platform_name`` are injectable solely so the Windows API
    behavior can be regression-tested on non-Windows build hosts.
    """
    platform = os.name if platform_name is None else platform_name
    if platform != "nt":
        return ConsoleGuardResult(
            attempted=False,
            protected=True,
            console_attached=False,
            reason="non_windows",
        )

    try:
        import ctypes
        from ctypes import wintypes

        configure_signatures = kernel32 is None
        if kernel32 is None:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        if configure_signatures:
            kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
            kernel32.GetStdHandle.restype = wintypes.HANDLE
            kernel32.GetConsoleMode.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(wintypes.DWORD),
            ]
            kernel32.GetConsoleMode.restype = wintypes.BOOL
            kernel32.SetConsoleMode.argtypes = [
                wintypes.HANDLE,
                wintypes.DWORD,
            ]
            kernel32.SetConsoleMode.restype = wintypes.BOOL

        std_input = ctypes.c_ulong(STD_INPUT_HANDLE).value
        handle = kernel32.GetStdHandle(std_input)
        handle_value = getattr(handle, "value", handle)
        invalid_handle = ctypes.c_void_p(-1).value
        if handle_value in (None, 0, invalid_handle):
            return ConsoleGuardResult(
                attempted=True,
                protected=True,
                console_attached=False,
                reason="no_console",
            )

        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            last_error = getattr(ctypes, "get_last_error", lambda: 0)()
            return ConsoleGuardResult(
                attempted=True,
                protected=False,
                console_attached=False,
                reason=f"get_console_mode_failed:{last_error}",
            )

        previous_mode = int(mode.value)
        protected_mode = (
            (previous_mode | ENABLE_EXTENDED_FLAGS)
            & ~ENABLE_QUICK_EDIT_MODE
        )
        if not kernel32.SetConsoleMode(handle, protected_mode):
            last_error = getattr(ctypes, "get_last_error", lambda: 0)()
            return ConsoleGuardResult(
                attempted=True,
                protected=False,
                console_attached=True,
                reason=f"set_console_mode_failed:{last_error}",
                previous_mode=previous_mode,
            )

        quick_edit_was_enabled = bool(
            previous_mode & ENABLE_QUICK_EDIT_MODE
        )
        return ConsoleGuardResult(
            attempted=True,
            protected=True,
            console_attached=True,
            reason=(
                "quick_edit_disabled"
                if quick_edit_was_enabled
                else "quick_edit_already_disabled"
            ),
            previous_mode=previous_mode,
            current_mode=protected_mode,
        )
    except Exception as exc:
        return ConsoleGuardResult(
            attempted=True,
            protected=False,
            console_attached=False,
            reason=f"console_guard_error:{type(exc).__name__}",
        )
