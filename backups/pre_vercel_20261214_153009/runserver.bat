@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
  echo Python launcher not found. Install Python 3.12 or newer and try again.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating project virtual environment...
  py -3 -m venv .venv
  if errorlevel 1 goto failed
)

if not exist ".env" (
  echo Creating a local .env from the safe example...
  copy /y ".env.example" ".env" >nul
  if errorlevel 1 goto failed
)

echo Installing or updating project dependencies...
.venv\Scripts\python.exe -m pip install --upgrade pip
if errorlevel 1 goto failed
.venv\Scripts\python.exe -m pip install -r "requirements.txt"
if errorlevel 1 goto failed

echo Checking Django configuration...
.venv\Scripts\python.exe "SoftMart\manage.py" check
if errorlevel 1 goto failed

echo Applying database migrations...
.venv\Scripts\python.exe "SoftMart\manage.py" migrate
if errorlevel 1 goto failed

echo Starting SoftMart at http://127.0.0.1:8000/
.venv\Scripts\python.exe "SoftMart\manage.py" runserver 127.0.0.1:8000
goto done

:failed
echo Setup failed. Read the error above and verify Python and internet access.
pause
:done
endlocal
