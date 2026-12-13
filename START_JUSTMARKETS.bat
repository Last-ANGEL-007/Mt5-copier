@echo off
setlocal
cd /d "%~dp0"
title MYBOT - JUSTMARKETS
python bot_justmarkets.py
if errorlevel 1 (
  echo.
  echo JUSTMARKETS bot stopped with an error.
  pause
)
endlocal
