@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "TOOLBOX_PY=%~dp0runtime\python\python.exe"
if not exist "%TOOLBOX_PY%" set "TOOLBOX_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%TOOLBOX_PY%" (
  echo 缺少 Python 运行环境，请重新解压完整绿色包，或由维护者准备 .venv。
  pause
  exit /b 1
)
"%TOOLBOX_PY%" -B -E -s -m toolbox.core.env_check
set "TOOLBOX_EXIT=%ERRORLEVEL%"
pause
exit /b %TOOLBOX_EXIT%
