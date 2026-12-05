# StudyFlow — Desktop (Windows EXE) packaging

Packaging layer for StudyFlow **v1.11.95 + P0 desktop lifecycle (5 Dec
2026)**. This directory (`desktop/`) contains **only packaging**: a
launcher, a PyInstaller spec, a build script, an Inno Setup installer
script, a proposed icon, and this README. **The application itself is
not changed by anything here** — with ONE approved exception: the P0
desktop-lifecycle fix (5 Dec 2026) needed a minimal, `sys.frozen`-
gated change in the app itself (server.py, srv/update.py,
public/app.js, public/i18n.js — see "Updates" below), because the
frozen build cannot be made safe from the launcher side alone. That
exception is documented file-by-file in the build log
(`~/workspace/.scratch/studyflow-desktop-p0-build-log.md`) and the
web build is byte-for-byte unaffected when not frozen. For anything
else, the rule still holds: `server.py`, `srv/`, `public/`,
`version.json`, `start.bat` and `tools/make_release.py` are untouched,
and must stay that way — if a packaging need ever seems to require an
app change, STOP and report it instead of editing app code.

> **Windows-only build.** This VM is Linux. Nothing here can build or
> test a Windows EXE on Linux, and no step below is marked passed
> until it is actually executed on Windows. The three stages are kept
> separate everywhere in these docs:
>
> 1. **Linux-side validation** — syntax + logic checks that CAN run here
>    (done: see "Validation on Linux" below).
> 2. **Windows build** — `build.bat` on the user's laptop (or CI).
> 3. **Windows runtime testing** — the checklist in the runbook, on a
>    SEPARATE COPY of user data.
>
> Never mark stage 2 or 3 passed until actually executed.

## What the desktop build is

| Piece | What it does |
|---|---|
| `launcher.py` | Starts the existing `server.py` as a child process, waits for `/api/health`, shows the app in a native pywebview window (WebView2). No app logic lives here. |
| `studyflow.spec` | PyInstaller **one-directory** build: `dist\StudyFlow\StudyFlow.exe` + its files. No console window. |
| `build.bat` | The whole pipeline in one script: PyInstaller → guard → smoke test (headless run of the built EXE) → portable ZIP → Inno Setup installer. Version read from `version.json`. |
| `studyflow.iss` | Inno Setup 6 installer (install / upgrade / uninstall). Never touches `%APPDATA%\KonkurApp`. |
| `icon.ico` | **Proposed** icon (see "Icon" below). |
| `README.md` | This file. |

### How it runs (frozen)

```
StudyFlow.exe  (windowed, no console)
  ├─ single-instance mutex (second copy focuses the window, exits 2)
  ├─ UI imports FIRST (import webview) — if the UI cannot be
  │   imported, the launcher dies here with a clear message and NO
  │   server child is ever spawned (P0, 5 Dec 2026)
  ├─ boot-integrity pre-check (P1, 5 Dec 2026): the files without
  │   which the server cannot start at all (server.py, public/*,
  │   srv/*, version.json) are verified before any spawn — a
  │   half-wiped tree fails here naming the missing files instead
  │   of a generic "server did not answer"
  ├─ port probe with health-check-attach: if 127.0.0.1:8765 is free,
  │   spawn the server child; if a healthy StudyFlow backend already
  │   answers there (/api/health + /api/version), ATTACH to it and
  │   spawn nothing; if a stranger owns the port, error naming its
  │   PID and exit — never kill, never attach to a stranger
  └─ re-execs itself as:  StudyFlow.exe --server
       └─ executes server.py as __main__ (runpy), exactly as
          `python server.py` does — same startup block, same
          127.0.0.1:8765 bind, same %APPDATA%\KonkurApp data dir.
          The --server child watches the launcher PID and exits by
          itself if the launcher is hard-killed (parent watchdog,
          P1, 5 Dec 2026 — no more orphan server on port 8765).
  └─ polls http://127.0.0.1:8765/api/health (up to 30 s)
  └─ pywebview window (WebView2) at http://127.0.0.1:8765/
  └─ on window close: terminate the OWNED server child (5 s grace,
     then kill). An ATTACHED backend (started by someone else) is
     never terminated on exit.
```

