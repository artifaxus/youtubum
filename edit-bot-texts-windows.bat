@echo off
rem YouTubum: open the file with the Telegram bot texts in Notepad. Double-click this file.
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" (
  echo YouTubum is not installed yet: run install-windows.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m youtubum.cli texts
pause
