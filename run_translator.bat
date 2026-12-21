@echo off
title TRPG-Trans-Local Launcher

cd /d "%~dp0"
set "VENV_PYTHON=.venv\Scripts\python.exe"
if exist ".venv-layout\Scripts\python.exe" set "VENV_PYTHON=.venv-layout\Scripts\python.exe"

echo [INFO] Starting TRPG-Trans-Local GUI...
echo [INFO] Using: %VENV_PYTHON%
echo --------------------------------------------------

if not exist "%VENV_PYTHON%" goto error_venv

:: Run the application as a module (Correct way for package imports)
"%VENV_PYTHON%" -m src.gui
if %errorlevel% neq 0 goto error_app

echo --------------------------------------------------
echo [INFO] Application finished successfully.
exit /b 0

:error_venv
echo [ERROR] Virtual environment (.venv) not found!
exit /b 1

:error_app
echo.
echo --------------------------------------------------
echo [ERROR] Application crashed with Exit Code: %errorlevel%
exit /b %errorlevel%