Why the order matters (4 Dec 2026 failure): the old launcher spawned
the server child FIRST and then died on `import webview` (the in-app
updater had wiped the pywebview files), leaving an orphan server
holding port 8765 — and the next launch then failed with "already
running" even after a Windows restart. Two fixes, both in this P0:
(1) the UI import check runs before any spawn, so a broken UI can no
longer orphan a server; (2) a healthy backend on the port is attached
to instead of reported as an error, so a leftover orphan is
recoverable. Full diagnosis:
`~/workspace/.scratch/studyflow-launch-failure-diagnosis.md`.

Dev mode (`python desktop\launcher.py`, or `--dev`) runs the same
flow with `[python, -u, server.py]` as the child and server logs on
the console. The frozen `--server` re-exec exists because a frozen
app has **no `python` on the target machine** — there is no second
frozen server.exe to ship, sign and keep in sync (one binary instead
of two, no duplicated Python runtime).

### Seeds vs user data — read this before touching the bundle

* **Bundled (fresh-install seeds, NOT user data):** root `data.json`
  (the 318-box programme seed — `srv/repository.py`
  `load_programme()` reads `BASE/data.json` on a first install with
  no `calendar_data.json` yet; `GET /data.json` reads the same file),
  `public/exams.json`, `public/testbook-seed.json` (fetched by
  `app.js`). These bytes are the same as in the web/chat zip.
* **NEVER bundled:** `state.json`, `testbook.json`, `seq.json`,
  `gemini_key.txt`, `gemini_model.txt`, `b2_config.json`,
  `calendar_config.json`, `calendar_data.json`, `google_oauth.json`,
  `google_push_state.json`, `backup_meta.json`, `telegram_token.txt`,
  `update_config.json`, anything under `%APPDATA%\KonkurApp`.
  `build.bat` step 3 and the CI workflow both FAIL the build if any
  of those names appears in `dist\`.
* **Deliberately excluded although present in the tree:**
  `public/data.json` and `public/testbook.json` — neither is read at
  runtime (programme seed = root `data.json`; testbook seed =
  `public/testbook-seed.json`), and both basenames are on the
  forbidden list.
* `make_release.py` excludes `data.json` from the **update** zip for a
  different reason: an in-app update must never touch the seed of an
  existing install. The desktop bundle is a **fresh-install**
  artifact (like the chat zip), so it includes the seed. Do not
  "fix" this by removing `data.json` from the spec — a fresh EXE
  install would then start with an empty programme.
* `desktop/` itself must stay OUT of the web release zips:
  `tools/make_release.py` uses an explicit `APP_FILES` list, so a new
  `desktop/` dir is not swept in — but verify that after any change
  to the release tooling. The chat zip
  (`~/workspace/your_files/konkur-local-site.zip`) is staged by the
  coordinator; it must not contain `desktop/` either.

### Icon

No icon file existed anywhere in the tree. `icon.ico` is a **proposed**
icon derived from the existing identity, not a redesign:

* Source: `public/index.html` brand mark = Material Symbol
  `auto_stories` (an open book) in a 32 px tile; wordmark
  "StudyFlow"; Stitch D4 palette Iris Violet `#5B48B8` → Warm Coral
  `#FC836C` (the 1.11.93 gradient mark).
* Produced by: `/tmp` script `make_icon.py` (Pillow 10.2 on the Linux
  VM; the script itself was ephemeral — to regenerate, redraw the
  same shapes: diagonal Iris→Coral gradient, 22% rounded corners,
  white open-book glyph with two text lines per page) at
  256/128/64/48/32/24/16 px in one `.ico`
  (SHA-256 `710a65dd92f93d7389c90153f3fd1f0c21c355e35df8e53c3ad72c1996bbd298`).
* If the user supplies a real logo later, replace `icon.ico` and
  re-run `build.bat` — no code change needed.

## Prerequisites (Windows build machine)

