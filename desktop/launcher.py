#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""StudyFlow desktop launcher (packaging layer, v1.11.95 + P0 desktop
lifecycle, 5 Dec 2026; false-port fix 1.11.97, 5 Dec 2026 — five-state
port probe, probe-error classification, one JSON probe-event line per
final decision, unique first lines for the fatal dialogs, server-log
tail in the startup-failure dialogs; see §5 of
~/workspace/.scratch/studyflow-false-port-root-cause.md).

Starts the EXISTING StudyFlow server (server.py, unchanged) as a child
process, waits for its /api/health endpoint, then shows the app in a
native pywebview window (WebView2 / Edge Chromium backend on Windows).

This file contains NO application logic: it does not reimplement the
server, the data layer, sync or updates. It only launches, watches and
shuts down the server process. The app itself is server.py + srv/ +
public/, exactly as shipped in the web zip.

Startup order (P0, 5 Dec 2026 — the order is the fix)
-----------------------------------------------------
1. Single-instance mutex.
2. UI imports FIRST (``import webview`` and anything else the window
   needs): if the UI cannot even be imported, the launcher dies with
   a clear message BEFORE any server child exists. The 4 Dec failure
   was exactly this order inverted — a server child was spawned, then
   the launcher died on ``import webview`` (pywebview files wiped by
   the in-app updater), leaving an orphan server holding port 8765.
   No code path in this file spawns a child and then dies on a UI
   error.
2b. Boot-integrity pre-check (P1, phase 2, DSK-03 mitigation): the
   files without which the server cannot start at all are verified
   before any spawn, so a half-wiped tree fails with the missing
   filenames instead of a generic "server did not answer".
3. Port probe with health-check-attach (see below).
4. Spawn the server child only when the port is free — telling it
   the launcher PID so the child can exit by itself if the launcher
   is hard-killed (parent watchdog, P1, DSK-01) and a one-time health
   token so wait_ready() can prove the answering process is our child
   (P2, DSK-07); wait for /api/health.
5. Native window. While it is up, a watcher thread reports it if the
   owned server child dies mid-session (P2, DSK-06). On every exit
   path the owned server child is stopped: first asked to shut down
   cleanly (POST /api/shutdown, P3, APP-06), then terminated
   (terminate -> grace -> kill); a backend the launcher did NOT start
   is never terminated.

Modes
-----
* Dev (from source):  ``python desktop/launcher.py``  (or
  ``python desktop/launcher.py --dev`` for a debug webview + server
  logs on the console). The server runs as
  ``[sys.executable, "-u", <tree>/server.py]``.
* Frozen (PyInstaller one-directory): the launcher is StudyFlow.exe
  (windowed, no console). There is no separate ``python`` on the target
  machine, so the server runs as a re-exec of the launcher itself:
  ``[sys.executable, "--server"]``. The ``--server`` branch below
  redirects stdout/stderr to a log file in the data dir and then
  executes server.py as ``__main__`` via runpy, i.e. the exact same
  startup block server.py runs under ``python server.py``.
  (Why not a second frozen server.exe? One binary to ship/sign/update
  instead of two, no duplicated Python runtime, and the subprocess
  model is identical in both modes. Rejected alternative documented in
  desktop/README.md.)

