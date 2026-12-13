@echo off
setlocal
cd /d "%~dp0"
title MYBOT - SUPREMEFX
python bot_supremefx.py
if errorlevel 1 (
  echo.
  echo SUPREMEFX bot stopped with an error.
  pause
)
endlocal