| Tool | Version | Notes |
|---|---|---|
| Windows | 11, 64-bit | Build + test machine (the user's laptop). |
| Python | 3.12.x | python.org installer, **tick "Add Python to PATH"**. The app itself is stdlib-only; Python is needed here only to run PyInstaller/pywebview at build time and `server.py` in dev mode. |
| PyInstaller | ≥ 6.10 | Installed by `build.bat` (`pip install`). |
| pywebview | ≥ 5.1 | Installed by `build.bat`. Provides the WebView2 backend. |
| Inno Setup | 6.x | https://jrsoftware.org/isdl.php — `ISCC.exe` on PATH or at the default `C:\Program Files (x86)\Inno Setup 6\ISCC.exe`. |
| WebView2 runtime | Evergreen | **Runtime only, not needed to build.** Detected by the installer and the launcher. Install from https://go.microsoft.com/fwlink/p/?LinkId=2124703 (official Microsoft Evergreen Bootstrapper). Offline alternative: the Evergreen Standalone Installer from https://developer.microsoft.com/en-us/microsoft-edge/webview2/ (x64). |

No other accounts, keys or secrets are needed to build. The build
never signs anything (see "Code signing" below).

## Building

```bat
cd <tree root>            :: the folder containing server.py
desktop\build.bat
```

One script, no manual steps. It reads the version from `version.json`,
installs PyInstaller + pywebview, runs the spec, runs the
user-data/secret guard, makes the portable ZIP, runs Inno Setup, and
prints SHA-256 hashes. Outputs (all under `dist\`):

```
dist\StudyFlow\StudyFlow.exe        (one-directory bundle)
dist\StudyFlow-Portable-v1.11.95.zip
dist\StudyFlow-Setup-v1.11.95.exe
```

Re-runnable: each run deletes the previous `dist\` and `build\`
first. It never touches `%APPDATA%\KonkurApp`.

### Dev mode (edit → run, no build)

```bat
python desktop\launcher.py --dev
```

* Server logs print on the console; the webview opens in debug mode.
* Edit `server.py` / `srv/` / `public/` and restart the launcher —
  no build step. (The running server keeps the old code in memory;
  restart the launcher after every edit — the same stale-server rule
  as `start.bat`.)
* `python desktop\launcher.py` without `--dev` behaves like
  production: the server child logs to a file in the data dir
  (`%APPDATA%\KonkurApp\studyflow-server.log`), not the console.
  Use `--dev` for console logs + debug webview.

### Testing a build (Windows)

Full checklist + exact commands: `~/workspace/.scratch/studyflow-exe-windows-runbook.md`.
Short version:

1. **Portable first:** unzip `StudyFlow-Portable-v<V>.zip` to a scratch
   folder, run `StudyFlow.exe`. No install, no Python needed.
   **Upgrading a portable copy:** close StudyFlow first, then extract
   into a FRESH folder (a new folder per version) — never over the
   folder a running copy lives in; Windows locks the exe/DLLs and the
   old files would mix with the new ones. `PORTABLE-README.txt`
   inside the ZIP says the same thing (P3, DSK-12).
2. **Health:** `http://127.0.0.1:8765/api/health` answers
   `{"ok": true}`; the window shows the app.
3. **Data safety test (mandatory):** copy `%APPDATA%\KonkurApp` to a
   scratch folder, record SHA-256 of every file, set
   `KONKUR_DATA_DIR` to the copy, launch, tick a box, quit, and
   re-hash. Only the files the app itself writes may change — and
   only because you used the app. **Never test against the real
   `%APPDATA%\KonkurApp` until the copy test passes.**
4. **Installer:** run the Setup exe, then the upgrade path (install
   v1.11.95 over the previous install), then uninstall — data dir
   must be byte-identical afterwards (compare hashes).
5. **Offline:** launch with Wi-Fi off — the app must open (only
   Google Calendar sync / Gemini / B2 need the network, as before).

## Version management — how a new release is cut

`version.json` is the **single source of truth**. The EXE version
resource (`.spec`), the installer version (`build.bat` →
`studyflow.iss` `/DAppVersion=`), and the CI workflow all read it.
Never hard-code a version in a packaging file.

```
1. Edit source (server.py / srv/ / public/) as usual.
2. Bump version.json: "version" (and "build_date").
   Keep "min_version" consistent with the app's own rule.
3. Run desktop\build.bat on Windows (or push a tag — see CI below).
4. Test (runbook checklist) on the portable build first.
5. Tag + release: git tag v<VERSION>, push the tag, attach
   dist\StudyFlow-Setup-v<VERSION>.exe and
   dist\StudyFlow-Portable-v<VERSION>.zip to the GitHub release.
   (The web release zip + latest.json flow via tools/make_release.py
   is UNCHANGED and separate — desktop artifacts are additional
   release assets, not a replacement.)
```

If a new `public/*.js|css|html` or `srv/*.py` file is added to the
app, it must ALSO be added to `studyflow.spec` (explicit datas list)
and to `tools/make_release.py` `APP_FILES` — the spec deliberately
lists files explicitly so a missed file fails loudly at review, not
silently at runtime. (Same rule as `make_release.py`'s stray-file
guard.)

## Updates — READ FIRST (in-app auto-update is incompatible)

**The existing in-app auto-update (`srv/update.py`) is NOT
compatible with the frozen desktop build, by architecture — not by a
bug in this packaging:**

1. `install_update_zip()` **wipes the app folder** (`BASE`) and
   extracts a web release zip over it. Under PyInstaller, `BASE` is
   the temporary `sys._MEIPASS` extraction dir — wiping it destroys
   the running app's own files (including the launcher support
   files), and the web zip contains no `desktop/` launcher at all.
2. `schedule_restart()` re-launches via **`python -u server.py`**.
   There is no `python` on a target machine that only has the EXE.
   The restart would fail and the app would be left dead until a
   reinstall.
3. The auto-update manifest (`latest.json` in the StudyFlow repo)
   points at a **web zip** (`releases/studyflow-v*.zip`) whose
   contents and layout are the web build, not the frozen bundle.

On 4 Dec 2026 this stopped being theoretical: the in-app updater was
used in a frozen 1.11.94 build, wiped `_internal` (including the
pywebview files), and left an orphan `--server` child holding port
8765, so no launch worked afterwards — not even after a Windows
restart. **Since the P0 desktop-lifecycle fix (5 Dec 2026) the
updater is NEUTRALISED in frozen builds — enforced in code, not just
in documentation:**

* **Server-side (the real enforcement):** when `sys.frozen` is set,
  the update install/rollback/check endpoints
  (`/api/update/upload`, `/api/update/url`, `/api/update/rollback`,
  `/api/update/install-auto`, `/api/update/check`) answer 400 with
  "به‌روزرسانی درون‌برنامه‌ای در نسخه‌ی دسکتاپ (EXE) پشتیبانی
  نمی‌شود — برای به‌روزرسانی، نصب‌کننده‌ی جدید
  (StudyFlow-Setup.exe) را اجرا کنید." (`server.py`,
  `FROZEN_UPDATE_REFUSAL`). The 10 s startup manifest check is
  skipped entirely in frozen builds (`srv/update.py`,
  `update_startup_check` returns early).
