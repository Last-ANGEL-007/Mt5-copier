@echo off
chcp 65001 >nul
cd /d "%~dp0"

:: Redis مش مطلوب في النسخة local-only
start "Watchdog"    cmd /k "python -u watchdog.py"
timeout /t 3 /nobreak >nul
start "Supervisor"  cmd /k "python -u mt5_supervisor.py"
start "Dashboard"   cmd /k "cd /d %~dp0 && python -u mt5_dashboard.py"
