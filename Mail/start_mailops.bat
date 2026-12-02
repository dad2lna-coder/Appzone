@echo off
setlocal
set "EMBED_PYTHON=%~dp0..\python-3.14.10-embed-amd64\python.exe"
cd /d "%~dp0"

if exist "%EMBED_PYTHON%" (
    "%EMBED_PYTHON%" run_mailops.py
    goto :done
)

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 run_mailops.py
    goto :done
)

where python >nul 2>nul
if %errorlevel%==0 (
    python run_mailops.py
    goto :done
)

echo Error: No Python interpreter found (checked embeddable Python, py -3, and python).
pause
exit /b 1

:done
pause
