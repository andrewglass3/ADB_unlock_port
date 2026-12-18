@echo off
cd /d "%~dp0"
mode con: cols=120 lines=42 >nul 2>&1

echo ===================================================
echo   Starting Geely ADB Unlock Master...
echo ===================================================
echo.

title Geely ADB Unlock Master

if exist "core\geely_unlock.exe" (
    start "Geely ADB Unlock Master" "core\geely_unlock.exe"
    exit /b 0
)

where python >nul 2>&1
if not errorlevel 1 (
    start "Geely ADB Unlock Master" python "core\main.py"
    exit /b 0
)

where py >nul 2>&1
if not errorlevel 1 (
    start "Geely ADB Unlock Master" py "core\main.py"
    exit /b 0
)

echo ERROR: Neither core\geely_unlock.exe nor Python was found.
pause
exit /b 1
