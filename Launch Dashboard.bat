@echo off
title Sidekick Dashboard
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel% equ 0 (
  start "" pythonw "skills\sidekick\dashboard.py"
  exit /b 0
)
where python >nul 2>nul
if %errorlevel% neq 0 (
  echo Python 3.9+ was not found in PATH. Please install Python from https://www.python.org/downloads/
  pause
  exit /b 1
)
start "" /min python "skills\sidekick\dashboard.py"
exit /b 0
