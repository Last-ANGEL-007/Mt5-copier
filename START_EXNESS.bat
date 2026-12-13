@echo off
setlocal
cd /d "%~dp0"
title MYBOT - EXNESS
python bot_exness.py
if errorlevel 1 (
  echo.
  echo EXNESS bot stopped with an error.
  pause
)
endlocal
