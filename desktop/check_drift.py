#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Spec-drift guard for the StudyFlow desktop build (audit B7 / F-S1).

The PyInstaller spec (desktop/studyflow.spec) is a THIRD explicit file
list, alongside tools/make_release.py APP_FILES and the updater's
UPDATE_REQUIRED list. If a new srv/*.py or public/* file is added to
the tree and forgotten in the spec, the build would still succeed and
the frozen app would fail at runtime (missing data file).

This script fails the build when the spec and the tree disagree:
  * every srv/*.py, public/*.{js,css,html} and public/fonts/* file on
    disk must be covered by the spec's datas list (a file entry, or
    inside a datas directory entry);
  * public/fonts/ must contain exactly the known font files (a stray
    file there would otherwise be swept into the bundle silently,
    because the spec copies the whole fonts/ directory);
  * every datas source the spec lists must exist on disk.

Run from the tree root:  python desktop/check_drift.py
Exit 0 = covered; exit 1 = drift found (prints the offending files).
build.bat runs this before PyInstaller, so a drift fails the build
instead of shipping a broken EXE. The CI workflow inherits the check
because it runs build.bat.
"""
import ast
import os
import sys

TREE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(TREE_ROOT, "desktop", "studyflow.spec")

KNOWN_FONTS = {"Vazirmatn.woff2", "Inter.woff2",
               "MaterialSymbolsRounded.woff2"}


def _join_to_rel(node):
    """os.path.join(TREE_ROOT, 'a', 'b') -> 'a/b';
    os.path.join(DESKTOP_DIR, 'x') -> 'desktop/x'. None otherwise."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return os.path.normpath(node.value)
    if not (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "join"):
        return None
    base = None
    parts = []
    for arg in node.args:
        if isinstance(arg, ast.Name) and arg.id in ("TREE_ROOT", "DESKTOP_DIR"):
            base = arg.id
        elif isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            parts.append(arg.value)
        else:
            return None
    if base is None:
        return None
    if base == "DESKTOP_DIR":
        parts = ["desktop"] + parts
    return os.path.normpath(os.path.join(*parts))


def spec_datas_sources():
    """Datas source paths from the spec's Analysis(datas=[...]),
    relative to the tree root. collect_all() output is third-party
    and ignored."""
    with open(SPEC, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    sources = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "Analysis"):
            continue
        for kw in node.keywords:
            if kw.arg != "datas":
                continue
            value = kw.value
            # datas=[...] + _webview_datas [+ _tz_datas ...]: unwind
            # any left-nested Add chain to reach the literal list.
            # collect_all() output is third-party and ignored.
            while isinstance(value, ast.BinOp) and isinstance(
                    value.op, ast.Add):
                value = value.left
            if not isinstance(value, ast.List):
                continue
            for elt in value.elts:
                if not (isinstance(elt, ast.Tuple) and elt.elts):
                    continue
                rel = _join_to_rel(elt.elts[0])
                if rel:
                    sources.add(rel)
    return sources


def required_files():
    """Every on-disk code/data file the frozen app needs from srv/
    and public/ (root files are covered by build.bat's existence
    check instead). Recursive: a new subdirectory of srv/ or public/
    is covered too. public/*.json is covered (DSK-20: exams.json and
    testbook-seed.json were in the spec but invisible to this check).
    public/data.json and public/testbook.json are DELIBERATELY
    excluded: they are not bundled (forbidden basenames, never read
    at runtime — see the spec) and must never be added here."""
    req = set()
    srv = os.path.join(TREE_ROOT, "srv")
    for root, dirs, files in os.walk(srv):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            if name.endswith(".py"):
                req.add(os.path.relpath(os.path.join(root, name),
                                       TREE_ROOT))
    pub = os.path.join(TREE_ROOT, "public")
    for root, dirs, files in os.walk(pub):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            if name.endswith((".js", ".css", ".html", ".json")):
                if root == pub and name in EXCLUDED_PUBLIC_JSON:
                    continue
                req.add(os.path.relpath(os.path.join(root, name),
                                       TREE_ROOT))
    fonts = os.path.join(pub, "fonts")
    for name in os.listdir(fonts):
        req.add(os.path.join("public", "fonts", name))
    return req


# public/*.json files that are deliberately NOT in the frozen bundle
# (see required_files()): the shipped programme seed is root
# data.json, and testbook.json is legacy user data — neither is read
# at runtime, and both basenames are on the build guard's forbidden
# list, so including them in the spec would trip the guard.
EXCLUDED_PUBLIC_JSON = {"data.json", "testbook.json"}


def main():
    sources = spec_datas_sources()

    def covered(rel):
        if rel in sources:
            return True
        parts = rel.split(os.sep)
        for i in range(1, len(parts)):
            if os.path.join(*parts[:i]) in sources:
                return True
        return False

    problems = []
    for rel in sorted(required_files()):
        if not covered(rel):
            problems.append("MISSING FROM SPEC: " + rel)
    fonts_dir = os.path.join(TREE_ROOT, "public", "fonts")
    for name in sorted(os.listdir(fonts_dir)):
        if name not in KNOWN_FONTS:
            problems.append("UNEXPECTED FILE IN public/fonts/: " + name)
    for rel in sorted(sources):
        if not os.path.exists(os.path.join(TREE_ROOT, rel)):
            problems.append("SPEC LISTS MISSING FILE: " + rel)

    if problems:
        print("SPEC DRIFT — desktop/studyflow.spec does not match the tree:")
        for p in problems:
            print("  " + p)
        print("Add the file to desktop/studyflow.spec (and to")
        print("tools/make_release.py APP_FILES if it ships in the web zip).")
        return 1
    print("SPEC DRIFT CHECK OK — spec covers all srv/*.py, public/* and fonts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
