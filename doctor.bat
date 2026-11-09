@echo off
rem 5S Vision - find why run.bat does not start
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run run.bat once first so it can install the packages.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 tools\doctor.py
pause
