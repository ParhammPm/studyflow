#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""desktop/test_port_utils.py — shared port-owner helpers for the CI
test harness (smoke_test.py, runtime_test.py). 1.11.106 (CI #22).

CI run #22 failed in the in-build smoke test: the built EXE --server
exited 1 before /api/health answered — a program already listened on
the test port 18765 but never answered /api/health (the pre-bind
probe reported "timed out"). The same stuck listener killed run #20
twice on 8765; run #21's diagnostic found "8765: no listener", so
it is intermittent, per-VM, and its identity is UNKNOWN. Two harness
flaws let it kill the run instead of naming it:
  (1) port_free() treated a connect TIMEOUT as "free" (socket.timeout
      is an OSError), so the smoke test spawned the EXE straight
      into the stuck port;
  (2) nothing identified the listener's owner, so the failure could
      not say WHO held the port.
This module fixes both, for the HARNESS ONLY — the product probe in
server.py still exits 1 on "stuck", and the launcher's self-heal
(try_recover_stuck_own_backend) is untouched. The helpers mirror the
launcher's proven implementations (find_port_owner_pid,
describe_process, process_image, process_cmdline, is_own_backend,
_stop_process_by_pid, _parent_alive) so the harness and the product
agree on what "provably our own backend" means. Never kills a
foreign process: only a stuck process that is provably our own
backend (StudyFlow.exe --server, or python running server.py) AND
does not answer /api/health is stopped; a healthy server is never
touched, and a foreign or unknown occupant fails the test with its
identity in the message.

Stdlib only, no side effects on import. Safe to import on any
platform; the Windows-only paths degrade to None/"" elsewhere.
"""
import os
import socket
import subprocess
import sys
import time

HOST = "127.0.0.1"


# ------------------------------------------------------------ port state

def classify_port(port, host=HOST, timeout=1.0):
    """Classify what a TCP connect to host:port does:
      "free"    — connection refused (nothing listening);
      "busy"    — connection accepted (a listener is there);
      "timeout" — the connect itself timed out (a silent or
                  backlogged listener that accepts but never
                  answers — the CI #20/#22 stuck listener).
    A timeout is NEVER "free": the old port_free() returned True on
    any OSError, so a connect timeout read as "free" and the smoke
    test spawned straight into the stuck port. Any other OSError
    (e.g. network unreachable) is "busy" — the safe direction: the
    caller fails with the occupant named instead of spawning blind.
    """
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return "busy"
    except socket.timeout:
        return "timeout"
    except ConnectionRefusedError:
        return "free"
    except OSError:
        return "busy"


def port_free(port, host=HOST):
    """True only when a connect is refused — nothing listens."""
    return classify_port(port, host) == "free"


def bind_probe(port, host=HOST):
    """True when a fresh socket can bind host:port right now (no
    SO_REUSEADDR) — the only check that sees TIME_WAIT, which a
    connect probe cannot (a refused connect still means the bind
    would fail EADDRINUSE). The socket is bound but never listens
    and is closed at once, so nothing is left behind."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


# -------------------------------------------------------- owner lookup

def parse_netstat_listeners(text, port):
    """PIDs owning a 127.0.0.1:port LISTENING socket, from `netstat
    -ano` output text. Pure (testable anywhere). Same parser as
    runtime_test.py (kept in sync)."""
    pids = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 5 or parts[0] != "TCP":
            continue
        if parts[3] != "LISTENING":
            continue
        if parts[1] not in ("127.0.0.1:{}".format(port),
                            "[::1]:{}".format(port)):
            continue
        try:
            pids.append(int(parts[4]))
        except ValueError:
            continue
    return pids


def _linux_port_owner_pid(port):
    """PID owning a 127.0.0.1:port LISTEN socket, via /proc (same
    algorithm as launcher._linux_port_owner_pid). Best effort: None
    when /proc is unavailable or the socket is not found."""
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
    """PID owning a 127.0.0.1:port LISTEN socket, via netstat -ano
    (same algorithm as launcher._windows_port_owner_pid)."""
    try:
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True,
            timeout=10).stdout or ""
    except Exception:
        return None
    pids = parse_netstat_listeners(out, port)
    return pids[0] if pids else None


def port_owner_pid(port):
    """Owning PID of the 127.0.0.1:port listener, or None (best
    effort — callers must work without it)."""
    if sys.platform == "win32":
        return _windows_port_owner_pid(port)
    if sys.platform.startswith("linux"):
        return _linux_port_owner_pid(port)
    return None


def _read_proc_file(pid, filename, binary=False):
    """Read /proc/<pid>/<filename>, retrying briefly: right after a
    fork the entry can read empty until the child execs, so a single
    read is not reliable evidence. Returns the content, or "" when
    unreadable. Never raises. (Same as launcher._read_proc_file.)"""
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
    when unreadable. Never raises. (Same as launcher.process_image:
    Windows tasklist; other platforms /proc/<pid>/comm.)"""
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
    raises. (Same as launcher.process_cmdline: Windows PowerShell
    Get-CimInstance Win32_Process — wmic is removed from current
    Windows 11; other platforms /proc/<pid>/cmdline.)"""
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


