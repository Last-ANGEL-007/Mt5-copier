@echo off
chcp 65001 >nul
title MYBOT Stop
cls

echo Stopping MYBOT...

taskkill /F /FI "WINDOWTITLE eq MYBOT Watchdog*"   >nul 2>&1
taskkill /F /FI "WINDOWTITLE eq MYBOT Supervisor*" >nul 2>&1
taskkill /F /FI "WINDOWTITLE eq MYBOT Dashboard*"  >nul 2>&1

echo Done.
pause
