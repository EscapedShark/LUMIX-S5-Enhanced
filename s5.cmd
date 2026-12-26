@echo off
rem S5 Enhanced on Windows. Run .\s5 with no arguments to list the commands.
setlocal
set PYTHONUTF8=1
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Not set up yet. In this folder run:
  echo   py -3.14 -m venv .venv
  echo   .venv\Scripts\pip install -r requirements.txt
  exit /b 1
)
".venv\Scripts\python.exe" -m tools.cli %*
