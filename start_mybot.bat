@echo off
chcp 65001 >nul
title MYBOT Launcher
cls

echo ============================================================
echo   MYBOT — Smart MT5 Signal Bot
echo ============================================================
echo.

cd /d "%~dp0"

:: ── Redis مش مطلوب في النسخة local-only (الـ workers معطّلين) ──

:: ── Watchdog ──────────────────────────────────────────────────
echo [1/3] Starting Bots (Watchdog)...
start "MYBOT Watchdog" cmd /k "cd /d %~dp0 && python watchdog.py"
timeout /t 3 /nobreak >nul

:: ── 3. Supervisor ─────────────────────────────────────────────
echo [2/3] Starting MT5 Supervisor...
start "MYBOT Supervisor" cmd /k "cd /d %~dp0 && python mt5_supervisor.py"
timeout /t 2 /nobreak >nul

:: ── 4. Dashboard (اختياري) ────────────────────────────────────
echo [3/3] Starting Dashboard (multi-bot)...
start "MYBOT Dashboard" cmd /k "cd /d %~dp0 && python mt5_dashboard.py"
echo       Dashboard: http://localhost:8051  (كل الـ 7 بوتات)

echo.
echo ============================================================
echo   All services started
echo   Logs: log_exness.txt, log_weltrade.txt ...
echo ============================================================
echo.
pause
