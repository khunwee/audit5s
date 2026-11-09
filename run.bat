@echo off
rem 5S Vision - start on this PC (Windows). Double-click to run.
setlocal
cd /d "%~dp0"
set PORT=8780

if not exist ".venv\Scripts\python.exe" (
  echo [5S Vision] First run: creating Python environment...
  rem Prefer Python 3.12 or 3.13 (same as the server on Render). Newer versions are used only when these are missing.
  py -3.12 -m venv .venv 2>nul || py -3.13 -m venv .venv 2>nul || py -3 -m venv .venv 2>nul || python -m venv .venv
  if errorlevel 1 (
    echo Python 3.10+ is required. Install it from https://www.python.org/downloads/ and tick "Add to PATH".
    pause
    exit /b 1
  )
)
call ".venv\Scripts\activate.bat"

rem Install packages only on the first run, or when requirements.txt has changed after an update.
rem Later starts skip this step, so they are fast and work without internet.
fc /b requirements.txt ".venv\requirements.installed" >nul 2>&1
if errorlevel 1 (
  echo [5S Vision] Installing packages. This takes 1 to 3 minutes and needs internet...
  python -m pip install --quiet --disable-pip-version-check --no-cache-dir -r requirements.txt
  if errorlevel 1 (
    echo Package install failed. Check the internet connection and run this file again.
    pause
    exit /b 1
  )
  echo [5S Vision] Preparing the program files so later starts are fast. This can take 1 to 3 minutes...
  python -m compileall -q -j 0 ".venv\Lib\site-packages" app tools >nul 2>&1
  copy /y requirements.txt ".venv\requirements.installed" >nul
)

rem A DATABASE_URL left on this PC (for example from reset_admin) would make the local test use the real database.
if defined DATABASE_URL if not exist "use-env-db.txt" (
  echo [5S Vision] DATABASE_URL is set on this PC. Ignoring it, this PC uses its own test database in the data folder.
  echo   To use DATABASE_URL on purpose, create an empty file named use-env-db.txt in this folder.
  set DATABASE_URL=
)
rem Stop here if another program (often an earlier run.bat window) already uses the port.
netstat -ano | findstr /r /c:":%PORT% .*LISTENING" >nul
if not errorlevel 1 (
  echo.
  echo [5S Vision] Port %PORT% is already in use, usually by an earlier 5S Vision window that is still open.
  echo   Close the other black window or run stop.bat, then run this file again.
  echo   If 5S Vision is already running, just open http://localhost:%PORT%
  pause
  exit /b 1
)
echo.
echo [5S Vision] Starting. The system is ready when you see "[5S Vision] READY".
echo   On this PC:             http://localhost:%PORT%
echo   Phones on same Wi-Fi:   http://THIS-PC-IP:%PORT%   - run "ipconfig" to see the IP
echo   To stop: close this window or run stop.bat
echo   Loading the program. The first start after installing can take a few minutes, later starts take a few seconds.
echo.
rem Open the browser only after the server answers (the first start can take up to a minute while Windows scans new files).
start "" /min powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command "for($i=0;$i -lt 300;$i++){try{$r=[Net.WebRequest]::Create('http://127.0.0.1:%PORT%/healthz');$r.Proxy=$null;$r.Timeout=2000;$r.GetResponse().Close();Start-Process 'http://localhost:%PORT%';break}catch{Start-Sleep -Seconds 1}}"
python -X utf8 tools\serve.py
pause
