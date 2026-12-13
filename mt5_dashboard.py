"""MYBOT FINAL175 dashboard server.

V85.17 includes the V85.15 date rollover, missing/rotated-log trades, partial JSON reads,
single-thread request stalls, and local access when an external token is set.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse


VERSION = "FINAL175-V85.18-CASCADE-LIFECYCLE"
BOT_DIR = Path(__file__).resolve().parent

try:
    from dotenv import load_dotenv

    load_dotenv(BOT_DIR / ".env")
except Exception:
    pass

PORT = int(os.getenv("DASHBOARD_PORT", "8051"))
TOKEN = os.getenv("DASHBOARD_TOKEN", "").strip()
_configured_host = os.getenv("DASHBOARD_HOST", "").strip()
# A configured token makes the safe external default useful on a VPS.  Without
# a token we stay loopback-only unless the operator explicitly overrides HOST.
HOST = _configured_host or ("0.0.0.0" if TOKEN else "127.0.0.1")
PUBLIC_HOST = os.getenv("DASHBOARD_PUBLIC_HOST", "").strip()
DATA_CACHE_SECONDS = max(0.5, float(os.getenv("DASHBOARD_CACHE_SECONDS", "1.5")))
OPEN_STALE_SECONDS = max(9, int(os.getenv("DASHBOARD_OPEN_STALE_SECONDS", "15")))

BOTS = [
    {"tag": "EXNESS", "log": "log_exness.txt"},
    {"tag": "VALETAX", "log": "log_valetax.txt"},
    {"tag": "VANTAGE", "log": "log_vantage.txt"},
    {"tag": "XLENCE", "log": "log_xlence.txt"},
    {"tag": "SUPREMEFX", "log": "log_supremefx.txt"},
    {"tag": "WELTRADE", "log": "log_weltrade.txt"},
    {"tag": "JUSTMARKETS", "log": "log_justmarkets.txt"},
]

RE_LOG_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
RE_CLOSED_HEAD = re.compile(
    r"CLOSED #(\d+)\s*\|\s*(BUY|SELL)\s+(\S+)", re.IGNORECASE
)
RE_PNL = re.compile(
    r"PnL:\s*([+\-]?)\s*\$?\s*([+\-]?\d+(?:\.\d+)?)", re.IGNORECASE
)
RE_RESULT = re.compile(r"\|\s*(WIN|LOSS|BE)\b", re.IGNORECASE)
RE_CLOSE_TIME = re.compile(
    r"CloseTime:(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})"
)
RE_CHANNEL = re.compile(
    r"\|\s*CH:(.*?)(?=\s*\|\s*(?:OpenTime|CloseTime)|$)"
)
RE_DAILY_TOTAL = re.compile(
    r"Daily P&L:.*?total=\$([+\-]?\d+(?:\.\d+)?)", re.IGNORECASE
)

_DATA_LOCK = threading.RLock()
_DATA_CACHE: dict[str, Any] = {"day": "", "at": 0.0, "data": None}
_LOG_STATES: dict[str, dict[str, Any]] = {}
_OPEN_LAST_GOOD: dict[str, dict[str, Any]] = {}


def _today() -> str:
    """Current server-local trading date; deliberately evaluated per request."""
    return datetime.now().strftime("%Y-%m-%d")


def _day_epoch_bounds(day: str) -> tuple[float, float]:
    start = datetime.strptime(day, "%Y-%m-%d")
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def _empty_bot(tag: str, error: str = "") -> dict[str, Any]:
    return {
        "tag": tag,
        "trades": [],
        "open": [],
        "all_trades": 0,
        "signals": 0,
        "wins": 0,
        "losses": 0,
        "be": 0,
        "unknown": 0,
        "gross": 0.0,
        "loss": 0.0,
        "net": 0.0,
        "daily_loss": None,
        "error": error,
        "source": "none",
    }


def _parse_pnl(match: re.Match[str]) -> float:
    prefix, raw = match.group(1), match.group(2)
    value = float(raw)
    if prefix == "-" and value > 0:
        value = -value
    elif prefix == "+" and value < 0:
        value = abs(value)
    return value


def _parse_closed_line(line: str, day: str) -> dict[str, Any] | None:
    if "CLOSED #" not in line:
        return None
    log_match = RE_LOG_TIME.search(line)
    head = RE_CLOSED_HEAD.search(line)
    if not log_match or not head:
        return None

    log_time = log_match.group(1)
    close_match = RE_CLOSE_TIME.search(line)
    close_at = close_match.group(1) if close_match else log_time
    if not close_at.startswith(day):
        return None
    # Startup history rows are useful only with their real close timestamp.
    if "[HISTORY]" in line and close_match is None:
        return None

    ticket, action, symbol = head.group(1), head.group(2).upper(), head.group(3)
    pnl_match = RE_PNL.search(line)
    result_match = RE_RESULT.search(line)
    if "PnL: unknown" in line:
        pnl, result = 0.0, "?"
    elif pnl_match:
        pnl = _parse_pnl(pnl_match)
        result = (
            result_match.group(1).upper()
            if result_match
            else ("WIN" if pnl > 0 else "LOSS" if pnl < 0 else "BE")
        )
    else:
        return None

    channel_match = RE_CHANNEL.search(line)
    channel = (channel_match.group(1) if channel_match else "").strip()
    channel = re.sub(r"\s*\[ID:[^\]]+\]\s*$", "", channel).strip()
    return {
        "ticket": ticket,
        "closed_at": close_at,
        "date": close_at[:10],
        "time": close_at[11:16],
        "action": action,
        "symbol": symbol,
        "pnl": round(pnl, 2),
        "result": result,
        "channel": channel,
        "today": True,
        "source": "log",
    }


def _rotation_number(path: Path) -> int:
    suffix = path.name.rsplit(".", 1)[-1]
    return int(suffix) if suffix.isdigit() else 0


def _log_paths(path: Path) -> tuple[list[Path], Path | None]:
    rotated = [p for p in path.parent.glob(path.name + ".*") if p.is_file()]
    rotated.sort(key=_rotation_number, reverse=True)  # oldest → newest
    current = path if path.is_file() else None
    return rotated + ([current] if current else []), current


def _identity(stat: os.stat_result | None) -> tuple[int, int] | None:
    if stat is None:
        return None
    return int(getattr(stat, "st_dev", 0)), int(getattr(stat, "st_ino", 0))


def _consume_log_bytes(
    state: dict[str, Any], raw: bytes, day: str, *, incremental: bool
) -> None:
    if incremental:
        payload = state.get("pending", b"") + raw
        chunks = payload.split(b"\n")
        state["pending"] = chunks.pop() if chunks else payload
    else:
        chunks = raw.splitlines()

    for raw_line in chunks:
        line = raw_line.decode("utf-8", errors="ignore").rstrip("\r")
        trade = _parse_closed_line(line, day)
        if trade:
            old = state["trades"].get(trade["ticket"])
            if old is None or old.get("result") == "?" or trade["result"] != "?":
                state["trades"][trade["ticket"]] = trade
        if line.startswith(day) and "📩 [" in line:
            state["signals"] += 1
        if line.startswith(day):
            daily = RE_DAILY_TOTAL.search(line)
            if daily:
                try:
                    state["daily_total"] = float(daily.group(1))
                except ValueError:
                    pass


def _rotated_signature(paths: list[Path], current: Path | None) -> tuple:
    signature = []
    for path in paths:
        if current is not None and path == current:
            continue
        try:
            stat = path.stat()
            signature.append((path.name, stat.st_size, stat.st_mtime_ns))
        except OSError:
            signature.append((path.name, -1, -1))
    return tuple(signature)


def _rebuild_log_state(tag: str, path: Path, day: str) -> dict[str, Any]:
    paths, current = _log_paths(path)
    state: dict[str, Any] = {
        "day": day,
        "trades": {},
        "signals": 0,
        "daily_total": None,
        "pending": b"",
        "offset": 0,
        "current_identity": None,
        "rotated_signature": _rotated_signature(paths, current),
    }
    for item in paths:
        try:
            raw = item.read_bytes()
        except OSError:
            continue
        if current is not None and item == current:
            # Keep an unfinished final line for the next incremental read.
            state["offset"] = len(raw)
            try:
                state["current_identity"] = _identity(item.stat())
            except OSError:
                state["current_identity"] = None
            _consume_log_bytes(state, raw, day, incremental=True)
        else:
            _consume_log_bytes(state, raw, day, incremental=False)
    _LOG_STATES[tag] = state
    return state


def _read_log_state(tag: str, filename: str, day: str) -> dict[str, Any]:
    path = BOT_DIR / filename
    paths, current = _log_paths(path)
    state = _LOG_STATES.get(tag)
    current_stat = None
    if current is not None:
        try:
            current_stat = current.stat()
        except OSError:
            current = None
    rotated_signature = _rotated_signature(paths, current)
    must_rebuild = (
        state is None
        or state.get("day") != day
        or state.get("rotated_signature") != rotated_signature
        or state.get("current_identity") != _identity(current_stat)
        or (current_stat is not None and current_stat.st_size < state.get("offset", 0))
    )
    if must_rebuild:
        return _rebuild_log_state(tag, path, day)

    if current is not None and current_stat is not None:
        offset = int(state.get("offset", 0))
        if current_stat.st_size > offset:
            try:
                with current.open("rb") as stream:
                    stream.seek(offset)
                    raw = stream.read()
                state["offset"] = offset + len(raw)
                _consume_log_bytes(state, raw, day, incremental=True)
            except OSError:
                return _rebuild_log_state(tag, path, day)
    return state


def _read_ledger_trades(tag: str, day: str) -> tuple[dict[str, dict], str]:
    path = BOT_DIR / f"channel_weekly_ledger_{tag}.sqlite3"
    if not path.exists():
        return {}, "ledger not found"
    start, end = _day_epoch_bounds(day)
    try:
        conn = sqlite3.connect(str(path), timeout=0.4)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA busy_timeout=400")
        rows = conn.execute(
            """
            SELECT ts, bot_tag, channel_name, action, symbol, entry,
                   ticket, pnl, details_json
            FROM events
            WHERE event_type='trade_closed' AND ts >= ? AND ts < ?
                  AND ticket IS NOT NULL
            ORDER BY ts, id
            """,
            (start, end),
        ).fetchall()
        conn.close()
    except Exception as exc:
        return {}, f"ledger read failed: {exc}"

    trades: dict[str, dict] = {}
    for row in rows:
        ticket = str(row["ticket"])
        stamp = datetime.fromtimestamp(float(row["ts"]))
        pnl = round(float(row["pnl"] or 0.0), 2)
        try:
            details = json.loads(row["details_json"] or "{}")
        except Exception:
            details = {}
        result = str(details.get("outcome") or "").upper()
        if result not in {"WIN", "LOSS", "BE"}:
            result = "WIN" if pnl > 0 else "LOSS" if pnl < 0 else "BE"
        trades[ticket] = {
            "ticket": ticket,
            "closed_at": stamp.strftime("%Y-%m-%d %H:%M:%S"),
            "date": day,
            "time": stamp.strftime("%H:%M"),
            "action": str(row["action"] or ""),
            "symbol": str(row["symbol"] or ""),
            "entry": row["entry"],
            "pnl": pnl,
            "result": result,
            "channel": str(row["channel_name"] or ""),
            "today": True,
            "source": "ledger",
        }
    return trades, ""


def parse_log(bot_tag: str, log_file: str, day: str | None = None) -> dict[str, Any]:
    """Return every closed trade for one local day, with ledger + log fallback."""
    day = day or _today()
    state = _read_log_state(bot_tag, log_file, day)
    log_trades = dict(state.get("trades") or {})
    ledger_trades, ledger_error = _read_ledger_trades(bot_tag, day)

    merged = dict(ledger_trades)
    # Log rows carry the broker's explicit CloseTime; prefer them when present.
    for ticket, log_trade in log_trades.items():
        if ticket in merged:
            row = dict(merged[ticket])
            for key, value in log_trade.items():
                if value not in (None, "") or key in {"pnl", "result"}:
                    row[key] = value
            row["source"] = "ledger+log"
            merged[ticket] = row
        else:
            merged[ticket] = log_trade

    trades = sorted(
        merged.values(), key=lambda row: (row.get("closed_at", ""), row.get("ticket", ""))
    )
    if ledger_trades and log_trades:
        source = "ledger+log"
    elif ledger_trades:
        source = "ledger"
    elif log_trades:
        source = "log"
    else:
        source = "none"
    error = "" if source != "none" else ledger_error
    return {
        "tag": bot_tag,
        "trades": trades,
        "open": [],
        "all_trades": len(trades),
        "signals": int(state.get("signals", 0)),
        "wins": sum(t["result"] == "WIN" for t in trades),
        "losses": sum(t["result"] == "LOSS" for t in trades),
        "be": sum(t["result"] == "BE" for t in trades),
        "unknown": sum(t["result"] == "?" for t in trades),
        "gross": round(sum(t["pnl"] for t in trades if t["pnl"] > 0), 2),
        "loss": round(sum(t["pnl"] for t in trades if t["pnl"] < 0), 2),
        "net": round(sum(t["pnl"] for t in trades), 2),
        "daily_loss": state.get("daily_total"),
        "error": error,
        "source": source,
    }


def _snapshot_payload(path: Path, tag: str) -> tuple[list[dict], float, bool, str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw, path.stat().st_mtime, True, ""
    if not isinstance(raw, dict) or not isinstance(raw.get("positions"), list):
        raise ValueError("invalid snapshot schema")
    updated = float(raw.get("updated_epoch") or path.stat().st_mtime)
    mt5_ok = bool(raw.get("mt5_ok", True))
    error = str(raw.get("mt5_error") or "")
    return raw["positions"], updated, mt5_ok, error


def get_open_positions() -> tuple[list[dict], list[dict]]:
    """Read all seven snapshots and retain the last valid one on a partial read."""
    now = time.time()
    positions: list[dict] = []
    statuses: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for bot in BOTS:
        tag = bot["tag"]
        path = BOT_DIR / f"open_positions_{tag}.json"
        if not path.exists():
            legacy = BOT_DIR / "open_positions.json"
            path = legacy if legacy.exists() else path
        error = ""
        mt5_ok = True
        if path.exists():
            try:
                rows, updated, mt5_ok, error = _snapshot_payload(path, tag)
                _OPEN_LAST_GOOD[tag] = {"positions": rows, "updated": updated}
            except Exception as exc:
                cached = _OPEN_LAST_GOOD.get(tag, {"positions": [], "updated": 0.0})
                rows, updated = cached["positions"], float(cached["updated"])
                mt5_ok = False
                error = f"snapshot read failed: {exc}"
        else:
            cached = _OPEN_LAST_GOOD.get(tag, {"positions": [], "updated": 0.0})
            rows, updated = cached["positions"], float(cached["updated"])
            mt5_ok = False
            error = "snapshot not found"

        age = max(0.0, now - updated) if updated else None
        stale = (age is None) or age > OPEN_STALE_SECONDS or not mt5_ok
        for item in rows:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            row["bot"] = str(row.get("bot") or tag)
            key = (row["bot"], str(row.get("ticket") or ""))
            if key in seen:
                continue
            seen.add(key)
            row["snapshot_stale"] = stale
            row["snapshot_age"] = round(age, 1) if age is not None else None
            positions.append(row)
        statuses.append(
            {
                "tag": tag,
                "state": "STALE" if stale else "FRESH",
                "age": round(age, 1) if age is not None else None,
                "count": len(rows),
                "mt5_ok": mt5_ok,
                "error": error,
            }
        )
    positions.sort(
        key=lambda row: (
            int(row.get("open_time_epoch") or 0),
            str(row.get("bot") or ""),
            str(row.get("ticket") or ""),
        ),
        reverse=True,
    )
    return positions, statuses


def _build_all_data(day: str) -> dict[str, Any]:
    bots = [parse_log(bot["tag"], bot["log"], day) for bot in BOTS]
    closed = [dict(trade, bot=bot["tag"]) for bot in bots for trade in bot["trades"]]
    closed.sort(
        key=lambda row: (row.get("closed_at", ""), row.get("bot", ""), row.get("ticket", "")),
        reverse=True,
    )
    open_positions, snapshot_status = get_open_positions()
    return {
        "version": VERSION,
        "updated": datetime.now().strftime("%H:%M:%S"),
        "updated_epoch": time.time(),
        "date": day,
        "bots": bots,
        "closed_trades": closed,
        "open_pos": open_positions,
        "snapshot_status": snapshot_status,
        "total": len(closed),
        "wins": sum(bot["wins"] for bot in bots),
        "losses": sum(bot["losses"] for bot in bots),
        "be": sum(bot["be"] for bot in bots),
        "unknown": sum(bot["unknown"] for bot in bots),
        "net": round(sum(bot["net"] for bot in bots), 2),
        "gross": round(sum(bot["gross"] for bot in bots), 2),
        "total_loss": round(sum(bot["loss"] for bot in bots), 2),
    }


def get_all_data() -> dict[str, Any]:
    day = _today()
    now = time.monotonic()
    with _DATA_LOCK:
        cached = _DATA_CACHE.get("data")
        if (
            cached is not None
            and _DATA_CACHE.get("day") == day
            and now - float(_DATA_CACHE.get("at", 0.0)) < DATA_CACHE_SECONDS
        ):
            return cached
        if _DATA_CACHE.get("day") != day:
            _LOG_STATES.clear()
        data = _build_all_data(day)
        _DATA_CACHE.update({"day": day, "at": now, "data": data})
        return data


def clear_runtime_caches() -> None:
    """Test/support hook; the live server normally rolls over automatically."""
    with _DATA_LOCK:
        _DATA_CACHE.update({"day": "", "at": 0.0, "data": None})
        _LOG_STATES.clear()
        _OPEN_LAST_GOOD.clear()


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        return


class Handler(BaseHTTPRequestHandler):
    server_version = "MYBOT-Dashboard/85.15"

    def log_message(self, *args):
        return

    def _is_loopback(self) -> bool:
        return self.client_address[0] in {"127.0.0.1", "::1"}

    def _auth_ok(self) -> bool:
        # Bare http://localhost:8051 must always work on the server itself.
        if self._is_loopback() or not TOKEN:
            return True
        query = parse_qs(urlparse(self.path).query)
        supplied = query.get("key", [""])[0]
        if supplied and hmac.compare_digest(supplied, TOKEN):
            self._set_auth_cookie = True
            return True
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "dashkey" and hmac.compare_digest(value, TOKEN):
                return True
        return False

    def _headers(self, content_type: str, length: int | None = None) -> None:
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if length is not None:
            self.send_header("Content-Length", str(length))
        if TOKEN and getattr(self, "_set_auth_cookie", False):
            self.send_header(
                "Set-Cookie",
                f"dashkey={TOKEN}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax",
            )

    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self._headers(content_type, len(body))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            if not self._auth_ok():
                body = "⛔ 403 — افتح رابط السيرفر بالمفتاح ?key=XXXX".encode("utf-8")
                self._send_bytes(403, body, "text/plain; charset=utf-8")
                return
            self._handle_get()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            return
        except Exception as exc:
            print(f"⚠️ Dashboard request failed: {type(exc).__name__}: {exc}")
            try:
                body = json.dumps(
                    {"ok": False, "error": type(exc).__name__}, ensure_ascii=False
                ).encode("utf-8")
                self._send_bytes(500, body, "application/json; charset=utf-8")
            except Exception:
                return

    def _handle_get(self):
        clean_path = urlparse(self.path).path
        if clean_path == "/api/data":
            body = json.dumps(get_all_data(), ensure_ascii=False).encode("utf-8")
            self._send_bytes(200, body, "application/json; charset=utf-8")
            return
        if clean_path == "/api/health":
            body = json.dumps(
                {"ok": True, "version": VERSION, "date": _today()},
                ensure_ascii=False,
            ).encode("utf-8")
            self._send_bytes(200, body, "application/json; charset=utf-8")
            return
        if clean_path in {"/", "/index.html"}:
            path = BOT_DIR / "dashboard.html"
            if path.exists():
                self._send_bytes(200, path.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send_bytes(404, b"dashboard.html not found", "text/plain")
            return
        static = {
            "/manifest.json": ("manifest.json", "application/manifest+json"),
            "/sw.js": ("sw.js", "application/javascript; charset=utf-8"),
            "/icon.svg": ("icon.svg", "image/svg+xml"),
        }
        if clean_path in static:
            filename, content_type = static[clean_path]
            path = BOT_DIR / filename
            if path.exists():
                self._send_bytes(200, path.read_bytes(), content_type)
            else:
                self._send_bytes(404, b"not found", "text/plain")
            return
        self._send_bytes(404, b"not found", "text/plain")


def _display_host() -> str:
    if PUBLIC_HOST:
        return PUBLIC_HOST
    try:
        import socket

        return socket.gethostbyname(socket.gethostname())
    except Exception:
        return "YOUR_SERVER_IP"


if __name__ == "__main__":
    print("✅ Dashboard FINAL175 V85.17")
    print(f"   🔌 Binding: {HOST}:{PORT}")
    print(f"   💻 Local  : http://localhost:{PORT}  (بدون مفتاح من نفس السيرفر)")
    print(f"   💻 IPv4   : http://127.0.0.1:{PORT}")
    if HOST not in {"127.0.0.1", "localhost"}:
        remote = f"http://{_display_host()}:{PORT}"
        if TOKEN:
            remote += f"/?key={TOKEN}"
            print(f"   📱 Remote : {remote}")
            print("   🔐 الوصول الخارجي محمي بالمفتاح؛ localhost مسموح محليًا")
        else:
            print(f"   📱 Remote : {remote}")
            print("   🚨 تحذير: الوصول الخارجي مفتوح من غير مفتاح")
    else:
        print("   ⛔ Remote access disabled — set DASHBOARD_HOST=0.0.0.0")
    print(f"📅 Today: {_today()} (auto-rollover enabled)")
    print(f"📡 Bots: {[bot['tag'] for bot in BOTS]}")
    print(f"⚡ Refresh pipeline: browser=3s server-cache={DATA_CACHE_SECONDS:.1f}s")
    server = DashboardServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n🛑 Dashboard stopped")
    finally:
        server.server_close()
