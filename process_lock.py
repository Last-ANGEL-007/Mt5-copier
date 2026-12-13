"""Robust per-process lock files for MYBOT on Windows.

Prevents false duplicate detection caused by Windows reusing a PID that now
belongs to conhost.exe or to a different bot. Lock files are JSON and include
PID, process creation time, script name and tag. Legacy plain-integer PID files
are still understood and are automatically upgraded/removed.
"""
from __future__ import annotations

import atexit
import json
import os
import pathlib
import sys
import time
from dataclasses import dataclass
from typing import Optional

import psutil


@dataclass(frozen=True)
class LockOwner:
    pid: int
    create_time: float
    script: str
    tag: str


def _norm(value: str) -> str:
    return os.path.normcase(os.path.abspath(value))


def _script_matches(cmdline: list[str], expected_script: str) -> bool:
    if not cmdline:
        return False
    expected_abs = _norm(expected_script)
    expected_name = os.path.normcase(os.path.basename(expected_script))
    for arg in cmdline[1:]:
        try:
            if _norm(arg) == expected_abs:
                return True
        except Exception:
            pass
        if os.path.normcase(os.path.basename(str(arg))) == expected_name:
            return True
    return False


def get_matching_process(pid: int, expected_script: str, expected_create_time: float | None = None) -> Optional[psutil.Process]:
    """Return the process only when PID belongs to Python running expected_script."""
    try:
        proc = psutil.Process(int(pid))
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return None
        name = (proc.name() or "").lower()
        if name not in {"python.exe", "pythonw.exe", "python", "python3", "python3.exe"}:
            return None
        if expected_create_time is not None and abs(proc.create_time() - float(expected_create_time)) > 1.0:
            return None
        if not _script_matches(proc.cmdline(), expected_script):
            return None
        return proc
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError, OSError):
        return None


def _read_lock(lock_path: pathlib.Path) -> Optional[LockOwner]:
    try:
        raw = lock_path.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        if raw.startswith("{"):
            data = json.loads(raw)
            return LockOwner(
                pid=int(data["pid"]),
                create_time=float(data.get("create_time", 0.0)),
                script=str(data.get("script", "")),
                tag=str(data.get("tag", "")),
            )
        # Backward compatibility with old files containing only a PID.
        return LockOwner(pid=int(raw), create_time=0.0, script="", tag="")
    except Exception:
        return None


def find_valid_owner(lock_path: os.PathLike[str] | str, expected_script: str) -> Optional[psutil.Process]:
    path = pathlib.Path(lock_path)
    if not path.exists():
        return None
    owner = _read_lock(path)
    if owner is None:
        return None
    create_time = owner.create_time or None
    return get_matching_process(owner.pid, expected_script, create_time)


def remove_stale_lock(lock_path: os.PathLike[str] | str, expected_script: str) -> bool:
    """Remove lock only if it does not identify the expected live bot process."""
    path = pathlib.Path(lock_path)
    if not path.exists():
        return False
    if find_valid_owner(path, expected_script) is not None:
        return False
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def acquire_lock(lock_path: os.PathLike[str] | str, expected_script: str, tag: str) -> tuple[bool, Optional[psutil.Process]]:
    """Atomically acquire a lock. Returns (acquired, existing_matching_process)."""
    path = pathlib.Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    expected_script = os.path.abspath(expected_script)

    for _ in range(4):
        existing = find_valid_owner(path, expected_script)
        if existing is not None:
            return False, existing
        remove_stale_lock(path, expected_script)

        proc = psutil.Process(os.getpid())
        payload = {
            "version": 2,
            "pid": os.getpid(),
            "create_time": proc.create_time(),
            "script": expected_script,
            "tag": tag,
            "written_at": time.time(),
        }
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            break
        except FileExistsError:
            time.sleep(0.05)
    else:
        existing = find_valid_owner(path, expected_script)
        return False, existing

    my_pid = os.getpid()
    my_ctime = payload["create_time"]

    def _release() -> None:
        try:
            owner = _read_lock(path)
            if owner and owner.pid == my_pid and abs((owner.create_time or my_ctime) - my_ctime) <= 1.0:
                path.unlink(missing_ok=True)
        except Exception:
            pass

    atexit.register(_release)
    return True, None


class ManagedProcess:
    """Popen-compatible wrapper that can also adopt an already-running bot."""
    def __init__(self, proc, expected_script: str):
        self._proc = proc
        self.expected_script = os.path.abspath(expected_script)
        self.pid = int(proc.pid)

    @classmethod
    def from_popen(cls, proc, expected_script: str) -> "ManagedProcess":
        return cls(proc, expected_script)

    @classmethod
    def from_psutil(cls, proc: psutil.Process, expected_script: str) -> "ManagedProcess":
        return cls(proc, expected_script)

    def poll(self):
        if hasattr(self._proc, "poll"):
            return self._proc.poll()
        return None if get_matching_process(self.pid, self.expected_script) is not None else 0

    def terminate(self):
        return self._proc.terminate()

    def kill(self):
        return self._proc.kill()

    def wait(self, timeout=None):
        if hasattr(self._proc, "wait"):
            return self._proc.wait(timeout=timeout)
        return self._proc.wait(timeout=timeout)
