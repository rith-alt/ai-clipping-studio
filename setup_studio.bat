@echo off
rem First-time setup: makes the Python environment (.venv) in this folder and installs the packages
rem listed in studio\requirements.txt from the official Python package index (pypi.org).
rem Nothing is installed into Windows itself. Run it once, then use start_studio.bat.
cd /d "%~dp0"
where python >nul 2>nul || (echo Python was not found. Install Python 3.13 from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^) and run this again. & pause & exit /b 1)
if not exist ".venv\Scripts\python.exe" python -m venv .venv || (echo Could not make .venv & pause & exit /b 1)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt || (echo Package install failed. Check the internet and try again. & pause & exit /b 1)
echo.
echo Setup done. Now double-click start_studio.bat. The console window lists any missing tools.
pause
