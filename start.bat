@echo off
REM Double-click to start Job Scanner. It opens in your browser with no black window.
REM To stop it, end "pythonw" in Task Manager (or use start_debug.bat to see a window).
cd /d "%~dp0"
start "" pyw dashboard.py
