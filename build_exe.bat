@echo off
REM Builds JobScanner.exe (one double-clickable file, no Python needed to run it).
REM Run this once on your PC. The result lands in the "dist" folder.
REM Keep JobScanner.exe in its own folder: it saves jobs.db, your resume and tailored
REM files next to itself. Your API keys are still read from Windows environment variables.
cd /d "%~dp0"
py -m pip install --upgrade pyinstaller
py -m pip install -r requirements.txt
py -m PyInstaller --onefile --noconsole --name JobScanner ^
  --hidden-import anthropic --collect-submodules anthropic ^
  --hidden-import email_alerts --hidden-import notify --hidden-import check_boards ^
  dashboard.py
echo.
echo Done. Your program is dist\JobScanner.exe
pause