* **UI-side (the visible half):** `/api/version` (and
  `/api/update/status`, `/api/update/auto`) carry an additive
  `frozen` field. The Backup tab reads it and disables every update
  control (install from file/URL, rollback, check, auto-install,
  manifest save), hides the auto-install button, and shows the
  installer-only notice on both status lines (`public/app.js`,
  `updApplyFrozenMode()`; the notice text is the `updFrozenDesktop`
  i18n key, fa+en).
* **The web build is unaffected:** when `sys.frozen` is not set,
  every guard is a single `if` that is False, the `frozen` fields
  read `false`, and all update paths behave byte-for-byte as before
  (verified by the in-repo suite, the verify1195 driver §P0 live
  checks, and the harness §31).

Consequences:

* **Desktop updates happen ONLY via the installer:** download the new
  `StudyFlow-Setup-v<VERSION>.exe`, close StudyFlow, run it. Inno
  replaces the program files in place; `%APPDATA%\KonkurApp` is
  untouched, so progress/books/exams/tasks/backups survive.
* The in-app **code-backup / rollback** (`/api/update/rollback`,
  `code-backups/` in the data dir) is likewise a web-build mechanism:
  it restores a previous *web tree* over `BASE`. It is refused in the
  desktop build and must not be used there.
* The "do not click the in-app update button" warning from before
  still applies to any OLD desktop build (1.11.94) that predates
  this fix — those builds have no neutralisation. Upgrade them with
  the installer.

### Proposed safe desktop update mechanism (future work — step 1 DONE in P0, steps 2–4 still design-only)

A frozen-aware updater would need a small, explicit app change.
Step 1 of that change is DONE since the P0 desktop-lifecycle fix
(5 Dec 2026): the server detects frozen mode (`sys.frozen`) and
refuses the `/api/update/*` install/rollback/check endpoints with a
clear "use the installer" message, skips the startup manifest check,
and the UI disables the update buttons. Steps 2–4 below are NOT
built — they are design only, documented in
`~/workspace/.scratch/studyflow-desktop-update-architecture.md`. Do
not implement them without a separate decision:

