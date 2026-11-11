@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo Python environment is missing: .venv\Scripts\pythonw.exe
  echo Please ask the maintainer to prepare the environment first.
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m toolbox.gui
