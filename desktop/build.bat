@echo off
REM ======================================================================
REM StudyFlow — Windows build pipeline (ONE script, whole pipeline)
REM
REM   desktop\build.bat
REM
REM Run from the tree root (or anywhere — the script cds to the tree
REM root itself). Windows only. Re-runnable: every run cleans the
REM previous dist\ / build\ output first, then rebuilds from source.
REM
REM Pipeline:
REM   0. Read the version from version.json (single source of truth).
REM   1. Install/upgrade the build dependencies (PyInstaller, pywebview).
REM   2. Spec-drift check: FAIL if any srv/*.py or public/* file on
REM      disk is missing from desktop\studyflow.spec (audit B7) —
REM      desktop\check_drift.py.
REM   3. PyInstaller (desktop\studyflow.spec, one-directory mode)
REM      -> dist\StudyFlow\StudyFlow.exe
REM   4. Guard: FAIL if any user-data / secret filename is present in
REM      the packaged output (state.json, testbook.json, seq.json,
REM      testbook_tombstones.json, *_config.json, google_oauth.json,
REM      gemini_key.txt, ...). Keep this list in sync with the CI
REM      workflow guard (.github/workflows/build-windows.yml).
REM   5. Smoke test (headless, --server mode): run the built
REM      dist\StudyFlow\StudyFlow.exe with a throwaway data dir
REM      (desktop\smoke_test.py) — /api/health + /api/version +
REM      clean stop + port freed. FAILS the build before packaging.
REM      Needs no GUI/WebView2. The full launcher+window path is
REM      tested by hand (runbook stage 3), not here. Runs on test
REM      port 18765 (1.11.104): the GitHub runner has a squatter on
REM      8765 (CI run #20) — see the [5/8] note below.
REM   6. Portable ZIP (+ PORTABLE-README.txt upgrade notes, DSK-12)
REM      -> dist\StudyFlow-Portable-v<VERSION>.zip
REM   7. Inno Setup    -> dist\StudyFlow-Setup-v<VERSION>.exe
REM   8. Print SHA-256 hashes of both deliverables and write
REM      dist\BUILD-INFO.txt (version + resolved dependency versions).
REM
REM Prerequisites (see desktop\README.md and the Windows runbook):
REM   Python 3.12 (python.org, "Add Python to PATH" ticked)
REM   Inno Setup 6 (iscc.exe on PATH, or the default install location)
REM   WebView2 Evergreen runtime is a RUNTIME requirement, not a build
REM   requirement — it is NOT needed to build.
REM
REM The script NEVER touches %APPDATA%\KonkurApp or any user data.
REM ======================================================================
setlocal EnableDelayedExpansion
cd /d "%~dp0.."
if not exist version.json (
  echo [ERROR] version.json not found — run build.bat from the StudyFlow tree.
  exit /b 1
)

REM --- 1. Version from version.json (single source of truth) -----------
for /f "usebackq delims=" %%V in (`python -c "import json;print(json.load(open('version.json',encoding='utf-8'))['version'])"`) do set "VERSION=%%V"
if "%VERSION%"=="" (
  echo [ERROR] Could not read "version" from version.json.
  exit /b 1
)
echo StudyFlow build — version %VERSION%
echo(

REM --- 1. Toolchain ------------------------------------------------------
python --version >nul 2>&1
if errorlevel 1 (
  echo [ERROR] Python is not installed or not on PATH.
  echo Install Python 3.12 from python.org and tick Add Python to PATH.
  exit /b 1
)
python -c "import sys; sys.exit(0 if sys.version_info[:2]==(3,12) else 1)" >nul 2>&1
if errorlevel 1 (
  echo [ERROR] Python 3.12.x is required - a different version was found.
  echo Install Python 3.12 from python.org and tick Add Python to PATH.
  exit /b 1
)
echo [1/8] Installing build dependencies (PyInstaller, pywebview)...
python -m pip install --quiet --upgrade "pyinstaller>=6.10,<7" "pywebview>=5.1,<6" "tzdata>=2024.1,<2027"
if errorlevel 1 (
  echo [ERROR] pip install failed — check the network connection and retry.
  exit /b 1
)

REM --- 2. Spec-drift check (audit B7) -------------------------------------
echo [2/8] Spec-drift check (desktop\studyflow.spec vs tree)...
python desktop\check_drift.py
if errorlevel 1 exit /b 1

REM --- 3. PyInstaller ----------------------------------------------------
echo [3/8] PyInstaller (one-directory, desktop\studyflow.spec)...
if exist dist rmdir /s /q dist
if exist build rmdir /s /q build
python -m PyInstaller desktop\studyflow.spec --noconfirm --clean --distpath dist --workpath build
if errorlevel 1 (
  echo [ERROR] PyInstaller failed. See the output above.
  exit /b 1
)
if not exist "dist\StudyFlow\StudyFlow.exe" (
  echo [ERROR] Expected output missing: dist\StudyFlow\StudyFlow.exe
  exit /b 1
)
for %%F in ("dist\StudyFlow\_internal\server.py" "dist\StudyFlow\_internal\b2.py" "dist\StudyFlow\_internal\version.json" "dist\StudyFlow\_internal\data.json" "dist\StudyFlow\_internal\public\index.html" "dist\StudyFlow\_internal\public\styles.css" "dist\StudyFlow\_internal\public\app.js" "dist\StudyFlow\_internal\public\i18n.js" "dist\StudyFlow\_internal\public\chem-data.js" "dist\StudyFlow\_internal\public\analytics.js" "dist\StudyFlow\_internal\public\exams.json" "dist\StudyFlow\_internal\public\testbook-seed.json" "dist\StudyFlow\_internal\srv\__init__.py" "dist\StudyFlow\_internal\srv\common.py" "dist\StudyFlow\_internal\srv\gemini.py" "dist\StudyFlow\_internal\srv\update.py" "dist\StudyFlow\_internal\srv\backup.py" "dist\StudyFlow\_internal\srv\repository.py" "dist\StudyFlow\_internal\srv\google_sync.py" "dist\StudyFlow\_internal\srv\telegram.py" "dist\StudyFlow\_internal\public\fonts\Vazirmatn.woff2" "dist\StudyFlow\_internal\public\fonts\Inter.woff2" "dist\StudyFlow\_internal\public\fonts\MaterialSymbolsRounded.woff2") do (
  if not exist %%F (
    echo [ERROR] Expected packaged file missing: %%F
    exit /b 1
  )
)
echo        PyInstaller output OK: dist\StudyFlow\StudyFlow.exe

REM --- 4. User-data / secret guard (FAILS the build on any hit) ---------
echo [4/8] Guard: no user data or secrets in the packaged output...
python -c "import os,sys; BAD={'state.json','testbook.json','testbook_tombstones.json','seq.json','gemini_key.txt','gemini_model.txt','b2_config.json','calendar_config.json','calendar_data.json','google_oauth.json','google_push_state.json','backup_meta.json','code-backup-meta.json','telegram_token.txt','update_config.json'}; hits=[]; [hits.append(os.path.join(r,f)) for r,_,fs in os.walk('dist') for f in fs if f.lower() in BAD or (f.lower().endswith('_config.json'))]; print('GUARD FAIL — forbidden files in dist:'); [print('  '+h) for h in hits]; sys.exit(1) if hits else print('GUARD OK — no user-data/secret files in dist.')"
if errorlevel 1 exit /b 1

REM --- 5. Smoke test the built EXE (headless, --server mode) ----------
REM P1 (5 Dec 2026, phase 2 — DSK-05): the file-existence checks in
REM step 3 cannot catch a bundle that fails at runtime (empty
REM collect_all, missing hidden import, broken spec). Run the real
REM exe headless before packaging: if the port is busy (StudyFlow is
REM running), the script fails with a clear message — close the app
REM and re-run; it never kills another process.
REM 1.11.104 (CI #20): --port 18765 — the GitHub runner has a
REM squatter on 8765 (accepts TCP, never answers /api/health), so
REM the in-build smoke test runs the whole desktop stack on the
REM test port via KONKUR_PORT (smoke_test.py sets it in the child
REM env; the frozen EXE drops --port args). The product default
REM stays 8765; run build.bat on a dev machine without --port to
REM smoke on 8765.
echo [5/8] Smoke test (headless, desktop\smoke_test.py)...
python desktop\smoke_test.py --mode server --exe "dist\StudyFlow\StudyFlow.exe" --port 18765
if errorlevel 1 (
  echo [ERROR] EXE smoke test failed — see the output above.
  exit /b 1
)

REM --- 6. Portable ZIP ---------------------------------------------------
echo [6/8] Portable ZIP...
REM P2 (5 Dec 2026, phase 3, DSK-12): the portable ZIP had no
REM upgrade protection at all - extracting over a running folder fails
REM on locked files, and extracting over an old folder leaves stale
REM files behind. The readme below ships INSIDE the zip (next to the
REM exe) with the close-first / fresh-folder procedure.
copy /y desktop\portable-readme.txt "dist\StudyFlow\PORTABLE-README.txt" >nul
if errorlevel 1 (
  echo [ERROR] Could not copy desktop\portable-readme.txt into dist\StudyFlow.
  exit /b 1
)
set "ZIPNAME=StudyFlow-Portable-v%VERSION%.zip"
if exist "dist\%ZIPNAME%" del "dist\%ZIPNAME%"
powershell -NoProfile -Command "Compress-Archive -Path 'dist\StudyFlow' -DestinationPath 'dist\%ZIPNAME%'"
if errorlevel 1 (
  echo [ERROR] Compress-Archive failed.
  exit /b 1
)
if not exist "dist\%ZIPNAME%" (
  echo [ERROR] Portable ZIP missing: dist\%ZIPNAME%
  exit /b 1
)
echo        Portable ZIP OK: dist\%ZIPNAME%

REM --- 6. Inno Setup ------------------------------------------------------
echo [7/8] Inno Setup installer...
set "ISCC=iscc.exe"
where iscc.exe >nul 2>&1
if errorlevel 1 (
  if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
  if exist "C:\Program Files\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files\Inno Setup 6\ISCC.exe"
)
"%ISCC%" /DAppVersion=%VERSION% desktop\studyflow.iss
if errorlevel 1 (
  echo [ERROR] Inno Setup failed. Is Inno Setup 6 installed?
  echo Install it from https://jrsoftware.org/isdl.php and re-run build.bat.
  exit /b 1
)
if not exist "dist\StudyFlow-Setup-v%VERSION%.exe" (
  echo [ERROR] Expected installer missing: dist\StudyFlow-Setup-v%VERSION%.exe
  exit /b 1
)
echo        Installer OK: dist\StudyFlow-Setup-v%VERSION%.exe

REM --- 7. Hashes + build info ---------------------------------------------
echo [8/8] SHA-256 and build info:
echo StudyFlow %VERSION% > dist\BUILD-INFO.txt
echo Built %DATE% %TIME% >> dist\BUILD-INFO.txt
python -m pip show pyinstaller pywebview tzdata >> dist\BUILD-INFO.txt 2>&1
powershell -NoProfile -Command "Get-FileHash 'dist\%ZIPNAME%' -Algorithm SHA256 | ForEach-Object { '  ZIP: ' + $_.Hash }; Get-FileHash 'dist\StudyFlow-Setup-v%VERSION%.exe' -Algorithm SHA256 | ForEach-Object { '  SETUP: ' + $_.Hash }"
echo        Build info: dist\BUILD-INFO.txt (resolved dependency versions)
echo(
echo BUILD DONE — version %VERSION%
echo   Portable: dist\%ZIPNAME%
echo   Installer: dist\StudyFlow-Setup-v%VERSION%.exe
echo   To test: see desktop\README.md ("Testing") and the runbook.
endlocal
exit /b 0