Safety rules (do not weaken them)
---------------------------------
* Localhost only: the server binds 127.0.0.1:8765 by default
  (server.py / srv/common.py PORT). The launcher reads KONKUR_PORT
  when it is explicitly set (the CI harness runs the whole stack
  on test port 18765 — the GitHub runner has a squatter on 8765,
  CI run #20) and never sets it itself. The Google OAuth redirect
  is http://127.0.0.1:8765/oauth/callback
  (srv/google_sync.py GOOGLE_REDIRECT_URI) and depends on that port.
* Port already occupied: the launcher probes the port BEFORE starting
  anything and asks the occupant WHO it is (GET /api/health +
  GET /api/version, plus the owning process PID). If it is a healthy
  StudyFlow backend, the launcher ATTACHES to it — opens the window
  on the existing backend and starts no second server (this is what
  makes a leftover orphan server recoverable instead of fatal). If
  it is anything else, the launcher shows a clear error naming the
  PID/process and exits. It NEVER kills another process and NEVER
  silently attaches to an unrelated service answering on that port.
  A backend the launcher attached to is never terminated on exit —
  it was not started by this launcher.
* Single instance: a named Windows mutex (``Global\\StudyFlowSingleInstance``
  — version-independent on purpose, so a second copy of ANY version
  is caught; a session-local mutex of the same name is the fallback
  when a standard user cannot create the Global\\ object). A second
  launch focuses the open window, shows a message and exits.
* External links: anything that is not http(s)://127.0.0.1:<PORT>/*
  opens in the user's DEFAULT browser (webbrowser.open), never inside
  the app window. This covers the Google sign-in URL (app.js
  openAuthUrl() first tries window.open() — the launcher overrides
  window.open so the fallback navigation of the app view itself never
  fires) and the class join links (target="_blank"). The OAuth flow
  still completes: Google redirects to 127.0.0.1:8765/oauth/callback,
  the server exchanges the code server-side and shows its plain
  result page in the browser; the user closes that tab and returns
  to the app. Known limitation, see _EXTERNAL_LINK_JS note below.
* Clean shutdown: closing the window first asks the server to stop
  cleanly (POST /api/shutdown — the only graceful path on Windows,
  where terminate() is an immediate TerminateProcess, DSK-17), then
  terminates it (terminate, 5 s grace, then kill) so no orphan
  python/StudyFlow process is left behind. atexit + finally both
  enforce it. A hard kill of the launcher itself (Task Manager "End
  task", a crash, power loss) runs no cleanup in this process — but
  the child now watches the launcher PID and exits by itself within
  ~5 s (parent watchdog, P1, DSK-01; see run_server_process()).
  Residual: the milliseconds before the watchdog arms, and PID reuse
  (if the dead launcher's PID is recycled before the next check, the
  child stays — the next launch still recovers via
  health-check-attach). A child that dies on its own mid-session is
  reported by the watcher thread (DSK-06), which shows a dialog
  instead of leaving a dead window.
* No console in production: the frozen exe is built windowed
  (console=False in the .spec); the server child is started with
  CREATE_NO_WINDOW and its output goes to a log file in the data dir.
* User data is NEVER touched by this launcher: it only reads
  version.json. All data lives in %APPDATA%\\KonkurApp (or
  $KONKUR_DATA_DIR) exactly as server.py resolves it.

In-app auto-update is NOT compatible with the frozen build
-----------------------------------------------------------
srv/update.py install_update_zip() wipes the app folder (BASE) and
extracts a web release zip over it, and schedule_restart() re-launches
via ``python -u server.py``. Under PyInstaller BASE is the temporary
``sys._MEIPASS`` extraction dir and there is no ``python`` on the
machine, so an in-app install would destroy the running extraction
and then fail to restart. Since the P0 desktop-lifecycle fix (5 Dec
2026) the updater is NEUTRALISED in frozen builds instead of merely
documented as "do not use": the server refuses the update
install/rollback/check endpoints when ``sys.frozen`` is set
(server.py), the 10 s startup manifest check is skipped
(srv/update.py update_startup_check), and the Backup-tab update
buttons are disabled in the UI (public/app.js, gated on the
``frozen`` field of /api/version). Desktop updates happen ONLY via
the installer (run the new StudyFlow-Setup.exe; see desktop/README.md
"Updates" and the rollback section). The web build is unaffected:
when ``sys.frozen`` is not set, every update path behaves exactly
as before.

Exit codes: 0 clean exit, 1 startup/runtime error, 2 already running.
"""
import atexit
import datetime
import errno
import json
import os
import runpy
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error
import webbrowser

HOST = "127.0.0.1"


def _resolve_launcher_port(environ=None):
    """Effective desktop port (1.11.104): KONKUR_PORT wins when
    explicitly set, else 8765. Same validation as srv/common.py
    resolve_port (int, 1..65535, else the default). The launcher
    NEVER sets KONKUR_PORT itself — the default on a real machine is
    8765 (the OAuth redirect is registered for 8765 only). The CI
    harness sets KONKUR_PORT=18765 so the smoke + runtime tests run
    the whole desktop stack on a test port instead of colliding with
    the GitHub-runner squatter on 8765 (CI run #20 failed twice the
    same way). `environ` is injectable so tests can resolve without
    touching os.environ."""
    env = os.environ if environ is None else environ
    try:
        p = int(str(env.get("KONKUR_PORT") or "").strip())
    except (TypeError, ValueError):
        return 8765
    return p if 1 <= p <= 65535 else 8765


PORT = _resolve_launcher_port()
HEALTH_URL = "http://127.0.0.1:{}/api/health".format(PORT)
# 1.11.103: /api/version as a module-level URL (was hardcoded inside
# fetch_version) so the stuck-backend recovery can be tested against
# a different port by patching the three URL/port constants together.
VERSION_URL = "http://127.0.0.1:{}/api/version".format(PORT)
# P3 (5 Dec 2026, phase 3, DSK-18): 30 s -> 60 s. A first launch on a
# slow/cold machine (Defender scanning the ~30 MB bundle) could take
# longer than 30 s, and the launcher then killed a healthy but slow
# server as "did not answer". 60 s is still a bounded wait.
HEALTH_TIMEOUT_S = 60.0
HEALTH_POLL_S = 0.5
SERVER_STOP_GRACE_S = 5.0
APP_TITLE = "StudyFlow"
WINDOW_WIDTH = 1600
WINDOW_HEIGHT = 900
WINDOW_MIN_SIZE = (1280, 720)
MUTEX_NAME = "Global\\StudyFlowSingleInstance"
# Session-local fallback when the Global\ object cannot be created
# (standard users normally lack SeCreateGlobalPrivilege).
LOCAL_MUTEX_NAME = "StudyFlowSingleInstance"
WEBVIEW2_DOWNLOAD_URL = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
SERVER_LOG_NAME = "studyflow-server.log"
LAUNCHER_LOG_NAME = "studyflow-launcher.log"

# ---------------------------------------------------------------- paths

def is_frozen():
    """True when running from a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def app_root():
    """Tree root: the PyInstaller extraction dir when frozen, else the
    parent of desktop/ (the checkout / release tree root)."""
    if is_frozen():
        return sys._MEIPASS  # noqa: SLF001  (documented PyInstaller API)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_version():
    """Single source of truth: version.json next to server.py.
    Returns e.g. "1.11.94", or "dev" when unreadable."""
    try:
        with open(os.path.join(app_root(), "version.json"),
                  encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("version"):
            return str(data["version"])
    except Exception:
        pass
    return "dev"


def resolve_data_dir():
    """Same rule as srv/common.py resolve_data_dir() (duplicated here
    on purpose: the launcher must not import srv before the server
    exists — in dev mode the import would work, in frozen mode the
    path layout differs; the rule itself is three lines)."""
    override = os.environ.get("KONKUR_DATA_DIR")
    if override:
        return override
    appdata = os.environ.get("APPDATA")
    if appdata:
        return os.path.join(appdata, "KonkurApp")
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support",
                            "KonkurApp")
    return os.path.join(home, ".local", "share", "KonkurApp")


def log_path(name):
    try:
        d = resolve_data_dir()
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, name)
    except Exception:
        return os.path.join(os.path.expanduser("~"), name)


def _rotate_server_log():
    """P3 (5 Dec 2026, phase 3, DSK-27): studyflow-server.log is
    append-only and never rotated. Before opening it for a new run,
    move a log over 1 MB aside to studyflow-server.log.1 (one
    generation kept). Best effort — a failure never blocks startup."""
    try:
        path = log_path(SERVER_LOG_NAME)
        if os.path.exists(path) and os.path.getsize(path) > 1024 * 1024:
            try:
                os.replace(path, path + ".1")
            except OSError:
                pass
    except Exception:
        pass


_LOGGED_ONCE = set()


def _log_launcher_once(key, message):
    """Append one warning line to the launcher log (best effort, once
    per key per process) and to stderr. Never raises. Used for
    non-fatal problems the user would otherwise never see (the frozen
    build has no console) — e.g. a link guard that failed to install
    (DSK-15)."""
    if key in _LOGGED_ONCE:
        return
    _LOGGED_ONCE.add(key)
    line = "StudyFlow launcher: {}\n".format(message)
    try:
        with open(log_path(LAUNCHER_LOG_NAME), "a",
                  encoding="utf-8", errors="replace") as f:
            f.write(line)
    except Exception:
        pass
    try:
        print(line, end="", file=sys.stderr)
    except Exception:
        pass


def log_probe_event(event):
    """Append ONE JSON decision line to studyflow-launcher.log (best
    effort — never blocks startup, never raises).

    False-port fix (1.11.97, §5.3 of the root-cause report): in
    1.11.94/1.11.96 a "Port In Use" dialog was the ONLY record of
    which branch fired, and its verbatim text was never stored, so
    the next such report could not be judged afterwards. main()
    calls this BEFORE showing any final dialog (and before spawning
    on the free path), with these fields:
      ts (local ISO), version, decision, port_in_use (bool, or None
      when the port was not probed on this path), probe_error (short
      error name such as ECONNREFUSED / timeout, or None),
      health (the observed /api/health dict or None),
      version_answer (the observed /api/version dict or None),
      pid, process, child_pid, child_exit_code, detail (short text).
    Decision values: free_spawn, studyflow_attach, foreign,
    foreign_recovered, foreign_after_recovery, startup_failed,
    health_check_failed, spawn_failed, already_running_mutex,
    ui_import_failed, boot_tree_missing, server_down_mid_session,
    window_open_failed.
    """
    try:
        record = {
            "ts": datetime.datetime.now().astimezone().isoformat(),
            "version": read_version(),
            "decision": event.get("decision"),
            "port_in_use": event.get("port_in_use"),
            "probe_error": event.get("probe_error"),
            "health": event.get("health"),
            "version_answer": event.get("version_answer"),
            "pid": event.get("pid"),
            "process": event.get("process"),
            "child_pid": event.get("child_pid"),
            "child_exit_code": event.get("child_exit_code"),
            "detail": event.get("detail"),
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        try:
            with open(log_path(LAUNCHER_LOG_NAME), "a",
                      encoding="utf-8", errors="replace") as f:
                f.write(line)
        except Exception:
            pass
        try:
            print("StudyFlow launcher probe: {}".format(line),
                  end="", file=sys.stderr)
        except Exception:
            pass
    except Exception:
        pass


def tail_server_log(n=10):
    """Last n lines of studyflow-server.log for Startup Failed /
    Health Check Failed dialogs (false-port fix 1.11.97, §5.4): the
    windowed exe user cannot easily reach %APPDATA%, so "check the
    log" alone is not enough. Best effort; when the server never
    wrote anything, the placeholder says so instead of failing."""
    try:
        with open(log_path(SERVER_LOG_NAME),
                  encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        tail = lines[-n:] if lines else []
        if not tail:
            return "(log empty — server never wrote anything)"
        return "\n".join(tail)
    except Exception:
        return "(log empty — server never wrote anything)"


# ---------------------------------------------------------------- errors

def show_error(title, message):
    """Show a fatal error where the user can see it. Windowed frozen
    builds have no console, so a GUI dialog is mandatory there.
    Windows: ctypes MessageBoxW (no extra dependency). Other
    platforms: tkinter if available, else stderr."""
    text = "{}\n\n{}".format(title, message)
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)
            return
        except Exception:
            pass
    try:
        import tkinter
        from tkinter import messagebox
        root = tkinter.Tk()
        root.withdraw()
        messagebox.showerror(title, message)
        root.destroy()
        return
    except Exception:
        pass
    print("ERROR: {}".format(text), file=sys.stderr)


def fatal(message, code=1):
    show_error(APP_TITLE, message)
    raise SystemExit(code)


# ------------------------------------------------------- single instance

def acquire_single_instance():
    """Return a handle/object to keep alive for the process lifetime,
    or None when another StudyFlow instance already holds the lock.
    Windows: a named mutex (works across user sessions for the same
    machine when Global\\ is used; falls back to a session-local
    mutex of the same name when creation of the global one is
    denied — a standard (non-admin) user normally lacks the
    privilege to create Global\\ objects, and this installer is
    per-user). Other platforms (dev only):
    an flock'd lock file in the temp dir.
    Sets SINGLE_INSTANCE_SCOPE ("global" / "local" / "file" /
    "unavailable") so the exit-2 message can say where the other
    copy may live (DSK-31)."""
    global SINGLE_INSTANCE_SCOPE
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
            if not handle:
                # Global\ creation denied: fall back to a
                # session-local mutex instead of giving up.
                handle = kernel32.CreateMutexW(None, False,
                                               LOCAL_MUTEX_NAME)
                if not handle:
                    SINGLE_INSTANCE_SCOPE = "unavailable"
                    return "unavailable"
                SINGLE_INSTANCE_SCOPE = "local"
            else:
                SINGLE_INSTANCE_SCOPE = "global"
            if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                kernel32.CloseHandle(handle)
                return None
            return handle
        except Exception:
            SINGLE_INSTANCE_SCOPE = "unavailable"
            return "unavailable"  # never block startup on a mutex failure
    try:
        import fcntl
        import tempfile
        path = os.path.join(tempfile.gettempdir(),
                            "studyflow-single-instance.lock")
        f = open(path, "w")
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        SINGLE_INSTANCE_SCOPE = "file"
        return f
    except Exception:
        SINGLE_INSTANCE_SCOPE = "unavailable"
        return "unavailable"


# DSK-31: which mutex actually guards this run — the main() exit-2
# message names it, so a user with two signed-in Windows accounts is
# not told to "close the other window" when the other copy lives in
# another session. Set by acquire_single_instance().
SINGLE_INSTANCE_SCOPE = "unknown"


def _title_matches_studyflow(title):
    """True for this app's window titles: "StudyFlow" or
    "StudyFlow <version>". DSK-32: the old code matched the exact
    title of THIS launcher's version, so a running 1.11.94 window was
    invisible to a 1.11.95 launcher and focus silently failed. Pure
    (testable on Linux); the EnumWindows walk below is Windows-only."""
    if not title:
        return False
    return title == "StudyFlow" or title.startswith("StudyFlow ")


def _window_title():
    """The native window title — the same string start_ui() uses."""
    version = read_version()
    return "StudyFlow" if version == "dev" else "StudyFlow {}".format(version)


def focus_existing_window():
    """Best-effort: bring the already-running StudyFlow window to the
    front. Windows only; failures are silent (the caller still shows
    its message). Returns True when a window was found and raised.
    P3 (5 Dec 2026, phase 3, DSK-32): EnumWindows + a "StudyFlow"
    prefix match, not FindWindowW on this launcher's exact versioned
    title — a running older-version window is found too."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []
        cmpfunc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND,
                                     wintypes.LPARAM)

        def _cb(hwnd, lparam):  # noqa: ARG001
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                buf = ctypes.create_unicode_buffer(256)
                if user32.GetWindowTextW(hwnd, buf, 256) > 0 and \
                        _title_matches_studyflow(buf.value):
                    found.append(hwnd)
                    return False  # stop enumerating
            except Exception:
                pass
            return True

        user32.EnumWindows(cmpfunc(_cb), 0)
        if not found:
            return False
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE: un-minimize
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


# ------------------------------------------------------------ port probe
#
# P0 (5 Dec 2026) — health-check-attach. The old code only asked
# "is the port busy?" and then errored. The 4 Dec failure showed why
# that is wrong: a healthy StudyFlow backend can legitimately own the
# port with no launcher window attached to it (orphan --server child
# left behind by the in-app updater's os._exit, or a web-mode
# `python server.py` the user started). Erroring out strands the
# user; the right behaviour is to ATTACH to a backend that proves it
# is StudyFlow, and to refuse — with the owning PID named — only a
# stranger. Identity is the /api/health + /api/version pair (a
# stranger would have to fake both), corroborated by the owning
# process's command line. Nothing here needs a GUI, so the whole
# probe is unit-testable headless on Linux and Windows alike
# (see ~/workspace/.scratch/test_launcher_p0.py).
# The platform branches are confined to find_port_owner_pid() and
# describe_process(); everything above them is platform-independent.

def _classify_probe_error(exc):
    """Short stable name for a connect-probe failure (false-port fix
    1.11.97, §5.1): "ECONNREFUSED" (nothing listens — the port is
    free), "timeout" (a listener with a full backlog, or a black-holed
    connect — NEVER read as "occupied"), or the errno name / exception
    class for anything else."""
    if isinstance(exc, socket.timeout):
        return "timeout"
    err = getattr(exc, "errno", None)
    if err is not None:
        if err == errno.ECONNREFUSED:
            return "ECONNREFUSED"
        name = errno.errorcode.get(err)
        if name:
            return name
    return type(exc).__name__


def _connect_probe():
    """One TCP connect attempt to the desktop port (127.0.0.1:PORT).
    Returns (connected, error): connected True on a successful
    connect; otherwise False and error is the short name from
    _classify_probe_error()."""
    try:
        with socket.create_connection((HOST, PORT), timeout=1.0):
            return True, None
    except OSError as exc:
        return False, _classify_probe_error(exc)


def port_in_use():
    """True when something is already listening on the desktop port.
    (Kept as the boolean view of _connect_probe() for the callers
    that only need yes/no; probe_port() uses _connect_probe()
    directly so it can tell "refused" apart from "timeout/other".)"""
    connected, _error = _connect_probe()
    return connected


# False-port fix (1.11.97, §5.1): how many times an inconclusive
# probe (anything but a clean connect or a clean refusal) is retried,
# and how long to wait between attempts, before probe_port() treats
# the port as spawnable. The spawn is self-correcting — a real
# listener makes the child bind fail and surface as Startup Failed
# with the real bind error — while a false "occupied" would block
# the user forever.
PROBE_RETRY_ATTEMPTS = 3
PROBE_RETRY_DELAY_S = 1.0


def _probe_connect():
    """Connect probe with retries for inconclusive errors. Returns
    (connected, error, attempts): a refusal settles immediately
    (free); a timeout/other error is retried up to
    PROBE_RETRY_ATTEMPTS times, 1 s apart, and still counts as
    "not connected" — the caller decides what that means, but it is
    NEVER "occupied"."""
    error = None
    for attempt in range(1, PROBE_RETRY_ATTEMPTS + 1):
        connected, error = _connect_probe()
        if connected or error == "ECONNREFUSED":
            return connected, error, attempt
        if attempt < PROBE_RETRY_ATTEMPTS:
            time.sleep(PROBE_RETRY_DELAY_S)
    return False, error, PROBE_RETRY_ATTEMPTS


def fetch_json(url, timeout=2.0):
    """GET a JSON object from the local server, or None on any failure
    (connection refused, timeout, non-200, bad JSON, not a dict)."""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def health_ok(timeout=2.0, expected_token=None):
    """True when /api/health answers {"ok": true} — and, when
    expected_token is given, the answer carries that exact token
    (P2, 5 Dec 2026, phase 3, DSK-07: proves the process answering
    is OUR child, not a stranger StudyFlow server that took the port
    in the race window between the port probe and the child bind).
    Without a token (the attach probe) any healthy StudyFlow backend
    counts, as before."""
    data = fetch_json(HEALTH_URL, timeout=timeout)
    if not (data is not None and data.get("ok")):
        return False
    if expected_token is not None:
        return data.get("token") == expected_token
    return True


def fetch_version(timeout=2.0):
    """GET /api/version ({"version", "build_date", "frozen"}) or None."""
    return fetch_json(VERSION_URL, timeout=timeout)


def _linux_port_owner_pid(port):
    """PID owning a 127.0.0.1:port LISTEN socket, via /proc. Best
    effort: None when /proc is unavailable or the socket is not
    found (e.g. owned by another user)."""
    try:
        inodes = set()
        for fname in ("/proc/net/tcp", "/proc/net/tcp6"):
            try:
                with open(fname, encoding="utf-8") as f:
                    lines = f.readlines()[1:]
            except OSError:
                continue
            for line in lines:
                parts = line.split()
                if len(parts) < 10 or parts[3] != "0A":  # LISTEN
                    continue
                local = parts[1]
                try:
                    ip_hex, port_hex = local.rsplit(":", 1)
                    if int(port_hex, 16) != port:
                        continue
                    # 127.0.0.1 is 0100007F little-endian; tcp6 uses
                    # the 128-bit form — accept either loopback form.
                    if ip_hex.upper() not in (
                            "0100007F",
                            "00000000000000000000000001000000"):
                        continue
                except ValueError:
                    continue
                inodes.add(parts[9])
        if not inodes:
            return None
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            fd_dir = os.path.join("/proc", pid, "fd")
            try:
                fds = os.listdir(fd_dir)
            except OSError:
                continue
            for fd in fds:
                try:
                    target = os.readlink(os.path.join(fd_dir, fd))
                except OSError:
                    continue
                if target.startswith("socket:[") and \
                        target[8:-1] in inodes:
                    return int(pid)
    except Exception:
        return None
    return None


def _windows_port_owner_pid(port):
    """PID owning a 127.0.0.1:port LISTEN socket, via netstat -ano.
    Best effort: None when netstat is unavailable or finds nothing."""
    try:
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True,
            timeout=10).stdout or ""
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split()
        # TCP    127.0.0.1:8765    0.0.0.0:0    LISTENING    1234
        if len(parts) != 5 or parts[0] != "TCP":
            continue
        if parts[3] != "LISTENING":
            continue
        if parts[1] not in ("127.0.0.1:{}".format(port),
                            "[::1]:{}".format(port)):
            continue
        try:
            return int(parts[4])
        except ValueError:
            return None
    return None


def find_port_owner_pid(port=None):
    """Owning PID of the 127.0.0.1:port listener, or None (best
    effort — callers must work without it). 1.11.103: the port
    resolves at call time (was a def-time default) so the recovery
    path can be tested against a different port."""
    if port is None:
        port = PORT
    if sys.platform == "win32":
        return _windows_port_owner_pid(port)
    if sys.platform.startswith("linux"):
        return _linux_port_owner_pid(port)
    return None


def describe_process(pid):
    """One-line description of a PID for error messages
    ("python3 server.py (pid 1234)"), or "" when it cannot be read.
    Never raises."""
    if pid is None:
        return ""
    try:
        if sys.platform == "win32":
            out = subprocess.run(
                ["tasklist", "/FI", "PID eq {}".format(pid),
                 "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=10).stdout or ""
            for line in out.splitlines():
                line = line.strip().strip('"')
                if not line:
                    continue
                # "Image Name","PID",... — first field is the exe name.
                name = line.split('","')[0].strip('"')
                if name:
                    return "{} (pid {})".format(name, pid)
            return "pid {}".format(pid)
        cmdline = os.path.join("/proc", str(pid), "cmdline")
        with open(cmdline, "rb") as f:
            raw = f.read()
        args = [a for a in raw.split(b"\x00") if a]
        if args:
            text = b" ".join(args).decode("utf-8", "replace")
            return "{} (pid {})".format(text, pid)
        with open(os.path.join("/proc", str(pid), "comm"),
                  encoding="utf-8") as f:
            return "{} (pid {})".format(f.read().strip(), pid)
    except Exception:
        pass
    return "pid {}".format(pid)


def _read_proc_file(pid, filename, binary=False):
    """Read /proc/<pid>/<filename>, retrying briefly: right after a
    fork the entry can read empty until the child execs, so a single
    read is not reliable evidence. Returns the content, or "" when
    unreadable. Never raises."""
    deadline = time.time() + 2.0
    while True:
        try:
            if binary:
                with open(os.path.join("/proc", str(pid), filename),
                          "rb") as f:
                    data = f.read()
            else:
                with open(os.path.join("/proc", str(pid), filename),
                          encoding="utf-8") as f:
                    data = f.read()
            if data:
                return data
        except Exception:
            pass
        if time.time() >= deadline:
            return b"" if binary else ""
        time.sleep(0.05)


def process_image(pid):
    """Image/exe name of a PID ("StudyFlow.exe", "python.exe"), or ""
    when unreadable. Never raises. Windows: tasklist; other
    platforms: /proc/<pid>/comm."""
    if pid is None:
        return ""
    try:
        if sys.platform == "win32":
            out = subprocess.run(
                ["tasklist", "/FI", "PID eq {}".format(pid),
                 "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=10).stdout or ""
            for line in out.splitlines():
                line = line.strip().strip('"')
                if not line:
                    continue
                name = line.split('","')[0].strip('"')
                if name:
                    return name
            return ""
        return _read_proc_file(pid, "comm").strip()
    except Exception:
        return ""


def process_cmdline(pid):
    """Full command line of a PID, or "" when unreadable. Never
    raises. Windows: PowerShell Get-CimInstance Win32_Process
    (wmic is removed from current Windows 11); other platforms:
    /proc/<pid>/cmdline. This is the evidence the stuck-backend
    recovery needs: the image name alone cannot tell a frozen
    StudyFlow.exe --server child apart from the StudyFlow.exe
    launcher itself."""
    if pid is None:
        return ""
    try:
        if sys.platform == "win32":
            cmd = ["powershell", "-NoProfile", "-NonInteractive",
                   "-Command",
                   "Get-CimInstance Win32_Process -Filter "
                   "\"ProcessId = {}\" | Select-Object -ExpandProperty "
                   "CommandLine".format(int(pid))]
            kwargs = {"capture_output": True, "text": True, "timeout": 15,
                      "creationflags": subprocess.CREATE_NO_WINDOW}
            out = subprocess.run(cmd, **kwargs).stdout or ""
            return out.strip()
        raw = _read_proc_file(pid, "cmdline", binary=True)
        args = [a for a in raw.split(b"\x00") if a]
        return b" ".join(args).decode("utf-8", "replace")
    except Exception:
        return ""


def is_own_backend(image, cmdline):
    """True ONLY when the process is provably our own backend:
      - frozen: image StudyFlow.exe AND "--server" in the command
        line (the launcher itself is StudyFlow.exe WITHOUT --server
        and never listens, so it is excluded);
      - dev: a python image AND "server.py" in the command line.
    Anything else (a stranger on the port, an unreadable process, a
    bare image with no command line) is False — the recovery path
    must refuse, never kill a stranger."""
    image = (image or "").strip().lower()
    cmdline = cmdline or ""
    if image == "studyflow.exe" and "--server" in cmdline:
        return True
    if (image.startswith("python") or image == "python3") \
            and "server.py" in cmdline:
        return True
    return False


def _stop_process_by_pid(pid, timeout_s=10.0):
    """Stop a process by PID (terminate, then kill) and wait until it
    is gone, up to timeout_s. Returns True when the PID no longer
    answers as alive. Never raises. Windows: taskkill /F (the
    launcher has no handle to the foreign child, so terminate/kill
    must go through the OS); POSIX: SIGTERM, then SIGKILL."""
    if pid is None:
        return False
    try:
        if sys.platform == "win32":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(int(pid)), "/F"],
                    capture_output=True, timeout=10)
            except Exception:
                pass
        else:
            import signal
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError:
                pass
    except Exception:
        return False
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not _parent_alive(int(pid)):
            return True
        time.sleep(0.25)
    # One forceful retry on POSIX (SIGKILL), then a final check.
    try:
        if sys.platform != "win32":
            import signal
            os.kill(int(pid), signal.SIGKILL)
    except Exception:
        pass
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if not _parent_alive(int(pid)):
            return True
        time.sleep(0.25)
    return False


def try_recover_stuck_own_backend(probe):
    """Self-heal for a stuck OWN backend on the port (1.11.103).

    The 10 Dec failure: a stuck StudyFlow server held 8765 without
    answering /api/health, the launcher spawned a shadow child that
    could never be reached, and the healthy child was killed while
    the stuck holder survived. This recovers exactly that case — and
    nothing else:
      1. the occupant must NOT answer /api/health as healthy (an
         answering backend is attached to, never killed);
      2. its PID must be known and its command line must prove it is
         our own backend (is_own_backend);
      3. stop it, wait for the port to free (up to 10 s).
    Returns (recovered, detail). A single attempt only — the caller
    re-probes afterwards and fatals if the port is still foreign.
    Never raises."""
    try:
        health = probe.get("health")
        if health is not None and health.get("ok"):
            return False, ("occupant answers /api/health — not a stuck "
                           "backend; refusing to stop it")
        pid = probe.get("pid")
        if not pid:
            return False, "no owner PID found for the port occupant"
        image = process_image(pid)
        cmdline = process_cmdline(pid)
        if not is_own_backend(image, cmdline):
            return False, ("occupant is not a StudyFlow backend "
                           "({} pid {}; refusing to stop it)"
                           .format(image or "unknown image", pid))
        if not _stop_process_by_pid(pid):
            return False, ("could not stop stuck own backend "
                           "(pid {})".format(pid))
        deadline = time.time() + 10.0
        while time.time() < deadline:
            connected, _err = _connect_probe()
            if not connected:
                return True, ("stopped stuck own backend ({} pid {}) "
                              "— port free".format(image, pid))
            time.sleep(0.5)
        return False, ("stopped own backend (pid {}) but the port "
                       "is still busy".format(pid))
    except Exception as exc:  # noqa: BLE001 — recovery must never crash startup
        return False, "recovery failed: {}".format(exc)


def probe_port():
    """Classify what (if anything) owns the desktop port
    (127.0.0.1:PORT) — the
    five-state machine of the false-port fix (1.11.97, §5.1).

    Returns a dict:
      {"status": "free", "probe_error": ..., "probe_attempts": N,
       ...} — nothing listening (Connection Refused), OR the probe
       stayed inconclusive (timeout/other) after retries: spawn our
       own server either way. Spawn is the ONLY state that may spawn,
       and it is self-correcting (a real listener makes the child
       bind fail -> Startup Failed with the real bind error).
      {"status": "studyflow", "health": {...}, "version": {...},
       "pid": int|None, "process": str, ...} — a healthy StudyFlow
       backend; attach to it, spawn nothing.
      {"status": "foreign", "health": {...}|None,
       "version": {...}|None, "pid": int|None, "process": str, ...} —
       something else owns the port; refuse, never kill, never
       attach.

    StudyFlow identity is the pair: /api/health answers {"ok": true}
    AND /api/version answers a dict with a non-empty "version"
    string. A stranger would have to fake both endpoints. Each
    fetch has a 2 s timeout; a timeout counts as "identity not
    proven" (foreign), never as "free".
    """
    connected, probe_error, attempts = _probe_connect()
    if not connected:
        return {"status": "free", "probe_error": probe_error,
                "probe_attempts": attempts, "health": None,
                "version": None, "pid": None, "process": ""}
    health = fetch_json(HEALTH_URL, timeout=2.0)
    version = fetch_version(timeout=2.0)
    pid = find_port_owner_pid()
    info = {"health": health, "version": version, "pid": pid,
            "process": describe_process(pid),
            "probe_error": None, "probe_attempts": attempts}
    if health is not None and health.get("ok") and isinstance(
            version, dict) and version.get("version"):
        info["status"] = "studyflow"
    else:
        info["status"] = "foreign"
    return info


def _short_json(value, limit=120):
    """One-line rendering of an observed health/version answer for
    the foreign-port message (None -> "no answer")."""
    if value is None:
        return "no answer"
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    except Exception:
        text = repr(value)
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def foreign_port_message(info):
    """The clear error for a foreign port occupant (never kill it).
    Names the owning PID/process AND the health/version answers
    actually observed (false-port fix 1.11.97, §5.1/§5.4), so the
    claim "something else owns the port" can be checked."""
    who = info.get("process") or (
        "pid {}".format(info["pid"]) if info.get("pid")
        else "unknown process (PID not found)")
    detail = ("Port {} is already in use.\n\n"
              "Another program is listening on 127.0.0.1:{} ({}), "
              "so StudyFlow cannot start its local server. That "
              "program does not answer as StudyFlow, so StudyFlow "
              "will not use its port and will not stop it.\n\n"
              "What it answered: health {}; version {}.\n\n"
              "Close the program using port {} and try again. "
              "(To find it: in PowerShell, "
              "Get-Process -Id (Get-NetTCPConnection -LocalPort {} "
              "-State Listen).OwningProcess)".format(
                  PORT, PORT, who, _short_json(info.get("health")),
                  _short_json(info.get("version")), PORT, PORT))
    return detail


# ------------------------------------------------- boot integrity check
#
# P1 (5 Dec 2026, phase 2 — DSK-03 mitigation): the updater is not
# atomic — a failed install can leave a half-wiped tree, and the
# server does not validate its own tree at boot. The full fix
# (staging/swap + boot recovery) is an architecture change that needs
# the user's decision (see the phase-2 build log, DSK-03). This check
# is the harmless half: BEFORE spawning anything, the launcher
# verifies the handful of files without which the server cannot start
# at all, and fails with their names instead of a generic "server did
# not answer". When the tree is complete the behaviour is identical
# (no spawn order, timing or message changes). Minimal subset of
# srv/update.py UPDATE_REQUIRED — the full list lives there; this is
# a diagnostic pre-check, not a replacement for the drift check
# (desktop/check_drift.py).

BOOT_REQUIRED_FILES = (
    "server.py",
    "version.json",
    "public/index.html",
    "public/app.js",
    "srv/__init__.py",
    "srv/common.py",
    "srv/update.py",
)


def check_boot_tree():
    """Missing boot-critical files under app_root(), or [] when the
    tree is complete."""
    root = app_root()
    return [rel for rel in BOOT_REQUIRED_FILES
            if not os.path.exists(os.path.join(root, rel))]


# ------------------------------------------------------- UI import check
#
# P0 (5 Dec 2026): the UI imports run BEFORE any server child is
# spawned (see main()). A missing/broken pywebview used to kill the
# launcher only AFTER the child existed, orphaning it on port 8765.
# This check is the gate: import webview here; start_ui() imports it
# again (from sys.modules — no second import) when it builds the
# window.

def check_ui_imports():
    """(ok, error). True when every import the window needs succeeds.
    Deliberately import-only: creating a window (and the WebView2
    runtime check that comes with it) still happens in start_ui(),
    after the server child exists — a missing WebView2 runtime is
    caught there with its own message, and the child is stopped by
    main()'s finally."""
    try:
        import webview  # noqa: F401  (import check only)
        return True, ""
    except Exception as exc:
        return False, str(exc)


# ---------------------------------------------------------- server child

class ServerProcess:
    """Owns the server.py child process and its shutdown."""

    def __init__(self, dev_mode):
        self.dev_mode = dev_mode
        self.proc = None
        self.log_file = None
        # P2 (DSK-07): one-time identity token for this child (None
        # until start()). The child echoes it in /api/health, so
        # wait_ready() can prove the answering process is ours.
        self.health_token = None
        # False-port fix (1.11.97, §5.1): what wait_ready() found, so
        # main() can tell Startup Failed apart from Health Check
        # Failed and report the wrong-token sub-state. One of None
        # (not run / still ok), "exited", "wrong_token", "no_answer".
        self.wait_failure_kind = None
        self.wait_child_exit_code = None
        self.wait_saw_wrong_token = False

    def command(self):
        if is_frozen():
            # Re-exec this same exe in hidden --server mode (see main()).
            return [sys.executable, "--server"]
        server_py = os.path.join(app_root(), "server.py")
        return [sys.executable, "-u", server_py]

    def start(self):
        cmd = self.command()
        env = dict(os.environ)
        # P1 (5 Dec 2026, phase 2 — DSK-01): tell the child the
        # launcher PID so the --server child can exit by itself if
        # this launcher is hard-killed (parent watchdog in
        # run_server_process()). Harmless in dev mode: a plain
        # `python server.py` child ignores the variable.
        env["STUDYFLOW_LAUNCHER_PID"] = str(os.getpid())
        # P2 (5 Dec 2026, phase 3, DSK-07): one-time health token —
        # the child echoes it in /api/health (server.py
        # _get_api_health) and wait_ready() requires the match, so a
        # stranger StudyFlow server on the port cannot be mistaken
        # for our child. Random per launch; never written anywhere.
        self.health_token = secrets.token_hex(16)
        env["STUDYFLOW_HEALTH_TOKEN"] = self.health_token
        # The server resolves its data dir from KONKUR_DATA_DIR /
        # %APPDATA% itself; pass the environment through unchanged.
        if self.dev_mode:
            self.proc = subprocess.Popen(cmd, env=env)
            return self.proc
        # Production: no console window for the child; logs to a file
        # in the data dir (never to a console the user cannot see).
        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        # P3 (5 Dec 2026, phase 3, DSK-27): rotate the server log
        # before opening it (see _rotate_server_log).
        _rotate_server_log()
        try:
            self.log_file = open(log_path(SERVER_LOG_NAME), "a",
                                 encoding="utf-8", errors="replace")
            kwargs["stdout"] = self.log_file
            kwargs["stderr"] = subprocess.STDOUT
        except Exception:
            kwargs["stdout"] = subprocess.DEVNULL
            kwargs["stderr"] = subprocess.DEVNULL
        kwargs["stdin"] = subprocess.DEVNULL
        self.proc = subprocess.Popen(cmd, env=env, **kwargs)
        return self.proc

    def wait_ready(self):
        """Poll /api/health until it answers or the child dies or the
        timeout expires. Returns (ok, detail). The health check
        requires OUR token (DSK-07): if another server took the port
        in the race window, its answer carries no (or a different)
        token, so wait_ready keeps waiting instead of attaching the
        window to the stranger — and the child then fails its bind
        and this reports the real failure.

        False-port fix (1.11.97, §5.1): the failure kind is recorded
        on the instance (wait_failure_kind: "exited" /
        "wrong_token" / "no_answer") so main() can build the right
        message and log event. A wrong-token answer is remembered
        (wait_saw_wrong_token): the child is expected to die on its
        bind shortly after, and the poll() check at the top of every
        iteration converts that into Startup Failed promptly instead
        of waiting out the full 60 s; only if the child is STILL
        alive at the deadline does the wrong-token message appear."""
        deadline = time.time() + HEALTH_TIMEOUT_S
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                self.wait_failure_kind = "exited"
                self.wait_child_exit_code = self.proc.returncode
                return False, ("The local server stopped unexpectedly "
                               "(exit code {}). Check {} for details."
                               .format(self.proc.returncode,
                                       log_path(SERVER_LOG_NAME)))
            # Inline the health_ok() check (instead of calling it) so
            # a healthy answer with the WRONG token is recorded, not
            # just treated as "not ready".
            data = fetch_json(HEALTH_URL, timeout=2.0)
            if data is not None and data.get("ok"):
                if self.health_token is not None and \
                        data.get("token") == self.health_token:
                    return True, ""
                self.wait_saw_wrong_token = True
            time.sleep(HEALTH_POLL_S)
        if self.proc is not None and self.proc.poll() is not None:
            self.wait_failure_kind = "exited"
            self.wait_child_exit_code = self.proc.returncode
            return False, ("The local server stopped unexpectedly "
                           "(exit code {}). Check {} for details."
                           .format(self.proc.returncode,
                                   log_path(SERVER_LOG_NAME)))
        if self.wait_saw_wrong_token:
            self.wait_failure_kind = "wrong_token"
            return False, ("The local server did not answer within {} "
                           "seconds. Another server answered on port {} instead "
                           "(its /api/health reply did not carry this launch's "
                           "token), so it may have taken the port before our "
                           "server could bind. Check {} for details."
                           .format(int(HEALTH_TIMEOUT_S), PORT,
                                   log_path(SERVER_LOG_NAME)))
        self.wait_failure_kind = "no_answer"
        return False, ("The local server did not answer within {} "
                       "seconds. It may have failed to bind port {} "
                       "or crashed during startup. Check {} for details."
                       .format(int(HEALTH_TIMEOUT_S), PORT,
                               log_path(SERVER_LOG_NAME)))

    def stop(self):
        """Stop the child: ask it to shut down cleanly first (POST
        /api/shutdown, APP-06), then terminate, with a grace period,
        then kill. Never leaves an orphan server behind on a clean
        exit. NOTE (DSK-17): on Windows Popen.terminate() IS
        TerminateProcess — immediate, no SIGTERM grace — so the
        endpoint is the only graceful path there; the 5 s grace below
        only waits for a terminate that already happened."""
        proc = self.proc
        if proc is None:
            return
        self.proc = None
        try:
            if proc.poll() is None:
                # APP-06 / DSK-17: ask first — a clean shutdown lets
                # in-flight requests finish instead of being cut off
                # mid-push by TerminateProcess. Best effort: any
                # failure falls through to terminate/kill below.
                try:
                    req = urllib.request.Request(
                        "http://127.0.0.1:{}/api/shutdown".format(PORT),
                        method="POST", data=b"{}")
                    with urllib.request.urlopen(req, timeout=2.0):
                        pass
                except Exception:
                    pass
                try:
                    proc.wait(timeout=SERVER_STOP_GRACE_S)
                except subprocess.TimeoutExpired:
                    pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=SERVER_STOP_GRACE_S)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=5.0)
                    except subprocess.TimeoutExpired:
                        pass
        except Exception:
            pass
        finally:
            try:
                if self.log_file is not None:
                    self.log_file.close()
            except Exception:
                pass
            self.log_file = None


