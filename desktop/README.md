# StudyFlow — Desktop (Windows EXE) packaging

Packaging layer for StudyFlow **v1.11.94**. This directory (`desktop/`)
contains **only packaging**: a launcher, a PyInstaller spec, a build
script, an Inno Setup installer script, a proposed icon, and this
README. **The application itself is not changed by anything here.**
`server.py`, `srv/`, `public/`, `version.json`, `start.bat` and
`tools/make_release.py` are untouched, and must stay that way — if a
packaging need ever seems to require an app change, STOP and report it
instead of editing app code.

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
| `build.bat` | The whole pipeline in one script: PyInstaller → guard → portable ZIP → Inno Setup installer. Version read from `version.json`. |
| `studyflow.iss` | Inno Setup 6 installer (install / upgrade / uninstall). Never touches `%APPDATA%\KonkurApp`. |
| `icon.ico` | **Proposed** icon (see "Icon" below). |
| `README.md` | This file. |

### How it runs (frozen)

```
StudyFlow.exe  (windowed, no console)
  └─ re-execs itself as:  StudyFlow.exe --server
       └─ executes server.py as __main__ (runpy), exactly as
          `python server.py` does — same startup block, same
          127.0.0.1:8765 bind, same %APPDATA%\KonkurApp data dir.
  └─ polls http://127.0.0.1:8765/api/health (up to 30 s)
  └─ pywebview window (WebView2) at http://127.0.0.1:8765/
  └─ on window close: terminate server child (5 s grace, then kill)
```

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
dist\StudyFlow-Portable-v1.11.94.zip
dist\StudyFlow-Setup-v1.11.94.exe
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
2. **Health:** `http://127.0.0.1:8765/api/health` answers
   `{"ok": true}`; the window shows the app.
3. **Data safety test (mandatory):** copy `%APPDATA%\KonkurApp` to a
   scratch folder, record SHA-256 of every file, set
   `KONKUR_DATA_DIR` to the copy, launch, tick a box, quit, and
   re-hash. Only the files the app itself writes may change — and
   only because you used the app. **Never test against the real
   `%APPDATA%\KonkurApp` until the copy test passes.**
4. **Installer:** run the Setup exe, then the upgrade path (install
   v1.11.94 over the previous install), then uninstall — data dir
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

Consequences, enforced by documentation (the app code is untouched,
so nothing here can disable the buttons):

* **Do NOT use the in-app "download and install" / auto-update
  buttons in the desktop build.** The Backup tab will still show an
  update notice (the startup manifest check only records a result);
  treat it as a notice only.
* **Desktop updates happen ONLY via the installer:** download the new
  `StudyFlow-Setup-v<VERSION>.exe`, close StudyFlow, run it. Inno
  replaces the program files in place; `%APPDATA%\KonkurApp` is
  untouched, so progress/books/exams/tasks/backups survive.
* The in-app **code-backup / rollback** (`/api/update/rollback`,
  `code-backups/` in the data dir) is likewise a web-build mechanism:
  it restores a previous *web tree* over `BASE`. It must not be used
  in the desktop build.

### Proposed safe desktop update mechanism (future work, needs an app change — NOT built here)

A frozen-aware updater would need a small, explicit app change
(currently out of scope — do not implement without a separate
decision):

1. Server detects frozen mode (`getattr(sys, "frozen", False)` in the
   launcher is not enough — the *server* must know) and disables the
   `/api/update/*` install/rollback endpoints (or answers them with a
   clear "use the installer" message), while keeping the *check*
   endpoint as a notice.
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

## Known limitations (honest list)

1. **In-app auto-update incompatible** — see "Updates" above. This
   is the biggest one; the in-app buttons remain visible in the
   desktop build and must not be used there.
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
6. **No Windows testing has been done yet** — stages 2–3 are
   UNVERIFIED until the runbook is executed on the laptop.
