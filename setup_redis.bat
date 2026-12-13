@echo off
echo ══════════════════════════════════════
echo   MYBOT Redis Setup - AOF + RDB
echo ══════════════════════════════════════

:: Create data directory
mkdir "C:\Redis\data" 2>nul

:: Copy config
copy /Y "%~dp0redis_mybot.conf" "C:\Redis\redis_mybot.conf"

:: Restart Redis with new config
echo Stopping Redis service...
net stop Redis 2>nul

echo Starting Redis with persistence config...
redis-server "C:\Redis\redis_mybot.conf" --service-install --service-name Redis 2>nul
net start Redis

echo.
echo Verifying persistence...
redis-cli config get appendonly
redis-cli config get save

echo.
echo ✅ Redis configured with AOF + RDB persistence
pause
