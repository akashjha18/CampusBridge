@echo off
setlocal
cd /d "%~dp0"
if not exist ".team-venv\Scripts\python.exe" (
    py -3.12 -c "import sys" >nul 2>&1
    if errorlevel 1 (
        python -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" >nul 2>&1
        if errorlevel 1 (
            echo Install Python 3.12 and add it to PATH, then run this file again.
            goto :failure
        )
        python -m venv ".team-venv"
    ) else (
        py -3.12 -m venv ".team-venv"
    )
    if errorlevel 1 goto :failure
)
if not exist ".team-venv\dependencies-ready" (
    if exist "dependencies\*.whl" (
        ".team-venv\Scripts\python.exe" -m pip install --disable-pip-version-check --no-index --find-links dependencies -r requirements.txt
    ) else (
        ".team-venv\Scripts\python.exe" -m pip install -r requirements.txt
    )
    if errorlevel 1 goto :failure
    type nul > ".team-venv\dependencies-ready"
)
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File ".\scripts\Start-CampusBridge.ps1" -Portable -Python "%~dp0.team-venv\Scripts\python.exe" %*
if errorlevel 1 goto :failure
exit /b 0

:failure
echo CampusBridge could not start. See TEAM-SETUP.md and the error above.
pause
exit /b 1
