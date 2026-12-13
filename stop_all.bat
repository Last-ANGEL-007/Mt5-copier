@echo off
echo  Stopping all MYBOT bots...
taskkill /F /FI "WINDOWTITLE eq watchdog*" /T >nul 2>&1
taskkill /F /FI "CommandLine eq *bot_exness*" /T >nul 2>&1
taskkill /F /FI "CommandLine eq *bot_valetax*" /T >nul 2>&1
taskkill /F /FI "CommandLine eq *bot_vantage*" /T >nul 2>&1
taskkill /F /FI "CommandLine eq *bot_xlence*" /T >nul 2>&1
taskkill /F /FI "CommandLine eq *bot_supremefx*" /T >nul 2>&1
taskkill /F /FI "CommandLine eq *bot_weltrade*" /T >nul 2>&1
taskkill /F /FI "CommandLine eq *bot_justmarkets*" /T >nul 2>&1

:: الطريقة الأمنة — اقفل كل Python شغال من مجلد MYBOT
wmic process where "name='python.exe' and CommandLine like '%%MYBOT%%'" delete >nul 2>&1

echo  Done.
timeout /t 2 >nul
