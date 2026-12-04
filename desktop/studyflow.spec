# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for StudyFlow (desktop EXE, one-directory mode).

Build on Windows only:
    desktop\\build.bat
or, from the tree root:
    pyinstaller desktop\\studyflow.spec --noconfirm --clean

ONE-DIRECTORY is the primary mode: the output is dist\\StudyFlow\\
(StudyFlow.exe + its _internal folder). One-file is NOT used here —
it would extract ~40 MB to a temp dir on every launch, which makes
startup slow and breaks the launcher's --server re-exec model
(sys._MEIPASS would be a fresh temp dir per process). One-file stays
an experiment only; see desktop/README.md.

What is bundled
---------------
* launcher.py (desktop/) — the windowed entry point (StudyFlow.exe).
* PyInstaller 6 one-directory puts every collected file (datas +
  binaries) under dist\\StudyFlow\\_internal\\; only the bootloader
  StudyFlow.exe sits at the top level. Any check that lists packaged
  files (build.bat, the CI workflow) must use the _internal paths
  for data files. The launcher resolves them via sys._MEIPASS,
  which IS the _internal dir in one-directory mode.
* server.py, b2.py, srv/*, public/* (incl. fonts + seeds), version.json
  — as DATA files, at the same relative layout as the source tree, so
  server.py's BASE / PUBLIC resolution (srv/common.py) and the
  runpy --server path in launcher.py work unchanged.
* pywebview + the Edge Chromium (WebView2) backend.
* icon.ico — the proposed app icon (desktop/icon.ico).

What is NEVER bundled
---------------------
* Any user data or secret: state.json, testbook.json, seq.json,
  gemini_key.txt, b2_config.json, calendar_config.json,
  calendar_data.json, google_oauth.json, google_push_state.json,
  backup_meta.json, or anything under %APPDATA%\\KonkurApp.
  The build (build.bat) and CI both run an explicit guard that FAILS
  the build if any of those names appears in dist\\. The data dir is
  resolved at runtime by server.py, exactly as in the web build.
* No dependency on the dev folder location and no separate Python
  install on the target machine: everything the app needs is inside
  dist\\StudyFlow\\, except the WebView2 Evergreen runtime, which is
  a Microsoft system component detected by the installer (see
  studyflow.iss) and by the launcher at startup.

Version: read from version.json at spec-eval time (the single source
of truth). The EXE's Windows version resource is generated from it
into build\\_version_info.txt; if version.json cannot be read the
build continues without a version resource rather than failing on a
cosmetic field (the app itself still reports its version from
version.json via /api/version).
"""
import json
import os

SPEC_DIR = SPECPATH  # PyInstaller-provided: dir containing this .spec
TREE_ROOT = os.path.dirname(SPEC_DIR)  # parent of desktop/
DESKTOP_DIR = SPEC_DIR

# ---------------------------------------------------------------- version
VERSION = "dev"
BUILD_DATE = ""
try:
    with open(os.path.join(TREE_ROOT, "version.json"),
              encoding="utf-8") as f:
        _ver = json.load(f)
    VERSION = str(_ver.get("version") or "dev")
    BUILD_DATE = str(_ver.get("build_date") or "")
except Exception:
    pass

_version_parts = []
if VERSION != "dev":
    _segments = VERSION.split(".")
    if not all(p.isdigit() for p in _segments):
        raise SystemExit(
            "studyflow.spec: version %r from version.json is not numeric "
            "(expected e.g. 1.11.94); fix version.json" % VERSION)
    _version_parts = [int(p) for p in _segments]
while len(_version_parts) < 4:
    _version_parts.append(0)
_VERSION_TUPLE = tuple(_version_parts[:4])
_VERSION_STR = ".".join(str(p) for p in _VERSION_TUPLE)

_VERSION_INFO = """# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=%s, prodvers=%s,
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
    subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904b0', [
    StringStruct('CompanyName', 'StudyFlow'),
    StringStruct('FileDescription', 'StudyFlow - Konkur study planner'),
    StringStruct('FileVersion', '%s'),
    StringStruct('InternalName', 'StudyFlow'),
    StringStruct('LegalCopyright', ''),
    StringStruct('OriginalFilename', 'StudyFlow.exe'),
    StringStruct('ProductName', 'StudyFlow'),
    StringStruct('ProductVersion', '%s')])]),
  VarFileInfo([VarStruct('Translation', [1033, 1200])])]
)
""" % (_VERSION_TUPLE, _VERSION_TUPLE, _VERSION_STR, _VERSION_STR)

_version_info_file = None
if VERSION != "dev":
    try:
        _version_info_file = os.path.join(
            TREE_ROOT, "build", "_version_info.txt")
        os.makedirs(os.path.dirname(_version_info_file), exist_ok=True)
        with open(_version_info_file, "w", encoding="utf-8") as f:
            f.write(_VERSION_INFO)
    except Exception:
        _version_info_file = None

# ------------------------------------------------------------- collection
from PyInstaller.utils.hooks import collect_all

_webview_datas, _webview_binaries, _webview_hidden = collect_all("webview")

# tzdata: Windows has no system tz database, so zoneinfo (used by
# srv/google_sync.py for non-Tehran TZIDs) needs the tzdata package
# bundled. build.bat installs it before PyInstaller runs; the guard
# below keeps a local build working (with a warning) if it is absent.
try:
    _tz_datas, _tz_binaries, _tz_hidden = collect_all("tzdata")
except Exception as _tz_err:  # noqa: BLE001 - optional dependency
    print("WARNING: tzdata not installed; zoneinfo will fall back "
          "to Tehran local on Windows (%s)" % _tz_err)
    _tz_datas, _tz_binaries, _tz_hidden = [], [], []

a = Analysis(
    [os.path.join(DESKTOP_DIR, "launcher.py")],
    pathex=[TREE_ROOT],
    binaries=_webview_binaries,
    datas=[
        # Server + stdlib-only backend, kept at tree-root layout.
        (os.path.join(TREE_ROOT, "server.py"), "."),
        (os.path.join(TREE_ROOT, "b2.py"), "."),
        (os.path.join(TREE_ROOT, "version.json"), "."),
        # srv/* listed explicitly (like make_release.py APP_FILES):
        # copying the whole srv/ dir would also sweep in
        # srv/__pycache__/*.pyc. Every srv/*.py must be listed here.
        (os.path.join(TREE_ROOT, "srv", "__init__.py"), "srv"),
        (os.path.join(TREE_ROOT, "srv", "common.py"), "srv"),
        (os.path.join(TREE_ROOT, "srv", "gemini.py"), "srv"),
        (os.path.join(TREE_ROOT, "srv", "update.py"), "srv"),
        (os.path.join(TREE_ROOT, "srv", "backup.py"), "srv"),
        (os.path.join(TREE_ROOT, "srv", "repository.py"), "srv"),
        (os.path.join(TREE_ROOT, "srv", "google_sync.py"), "srv"),
        (os.path.join(TREE_ROOT, "srv", "telegram.py"), "srv"),
        # Programme SEED (root data.json, the 318 boxes): srv/repository
        # load_programme() reads BASE/data.json on a first install with
        # no calendar_data.json yet, and server.py GET /data.json reads
        # the same file. This is the shipped seed, byte-identical to
        # public/data.json — NOT user data. The user's programme lives
        # in %APPDATA%\\KonkurApp\\calendar_data.json and is never
        # overwritten by install/upgrade. (make_release.py excludes
        # data.json from the UPDATE zip because an update must never
        # touch the seed of an existing install; the desktop bundle is
        # a FRESH-INSTALL artifact like the chat zip, so it includes
        # the seed. See desktop/README.md "Seeds vs user data".)
        (os.path.join(TREE_ROOT, "data.json"), "."),
        # Static frontend, listed EXPLICITLY (like make_release.py
        # APP_FILES): a new public/*.js|css|html file that is not
        # listed here would silently ship without its code, so the
        # list must be kept in sync with the tree. Deliberately NOT
        # bundled: public/data.json and public/testbook.json — neither
        # is read at runtime (the programme seed is root data.json;
        # the testbook seed is public/testbook-seed.json, fetched by
        # app.js) and both basenames are on the forbidden list, so
        # including them would trip the build guard.
        (os.path.join(TREE_ROOT, "public", "index.html"), "public"),
        (os.path.join(TREE_ROOT, "public", "app.js"), "public"),
        (os.path.join(TREE_ROOT, "public", "i18n.js"), "public"),
        (os.path.join(TREE_ROOT, "public", "chem-data.js"), "public"),
        (os.path.join(TREE_ROOT, "public", "analytics.js"), "public"),
        (os.path.join(TREE_ROOT, "public", "styles.css"), "public"),
        (os.path.join(TREE_ROOT, "public", "exams.json"), "public"),
        (os.path.join(TREE_ROOT, "public", "testbook-seed.json"), "public"),
        (os.path.join(TREE_ROOT, "public", "fonts"), "public/fonts"),
        (os.path.join(DESKTOP_DIR, "icon.ico"), "."),
    ] + _webview_datas + _tz_datas,
    hiddenimports=[
        # srv/* is imported by server.py; list explicitly so a missed
        # import fails loudly at build review, not at runtime.
        "srv.common",
        "srv.gemini",
        "srv.update",
        "srv.backup",
        "srv.repository",
        "srv.google_sync",
        "srv.telegram",
        "b2",
    ] + _webview_hidden + _tz_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Keep the bundle lean and offline: no test frameworks, no
        # GUI toolkits the launcher does not use. (tkinter is NOT
        # excluded: show_error() falls back to it on non-Windows dev
        # runs; on Windows the ctypes MessageBoxW path is used.)
        "pytest", "unittest",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="StudyFlow",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX off: it buys little here and has caused false
                # positives in Windows Defender for PyInstaller builds.
    console=False,  # windowed: NO console window in production.
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(DESKTOP_DIR, "icon.ico"),
    version=_version_info_file,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="StudyFlow",
)
