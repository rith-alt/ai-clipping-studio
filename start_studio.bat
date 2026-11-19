@echo off
rem Starts AI Clipping Studio. Keep this window open while you use the app.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo The Python environment .venv is missing. Double-click setup_studio.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" studio\app.py %*
if errorlevel 1 pause