# ------------------------------------------------------- external links
#
# pywebview has no built-in "open external links in the default
# browser" switch, so the launcher injects JavaScript after every page
# load that:
#   1. overrides window.open(): external URLs go to the Python bridge
#      (js_api.open_external) and the call returns a dummy window
#      object, so app.js openAuthUrl() believes the popup opened and
#      does NOT fall back to navigating the app view itself to Google.
#   2. captures clicks on <a target="_blank"> and on links whose href
#      is an http(s) URL outside 127.0.0.1:<PORT> (class join links):
#      preventDefault + open in the default browser.
#   3. leaves every same-origin navigation (the app's own pages and
#      the /oauth/callback result page when it loads inside the
#      webview) untouched.
# KNOWN LIMITATION: a direct `window.location.href = <external>` in
# app code cannot be intercepted from injected JS. Today the only
# external navigation in app.js is openAuthUrl(), which is covered by
# (1). If a future app version navigates the view itself to an
# external site, the window would show that site; restarting the app
# returns to StudyFlow (the server is untouched). This is documented
# in desktop/README.md, not silently assumed away.
_EXTERNAL_LINK_JS_TEMPLATE = r"""
(function () {
  if (window.__studyflowLinksInstalled) return;
  window.__studyflowLinksInstalled = true;
  function isExternal(url) {
    try {
      var u = new URL(url, window.location.href);
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return false;
      var host = u.hostname;
      var isLocal = (host === '127.0.0.1' || host === 'localhost');
      var isApp = isLocal && String(u.port) === '__STUDYFLOW_PORT__';
      return !isApp;
    } catch (e) { return false; }
  }
  window.open = function (url) {
    if (typeof url === 'string' && isExternal(url)) {
      try { window.pywebview.js_api.open_external(url); } catch (e) {}
      return { closed: false, close: function () {}, focus: function () {} };
    }
    return null;
  };
  document.addEventListener('click', function (ev) {
    var a = ev.target && ev.target.closest ? ev.target.closest('a[href]') : null;
    if (!a) return;
    var href = a.getAttribute('href') || '';
    if (isExternal(href)) {
      ev.preventDefault();
      ev.stopPropagation();
      try { window.pywebview.js_api.open_external(a.href); } catch (e) {}
    }
  }, true);
})();
"""

