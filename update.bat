@echo off
rem Checks for a new version of the studio and asks before applying it. Your data folder is never touched:
rem the database is backed up first, the new version is tested on a copy, and a failed update is rolled back.
cd /d "%~dp0"
".venv\Scripts\python.exe" studio\updater.py apply
pause
