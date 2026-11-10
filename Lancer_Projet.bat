@echo off
chcp 65001 >nul
cd /d "%~dp0"
title WinDrop

if exist "%~dp0venv\Scripts\python.exe" (
    set "WINDROP_PYTHON=%~dp0venv\Scripts\python.exe"
    goto LAUNCH
)
python --version >nul 2>&1
if errorlevel 1 (
    echo Python 3.11 ou plus recent est necessaire pour ouvrir WinDrop.
    echo Installez Python depuis https://www.python.org/downloads/
    pause
    exit /b 1
)
set "WINDROP_PYTHON=python"

:LAUNCH
"%WINDROP_PYTHON%" "%~dp0launch.py"
if errorlevel 1 (
    echo.
    echo WinDrop n'a pas pu demarrer. Consultez le message ci-dessus.
    pause
    exit /b 1
)
exit /b 0
