@echo off
setlocal
cd /d "%~dp0"
title MYBOT - XLENCE
python bot_xlence.py
if errorlevel 1 (
  echo.
  echo XLENCE bot stopped with an error.
  pause
)
endlocal
