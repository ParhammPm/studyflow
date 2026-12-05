#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""desktop/smoke_test.py — headless smoke test for a BUILT StudyFlow
desktop bundle (P1, 5 Dec 2026, phase 2 — DSK-05).

Before this script, the CI build only checked that the expected files
EXIST (24 files in build.bat / the workflow). A bundle with an empty
`collect_all("webview")`, a missing hidden import, or a broken spec
would pass that check and go straight to the release. This script
actually RUNS the built exe and proves it serves.

Modes
-----
* ``--mode server`` (default; the CI gate): run
  ``StudyFlow.exe --server`` with a throwaway KONKUR_DATA_DIR, poll
  /api/health until it answers, check /api/version (version matches
  --expected-version, and frozen==true on Windows), then terminate
  the process and check port 8765 is freed. No GUI, no WebView2
  needed — deterministic on a headless CI runner. This validates the
  frozen bundle end to end: the Python runtime, the server entry
  point, every srv/*.py and public/* file the server loads.
* ``--mode full`` (manual / stage-3 runs): run ``StudyFlow.exe``
  with no arguments (the real launcher path: mutex -> UI imports ->
  port probe -> spawn -> window). Poll /api/health, then require the
  process to still be alive after a short settle period (the window
  is open), then terminate the launcher and check the port is freed.
  Needs a working window/WebView2 runtime — on a machine without it
  the launcher exits with its WebView2 message and this mode FAILS
  (that is the correct signal there, not a skip: the bundle cannot
  show its window). Use --mode server on headless machines.

Safety rules
------------
* The test NEVER kills a process it did not start, and never touches
  real user data: KONKUR_DATA_DIR is a fresh temp dir, removed at
  the end (on failure it is kept and its path printed, for diagnosis).
* If port 8765 is busy at the start, the test FAILS immediately with
  a clear message instead of waiting or killing the occupant.
* Exit codes: 0 PASS, 1 FAIL. The output always ends with one
  ``SMOKE <mode>: PASS`` or ``SMOKE <mode>: FAIL - <reason>`` line.

The installer (StudyFlow-Setup-*.exe) is NOT smoked here: installing
it on the CI runner (silent install + run + uninstall) is future CI
work, not part of this step (see the phase-2 build log, DSK-05).

Usage (Windows CI):
  python desktop\\smoke_test.py --mode server ^
      --exe dist\\StudyFlow\\StudyFlow.exe ^
      --expected-version 1.11.95
Usage (Linux, testing this script itself against a shim exe):
  python3 desktop/smoke_test.py --mode server --exe /tmp/fake-exe
  (the shim must accept "--server" and serve on 8765; see the
  phase-2 build log for the shim used on this VM).
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

HOST = "127.0.0.1"
PORT = 8765
HEALTH_URL = "http://127.0.0.1:8765/api/health"
VERSION_URL = "http://127.0.0.1:8765/api/version"
SERVER_LOG_NAME = "studyflow-server.log"


def tree_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_version():
    try:
        with open(os.path.join(tree_root(), "version.json"),
                  encoding="utf-8") as f:
            return str(json.load(f).get("version") or "")
    except Exception:
        return ""


def port_free():
    try:
        with socket.create_connection((HOST, PORT), timeout=1.0):
            return False
    except OSError:
        return True


def wait_port_free(timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if port_free():
            return True
        time.sleep(0.25)
    return False


def get_json(url, timeout=2.0):
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def wait_health(timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = get_json(HEALTH_URL, timeout=2.0)
        if data is not None and data.get("ok"):
            return True
        time.sleep(0.5)
    return False


def pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def stop_process(proc, timeout=10.0):
    """Terminate, grace, kill. Returns the exit code (or None)."""
    if proc.poll() is not None:
        return proc.poll()
    try:
        proc.terminate()
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.kill()
        return proc.wait(timeout=5.0)
    except Exception:
        return proc.poll()


def log_tail(data_dir, lines=30):
    path = os.path.join(data_dir, SERVER_LOG_NAME)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            all_lines = f.read().splitlines()
        return "\n".join(all_lines[-lines:])
    except OSError:
        return "(no server log at {})".format(path)


def fail(mode, reason, data_dir=None, proc=None):
    if proc is not None:
        stop_process(proc)
    print("SMOKE {}: FAIL - {}".format(mode, reason))
    if data_dir:
        tail = log_tail(data_dir)
        if tail:
            print("  --- studyflow-server.log (tail) ---")
            print(tail)
            print("  --- end log tail ---")
    return 1


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Headless smoke test for a built StudyFlow exe.")
    ap.add_argument("--exe", default=None,
                    help="Path to StudyFlow.exe "
                         "(default: dist/StudyFlow/StudyFlow.exe "
                         "under the tree root)")
    ap.add_argument("--expected-version", default=None,
                    help="Version /api/version must report "
                         "(default: version.json)")
    ap.add_argument("--mode", choices=("server", "full"),
                    default="server",
                    help="'server': run <exe> --server (headless, "
                         "the CI gate). 'full': run <exe> with no "
                         "args (real launcher + window path).")
    ap.add_argument("--timeout", type=float, default=60.0,
                    help="Seconds to wait for /api/health (default 60)")
    ap.add_argument("--settle", type=float, default=5.0,
                    help="Full mode only: seconds the process must "
                         "stay alive after health answers (default 5)")
    ap.add_argument("--require-frozen", action="store_true",
                    default=None,
                    help="Require /api/version frozen==true "
                         "(default: on win32 only)")
    ap.add_argument("--no-require-frozen", action="store_true",
                    help="Do not require frozen==true even on win32")
    args = ap.parse_args(argv)
    mode = args.mode

    exe = args.exe or os.path.join(
        tree_root(), "dist", "StudyFlow", "StudyFlow.exe")
    if not os.path.isfile(exe):
        print("SMOKE {}: FAIL - exe not found: {}".format(mode, exe))
        return 1
    expected = args.expected_version or read_version()
    require_frozen = args.require_frozen
    if require_frozen is None:
        require_frozen = (sys.platform == "win32"
                          and not args.no_require_frozen)

    if not port_free():
        print("SMOKE {}: FAIL - port 8765 is already in use before the "
              "smoke run; close the program using it and re-run "
              "(this test never kills another process).".format(mode))
        return 1

    data_dir = tempfile.mkdtemp(prefix="studyflow-smoke-")
    env = dict(os.environ, KONKUR_DATA_DIR=data_dir)
    cmd = [exe, "--server"] if mode == "server" else [exe]
    print("SMOKE {}: running {} (data dir {})".format(
        mode, " ".join(cmd), data_dir))
    proc = None
    ok = False
    try:
        proc = subprocess.Popen(cmd, env=env,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
    except Exception as exc:
        return fail(mode, "could not start {}: {}".format(exe, exc),
                    data_dir=data_dir)
    try:
        if not wait_health(args.timeout):
            rc = proc.poll()
            detail = ("process exited with code {} before /api/health "
                      "answered".format(rc) if rc is not None else
                      "/api/health did not answer within {} s"
                      .format(int(args.timeout)))
            if mode == "full":
                detail += (" (no window appeared — on a machine without "
                           "the WebView2 runtime the launcher exits here "
                           "with its WebView2 message; --mode server "
                           "still validates the bundle)")
            return fail(mode, detail, data_dir=data_dir, proc=proc)

        ver = get_json(VERSION_URL, timeout=2.0)
        if not isinstance(ver, dict) or not ver.get("version"):
            return fail(mode, "/api/version did not answer with a "
                        "version dict: {!r}".format(ver),
                        data_dir=data_dir, proc=proc)
        if expected and ver.get("version") != expected:
            return fail(mode, "version mismatch: /api/version says "
                        "{!r}, expected {!r}".format(ver.get("version"),
                                                     expected),
                        data_dir=data_dir, proc=proc)
        if require_frozen and ver.get("frozen") is not True:
            return fail(mode, "/api/version frozen={!r}, expected true "
                        "for a frozen build".format(ver.get("frozen")),
                        data_dir=data_dir, proc=proc)
        print("SMOKE {}: health OK, version={} frozen={}".format(
            mode, ver.get("version"), ver.get("frozen")))

        if mode == "full":
            time.sleep(args.settle)
            if proc.poll() is not None:
                return fail(mode, "the launcher exited (code {}) "
                            "during the {} s settle period — the window "
                            "did not stay open".format(
                                proc.poll(), args.settle),
                            data_dir=data_dir, proc=proc)
            print("SMOKE full: process still alive after {} s settle "
                  "(window open)".format(args.settle))

        rc = stop_process(proc)
        print("SMOKE {}: process stopped (exit code {})".format(mode, rc))
        if not wait_port_free(timeout=15.0):
            return fail(mode, "port 8765 still busy 15 s after "
                        "stopping the process (orphan server?)",
                        data_dir=data_dir)
        print("SMOKE {}: PASS".format(mode))
        ok = True
        return 0
    finally:
        if proc is not None and proc.poll() is None:
            stop_process(proc)
        if ok:
            # Success: throw the temp data dir away.
            shutil.rmtree(data_dir, ignore_errors=True)
        else:
            # Failure (or a leaked port): keep the data dir + log.
            print("SMOKE {}: data dir kept for diagnosis: {}"
                  .format(mode, data_dir))


if __name__ == "__main__":
    sys.exit(main())