# The guard JS with the resolved desktop port baked in (1.11.104):
# same-origin app links are 127.0.0.1:<PORT>. Tests that patch
# launcher.PORT must rebuild this constant the same way.
_EXTERNAL_LINK_JS = _EXTERNAL_LINK_JS_TEMPLATE.replace(
    "__STUDYFLOW_PORT__", str(PORT))


class JsApi:
    """Python side of the webview JS bridge. Only one method, and it
    only ever opens a URL in the user's default browser."""

    def open_external(self, url):
        try:
            url = str(url or "").strip()
            if not url.startswith(("http://", "https://")):
                return False
            # Never hand a localhost URL to the outside browser as an
            # "external" link — those belong inside the app window.
            host = urllib.request.urlparse(url).hostname or ""
            if host in ("127.0.0.1", "localhost"):
                return False
            webbrowser.open(url)
            return True
        except Exception:
            return False


def _install_link_guard(window):
    """Install the external-link guard JS; return True when the guard
    reports itself installed. P2 (5 Dec 2026, phase 3, DSK-15): the
    old code swallowed every failure, so a pywebview API change could
    silently leave external links opening inside the app window (the
    user loses the app view). A failed install now logs one warning
    (launcher log + stderr) instead of failing silently — the app
    itself still works."""
    try:
        window.evaluate_js(_EXTERNAL_LINK_JS)
    except Exception as exc:
        _log_launcher_once(
            "link-guard",
            "external-link guard FAILED to install (evaluate_js "
            "raised: {}) — external links may open inside the app "
            "window".format(exc))
        return False
    try:
        installed = window.evaluate_js(
            "window.__studyflowLinksInstalled === true")
    except Exception:
        installed = None
    if installed is not True:
        _log_launcher_once(
            "link-guard",
            "external-link guard did not report itself installed "
            "(probe returned {!r}) — external links may open inside "
            "the app window".format(installed))
        return False
    return True


