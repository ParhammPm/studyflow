#!/usr/bin/env python3
"""Build a CODE-ONLY release zip for StudyFlow (local Konkur study app).

The release zip contains application code only — never user data:
  * INCLUDED: server.py, b2.py, start.bat, version.json, README.md, the
    srv/ modules (common, gemini, update, backup, repository,
    google_sync, telegram) and the public/ code + seed files (index.html, app.js,
    i18n.js, analytics.js, styles.css, exams.json, testbook-seed.json).
  * EXCLUDED, always: any data.json (the user's personal programme),
    testbook.json, state.json, gemini_key.txt, gemini_model.txt,
    b2_config.json, calendar_config.json, calendar_data.json,
    __pycache__ / *.pyc, and everything in the data dir.

An update replaces only the app's code. The user's data lives in the data
dir (%APPDATA%\\KonkurApp on Windows) and is never touched by an update.

Usage:
    python3 tools/make_release.py [--tree DIR] [--out DIR]

Writes <out>/studyflow-v<VERSION>.zip and prints the sha256 plus the
latest.json manifest entry for the release.
"""
import hashlib
import json
import os
import sys
import zipfile

APP_FILES = [
    "server.py",
    "srv/__init__.py",
    "srv/common.py",
    "srv/gemini.py",
    "srv/update.py",
    "srv/backup.py",
    "srv/repository.py",
    "srv/google_sync.py",
    # v1.11.65 (Batch 6): srv/telegram.py was missing from this list
    # since 1.11.64 added it — server.py imports it unconditionally,
    # and install_update_zip wipes the app folder before extracting,
    # so an in-app update from the release zip would restart into a
    # broken tree (ImportError). It is a required code file now.
    "srv/telegram.py",
    "b2.py",
    "start.bat",
    "version.json",
    "README.md",
    "public/index.html",
    "public/app.js",
    "public/i18n.js",
    "public/chem-data.js",
    "public/analytics.js",
    "public/styles.css",
    "public/fonts/Vazirmatn.woff2",
    "public/fonts/Inter.woff2",
    # v1.11.94 (dashboard): Material Symbols icon font, local only.
    # styles.css @font-face references it; without it an in-app update
    # wipes the app folder and restarts with raw ligature strings.
    "public/fonts/MaterialSymbolsRounded.woff2",
    "public/exams.json",
    "public/testbook-seed.json",
]

# Basenames that must never appear in a release, wherever they sit.
FORBIDDEN = {
    "data.json", "testbook.json", "state.json",
    "gemini_key.txt", "gemini_model.txt", "b2_config.json",
    "calendar_config.json", "calendar_data.json",
    "google_oauth.json", "google_push_state.json",
    "backup_meta.json", "code-backup-meta.json",
}

MANIFEST_ZIP_URL = ("https://raw.githubusercontent.com/ParhammPm/studyflow/"
                    "main/releases/{name}")


def build(tree, out_dir):
    with open(os.path.join(tree, "version.json"), encoding="utf-8") as f:
        ver = json.load(f)
    version = str(ver["version"])
    notes = str(ver.get("notes") or "")
    min_version = str(ver.get("min_version") or "1.5.0")
    name = "studyflow-v{}.zip".format(version)
    os.makedirs(out_dir, exist_ok=True)
    zpath = os.path.join(out_dir, name)
    missing = [p for p in APP_FILES
               if not os.path.isfile(os.path.join(tree, p))]
    if missing:
        raise SystemExit("missing files in tree: " + ", ".join(missing))
    for p in APP_FILES:
        if os.path.basename(p) in FORBIDDEN:
            raise SystemExit("include list contains a forbidden file: " + p)
    # A new public/*.js|*.css|*.html file that is not in APP_FILES would
    # silently ship WITHOUT the new code (the app loads it, the zip does
    # not contain it): fail loudly instead of glob-including. Data files
    # (public/data.json) are deliberately excluded and never flagged.
    pub = os.path.join(tree, "public")
    stray = sorted(
        "public/" + fn for fn in os.listdir(pub)
        if fn.endswith((".js", ".css", ".html"))
        and "public/" + fn not in APP_FILES)
    if stray:
        raise SystemExit("code files not in APP_FILES (add them or delete them): "
                         + ", ".join(stray))
    # v1.11.74 (audit #3, L25): the same guard for srv/ — a fresh srv/
    # module missed BOTH gates in 1.11.64 (srv/telegram.py was in
    # neither this list nor UPDATE_REQUIRED) and the zip shipped
    # without it. Every srv/*.py file must be in APP_FILES (the
    # __pycache__ dir is not a module).
    srvd = os.path.join(tree, "srv")
    stray_srv = sorted(
        "srv/" + fn for fn in os.listdir(srvd)
        if fn.endswith(".py") and "srv/" + fn not in APP_FILES)
    if stray_srv:
        raise SystemExit("code files not in APP_FILES (add them or delete them): "
                         + ", ".join(stray_srv))
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in APP_FILES:
            zf.write(os.path.join(tree, p), p)
    with open(zpath, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    manifest = {
        "version": version,
        "zip_url": MANIFEST_ZIP_URL.format(name=name),
        "sha256": digest,
        "notes": notes,
        "min_version": min_version,
    }
    # Safety net: the zip must not contain a forbidden basename.
    with zipfile.ZipFile(zpath) as zf:
        bad = [n for n in zf.namelist()
               if os.path.basename(n) in FORBIDDEN or "__pycache__" in n]
    if bad:
        raise SystemExit("forbidden entries in zip: " + ", ".join(bad))
    return name, digest, manifest


def main(argv):
    tree = "."
    out_dir = os.path.join(".", "releases")
    i = 0
    while i < len(argv):
        if argv[i] == "--tree" and i + 1 < len(argv):
            tree = argv[i + 1]
            i += 2
        elif argv[i] == "--out" and i + 1 < len(argv):
            out_dir = argv[i + 1]
            i += 2
        else:
            raise SystemExit("usage: make_release.py [--tree DIR] [--out DIR]")
    name, digest, manifest = build(tree, out_dir)
    print("zip: {}".format(os.path.join(out_dir, name)))
    print("sha256: {}".format(digest))
    print("latest.json:")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
