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
  the process and check the port is freed. No GUI, no WebView2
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

Port (1.11.104): --port N wins, then the KONKUR_PORT env var, else
8765 (same rule as srv/common.py resolve_port). CI runs on test port
18765: the GitHub runner has a squatter on 8765 (accepts TCP but
never answers /api/health — CI run #20 failed twice the same way),
so the smoke + runtime tests run the whole desktop stack on 18765.
The port travels to the child in the KONKUR_PORT env var, NEVER as
a --port argument: the frozen EXE drops --port args (launcher.py
sets sys.argv = ["server.py"] in --server mode). The product
default stays 8765.

Stuck listener (1.11.106, CI #22): the same stuck listener killed
run #22 on 18765 — the built EXE --server exited 1 at the pre-bind
probe ("listener exists but /api/health timed out"). The gate in
main() now uses test_port_utils.clear_stuck_own_backend(): a stuck
process provably OUR OWN backend is stopped and the run retried
once; a healthy server or a foreign occupant fails the run with
the occupant's identity named. port_free() no longer treats a
connect timeout as "free" (the 1.11.104 flaw: socket.timeout is an
OSError) — see desktop/test_port_utils.py.

Safety rules
------------
* The test NEVER kills a process it did not start — EXCEPT a stuck
  process provably our own backend (1.11.106): when the port is
  busy at the start, clear_stuck_own_backend() stops a stuck
  StudyFlow --server leftover and retries once; a healthy server or
  a foreign occupant fails the run with its identity named instead.
* If the port is busy at the start, the test FAILS immediately with
  a clear message instead of waiting — unless the occupant is a
  stuck own backend (see above).
* wait_health fails fast when the child already exited (1.11.104):
  the old loop waited the full 60 s timeout on a dead process (CI
  #20 wasted ~50 s there after the probe killed the child).
* Exit codes: 0 PASS, 1 FAIL. The output always ends with one
  ``SMOKE <mode>: PASS`` or ``SMOKE <mode>: FAIL - <reason>`` line.

The installer (StudyFlow-Setup-*.exe) is NOT smoked here: installing
it on the CI runner (silent install + run + uninstall) is future CI
work, not part of this step (see the phase-2 build log, DSK-05).

Usage (Windows CI):
  python desktop\\smoke_test.py --mode server ^
      --exe dist\\StudyFlow\\StudyFlow.exe ^
      --expected-version 1.11.95 --port 18765
Usage (Linux, testing this script itself against a shim exe):
  python3 desktop/smoke_test.py --mode server --exe /tmp/fake-exe
  (the shim must accept "--server" and serve on the --port given
  (default 8765); see the phase-2 build log for the shim used on
  this VM).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

# Shared port-owner helpers (1.11.106, CI #22): classify_port,
# clear_stuck_own_backend and the "provably our own backend" check
# live in desktop/test_port_utils.py so the smoke test and the
# runtime tests agree with the launcher on what may be stopped.
# The import works when run as `python desktop/smoke_test.py`
# (script dir on sys.path) and when imported by the in-repo tests
# (desktop/ on sys.path); the fallback covers `python -m` runs.
try:
    import test_port_utils
except ImportError:  # pragma: no cover - path fallback
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_port_utils

HOST = "127.0.0.1"
# 1.11.104 (CI #20): the CI test port. The GitHub runner has a
# squatter on 8765 (accepts TCP but never answers /api/health — two
# fresh runners failed the in-build smoke test the same way), so the
# CI smoke + runtime tests run the whole desktop stack on 18765.
# The product default stays 8765.
TEST_PORT = 18765
PORT = 8765
HEALTH_URL = "http://127.0.0.1:8765/api/health"
VERSION_URL = "http://127.0.0.1:8765/api/version"
SERVER_LOG_NAME = "studyflow-server.log"


def resolve_port(argv_port=None):
    """Port this run tests: --port N wins, then the KONKUR_PORT env
    var, else 8765. Invalid values fall back to 8765 (same rule as
    srv/common.py resolve_port)."""
    if argv_port is not None:
        return argv_port if 1 <= argv_port <= 65535 else 8765
    try:
        p = int(str(os.environ.get("KONKUR_PORT") or "").strip())
    except (TypeError, ValueError):
        return 8765
    return p if 1 <= p <= 65535 else 8765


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
    # 1.11.106 (CI #22): the shared classify_port() — a connect
    # TIMEOUT is NOT "free" (the old local version returned True
    # on any OSError, so a silent listener read as "free" and the
    # smoke test spawned straight into the stuck port).
    return test_port_utils.port_free(PORT)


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


def wait_health(timeout, proc=None):
    deadline = time.time() + timeout
    while time.time() < deadline:
        # 1.11.104: fail fast when the child already exited — the old
        # loop waited the full timeout on a dead process (CI #20
        # wasted ~50 s here after the probe killed the child).
        if proc is not None and proc.poll() is not None:
            return False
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
    ap.add_argument("--port", type=int, default=None,
                    help="Port to run the server on (default: "
                         "KONKUR_PORT env, else 8765). CI uses 18765: "
                         "the GitHub runner has a squatter on 8765 "
                         "(CI #20). The port is passed to the child "
                         "via KONKUR_PORT, never as --port: the frozen "
                         "EXE drops --port args (launcher.py sets "
                         "sys.argv = [\"server.py\"] in --server mode).")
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

    # Resolve the port once; every helper below reads the module
    # globals, so point them at the resolved port (1.11.104).
    global PORT, HEALTH_URL, VERSION_URL
    port = resolve_port(args.port)
    PORT = port
    HEALTH_URL = "http://127.0.0.1:%d/api/health" % port
    VERSION_URL = "http://127.0.0.1:%d/api/version" % port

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

    # 1.11.106 (CI #22): clear the port first. A stuck process
    # provably our own backend is stopped and the run retried once;
    # a healthy server or a foreign occupant fails the run with the
    # occupant's identity named — the run #22 failure ("a program
    # is already listening on 18765 but does not answer") named
    # nobody, so the cause could not be found from the log.
    cleared, clear_detail = \
        test_port_utils.clear_stuck_own_backend(port)
    if not cleared:
        print("SMOKE {}: FAIL - port {} is occupied: {}".format(
            mode, port, clear_detail))
        return 1
    if clear_detail.startswith("stopped stuck own backend"):
        print("SMOKE {}: {}".format(mode, clear_detail))

    data_dir = tempfile.mkdtemp(prefix="studyflow-smoke-")
    # KONKUR_PORT carries the port to the child: the frozen EXE drops
    # --port args, and the launcher (1.11.104) honours KONKUR_PORT
    # for its own probe too, so --mode full works on the test port.
    env = dict(os.environ, KONKUR_DATA_DIR=data_dir,
               KONKUR_PORT=str(port))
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
        if not wait_health(args.timeout, proc):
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
            return fail(mode, "port {} still busy 15 s after "
                        "stopping the process (orphan server?)"
                        .format(port),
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
