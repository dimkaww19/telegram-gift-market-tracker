@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python 3 is required. Install it, then run this file again.
    pause
    exit /b 1
)

if not exist ".env" (
    copy /y ".env.example" ".env" >nul
    echo Fill in API_ID, API_HASH and BOT_TOKEN in the opened file. OWNER_ID=auto uses your signed-in account.
    start "" notepad.exe ".env"
    pause
    exit /b 1
)

python -c "import telethon" >nul 2>nul
if errorlevel 1 (
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Dependency installation failed.
        pause
        exit /b 1
    )
)

python -c "from tracker import load_config; import sys; sys.exit(0 if load_config().site_url else 1)" >nul 2>nul
if errorlevel 1 (
    if not exist "tools\cloudflared.exe" (
        powershell -NoProfile -ExecutionPolicy Bypass -File "install_cloudflared.ps1"
        if errorlevel 1 (
            echo Could not install HTTPS tunnel. Chat menu will still work.
        )
    )
)

python tracker.py
set "TRACKER_EXIT=%errorlevel%"
echo.
if "%TRACKER_EXIT%"=="0" (
    echo Tracker stopped.
) else (
    echo The tracker could not start or stopped with an error. Read the message above.
)
pause
