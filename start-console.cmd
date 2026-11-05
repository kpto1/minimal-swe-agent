@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Please create .venv first. See docs/quickstart.md.
  pause
  exit /b 2
)
".venv\Scripts\python.exe" -X utf8 -B -m agentpact serve
pause
