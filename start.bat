@echo off
title HubSpot Dashboard Server
cd /d "%~dp0"

echo ============================================
echo  HubSpot Dashboard Server
echo  http://localhost:8000
echo ============================================
echo.
echo  Sync Schedule:
echo    Deals     : every 10 min
echo    Contacts  : every 1 hour
echo    Companies : every 1 hour
echo    Meetings  : every 1 hour
echo    Calls     : every 1 hour
echo.
echo  Press Ctrl+C to stop
echo ============================================

set PYTHONPATH=%~dp0backend
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000

pause
