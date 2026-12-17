@echo off
:: Enable local environment changes and delayed expansion
setlocal enabledelayedexpansion
title Voice Agent Service Controller

:: Ensure we are in the script's directory, then navigate to the project root
cd /d "%~dp0"
cd sarvam\realtime-voice\prd-pipecat

echo =======================================================================
echo              VOICE AGENT SERVICE CONTROLLER (PRD PIPECAT)
echo =======================================================================
echo.

:: 1. Load and parse .env file
set PORT=3002
if not exist .env (
    echo [INFO] .env file not found. Copying from .env.example...
    copy .env.example .env >nul
    if errorlevel 1 (
        echo [ERROR] Failed to copy .env.example to .env
        pause
        exit /b 1
    )
    echo [SUCCESS] Created default .env file from .env.example.
    echo [IMPORTANT] Please edit the .env file to configure your credentials/API keys.
    echo.
)

:: Read PORT from .env
for /f "usebackq tokens=1,2 delims==" %%i in (".env") do (
    set "key=%%i"
    set "val=%%j"
    :: Strip whitespace from key
    set "key=!key: =!"
    if "!key!"=="PORT" (
        :: Strip whitespace from val
        set "PORT=!val: =!"
    )
)

echo [INFO] Targeting port: %PORT%
echo.

:: 2. Port Check & Cleanup (Kill process if port is in use)
echo [STATUS] Checking if port %PORT% is currently occupied...
set "PORT_BUSY=0"
for /f "tokens=5" %%a in ('netstat -aon ^| findstr /r /c:"LISTENING" ^| findstr /r /c:":%PORT% "') do (
    set "PID=%%a"
    set "PORT_BUSY=1"
    echo [WARNING] Port %PORT% is in use by PID !PID!.
    echo [ACTION] Terminating process !PID! to free up the port...
    taskkill /F /PID !PID! >nul 2>&1
    if !errorlevel! equ 0 (
        echo [SUCCESS] Terminated PID !PID!. Port %PORT% is now free.
    ) else (
        echo [ERROR] Failed to kill PID !PID!. You may need to run this BAT file as Administrator if permissions are missing.
    )
)

if "%PORT_BUSY%"=="0" (
    echo [INFO] Port %PORT% is free and ready.
)
echo.

:: 2.5 LiveKit Worker Port Cleanup (Kill process if port 3003 is in use)
set "WORKER_PORT=3003"
for /f "tokens=5" %%a in ('netstat -aon ^| findstr /r /c:"LISTENING" ^| findstr /r /c:":!WORKER_PORT! "') do (
    set "PID=%%a"
    echo [WARNING] LiveKit Worker Port !WORKER_PORT! is in use by PID !PID!.
    echo [ACTION] Terminating process !PID! to free up the LiveKit worker port...
    taskkill /F /PID !PID! >nul 2>&1
)


:: 3. Python Virtual Environment Resolution
echo [STATUS] Resolving Python virtual environment...
set "VENV_DIR="

:: Check common virtual environment directory names
if exist ".venv\Scripts\activate.bat" (
    set "VENV_DIR=.venv"
) else if exist "venv\Scripts\activate.bat" (
    set "VENV_DIR=venv"
)

if not "%VENV_DIR%"=="" (
    echo [INFO] Found virtual environment: %VENV_DIR%
    echo [ACTION] Activating virtual environment...
    call "%VENV_DIR%\Scripts\activate.bat"
) else (
    echo [WARNING] No virtual environment .venv or venv detected.
    echo [ACTION] Creating a new Python virtual environment .venv...

    :: Attempt creation using different python commands
    py -3.12 -m venv .venv >nul 2>&1
    if !errorlevel! neq 0 (
        py -3 -m venv .venv >nul 2>&1
        if !errorlevel! neq 0 (
            python -m venv .venv >nul 2>&1
        )
    )

    if exist ".venv\Scripts\activate.bat" (
        set "VENV_DIR=.venv"
        echo [SUCCESS] Virtual environment created successfully at .venv.
        echo [ACTION] Activating new environment and installing dependencies...
        call .venv\Scripts\activate.bat
        pip install --upgrade pip setuptools wheel
        pip install -r requirements.txt
    ) else (
        echo [ERROR] Python not found or failed to create venv.
        echo Please ensure Python 3.12+ is installed and added to your system PATH.
        pause
        exit /b 1
    )
)
echo.

:: 4. Start the Agent Service
echo [STATUS] Starting Voice Agent (Uvicorn server) on port %PORT%...
echo [INFO] Press Ctrl+C to stop the server at any time.
echo -----------------------------------------------------------------------
uvicorn main:app --host 0.0.0.0 --port %PORT%

if !errorlevel! neq 0 (
    echo.
    echo [ERROR] The service exited with error code !errorlevel!.
    echo [TIP] Double-check your .env file credentials and requirements.txt installation.
    pause
)

endlocal