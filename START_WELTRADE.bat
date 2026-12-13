@echo off
setlocal
cd /d "%~dp0"
title MYBOT - WELTRADE
python bot_weltrade.py
if errorlevel 1 (
  echo.
  echo WELTRADE bot stopped with an error.
  pause
)
endlocal
