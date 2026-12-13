@echo off

C:\Windows\System32\wsl.exe -d Ubuntu -u root -- sh -lc "service redis-server start"

for /L %%i in (1,1,20) do (
    C:\Windows\System32\wsl.exe -d Ubuntu -u root -- redis-cli ping | findstr /I "PONG" >nul
    if not errorlevel 1 exit /b 0
    timeout /t 2 /nobreak >nul
)

exit /b 1