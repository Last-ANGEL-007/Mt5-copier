# Mt5-copier — Telegram to MetaTrader 5 signal copier

A Python bot that listens to Telegram signal channels you configure and
copies gold (XAUUSD) trade signals to MetaTrader 5, with risk guards,
channel performance tracking, a watchdog/supervisor, and a local dashboard.

This is a sanitized public copy: it contains no credentials, no Telegram
account or channel data, and no broker account details. You supply all of
those locally through `.env` and the `CHANNELS` map in each `bot_*.py`.

## Included

- Shared trading and parsing engine (`core_bot.py`)
- Seven broker launchers (`bot_exness.py`, `bot_valetax.py`, ...)
- Telegram ingestion and session setup helpers
- MT5 supervision, watchdog, health metrics, and dashboard
- Redis and Grafana configuration
- Regression and core test suites
- Windows and Linux start/stop scripts

## Setup

1. Install dependencies (MetaTrader 5 and Tesseract OCR must also be
   installed on the Windows host):

   ```powershell
   py -m pip install -r requirements.txt
   ```

2. Copy `.env.template` to `.env` and fill in your own values:
   Telegram API credentials, your phone number, and for each broker you
   use its MT5 login, password, and server name
   (for example `EXNESS_LOGIN`, `EXNESS_PASSWORD`, `EXNESS_SERVER`).

3. Add your own Telegram channels to the `CHANNELS` map in the relevant
   `bot_*.py` file, mapping each channel ID to a display name:

   ```python
   CHANNELS = {
       -1001234567890: "Example Channel",
   }
   ```

   Optional per-channel settings (edit-polling, split-signal channels,
   VIP/no-cooldown lists, per-channel risk overrides, ...) are empty by
   default; add channel IDs to them as needed.

4. Create a Telegram session once:

   ```powershell
   python setup_one_telegram_login.py
   ```

5. Start everything:

   ```powershell
   .\START.bat
   ```

See `START_HERE.md` and `DEPLOY_README.md` for more detail.

## Security

Never commit `.env`, Telegram session files (`*.session`), MT5
credentials, logs, databases, or runtime state. The repository
`.gitignore` excludes these files. Keep the dashboard bound to
`127.0.0.1` unless you set a `DASHBOARD_TOKEN`.

## Validation

Run the current V85 regression suite from the project root:

```powershell
python V85_REGRESSION_TEST.py
python V85_8_REGRESSION_TEST.py
```

Older test files are retained as historical regression references.

## Disclaimer

Trading involves substantial risk of loss. This software is provided
as-is, without warranty. Test on a demo account first and review the
risk settings before using it with real money.
