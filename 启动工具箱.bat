@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "TOOLBOX_PY=%~dp0runtime\python\python.exe"
set "TOOLBOX_PYW=%~dp0runtime\python\pythonw.exe"
if not exist "%TOOLBOX_PYW%" (
  set "TOOLBOX_PY=%~dp0.venv\Scripts\python.exe"
  set "TOOLBOX_PYW=%~dp0.venv\Scripts\pythonw.exe"
)
if not exist "%TOOLBOX_PY%" goto missing
if not exist "%TOOLBOX_PYW%" goto missing
"%TOOLBOX_PY%" -B -E -s -m toolbox.core.env_check
if errorlevel 1 (
  echo 环境自检未通过。请按上方中文提示处理，或双击「环境自检.bat」截图给维护者。
  pause
  exit /b 1
)
start "" "%TOOLBOX_PYW%" -B -E -s -m toolbox.gui
exit /b 0
:missing
echo 缺少完整 Python 运行环境。请重新解压绿色包，确保 runtime\python 完整。
echo 开发环境请使用 Python 3.11 创建 .venv 并安装根 requirements.txt。
pause
exit /b 1
