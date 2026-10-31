@echo off
REM =============================================================================
REM  OpenPath - 1-click launcher for Windows
REM  Double-click, or run:  start_openpath.bat --port 8000 --workspace "D:\Projects\AI_Workspace"
REM =============================================================================
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
title OpenPath - Local DevOps Runner ^& AI Workspace Gateway

REM 1. Find Python 3.9+ ---------------------------------------------------------
set "PY="
where py >nul 2>nul && (py -3 -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>nul && set "PY=py -3")
if not defined PY (
  where python >nul 2>nul && (python -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>nul && set "PY=python")
)
if not defined PY (
  echo [OpenPath] Python 3.9+ was not found.
  echo            Install it from https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^)
  echo            or run:  winget install Python.Python.3.12
  pause
  exit /b 1
)
for /f "delims=" %%v in ('%PY% --version 2^>^&1') do echo [OpenPath] Using %%v

REM 2. Virtual environment + dependencies --------------------------------------
if not exist ".venv\Scripts\python.exe" (
  echo [OpenPath] Creating virtual environment in .venv ...
  %PY% -m venv .venv
  if errorlevel 1 ( echo [OpenPath] Could not create the virtual environment. & pause & exit /b 1 )
)
set "VPY=.venv\Scripts\python.exe"
"%VPY%" -c "import fastapi, uvicorn, psutil, pydantic" >nul 2>nul
if errorlevel 1 (
  echo [OpenPath] Installing Python dependencies ^(fastapi, uvicorn, psutil, pydantic^) ...
  "%VPY%" -m pip install -q --upgrade pip >nul 2>nul
  "%VPY%" -m pip install -q -r requirements.txt
  if errorlevel 1 ( echo [OpenPath] pip install failed - check your internet connection. & pause & exit /b 1 )
)
echo [OpenPath] Python dependencies OK

REM 3. Tunnel binaries and git (optional) --------------------------------------
where cloudflared >nul 2>nul
if errorlevel 1 (
  if exist "%ProgramFiles%\cloudflared\cloudflared.exe" ( echo [OpenPath] cloudflared found ^(Program Files^) ) else if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\cloudflared.exe" ( echo [OpenPath] cloudflared found ^(WinGet^) ) else (
    echo [OpenPath] cloudflared not found - install:  winget install --id Cloudflare.cloudflared
    echo            ^(or click "Run installer" in the Tunnel popup^)
  )
) else ( echo [OpenPath] cloudflared found )
where ngrok >nul 2>nul
if errorlevel 1 (
  if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\ngrok.exe" ( echo [OpenPath] ngrok found ^(WinGet^) ) else (
    echo [OpenPath] ngrok not found ^(optional fallback^) - install:  winget install --id Ngrok.Ngrok
  )
) else ( echo [OpenPath] ngrok found )
where git >nul 2>nul
if errorlevel 1 ( echo [OpenPath] git not found - needed for the Git Time Machine: winget install --id Git.Git ) else ( echo [OpenPath] git found )

REM 4. Launch -------------------------------------------------------------------
echo.
echo [OpenPath] Starting...  the dashboard opens in your browser   ^(Ctrl+C to stop^)
echo.
"%VPY%" server.py --open %*
if errorlevel 1 pause
endlocal
