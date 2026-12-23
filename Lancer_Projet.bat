@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem WinDrop tourne en arriere-plan (icone pres de l'horloge) : cette fenetre se ferme seule.
if exist "%~dp0venv\Scripts\pythonw.exe" (
    start "" "%~dp0venv\Scripts\pythonw.exe" "%~dp0launch.py" %*
    exit /b 0
)
where pythonw >nul 2>&1
if errorlevel 1 (
    echo Python 3.11 ou plus recent est necessaire pour ouvrir WinDrop.
    echo Installez Python depuis https://www.python.org/downloads/
    pause
    exit /b 1
)
start "" pythonw "%~dp0launch.py" %*
exit /b 0
