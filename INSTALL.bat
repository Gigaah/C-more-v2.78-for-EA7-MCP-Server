@echo off
title C-more Programming Software Ver 2.78 SP2 MCP Server - Installer V6.0
setlocal EnableExtensions

set "CMORE_INSTALL_ROOT=%~dp0"
if "%CMORE_INSTALL_ROOT:~-1%"=="\" set "CMORE_INSTALL_ROOT=%CMORE_INSTALL_ROOT:~0,-1%"
set "CMORE_PS_SCRIPT=%CMORE_INSTALL_ROOT%\scripts\SmartInstaller.ps1"

if not exist "%CMORE_PS_SCRIPT%" (
    echo.
    echo [ERROR] Could not locate scripts\SmartInstaller.ps1 next to INSTALL.bat.
    echo         Make sure you extracted the entire package before running INSTALL.bat.
    echo.
    pause
    exit /b 1
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "try { Unblock-File -Path $env:CMORE_PS_SCRIPT -ErrorAction SilentlyContinue } catch {}; & $env:CMORE_PS_SCRIPT -SourceRoot $env:CMORE_INSTALL_ROOT; exit $LASTEXITCODE"
set "CMORE_EXIT=%ERRORLEVEL%"

echo.
if "%CMORE_EXIT%"=="0" (
    echo Installer finished successfully. Press any key to close this window...
) else (
    echo Installer exited with code %CMORE_EXIT%. Review messages above, then press any key to close...
)
pause >nul
exit /b %CMORE_EXIT%