def _window_open_failed(exc):
    """Fatal error for a window that cannot be created or started.
    P3 (5 Dec 2026, phase 3, DSK-16): import webview / create_window
    used to sit outside the try that maps failures to the friendly
    WebView2 message, so a missing pywebview (or a create_window
    failure) escaped as a raw traceback or silence. Both paths now
    share this mapping with the webview.start() handler below.
    False-port follow-up (1.11.97, O1): both fatal paths log one
    JSON probe event (decision window_open_failed) BEFORE the
    dialog, so a window that never opens is covered by the
    "one JSON line per final decision" rule too. Dialog text is
    unchanged."""
    msg = str(exc)
    if "WebView2" in msg or "edgechromium" in msg.lower() \
            or "runtime" in msg.lower():
        log_probe_event({
            "decision": "window_open_failed", "port_in_use": None,
            "probe_error": None,
            "detail": "WebView2 runtime missing: {}".format(msg[:300])})
        fatal("Microsoft Edge WebView2 Runtime is not installed.\n\n"
              "StudyFlow's window needs the free WebView2 runtime "
              "from Microsoft (it is not the Edge browser itself).\n\n"
              "Install it from:\n"
              + WEBVIEW2_DOWNLOAD_URL + "\n\n"
              "That page is the official Microsoft Evergreen "
              "Bootstrapper — a small download that fetches the "
              "current runtime. After installing it, start "
              "StudyFlow again.")
    log_probe_event({
        "decision": "window_open_failed", "port_in_use": None,
        "probe_error": None,
        "detail": "window open failed: {}".format(msg[:300])})
    fatal("Could not open the StudyFlow window.\n\n{}".format(msg))


