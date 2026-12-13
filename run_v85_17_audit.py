#!/usr/bin/env python3
"""Run the complete deterministic MYBOT V85.18 audit battery.

This runner never connects to Telegram or a live MetaTrader 5 terminal.  Each
versioned suite owns a bounded regression subsystem; together they contain 111
test groups.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
SUITES = (
    ("V81_REGRESSION_TEST.py", 6),
    ("V85_REGRESSION_TEST.py", 27),
    ("V85_8_REGRESSION_TEST.py", 8),
    ("V85_9_REGRESSION_TEST.py", 6),
    ("V85_10_REGRESSION_TEST.py", 5),
    ("V85_11_REGRESSION_TEST.py", 7),
    ("V85_12_REGRESSION_TEST.py", 9),
    ("V85_13_REGRESSION_TEST.py", 9),
    ("V85_14_REGRESSION_TEST.py", 5),
    ("V85_15_DASHBOARD_TEST.py", 9),
    ("V85_16_REGRESSION_TEST.py", 6),
    ("V85_17_REGRESSION_TEST.py", 5),
    ("V85_18_REGRESSION_TEST.py", 9),
)
EXPECTED_GROUPS = 111


def main() -> int:
    missing = [name for name, _ in SUITES if not (ROOT / name).is_file()]
    if missing:
        print(f"FAIL: missing audit suites: {missing}", file=sys.stderr)
        return 2

    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    passed_groups = 0
    for name, groups in SUITES:
        print(f"\n=== {name} ({groups} groups) ===", flush=True)
        completed = subprocess.run(
            [sys.executable, str(ROOT / name)],
            cwd=ROOT,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if completed.stdout:
            print(completed.stdout, end="")
        if completed.stderr:
            print(completed.stderr, end="", file=sys.stderr)
        if completed.returncode != 0:
            print(
                f"FAIL: {name} exited with {completed.returncode}; "
                f"passed={passed_groups}/{EXPECTED_GROUPS}",
                file=sys.stderr,
            )
            return completed.returncode or 1
        passed_groups += groups

    if passed_groups != EXPECTED_GROUPS:
        print(
            f"FAIL: suite inventory drifted: "
            f"{passed_groups}!={EXPECTED_GROUPS}",
            file=sys.stderr,
        )
        return 3

    print(f"\nPASS: {passed_groups}/{EXPECTED_GROUPS} deterministic audit groups")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