def describe_process(pid):
    """Fullest one-line description of a PID for error messages
    ("python3 server.py (pid 1234)"), or "pid N" when nothing can
    be read. Never raises. Prefers the command line (the evidence
    that names the occupant); falls back to the image name."""
    if pid is None:
        return "pid ?"
    cmdline = process_cmdline(pid)
    if cmdline:
        return "{} (pid {})".format(cmdline, pid)
    image = process_image(pid)
    if image:
        return "{} (pid {})".format(image, pid)
    return "pid {}".format(pid)


def is_own_backend(image, cmdline):
    """True ONLY when the process is provably our own backend —
    the launcher's exact definition (kept in sync):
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


# --------------------------------------------------------- stopping

def pid_alive(pid):
    """True when the process `pid` still exists. Windows: ask the
    process for its exit code with GetExitCodeProcess — only
    STILL_ACTIVE (259) means alive (a dead process whose kernel
    object still exists still answers OpenProcess). POSIX: a zombie
    (state Z) is dead but unreaped, so /proc/<pid>/stat is read
    first; otherwise kill(pid, 0). A checker error counts as alive
    (never kill on uncertain evidence). (Same as
    launcher._parent_alive.)"""
    if not pid or pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            import ctypes
            kernel32 = ctypes.windll.kernel32
            # PROCESS_QUERY_LIMITED_INFORMATION
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong(0)
                ok = kernel32.GetExitCodeProcess(
                    handle, ctypes.byref(code))
                if not ok:
                    return True
                return code.value == 259
            finally:
                kernel32.CloseHandle(handle)
        try:
            with open("/proc/{}/stat".format(pid), "rb") as f:
                stat = f.read()
            state = stat.rsplit(b")", 1)[-1].split()[0]
            if state == b"Z":
                return False
        except Exception:
            pass
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True
    except Exception:
        return True


def stop_process_by_pid(pid, timeout_s=10.0):
    """Stop a process by PID (terminate, then kill) and wait until
    it is gone, up to timeout_s. Returns True when the PID no
    longer answers as alive. Never raises. (Same as
    launcher._stop_process_by_pid: Windows taskkill /F; POSIX
    SIGTERM, then SIGKILL.)"""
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
        if not pid_alive(int(pid)):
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
        if not pid_alive(int(pid)):
            return True
        time.sleep(0.25)
    return False


# ------------------------------------------------- the recovery gate

def health_ok(port, timeout=2.0):
    """True when /api/health on the port answers {"ok": true}."""
    import urllib.request
    import json
    try:
        req = urllib.request.Request(
            "http://{}:{}/api/health".format(HOST, port), method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return isinstance(data, dict) and bool(data.get("ok"))
    except Exception:
        return False


def clear_stuck_own_backend(port, timeout=10.0):
    """Clear a test port for the harness, or explain why it cannot
    be cleared. Returns (cleared, detail):
      - port free -> (True, "port N is free");
      - a HEALTHY server owns it -> (False, ...) — a healthy
        server is never stopped, whoever it belongs to;
      - a stuck process provably OUR OWN backend -> stop it, wait
        for the port to free AND become bindable (the bind probe
        is the only check that sees TIME_WAIT), retry once by
        re-checking, then (True, "stopped stuck own backend ...");
      - a foreign occupant -> (False, ...) naming it (image +
        command line + PID) so the next failure names the culprit;
      - owner unidentifiable -> (False, ...) saying so with the
        connect-probe state.
    Never kills a foreign process. Never raises (a checker error
    fails closed as "could not be identified/stopped").
    """
    try:
        state = classify_port(port)
        if state == "free":
            return True, "port {} is free".format(port)
        # A healthy server is never touched — it is a live server
        # (the user's own, or a previous test run's that did not
        # stop), not a stuck leftover.
        if health_ok(port):
            return False, ("a healthy StudyFlow server already owns "
                           "port {} ({}) — refusing to stop it; close "
                           "it and re-run".format(
                               port, describe_process(
                                   port_owner_pid(port))))
        pid = port_owner_pid(port)
        if not pid:
            return False, ("a program is listening on port {} but "
                           "its owner could not be identified "
                           "(connect probe: {}) — close the program "
                           "using port {} and re-run".format(
                               port, state, port))
        image = process_image(pid)
        cmdline = process_cmdline(pid)
        desc = describe_process(pid)
        if not is_own_backend(image, cmdline):
            return False, ("a foreign program owns port {}: {} — "
                           "close it and re-run (this test never "
                           "kills a process it did not start)"
                           .format(port, desc))
        if not stop_process_by_pid(pid, timeout_s=timeout):
            return False, ("could not stop stuck own backend {} on "
                           "port {}".format(desc, port))
        deadline = time.time() + timeout
        while time.time() < deadline:
            if classify_port(port) == "free" and bind_probe(port):
                return True, ("stopped stuck own backend {} — port "
                              "{} is free".format(desc, port))
            time.sleep(0.25)
        return False, ("stopped own backend {} but port {} is still "
                       "not bindable".format(desc, port))
    except Exception as exc:  # noqa: BLE001 — the gate must never crash a test
        return False, "port check failed: {}".format(exc)
