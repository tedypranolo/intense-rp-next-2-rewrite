@echo off
setlocal

cd /d "%~dp0"

set "PYTHON_CMD="
set "VENV_DIR="

py -3.13 -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 13) else 1)" >nul 2>nul
if not errorlevel 1 (
    set "PYTHON_CMD=py -3.13"
    set "VENV_DIR=.venv313"
)

if not defined PYTHON_CMD (
    py -3.12 -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON_CMD=py -3.12"
        set "VENV_DIR=.venv312"
    )
)

if not defined PYTHON_CMD (
    echo Python 3.12 or 3.13 is required for this project.
    echo Python 3.14 is not compatible with the pinned PySide6 version in requirements.txt.
    goto :error
)

set "PYTHON_EXE=%VENV_DIR%\Scripts\python.exe"
set "PIP_EXE=%VENV_DIR%\Scripts\pip.exe"
set "REQ_STAMP=%VENV_DIR%\.requirements-installed"

if not exist "%PYTHON_EXE%" (
    echo Creating virtual environment with %PYTHON_CMD%...
    %PYTHON_CMD% -m venv "%VENV_DIR%"
    if errorlevel 1 goto :error
)

if not exist "%REQ_STAMP%" (
    echo Installing dependencies...
    "%PYTHON_EXE%" -m pip install --upgrade pip
    if errorlevel 1 goto :error
    "%PIP_EXE%" install --timeout 60 -r requirements.txt
    if errorlevel 1 goto :error
    echo installed>"%REQ_STAMP%"
)

echo Starting IntenseRP Next...
"%PYTHON_EXE%" main.py %*
if errorlevel 1 goto :error

goto :end

:error
echo.
echo Run failed. Check the error output above.
pause
exit /b 1

:end
endlocal
