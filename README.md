# MT5 Copier

[العربية](START_HERE.md) · [Security](SECURITY.md) · [Maintenance](CONTRIBUTING.md) · [Changes](CHANGELOG.md)

MT5 Copier reads XAUUSD messages from configured Telegram channels, checks signals against local rules and submits eligible orders to MetaTrader 5. A local dashboard brings together closed trades, open positions and the freshness of broker snapshots.

**Start with the preview.** The broker launchers can place real orders. The preview runs separately with invented records and never starts a launcher.

## Explore without accounts

From the repository root with Python 3.12, run either command separately.

| Command | What to expect |
| --- | --- |
| `python tools/demo.py` | Open the printed local URL. Seven broker panels use synthetic records. Press Ctrl+C to stop. |
| `python tools/check.py` | Run the 12 V85 suites through V85.18, including the dashboard tests. A failure returns a nonzero exit code. |

For a static view, download [the standalone dashboard](docs/preview.html) and open it locally. All figures are illustrative. The offline suites cover selected code paths with fixtures and a loopback HTTP server. Broker execution, Telegram delivery and profitability remain unverified.

## How a signal moves through the system

```mermaid
flowchart TD
  T[Telegram updates] --> P[Message parsing and OCR]
  P --> G{Duplicate and risk checks}
  G -->|Rejected| S[Skip signal]
  G -->|Eligible| M[MT5 terminal]
  M --> L[Logs and position snapshots]
  L --> D[Local dashboard]
  W[Watchdog] -. monitors .-> B[Broker processes]
  B --> P
```

Each launcher supplies account settings and a channel map to [core_bot.py](core_bot.py). The shared engine processes messages and tracks orders. Repeated messages, delayed edits and reconnects can produce unexpected results. Check terminal history before retrying an order. A stale snapshot reflects the last available data.

## Configure one Windows demo terminal

Use a separate working copy for private settings. Install a compatible 64-bit Python, the broker's MetaTrader 5 terminal and Tesseract for image recognition. From PowerShell in a fresh checkout run

```powershell
py -3.12 -m venv .venv
.\\.venv\\Scripts\\Activate.ps1
python -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.template .env }
```

1. Enter your own Telegram API ID, hash and phone number in `.env`. Clear unused API placeholders. Keep `DASHBOARD_HOST=127.0.0.1`. Review [data handling](SECURITY.md) before enabling external parsers.
2. Choose Exness, JustMarkets, SupremeFX, Valetax, Vantage, Weltrade or Xlence. For example, set `EXNESS_LOGIN`, `EXNESS_PASSWORD` and `EXNESS_SERVER` for a demo account. Verify the terminal path, account, symbol, lot limits and risk settings before starting.
3. In the private copy of the chosen launcher, set `CHANNELS` to a mapping such as `{-1001234567890: "Example"}`. Local changes to these tracked files can accidentally expose channel IDs.
4. With all launchers stopped, run `python setup_one_telegram_login.py` once. Protect the master session and all copies.
5. For the Exness example run `python bot_exness.py` only after confirming the demo account. In a second activated shell run `python mt5_dashboard.py` and open http://127.0.0.1:8051. Verify positions directly in MT5 before stopping any process.

`START.bat` starts the multi-broker watchdog, supervisor and dashboard. Avoid running it alongside individual launchers. For optional Redis, metrics or FastAPI components see [requirements-optional.txt](requirements-optional.txt).

## Project status

MT5 Copier is distributed under the [MIT License](LICENSE). Third-party dependencies retain their own licenses. [Roadmap](ROADMAP.md) lists proposed work. Trading can cause losses even when risk checks pass.