# ------------------------------------------------------------- webview UI

def start_ui(dev_mode):
    """Create the native window and block until it is closed.
    Imported lazily so `--server` mode and the Linux test harness
    never need pywebview installed. main() already ran
    check_ui_imports() before spawning the server child, so this
    import is expected to succeed; if the WebView2 runtime itself is
    missing, webview.start() raises and main()'s finally stops the
    child — no orphan, no blank window."""
    try:
        import webview
    except Exception as exc:
        # DSK-16: the import used to escape as a raw traceback.
        _window_open_failed(exc)

    title = _window_title()
    api = JsApi()
    try:
        window = webview.create_window(
            title,
            HEALTH_URL.replace("/api/health", "/"),
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            min_size=WINDOW_MIN_SIZE,
            resizable=True,
            # Text selection stays enabled (copy/paste, selecting in
            # inputs), exactly as in the browser.
            text_select=True,
            js_api=api,
        )
    except Exception as exc:
        # DSK-16: create_window used to sit outside the friendly
        # WebView2 mapping too.
        _window_open_failed(exc)

    def on_loaded():
        _install_link_guard(window)

    try:
        window.events.loaded += on_loaded
    except Exception:
        pass
    try:
        webview.start(gui="edgechromium", debug=dev_mode)
    except Exception as exc:
        # The common cause on a fresh Windows install is a missing
        # WebView2 Evergreen runtime: pywebview cannot create the
        # Edge Chromium backend and raises here. Never show a blank
        # window and never fail silently.
        _window_open_failed(exc)


# ------------------------------------------------------- parent watchdog
#
# P1 (5 Dec 2026, phase 2 — DSK-01): a hard kill of the launcher
# (Task Manager "End task", a crash, power loss) runs no cleanup in
# the launcher process, so the old code always orphaned the --server
# child on port 8765 (reproduced in the DSK audit, E2/E3). The fix is
# a watchdog INSIDE the child: the launcher tells the child its own
# PID (STUDYFLOW_LAUNCHER_PID, set in ServerProcess.start), and the
# child exits by itself when that PID stops existing. A Windows Job
# Object would do the same thing from the launcher side, but it is
# not testable on this Linux VM and is NOT built here (see the
# phase-2 build log, DSK-01). The watchdog changes nothing while the
# launcher is alive, and it only runs in --server mode (the frozen
# child); a dev-mode `python server.py` never reads the variable.
# os._exit is deliberate: the server main thread is blocked in
# serve_forever() and there is no shutdown handle to call from here;
# all state writes are atomic, so an abrupt exit cannot corrupt user
# data (same reasoning as the launcher's kill path).
# 1.11.99 (5 Dec 2026, RT5): _parent_alive on Windows now reads
# the exit code (GetExitCodeProcess, STILL_ACTIVE == alive) instead
# of OpenProcess existence + GetLastError — CI runs #14-#16 proved
# the old check never fired: a dead launcher's kernel object can
# outlive it (handles / job object), so OpenProcess kept
# succeeding and the child never freed the port.

