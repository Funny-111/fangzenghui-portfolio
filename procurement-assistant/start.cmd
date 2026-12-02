@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Python environment is missing. See README.md.
  pause
  exit /b 1
)
echo Open http://127.0.0.1:8016 after the server starts.
echo Demo accounts: lin / wang / zhou. Password: demo1234.
echo Press Ctrl+C to stop.
".venv\Scripts\python.exe" -m uvicorn app:app --host 127.0.0.1 --port 8016
pause
