@echo off
REM Double-click to start the dashboard. It opens in your browser.
REM Close this window to stop it.
cd /d "%~dp0"
py dashboard.py
pause