PARENT_WATCHDOG_INTERVAL_S = 5.0


def _parent_alive(pid):
    """True when the process `pid` still exists. A permission error
    means it exists (we just cannot signal it); only "no such
    process" means dead. Windows: ask the process for its exit
    code with GetExitCodeProcess — only STILL_ACTIVE (259) means
    alive. A dead process whose kernel object still exists (a
    handle or a job object keeps it alive) still answers
    OpenProcess, so mere existence of the handle proves nothing;
    the exit code is the only reliable signal. GetLastError is
    not used anywhere here (its ctypes read is unreliable without
    use_last_error=True). A checker error never kills the server:
    it counts as alive."""
    if not pid or pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            import ctypes
            kernel32 = ctypes.windll.kernel32
            # PROCESS_QUERY_LIMITED_INFORMATION
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                # No such process object at all: dead.
                return False
            try:
                code = ctypes.c_ulong(0)
                ok = kernel32.GetExitCodeProcess(
                    handle, ctypes.byref(code))
                if not ok:
                    # Cannot tell: never kill the server on a
                    # checker error.
                    return True
                # STILL_ACTIVE (259) is the only "alive" value;
                # any real exit code means the process is dead
                # even if its kernel object still exists.
                return code.value == 259
            finally:
                kernel32.CloseHandle(handle)
        # 1.11.103: a zombie (state Z) is dead but unreaped — kill(pid, 0)
        # still succeeds on it, so mere existence cannot prove the
        # launcher is alive (the same class of bug as the 1.11.99
        # Windows exit-code fix: a dead process whose kernel object
        # persists). Read /proc/<pid>/stat when available; the state
        # is the first field after the parenthesised comm.
        try:
            with open("/proc/{}/stat".format(pid), "rb") as f:
                stat = f.read()
            state = stat.rsplit(b")", 1)[-1].split()[0]
            if state == b"Z":
                return False
        except Exception:
            pass
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False
    except Exception:
        return True


def _watch_parent_and_exit(pid, interval=PARENT_WATCHDOG_INTERVAL_S):
    """Daemon thread: when the launcher PID disappears, stop this
    --server process so it never becomes an orphan holding port
    8765. The message goes to the server log (stderr is redirected
    there in --server mode) before exiting."""
    def _watch():
        while True:
            time.sleep(interval)
            if not _parent_alive(pid):
                try:
                    print("StudyFlow --server: launcher process (pid {}) "
                          "is gone; stopping this server so port 8765 is "
                          "freed.".format(pid), file=sys.stderr, flush=True)
                except Exception:
                    pass
                os._exit(0)
    t = threading.Thread(target=_watch, daemon=True,
                         name="studyflow-parent-watchdog")
    t.start()
    return t


# ------------------------------------------------------------ --server mode

def run_server_process():
    """Hidden frozen-server mode: this same exe re-executed with
    --server. Redirect stdio to the data-dir log (a windowed exe has
    no console; server.py prints at startup and in several paths, and
    print() to a missing stdout would raise), then execute server.py
    as __main__ so its startup block runs verbatim."""
    try:
        logf = open(log_path(SERVER_LOG_NAME), "a",
                    encoding="utf-8", errors="replace")
        sys.stdout = logf
        sys.stderr = logf
    except Exception:
        pass
    # P1 (DSK-01): arm the parent watchdog when the launcher told us
    # its PID. Without it, a hard-killed launcher orphans this child.
    launcher_pid = None
    try:
        launcher_pid = int(os.environ.get("STUDYFLOW_LAUNCHER_PID") or 0)
    except ValueError:
        launcher_pid = None
    if launcher_pid and launcher_pid != os.getpid():
        _watch_parent_and_exit(launcher_pid)
        try:
            print("StudyFlow --server: parent watchdog armed for "
                  "launcher pid {}.".format(launcher_pid), flush=True)
        except Exception:
            pass
    server_py = os.path.join(app_root(), "server.py")
    # runpy.run_path does NOT put the script's directory on sys.path
    # (only `python server.py` does), so insert the tree root first —
    # otherwise `import srv...` / `import b2` fail. In the frozen app
    # sys.path already contains sys._MEIPASS; the insert is harmless
    # there and makes dev/frozen behaviour identical.
    if app_root() not in sys.path:
        sys.path.insert(0, app_root())
    sys.argv = ["server.py"]
    runpy.run_path(server_py, run_name="__main__")


# ------------------------------------------------------------------ main

def watch_server_child(server, on_down, stop_event):
    """Daemon thread (P2, 5 Dec 2026, phase 3, DSK-06): after start,
    nobody watched the child — if the server died mid-session the
    window stayed open on a dead page with no message and no way back
    (the mutex still said "already running"). This thread polls the
    owned child; if it exits while the UI is still up (stop_event not
    set), it calls on_down(). A clean shutdown sets stop_event before
    stopping the child, so no dialog appears then. Polling (not
    proc.wait()) so the watcher never races ServerProcess.stop()."""
    proc = server.proc
    if proc is None:
        return
    while True:
        if stop_event.is_set():
            return
        try:
            if proc.poll() is not None:
                break
        except Exception:
            return
        stop_event.wait(1.0)
    if stop_event.is_set():
        return
    try:
        on_down()
    except Exception:
        pass


def _install_signal_handlers():
    """Best-effort POSIX graceful shutdown: SIGTERM/SIGINT raise
    SystemExit in the main thread so main()'s finally (and atexit)
    still stop the owned server child. On Windows there are no POSIX
    signals and the window-close path already covers shutdown; a
    failure to install a handler never blocks startup."""
    if sys.platform == "win32":
        return
    try:
        import signal

        def _handler(signum, frame):  # noqa: ARG001
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, _handler)
        signal.signal(signal.SIGINT, _handler)
    except Exception:
        pass


