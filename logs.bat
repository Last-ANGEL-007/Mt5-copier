@echo off
chcp 65001 >nul
title MYBOT Logs
cd /d "%~dp0"

:menu
cls
echo ============================================================
echo   MYBOT — View Logs
echo ============================================================
echo.
echo  1. Exness
echo  2. Valetax
echo  3. Vantage
echo  4. Xlence
echo  5. SupremeFX
echo  6. Weltrade
echo  7. JustMarkets
echo  8. Supervisor
echo  9. Exit
echo.
set /p choice=Choose (1-9):

if "%choice%"=="1" ( powershell Get-Content log_exness.txt -Tail 50 -Wait && goto menu )
if "%choice%"=="2" ( powershell Get-Content log_valetax.txt -Tail 50 -Wait && goto menu )
if "%choice%"=="3" ( powershell Get-Content log_vantage.txt -Tail 50 -Wait && goto menu )
if "%choice%"=="4" ( powershell Get-Content log_xlence.txt -Tail 50 -Wait && goto menu )
if "%choice%"=="5" ( powershell Get-Content log_supremefx.txt -Tail 50 -Wait && goto menu )
if "%choice%"=="6" ( powershell Get-Content log_weltrade.txt -Tail 50 -Wait && goto menu )
if "%choice%"=="7" ( powershell Get-Content log_justmarkets.txt -Tail 50 -Wait && goto menu )
if "%choice%"=="8" ( powershell Get-Content log_supervisor.txt -Tail 50 -Wait && goto menu )
if "%choice%"=="9" exit
goto menu
