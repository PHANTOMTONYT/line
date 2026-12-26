@echo off
title Line launcher
rem Starts everything locally: LiveKit OSS server, backend (API + MCP tools), live voice agent, Line bar.
cd /d "%~dp0"

echo [1/5] LiveKit server (self-hosted, dev keys, this computer only)...
rem --dev means the key pair is the published default (devkey/secret), so anyone who can reach port 7880 can mint a
rem token, list the rooms and join a live call. Keep it on loopback like the backend. To use live voice from your phone
rem on the same Wi-Fi, start it yourself with a real key pair instead:
rem   livekit-server.exe --bind 0.0.0.0 --keys "line: <32+ random characters>"
rem and put the same LIVEKIT_API_KEY / LIVEKIT_API_SECRET in .env.
start "LiveKit" cmd /k "tools\livekit\livekit-server.exe --dev --bind 127.0.0.1"

echo [2/5] Line backend on http://localhost:8080 ...
rem one Line only: a second backend would fail on the port with the reason hidden in a log, so check first
netstat -ano | findstr /C:":8080 " | findstr /C:"LISTENING" >nul
if errorlevel 1 (
  start "Line backend" cmd /k "cd backend && .venv\Scripts\python -m app.main"
  timeout /t 6 /nobreak >nul
) else (
  echo     port 8080 is already in use: not starting a second backend. Open http://localhost:8080/app2/
)

if not exist web\dist\index.html (
  echo     building the web app once...
  pushd web && call npm install --no-audit --no-fund && call npm run build && popd
)

echo [4/5] Live voice agent...
start "Line voice" cmd /k "cd backend && .venv-voice\Scripts\python voice_agent.py dev"

echo [5/5] Line bar (desktop overlay)...
start "Line bar" cmd /c "desktop\.venv\Scripts\python desktop\the_line.py"

echo.
echo Line is starting. Open http://localhost:8080/app2/  |  Ctrl+Space anywhere to talk. Double-click the line to open the full app.
