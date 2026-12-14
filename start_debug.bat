@echo off
REM Same as start.bat but keeps a window open so you can read any errors.
cd /d "%~dp0"
py dashboard.py
pause
