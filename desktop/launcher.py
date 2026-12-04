#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""StudyFlow desktop launcher (packaging layer, v1.11.94).

Starts the EXISTING StudyFlow server (server.py, unchanged) as a child
process, waits for its /api/health endpoint, then shows the app in a
native pywebview window (WebView2 / Edge Chromium backend on Windows).

This file contains NO application logic: it does not reimplement the
server, the data layer, sync or updates. It only launches, watches and
shuts down the server process. The app itself is server.py + srv/ +
public/, exactly as shipped in the web zip.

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
* Localhost only: the server binds 127.0.0.1:8765 (server.py /
  srv/common.py PORT). The launcher never changes the host or port.
  The Google OAuth redirect is http://127.0.0.1:8765/oauth/callback
  (srv/google_sync.py GOOGLE_REDIRECT_URI) and depends on that port.
* Port already occupied: the launcher probes the port BEFORE starting
  anything. If something answers on 127.0.0.1:8765 it shows an error
  and exits. It NEVER kills another process and NEVER silently
  attaches to an unrelated service answering on that port.
* Single instance: a named Windows mutex (``Global\\StudyFlowSingleInstance``
  — version-independent on purpose, so a second copy of ANY version
  is caught; a session-local mutex of the same name is the fallback
  when a standard user cannot create the Global\\ object). A second
  launch focuses the open window, shows a message and exits.
* External links: anything that is not http(s)://127.0.0.1:8765/*
  opens in the user's DEFAULT browser (webbrowser.open), never inside
  the app window. This covers the Google sign-in URL (app.js
  openAuthUrl() first tries window.open() — the launcher overrides
  window.open so the fallback navigation of the app view itself never
  fires) and the class join links (target="_blank"). The OAuth flow
  still completes: Google redirects to 127.0.0.1:8765/oauth/callback,
  the server exchanges the code server-side and shows its plain
  result page in the browser; the user closes that tab and returns
  to the app. Known limitation, see _EXTERNAL_LINK_JS note below.
* Clean shutdown: closing the window terminates the server child
  (terminate, 5 s grace, then kill) so no orphan python/StudyFlow
  process is left behind. atexit + finally both enforce it.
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
and then fail to restart. The launcher deliberately does NOT work
around this (it cannot: server.py must stay untouched). Until the app
gains a frozen-aware update path, desktop updates happen ONLY via the
installer (run the new StudyFlow-Setup.exe; see desktop/README.md
"Updates" and the rollback section). Do NOT click the in-app
"download and install" button in the desktop build.

Exit codes: 0 clean exit, 1 startup/runtime error, 2 already running.
"""
import atexit
import json
import os
import runpy
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error
import webbrowser

HOST = "127.0.0.1"
PORT = 8765
HEALTH_URL = "http://127.0.0.1:8765/api/health"
HEALTH_TIMEOUT_S = 30.0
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
    an flock'd lock file in the temp dir."""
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
                    return "unavailable"
            if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                kernel32.CloseHandle(handle)
                return None
            return handle
        except Exception:
            return "unavailable"  # never block startup on a mutex failure
    try:
        import fcntl
        import tempfile
        path = os.path.join(tempfile.gettempdir(),
                            "studyflow-single-instance.lock")
        f = open(path, "w")
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except Exception:
        return "unavailable"


def _window_title():
    """The native window title — the same string start_ui() uses."""
    version = read_version()
    return "StudyFlow" if version == "dev" else "StudyFlow {}".format(version)


