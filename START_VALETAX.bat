@echo off
setlocal
cd /d "%~dp0"
title MYBOT - VALETAX
python bot_valetax.py
if errorlevel 1 (
  echo.
  echo VALETAX bot stopped with an error.
  pause
)
endlocal
