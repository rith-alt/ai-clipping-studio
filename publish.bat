@echo off
rem Publishes the studio CODE to your private GitHub repository. Your data is never included:
rem every file is scanned for personal data first, and nothing is pushed if something is found.
cd /d "%~dp0"
set /p MSG="What changed (one line): "
".venv\Scripts\python.exe" studio\updater.py publish %MSG%
pause