def focus_existing_window():
    """Best-effort: bring the already-running StudyFlow window to the
    front. Windows only; failures are silent (the caller still shows
    its message). Returns True when a window was found and raised."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, _window_title())
        if not hwnd:
            return False
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE: un-minimize
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


# ------------------------------------------------------------ port probe

def port_in_use():
    """True when something is already listening on 127.0.0.1:8765."""
    try:
        with socket.create_connection((HOST, PORT), timeout=1.0):
            return True
    except OSError:
        return False


def health_ok(timeout=2.0):
    """True when /api/health answers {"ok": true}."""
    try:
        req = urllib.request.Request(HEALTH_URL, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return bool(isinstance(data, dict) and data.get("ok"))
    except Exception:
        return False


def check_port_free():
    """Fail fast with a clear message when the port is occupied.
    Never kill anything, never attach to an unknown service."""
    if not port_in_use():
        return
    if health_ok(timeout=2.0):
        focus_existing_window()
        fatal("StudyFlow is already running.\n\n"
              "Another StudyFlow is already using port 8765 on this "
              "computer. Switch to that window instead of starting a "
              "second copy.\n\n"
              "If no StudyFlow window is visible, open Task Manager, "
              "end the leftover StudyFlow / python (server.py) process, "
              "and try again.")
    fatal("Port 8765 is already in use.\n\n"
          "Another program is listening on 127.0.0.1:8765, so StudyFlow "
          "cannot start its local server. StudyFlow will not stop the "
          "other program and will not use its port.\n\n"
          "Close the program using port 8765 and try again. (To find "
          "it: in PowerShell, "
          "Get-Process -Id (Get-NetTCPConnection -LocalPort 8765 "
          "-State Listen).OwningProcess)")


# ---------------------------------------------------------- server child

class ServerProcess:
    """Owns the server.py child process and its shutdown."""

    def __init__(self, dev_mode):
        self.dev_mode = dev_mode
        self.proc = None
        self.log_file = None

    def command(self):
        if is_frozen():
            # Re-exec this same exe in hidden --server mode (see main()).
            return [sys.executable, "--server"]
        server_py = os.path.join(app_root(), "server.py")
        return [sys.executable, "-u", server_py]

    def start(self):
        cmd = self.command()
        env = dict(os.environ)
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
        timeout expires. Returns (ok, detail)."""
        deadline = time.time() + HEALTH_TIMEOUT_S
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                return False, ("The local server stopped unexpectedly "
                               "(exit code {}). Check {} for details."
                               .format(self.proc.returncode,
                                       log_path(SERVER_LOG_NAME)))
            if health_ok(timeout=2.0):
                return True, ""
            time.sleep(HEALTH_POLL_S)
        return False, ("The local server did not answer within {} "
                       "seconds. It may have failed to bind port 8765 "
                       "or crashed during startup. Check {} for details."
                       .format(int(HEALTH_TIMEOUT_S),
                               log_path(SERVER_LOG_NAME)))

    def stop(self):
        """Terminate the child, with a grace period, then kill. Never
        leaves an orphan server behind on a clean exit."""
        proc = self.proc
        if proc is None:
            return
        self.proc = None
        try:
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
#      is an http(s) URL outside 127.0.0.1:8765 (class join links):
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
_EXTERNAL_LINK_JS = r"""
(function () {
  if (window.__studyflowLinksInstalled) return;
  window.__studyflowLinksInstalled = true;
  function isExternal(url) {
    try {
      var u = new URL(url, window.location.href);
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return false;
      var host = u.hostname;
      var isLocal = (host === '127.0.0.1' || host === 'localhost');
      var isApp = isLocal && String(u.port) === '8765';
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
    try:
        window.evaluate_js(_EXTERNAL_LINK_JS)
    except Exception:
        pass  # the app still works; links just open inside the view


# ------------------------------------------------------------- webview UI

def start_ui(dev_mode):
    """Create the native window and block until it is closed.
    Imported lazily so `--server` mode and the Linux test harness
    never need pywebview installed."""
    import webview

    title = _window_title()
    api = JsApi()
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
        msg = str(exc)
        if "WebView2" in msg or "edgechromium" in msg.lower() \
                or "runtime" in msg.lower():
            fatal("Microsoft Edge WebView2 Runtime is not installed.\n\n"
                  "StudyFlow's window needs the free WebView2 runtime "
                  "from Microsoft (it is not the Edge browser itself).\n\n"
                  "Install it from:\n"
                  + WEBVIEW2_DOWNLOAD_URL + "\n\n"
                  "That page is the official Microsoft Evergreen "
                  "Bootstrapper — a small download that fetches the "
                  "current runtime. After installing it, start "
                  "StudyFlow again.")
        fatal("Could not open the StudyFlow window.\n\n{}".format(msg))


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
        fatal("StudyFlow is already running.\n\n"
              "Switch to the open StudyFlow window instead of "
              "starting a second copy.", code=2)
    if mutex == "unavailable":
        print("StudyFlow: single-instance lock unavailable; continuing.",
              file=sys.stderr)

    # 2. Port must be free (never kill, never attach to a stranger).
    check_port_free()

    # 3. Start the existing server, wait for /api/health.
    server = ServerProcess(dev_mode=dev_mode)
    atexit.register(server.stop)
    try:
        server.start()
    except Exception as exc:
        fatal("Could not start the StudyFlow server.\n\n{}".format(exc))
    ok, detail = server.wait_ready()
    if not ok:
        server.stop()
        fatal("StudyFlow could not start.\n\n" + detail)

    # 4. Native window. Blocks until the user closes it.
    try:
        start_ui(dev_mode)
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
