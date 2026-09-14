@echo off
cd /d "%~dp0"
set "PY_EXE=%BOT_PYTHON_EXE%"
if "%PY_EXE%"=="" set "PY_EXE=python"
"%PY_EXE%" consolidate_open.py %*
pause
