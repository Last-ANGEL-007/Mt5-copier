@echo off
setlocal
cd /d "%~dp0"
title MYBOT - VANTAGE
python bot_vantage.py
if errorlevel 1 (
  echo.
  echo VANTAGE bot stopped with an error.
  pause
)
endlocal
