@echo off
title LLM Worker Dashboard
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel% equ 0 (
  start "" pythonw "skills\llm-worker\dashboard.py"
  exit /b 0
)
where python >nul 2>nul
if %errorlevel% neq 0 (
  echo Python 3.9+ was not found in PATH. Please install Python from https://www.python.org/downloads/
  pause
  exit /b 1
)
start "" /min python "skills\llm-worker\dashboard.py"
exit /b 0