def main(argv):
    if "--server" in argv:
        run_server_process()
        return 0
    dev_mode = "--dev" in argv or os.environ.get("STUDYFLOW_DEV") == "1"

    # 1. Single instance first: a second copy must not even probe the
    #    port (the first copy owns it, and the probe would misreport).
    #    acquire_single_instance() returns None ONLY for "already
    #    running"; "unavailable" means the mutex itself failed and the
    #    port probe below becomes the real guard.
    mutex = acquire_single_instance()
    if mutex is None:
        focus_existing_window()
        # One probe for the log (false-port fix 1.11.97, §5.3): the
        # DSK-29 branch below and the already-running branch share
        # it, so the port state is not probed twice.
        mutex_in_use, mutex_err = _connect_probe()
        if not mutex_in_use:
            # P3 (5 Dec 2026, phase 3, DSK-29): the mutex is held but
            # nothing listens on the desktop port — the first copy
            # died between taking the mutex and binding the port (or
            # is still starting). The plain "already running" message
            # would be wrong here; say so and ask for a retry.
            # (Message text unchanged by the 1.11.97 fix.)
            log_probe_event({
                "decision": "already_running_mutex",
                "port_in_use": False, "probe_error": mutex_err,
                "detail": "DSK-29: mutex held but nothing listens "
                          "on {}".format(PORT)})
            fatal("StudyFlow is already running — or a previous start failed.\n\n"
                  "No StudyFlow server is listening on port {} right now, "
                  "so the other copy may still be starting up, or a previous "
                  "start may have failed after taking the single-instance "
                  "lock. Wait a few seconds and try again; if it keeps "
                  "happening, close the other StudyFlow window first.".format(PORT),
                  code=2)
        log_probe_event({
            "decision": "already_running_mutex",
            "port_in_use": True, "probe_error": mutex_err,
            "detail": "another StudyFlow window holds the "
                      "single-instance lock"})
        # False-port fix (1.11.97, §5.4): the first line is unique —
        # "(another window)" — so this mutex dialog can no longer be
        # confused with the old M2 port message, which shared the
        # title "StudyFlow is already running."
        msg = ("StudyFlow is already running (another window).\n\n"
               "Switch to the open StudyFlow window instead of "
               "starting a second copy.")
        if SINGLE_INSTANCE_SCOPE == "local":
            # P3 (5 Dec 2026, phase 3, DSK-31): a session-local mutex
            # cannot see a copy in another Windows session — say so
            # instead of sending the user to a window that is not
            # in this session.
            msg += ("\n\nNote: the lock is session-local on this machine, "
                    "so the other copy may be running under a different "
                    "Windows user account (fast user switching) — check "
                    "the other signed-in accounts.")
        fatal(msg, code=2)
    if mutex == "unavailable":
        print("StudyFlow: single-instance lock unavailable; continuing.",
              file=sys.stderr)

    # 2. UI imports BEFORE any server child exists (P0, 5 Dec 2026).
    #    If pywebview cannot be imported (e.g. its files were wiped
    #    by a bad update), die here with a clear message — NO server
    #    child is spawned, so nothing is orphaned on port 8765.
    ui_ok, ui_err = check_ui_imports()
    if not ui_ok:
        log_probe_event({
            "decision": "ui_import_failed", "port_in_use": None,
            "probe_error": None,
            "detail": "pywebview import failed: {}".format(
                ui_err or "unknown error")})
        fatal("StudyFlow could not start.\n\n"
              "The app window could not be loaded (pywebview import "
              "failed: {}).\n\n"
              "No server process was started. This usually means the "
              "installed files are damaged — reinstall StudyFlow with "
              "the installer (StudyFlow-Setup.exe); do not use the "
              "in-app update button. If the install is fresh, check "
              "%APPDATA%\\KonkurApp\\studyflow-launcher.log for "
              "details.".format(ui_err or "unknown error"))

    _install_signal_handlers()

    # 2b. Boot-integrity pre-check (P1, DSK-03 mitigation): a
    #     half-wiped tree fails here with the missing filenames,
    #     instead of spawning a child that dies on ImportError and
    #     leaving a confusing "did not answer" error.
    missing = check_boot_tree()
    if missing:
        log_probe_event({
            "decision": "boot_tree_missing", "port_in_use": None,
            "probe_error": None,
            "detail": "missing files: {}".format(", ".join(missing))})
        fatal("StudyFlow could not start.\n\n"
              "Some files of the installation are missing:\n{}\n\n"
              "No server process was started. This usually means a "
              "previous update was interrupted — reinstall StudyFlow "
              "with the installer (StudyFlow-Setup.exe)."
              .format("\n".join("  - " + m for m in missing)))

    # 3. Port probe with health-check-attach (P0) — five-state
    #    machine (false-port fix 1.11.97, §5.1):
    #    free -> spawn our own server (the ONLY state that spawns);
    #    studyflow -> attach to the healthy backend already there
    #    (spawn nothing, and never terminate it on exit);
    #    foreign -> 1.11.103: first try to heal a stuck OWN backend
    #    (stop it, wait for the port to free, re-probe once); only
    #    when that refuses, or the port is still foreign afterwards,
    #    show the clear error naming PID/process + the observed
    #    health/version answers, exit 1, kill nothing.
    #    Every branch logs one JSON probe event BEFORE acting (§5.3).
    probe = probe_port()
    server = None
    owns_server = False
    if probe["status"] == "foreign":
        # 1.11.103: a stuck OWN backend is healed (stopped, port
        # freed, fresh spawn) instead of stranding the user — but
        # ONLY when the occupant provably is our backend and does
        # not answer /api/health. Anything else refuses exactly as
        # before. One attempt; the re-probe below decides.
        recovered, recover_detail = try_recover_stuck_own_backend(probe)
        log_probe_event({
            "decision": "foreign_recovered" if recovered else "foreign",
            "port_in_use": True,
            "probe_error": probe.get("probe_error"),
            "health": probe.get("health"),
            "version_answer": probe.get("version"),
            "pid": probe.get("pid"), "process": probe.get("process"),
            "detail": "foreign occupant on {}: health {}; "
                      "version {}; recovery: {}".format(
                          PORT,
                          _short_json(probe.get("health")),
                          _short_json(probe.get("version")),
                          recover_detail)})
        if not recovered:
            fatal(foreign_port_message(probe))
        probe = probe_port()
        if probe["status"] == "foreign":
            log_probe_event({
                "decision": "foreign_after_recovery",
                "port_in_use": True,
                "probe_error": probe.get("probe_error"),
                "health": probe.get("health"),
                "version_answer": probe.get("version"),
                "pid": probe.get("pid"), "process": probe.get("process"),
                "detail": "port still foreign after stopping the "
                          "stuck own backend — refusing a second "
                          "recovery attempt"})
            fatal(foreign_port_message(probe))
        # Recovered: fall through to the studyflow/free dispatch
        # below with the fresh probe.
    if probe["status"] == "studyflow":
        version = (probe.get("version") or {}).get("version") or "?"
        who = probe.get("process") or "unknown process"
        launcher_version = read_version()
        # False-port fix (1.11.97, §5.1): the attach line names the
        # backend version AND the owning process/PID, in stderr and
        # in the probe log. (The 1.11.96 wording "attaching to the
        # already-running backend (version X, ...)" is replaced.)
        attach_note = ("attaching to backend version {} ({})"
                       .format(version, who))
        if version != "?" and version != launcher_version:
            # Warning, not an error — the behaviour is unchanged
            # (attach anyway); the mismatch is only recorded.
            attach_note += (" — WARNING: backend version {} differs "
                            "from launcher version {}"
                            .format(version, launcher_version))
        print("StudyFlow: {} — no second server will be started."
              .format(attach_note), file=sys.stderr)
        log_probe_event({
            "decision": "studyflow_attach", "port_in_use": True,
            "probe_error": probe.get("probe_error"),
            "health": probe.get("health"),
            "version_answer": probe.get("version"),
            "pid": probe.get("pid"), "process": probe.get("process"),
            "detail": attach_note})
    else:
        # Free — either a clean refusal, or an inconclusive probe
        # after retries. The second case is logged explicitly: the
        # spawn is self-correcting (a real listener makes the child
        # bind fail -> Startup Failed with the real bind error).
        if probe.get("probe_error") not in (None, "ECONNREFUSED"):
            free_detail = (
                "port probe inconclusive after {} attempts (last "
                "error: {}); spawning — a real listener will make "
                "the child bind fail and surface as Startup Failed"
                .format(probe.get("probe_attempts"),
                        probe.get("probe_error")))
        else:
            free_detail = "port free (probe: {})".format(
                probe.get("probe_error") or "ECONNREFUSED")
        log_probe_event({
            "decision": "free_spawn", "port_in_use": False,
            "probe_error": probe.get("probe_error"),
            "detail": free_detail})
        # 4. Start the existing server, wait for /api/health.
        server = ServerProcess(dev_mode=dev_mode)
        owns_server = True
        atexit.register(server.stop)
        try:
            server.start()
        except Exception as exc:
            log_probe_event({
                "decision": "spawn_failed", "port_in_use": False,
                "probe_error": probe.get("probe_error"),
                "detail": "ServerProcess.start raised: {}".format(exc)})
            fatal("Could not start the StudyFlow server.\n\n{}".format(exc))
        ok, detail = server.wait_ready()
        if not ok:
            child_pid = (server.proc.pid
                         if server.proc is not None else None)
            was_alive = (server.proc is not None
                         and server.proc.poll() is None)
            child_code = server.wait_child_exit_code
            kind = server.wait_failure_kind or "no_answer"
            server.stop()
            tail = tail_server_log(10)
            # Port state at decision time (after the child was
            # stopped): a fresh probe, so the log records reality.
            after_in_use, after_err = _connect_probe()
            if kind == "exited":
                decision = "startup_failed"
                first_line = "StudyFlow could not start — server exited."
                body = ("The local server stopped unexpectedly "
                        "(exit code {}).".format(child_code))
            else:
                decision = "health_check_failed"
                first_line = "StudyFlow could not start — server did not answer."
                body = detail
                if was_alive:
                    body += (" The server process (pid {}) was still "
                             "running; it has been stopped."
                             .format(child_pid))
                else:
                    body += (" The server process (pid {}) is no "
                             "longer running.".format(child_pid))
            # The tail is in the message verbatim, so a bind failure
            # ("Could not bind port <n>: ...") shows up in the
            # dialog itself, not only behind "check the log".
            message = ("{}\n\n{}\n\nServer log (last 10 lines):\n{}"
                       "\n\nFull log: {}"
                       .format(first_line, body, tail,
                               log_path(SERVER_LOG_NAME)))
            log_probe_event({
                "decision": decision, "port_in_use": after_in_use,
                "probe_error": after_err,
                "child_pid": child_pid, "child_exit_code": child_code,
                "detail": "{} child pid {} exit {}; wrong token "
                          "seen: {}".format(
                              decision, child_pid, child_code,
                              server.wait_saw_wrong_token)})
            fatal(message)

    # 5. Native window. Blocks until the user closes it. The finally
    #    stops ONLY a server this launcher started: an attached
    #    backend belongs to someone else and is left running.
    #    P2 (5 Dec 2026, phase 3, DSK-06): while the window is up, a
    #    watcher thread reports it if the owned child dies — without
    #    it the window would sit on a dead page with no message.
    stop_event = threading.Event()

    def _server_down():
        log_probe_event({
            "decision": "server_down_mid_session",
            "port_in_use": None, "probe_error": None,
            "detail": "owned server child exited while the window "
                      "was open"})
        show_error(APP_TITLE,
                   "The StudyFlow server stopped unexpectedly.\n\n"
                   "The app window can no longer load data. Close the "
                   "window and start StudyFlow again. If this keeps "
                   "happening, check {} for details."
                   .format(log_path(SERVER_LOG_NAME)))

    if owns_server and server is not None:
        threading.Thread(target=watch_server_child,
                         args=(server, _server_down, stop_event),
                         daemon=True,
                         name="studyflow-child-watch").start()
    try:
        start_ui(dev_mode)
    finally:
        stop_event.set()
        if owns_server and server is not None:
            server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
