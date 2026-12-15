@echo off
setlocal
cd /d "%~dp0"
REM Khuyen nghi giai nen vao C:\TVJOB de tranh loi Windows 206.
REM Dat virtualenv o duong dan ngan C:\TVJOB\venv, neu thu muc app qua dai.
set "VENV=%~dp0.venv"
if "%~dp0"=="C:\TVJOB\" set "VENV=C:\TVJOB\venv"
where py >nul 2>nul
if %errorlevel%==0 (set "PY=py -3") else (set "PY=python")
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo Khong tim thay Python. Cai Python 3.10+ va chon Add Python to PATH.
  pause
  exit /b 1
)
if not exist "%VENV%\Scripts\python.exe" (
  echo [1/3] Tao moi truong Python...
  %PY% -m venv "%VENV%"
  if errorlevel 1 goto error
)
echo [2/3] Cai thu vien...
"%VENV%\Scripts\python.exe" -m pip install --upgrade pip
"%VENV%\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto error
if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo Da tao file .env mau. Dien Supabase URL va KEY.
)
echo [3/3] Khoi dong Loc Job Tau...
"%VENV%\Scripts\python.exe" -m streamlit run app.py
if errorlevel 1 goto error
exit /b 0
:error
echo Loi cai dat/khoi dong. Hay giai nen vao C:\TVJOB va chay lai.
pause
exit /b 1
