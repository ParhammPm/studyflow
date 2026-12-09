@echo off
REM StudyFlow - start the local server and open the app in the browser.
REM
REM 1.11.101 (9 Dec 2026): the WEB build runs on port 8766
REM (server.py --port 8766) so web + desktop can run at the same
REM time. The DESKTOP launcher passes no port and stays on 8765
REM with its OAuth redirect (127.0.0.1:8765/oauth/callback) - this
REM script is the web build only.
REM
REM P3 (5 Dec 2026, phase 3, APP-05): the old script opened the browser
REM BEFORE the server was up (cold start = connection-error page, the
REM user had to refresh) and a second run opened another dead tab while
REM a second server spent ~12 s failing to bind. Now: (1) if a healthy
REM StudyFlow server is already listening, just open the browser and
REM exit - no second server is started (single instance for the web
REM build); (2) otherwise start the server in its own window, poll
REM /api/health for up to 30 s, and open the browser only once it
REM answers; (3) if it never answers, say so clearly instead of
REM opening a dead tab. To stop the server, close the "StudyFlow
REM server" window.
REM
REM A server-side single-instance lockfile was NOT added: it would
REM need stale-lock handling (a crash leaves the lock behind) and
REM must not fight the desktop launcher's own mutex/port probe.
REM The health pre-check above is the single-instance behaviour for
REM the web build; see the phase-3 build log (APP-05).
cd /d "%~dp0"
python --version >nul 2>&1
if errorlevel 1 goto nopython
REM --- 1. Is a server already up? (PowerShell probe, 2 s timeout) ---
powershell -NoProfile -Command "try { $r = Invoke-RestMethod -Uri 'http://localhost:8766/api/health' -TimeoutSec 2; if ($r.ok -eq $true) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
if not errorlevel 1 (
  echo StudyFlow is already running - opening it in the browser.
  start "" "http://localhost:8766"
  exit /b 0
)
REM --- 2. Start the server in its own window ---
start "StudyFlow server" python -u server.py --port 8766
REM --- 3. Wait for /api/health (up to 30 s), then open the browser ---
for /l %%i in (1,1,30) do (
  powershell -NoProfile -Command "try { $r = Invoke-RestMethod -Uri 'http://localhost:8766/api/health' -TimeoutSec 2; if ($r.ok -eq $true) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
  if not errorlevel 1 (
    start "" "http://localhost:8766"
    echo StudyFlow is running at http://localhost:8766
    echo To stop it, close the "StudyFlow server" window.
    exit /b 0
  )
  timeout /t 1 /nobreak >nul
)
echo [ERROR] The StudyFlow server did not answer within 30 seconds.
echo It may have failed to start, or port 8766 is already in use by
echo another program. Check the "StudyFlow server" window for the
echo error, close it, and run start.bat again.
pause
exit /b 1
:nopython
echo Python is not installed. Please install Python from python.org and tick Add Python to PATH, then run start.bat again.
pause
exit /b 1