1. ~~Server detects frozen mode ... and disables the `/api/update/*`
   install/rollback endpoints~~ — **DONE (P0)**. The *check*
   endpoint is refused too (a notice would only advertise an install
   the build must refuse); the read-only status endpoints stay.
2. New desktop releases ship as **signed installer + portable ZIP**
   (the artifacts `build.bat` already produces), with a separate
   desktop manifest (e.g. `latest-desktop.json`) carrying the
   installer URL + SHA-256.
3. The installer (or a small updater) verifies the SHA-256 **before**
   installing, refuses a mismatch, and never overwrites running
   files: it asks the user to close StudyFlow first (Inno
   `CloseApplications=yes` already does this) and installs into a
   fresh folder only after verification.
4. Rollback stays installer-based: re-run the previous version's
   Setup exe (kept as a release asset). The data dir is never rolled
   back — it is forward-compatible by design (state schema version 1,
   seq-guarded saves).

Until that exists, the installer IS the update mechanism.

### Rollback (if a desktop update fails)

1. **Data first:** the data dir is never touched by install/upgrade,
   so a failed update cannot lose progress. Verify:
   `dir %APPDATA%\KonkurApp` still lists `state.json`,
   `testbook.json`, `seq.json`, `backups\`.
2. **If the new version fails to start:** close it, re-run the
   **previous** version's `StudyFlow-Setup-v<OLD>.exe` (keep old
   installers as release assets). That restores the previous program
   files; the data dir is reused as-is.
3. **If the app starts but the window is broken:** check
   `%APPDATA%\KonkurApp\studyflow-launcher.log` and
   `studyflow-server.log` for the error, and report the last lines.
4. **If data itself looks wrong after an update:** do NOT delete
   anything. The server keeps versioned backups in
   `%APPDATA%\KonkurApp\backups\` (30 per kind, SHA-256-verified) —
   restore from the Backup tab, or copy the whole data dir aside
   first and then restore.
5. **Nuclear option:** uninstall StudyFlow (data dir survives),
   delete the install folder if anything remains, reinstall the last
   known-good Setup exe.

## Uninstall

Control Panel / Settings → uninstall StudyFlow. That removes the
install folder only. `%APPDATA%\KonkurApp` is deliberately left
behind so a later reinstall recovers everything. To remove data too
(only when the user explicitly wants a clean slate): after
uninstalling, delete `%APPDATA%\KonkurApp` by hand — and only after
copying it somewhere safe.

## Maintainability

* **No obfuscation.** `launcher.py` is plain, commented Python; the
  `.spec` is a normal PyInstaller spec; the `.iss` is a normal Inno
  script. Anyone can read and edit them.
* **Source stays editable.** The EXE is a *packaging* of the tree,
  not the only copy: the tree (`server.py`, `srv/`, `public/`) is the
  source of truth and stays in the repo. Rebuilding from source is
  one command (`build.bat`).
* **The web build is unaffected.** `start.bat` + `python server.py`
  keep working exactly as before; `desktop/` is not included in web
  release zips (explicit `APP_FILES` list).
* **Single-instance + port rules live in the launcher**, not the app:
  if they ever need changing, change `launcher.py` only.

## CI (staged, NOT enabled)

`~/workspace/.scratch/studyflow-exe-workflow/build-windows.yml` is a
**staged file only** — it is not committed, not pushed, not enabled.
It builds on `windows-latest` on `v*` tags / manual dispatch,
validates outputs, runs the same user-data/secret guard, and uploads
the portable ZIP + installer as artifacts. See the header comment in
that file for the exact enable steps (where it goes, secrets: none
needed, first-run behaviour). Do not enable it without the user's
explicit say-so.

## Code signing

The build does **not** sign the EXE or installer (no certificate is
available). Consequence to expect on first launch on a fresh machine:
Windows SmartScreen may warn ("Windows protected your PC") because
the binary is unsigned and new. The user clicks "More info" → "Run
anyway". If a code-signing certificate is ever obtained, add a
`signtool` step to `build.bat` after the PyInstaller step (and set
`SignTool` in the `.iss`) — that is a one-line change, not a
redesign.

## Validation on Linux (what WAS checked here)

Executed on this Linux VM, 4 Dec 2026 (stage 1 only):

* `python3 -m py_compile desktop/launcher.py` — passes.
* `python3 -m py_compile` equivalent review of `studyflow.spec` —
  the spec is Python; it cannot be *executed* on Linux (PyInstaller
  is not installed here and the spec targets Windows), so it was
  validated by careful review + a dry parse (see builder notes).
* `studyflow.iss` — syntax reviewed by inspection against Inno Setup
  6 docs; it **cannot run on Linux** (no Inno Setup). UNVERIFIED
  until `build.bat` runs on Windows.
* `build.bat` — reviewed by inspection; cannot run on Linux.
* Linux smoke harness (`/tmp`, throwaway `KONKUR_DATA_DIR`, real
  `server.py`): clean startup, `/api/health` answers, port-occupied
  error path (second instance refuses to bind), clean shutdown with
  no orphan process — see
  `~/workspace/.scratch/studyflow-exe-builder-notes.md`.
* SHA-256 baseline re-checked after all work: the 33 files in
  `~/workspace/.scratch/studyflow-exe-sha256-before.txt` are
  byte-identical (only `desktop/` + `.scratch` files were added).

### P0 desktop lifecycle (5 Dec 2026, app version still 1.11.95)

Full log: `~/workspace/.scratch/studyflow-desktop-p0-build-log.md`.

* `python3 -m py_compile` on every changed Python file — passes.
* `python3 desktop/check_drift.py` — OK.
* In-repo suite `python3 tests/run_tests.py` — **761/761 OK** (two
  server.py hash pins updated to the P0 build's hash, documented in
  the build log; data-file hashes unchanged).
* `verify1195.js` harness — **226/226** (217 baseline + 9 new §31
  P0 checks: frozen gating static + live).
* `verify1195_driver.py` — **93/93** (82 baseline + 11 new P0 live
  checks, incl. toggling `sys.frozen` on the real server).
* `smoke1195.py` — tree + zip OK (1.11.95, 318 boxes).
* `dey-compare-1162.js` — plain + f6 byte-identical (44 boxes,
  26 days). The 6 FAILs it prints are the known stale 1.11.61 pins,
  obsolete since 1.11.95.
* Headless launcher tests (`~/workspace/.scratch/test_launcher_p0.py`)
  — **5/5**: (1) port free → child spawned + health answers;
  (2) healthy StudyFlow backend → attach, no second server, backend
  survives; (3) foreign server → clear error naming its PID, foreign
  untouched; (4) webview import fails → exit 1, no orphan child,
  port free; (5) shutdown (window close + SIGTERM) → owned child
  terminated, port freed.
* Drift vs the hash-verified 1.11.95 backup: only the 8 intended
  files differ (`desktop/launcher.py`, `server.py`, `srv/update.py`,
  `public/app.js`, `public/i18n.js`, `tests/test_server.py`,
  `version.json`, `desktop/README.md`); all data-file hashes
  byte-identical.
* NOT TESTED on Linux (needs Windows): the real pywebview window,
  WebView2 detection, the named-mutex single instance, netstat-based
  PID lookup, the PyInstaller build, the Inno installer, and any
  runtime behaviour of the frozen EXE itself. Stages 2–3 are still
  UNVERIFIED until the runbook is executed on Windows.

### P1 phase 2 (5 Dec 2026, app version still 1.11.95)

Full log: `~/workspace/.scratch/studyflow-phase2-build-log.md`.

* Regression gate re-run, all green: in-repo suite **761/761**,
  `verify1195.js` **226/226**, `verify1195_driver.py` **93/93**,
  `smoke1195.py` tree + zip OK, `dey-compare-1162.js` plain + f6
  byte-identical (6 known stale 1.11.61 pins), headless launcher
  tests `test_launcher_p0.py` **5/5**.
* DSK-01 (parent watchdog): new `test_launcher_p2.py` **5/5** —
  (W1) `--server` with a dead parent PID exits by itself, port
  freed, watchdog message in the server log; (W2) `--server` with a
  live parent stays up + healthy for 11 s; (W3) frozen-mode launcher
  killed with SIGKILL → the child exits by itself (the DSK-01 repro,
  now fixed); (W4) frozen-mode normal close → exit 0, child gone;
  (B1) boot check with a tree missing server.py → exit 1 naming the
  file, no child spawned. Linux only: the frozen mode is simulated
  by a fake-exe shim (sys.frozen + sys._MEIPASS + sys.executable);
  the Windows Job Object alternative was NOT built (not testable on
  Linux — see the phase-2 build log).
* DSK-05 (EXE smoke test): new `desktop/smoke_test.py` + a CI step
  (workflow) + `build.bat` step 5 — runs the built exe `--server`
  headless, polls `/api/health`, checks `/api/version`, stops the
  process, checks the port is freed; a failure fails the build
  before any upload/release. Tested on Linux against a shim exe
  (`--mode server` PASS, `--mode full` PASS incl. `frozen=True`,
  missing-exe and busy-port paths FAIL cleanly). The Windows CI run
  and the `--mode full` run on a real Windows machine are still
  NOT TESTED. The installer is not smoked in CI (future work).
* DSK-04 (close mid-update): CLOSED with evidence — in a frozen
  build no install can ever be in progress (all five mutating update
  endpoints refuse 400, the only install-thread spawn site sits
  behind the frozen guard, the startup manifest check returns
  immediately when frozen); probe `probe_dsk04.py` **12/12**.
  In the web build closing a tab never kills the server, so the
  scenario does not exist there either.
* DSK-03 (non-atomic install): NOT fixed — needs a user decision
  (staging/swap + boot recovery). Only the harmless mitigation
  shipped: the launcher's boot-integrity pre-check (B1 above).
  Problem statement + architecture proposal are in the phase-2
  build log.
* Drift vs the hash-verified 1.11.95 backup after phase 2: the 8
  P0 files plus `desktop/smoke_test.py` (new),
  `.github/workflows/build-windows.yml`, `desktop/build.bat`
  (smoke step); all data-file hashes byte-identical.
  `version.json` keeps version 1.11.95 — only its notes gained one
  P1 sentence.

## Known limitations (honest list)

1. **In-app auto-update incompatible — now NEUTRALISED in frozen
   builds (P0, 5 Dec 2026), not just documented.** The server
   refuses the install/rollback/check endpoints when frozen, the
   startup manifest check is skipped, and the Backup-tab update
   buttons are disabled with an installer-only notice. The old
   1.11.94 desktop build predates this fix and still shows working
   update buttons — upgrade it with the installer, never with the
   in-app updater. A frozen-aware updater (latest-desktop.json) is
   design-only; see "Updates" above and the architecture doc.
2. **External-link interception is JS-based** (see `launcher.py`).
   `window.open()` and `target="_blank"` clicks are routed to the
   default browser; a direct `window.location.href = <external>` in
   future app code would navigate the app view away. Today the only
   external navigation is `openAuthUrl()`, which is covered.
3. **WebView2 is a runtime prerequisite.** On a bare Windows install
   without Edge/Office, the user must install it once (installer
   offers the Microsoft download; launcher shows the link instead of
   a blank window).
4. **Unsigned binaries** — expect a SmartScreen prompt on first run
   (see "Code signing").
5. **One-file mode deliberately not used** — see the `.spec` header.
6. **A hard kill of the launcher no longer orphans the server
   child (P1, 5 Dec 2026 — parent watchdog).** Closing the window,
   X, Taskbar/Exit, a UI-start error and a launcher exception all
   terminate the owned child (atexit + finally + SIGTERM handler).
   Task Manager "End task", a launcher crash, or power loss still
   cannot run any cleanup in the launcher — but the --server child
   now watches the launcher PID (`STUDYFLOW_LAUNCHER_PID`) and exits
   by itself within ~5 s, freeing port 8765. Residual: the
   milliseconds before the watchdog arms, and PID reuse (if the dead
   launcher's PID is recycled before the next check, the child stays
   — the next launch still recovers via health-check-attach). A
   Windows Job Object (`KILL_ON_JOB_CLOSE`) would cover the same
   case from the launcher side; it was deliberately NOT built — it
   is not testable on Linux (see the phase-2 build log, DSK-01).
7. **Attach can show an older backend's app.** If the healthy
   backend on port 8765 is an older version than the launcher (e.g.
   a leftover web-mode server), the window shows that backend's app
   version. The launcher logs the attached version + process to
   stderr; restart the other server to match.
8. **Health-check-attach identity is the /api/health +
   /api/version pair.** A foreign service that faked both endpoints
   would be misidentified as StudyFlow; the owning process's
   command line is shown in the log/message as corroboration, but
   the attach decision itself trusts the two endpoints. On a
   localhost-only port this is the practical trade-off (a stricter
   token handshake would need an app change).
9. **No Windows testing has been done yet** — stages 2–3 are
   UNVERIFIED until the runbook is executed on the laptop.
