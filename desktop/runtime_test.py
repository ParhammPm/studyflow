#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runtime_test.py — headless runtime tests for the built StudyFlow
EXE on a Windows runner (CI stage 2 / RT plan).

Covers the false-port fix (1.11.97) behaviours that only the real
frozen EXE can prove (RT3/RT4/RT5/RT10 of the RT1–RT10 plan in the
root-cause report §6.2):
  RT3  a foreign listener on the test port -> the launcher refuses
       with the foreign error (PID named in studyflow-launcher.log),
       exits non-zero, and the listener is left untouched;
  RT4  two `StudyFlow.exe --server` runs -> exactly one server
       (the second exits on its failed bind; the first stays
       healthy);
  RT5  after every stop, the test port is freed (checked after RT4
       and after RT10);
  RT10 a full launcher run (window opens) closed by killing the
       launcher PID -> the --server child exits by itself via the
       parent watchdog and frees the port.

Port (1.11.104): --port N wins, then the KONKUR_PORT env var, else
8765 (same rule as srv/common.py resolve_port). CI runs on test
port 18765: the GitHub runner has a squatter on 8765 (accepts TCP
but never answers /api/health — CI run #20 failed twice the same
way), so the smoke + runtime tests run the whole desktop stack on
18765. The port travels to the child processes in the KONKUR_PORT
env var, NEVER as a --port argument: the frozen EXE drops --port
args (launcher.py sets sys.argv = ["server.py"] in --server mode),
and the launcher (1.11.104) honours KONKUR_PORT for its own probe
too. The product default stays 8765.

Windows-only: the EXE, taskkill, netstat and the WebView2 window
only exist there. On any other platform the script exits 3
("SKIP: Windows-only") without doing anything.

How the verdicts are judged (no GUI interaction): the frozen EXE
is windowed, so a fatal dialog (MessageBox) blocks the launcher
process until it is dismissed — the script therefore NEVER waits
for the launcher process to exit on the RT3 path. It judges by the
evidence the launcher writes itself: the JSON probe-event line in
studyflow-launcher.log (decision "foreign", pid == the listener),
the listener process still alive, and the port still busy. The
launcher is then killed by PID and the listener re-checked. RT10
kills ONLY the launcher PID (never `taskkill /IM StudyFlow.exe`,
which would also kill the --server child outright and prove
nothing about the watchdog).

Usage (from the repo root, on the Windows runner):
  python desktop\\runtime_test.py --exe dist\\StudyFlow\\StudyFlow.exe
      [--expected-version 1.11.97] [--data-dir %TEMP%\\sf-rt] [--port 18765]
  Exit 0 = all RT checks pass; 1 = a check failed; 3 = skipped
  (not Windows). --check only validates the pure helpers
  (netstat parsing, log-line parsing) and exits 0 on any platform.

All data goes to a throwaway KONKUR_DATA_DIR; the real
%APPDATA%\\KonkurApp is never touched.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

HOST = "127.0.0.1"
PORT = 8765
# 1.11.104 (CI #20): the CI test port — see the module docstring.
TEST_PORT = 18765
LAUNCHER_LOG = "studyflow-launcher.log"
SERVER_LOG = "studyflow-server.log"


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


# ------------------------------------------------------------ pure bits
# (validated on Linux with --check; the Windows-only paths below
# only call these plus subprocess/socket.)

def parse_netstat_listeners(text, port=PORT):
    """PIDs owning a 127.0.0.1:port LISTENING socket, from `netstat
    -ano` output text. Pure (testable anywhere)."""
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


def probe_log_events(data_dir):
    """JSON probe-event lines from studyflow-launcher.log ({} list;
    [] when the log does not exist yet)."""
    path = os.path.join(data_dir, LAUNCHER_LOG)
    events = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line.startswith("{"):
                    try:
                        events.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return events


# --------------------------------------------------------- win helpers

def port_free(port=PORT):
    try:
        with socket.create_connection((HOST, port), timeout=1.0):
            return False
    except OSError:
        return True


def wait_until(fn, timeout, step=0.5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if fn():
            return True
        time.sleep(step)
    return False


def get_json(path, port=PORT, timeout=2.0):
    import urllib.request
    try:
        with urllib.request.urlopen(
                "http://{}:{}{}".format(HOST, port, path),
                timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except Exception as exc:
        return None, exc


def pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def taskkill_pid(pid):
    r = subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                       stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False)
    return r.returncode


def netstat_owner_pid(port=PORT):
    try:
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True,
            timeout=10).stdout or ""
    except Exception:
        return None
    pids = parse_netstat_listeners(out, port)
    return pids[0] if pids else None


def tail_log(data_dir, name, n=15):
    path = os.path.join(data_dir, name)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        return "\n".join(lines[-n:])
    except OSError:
        return "(log missing: {})".format(path)


class RT:
    """One run: fresh data dir, the EXE under test, per-check
    results. fail() records and raises so the run stops at the
    first failed check (the logs still show what happened)."""

    def __init__(self, exe, expected_version, data_dir, port=PORT):
        self.exe = os.path.abspath(exe)
        self.expected_version = expected_version
        self.data_dir = data_dir
        self.port = port
        # KONKUR_PORT carries the port to every child: the frozen
        # EXE drops --port args, and the launcher (1.11.104) honours
        # KONKUR_PORT for its own probe too.
        self.env = dict(os.environ, KONKUR_DATA_DIR=data_dir,
                        KONKUR_PORT=str(port))
        self.results = []

    def check(self, name, ok, detail=""):
        self.results.append((name, bool(ok), detail))
        print("  [{}] {} {}".format("PASS" if ok else "FAIL", name,
                                    detail))
        if not ok:
            raise AssertionError("RT check failed: " + name)

    def start_exe(self, args):
        return subprocess.Popen(
            [self.exe] + args, env=self.env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def start_foreign_listener(self):
        """`python -m http.server <port>` as the stranger. Returns
        the Popen object (its pid is the expected foreign pid).
        The listener is spawned in its OWN process group
        (CREATE_NEW_PROCESS_GROUP on Windows): CI runs #9-#12
        were all hit ~3 s in by a Ctrl+C delivered to the step's
        console process group, which killed the listener (and the
        test) with it — run #12's RT3 check 4 failed only because
        the listener died between check 3 and check 4. A new
        group keeps the listener out of that event's reach;
        terminate()/kill() by PID still work."""
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP
        p = subprocess.Popen(
            [sys.executable, "-m", "http.server", str(self.port),
             "--bind", HOST],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags)
        assert wait_until(lambda: not port_free(self.port), timeout=15), \
            "foreign listener did not bind in 15 s"
        return p

    # ---------------------------------------------------------- RT3
    def rt3_foreign_listener(self):
        print("== RT3: foreign listener on %d ==" % self.port)
        foreign = self.start_foreign_listener()
        try:
            assert wait_until(lambda: not port_free(self.port),
                              timeout=10)
            launcher = self.start_exe([])
            try:
                # Judge by the probe log, NOT by process exit: the
                # fatal dialog blocks the launcher until dismissed.
                ok = wait_until(
                    lambda: any(
                        e.get("decision") == "foreign"
                        for e in probe_log_events(self.data_dir)),
                    timeout=60)
                self.check("RT3 launcher logged decision=foreign",
                           ok, "no foreign probe event in 60 s")
                events = [e for e in probe_log_events(self.data_dir)
                          if e.get("decision") == "foreign"]
                ev = events[-1]
                self.check("RT3 foreign event names the listener pid",
                           ev.get("pid") == foreign.pid,
                           "event pid=%r listener pid=%s"
                           % (ev.get("pid"), foreign.pid))
                # Kill the launcher NOW, before the remaining
                # checks: its fatal dialog is modal and blocks the
                # launcher process, and leaving it up while probing
                # the port cost two CI runs (an external Ctrl+C
                # killed the step ~3 s in, runs #9/#10, while the
                # dialog was up). The checks below only need the
                # listener, not the launcher.
                if launcher.poll() is None:
                    taskkill_pid(launcher.pid)
                    try:
                        launcher.wait(timeout=10)
                    except Exception:
                        pass
                self.check("RT3 listener process untouched",
                           pid_alive(foreign.pid)
                           and not port_free(self.port),
                           "listener died or lost the port")
                self.check("RT3 no server child appeared",
                           netstat_owner_pid(self.port) == foreign.pid,
                           "port owner is not the listener")
            finally:
                # Safety net: the launcher is already dead here on
                # the normal path (killed above); this only fires
                # if an earlier check raised.
                if launcher.poll() is None:
                    taskkill_pid(launcher.pid)
                    try:
                        launcher.wait(timeout=10)
                    except Exception:
                        pass
            self.check("RT3 listener survives the launcher kill",
                       pid_alive(foreign.pid)
                       and not port_free(self.port),
                       "listener died after the launcher was killed")
            print("  RT3 listener pid=%s untouched throughout"
                  % foreign.pid)
        finally:
            foreign.terminate()
            try:
                foreign.wait(timeout=10)
            except Exception:
                foreign.kill()
        self.check("RT5 (after RT3) port freed",
                   wait_until(lambda: port_free(self.port), timeout=15),
                   "port still busy after the listener stopped")

    # ---------------------------------------------------------- RT4
    def rt4_two_servers(self):
        print("== RT4: two --server runs -> one server ==")
        first = self.start_exe(["--server"])
        try:
            ok = wait_until(
                lambda: get_json("/api/health", self.port)[0] == 200,
                timeout=60)
            self.check("RT4 first --server becomes healthy", ok,
                       "no /api/health in 60 s")
            st, ver = get_json("/api/version", self.port)
            self.check("RT4 first --server version matches",
                       st == 200
                       and ver.get("version") == self.expected_version
                       and ver.get("frozen") is True,
                       "version=%r" % (ver,))
            owner = netstat_owner_pid(self.port)
            self.check("RT4 port owner is the first server",
                       owner == first.pid,
                       "owner=%r first=%s" % (owner, first.pid))
            second = self.start_exe(["--server"])
            try:
                rc = second.wait(timeout=60)
                self.check("RT4 second --server exits (bind fails)",
                           rc != 0,
                           "second --server exit=%s (expected non-zero)"
                           % rc)
            except subprocess.TimeoutExpired:
                second.kill()
                self.check("RT4 second --server exits (bind fails)",
                           False, "second --server still running after "
                           "60 s (two servers!)")
            ok = wait_until(
                lambda: get_json("/api/health", self.port)[0] == 200,
                timeout=10)
            self.check("RT4 first server still healthy", ok,
                       "first server lost health after the second exit")
            self.check("RT4 still exactly one listener",
                       netstat_owner_pid(self.port) == first.pid,
                       "port owner changed")
        finally:
            if first.poll() is None:
                first.terminate()
                try:
                    first.wait(timeout=15)
                except Exception:
                    first.kill()
        self.check("RT5 (after RT4) port freed",
                   wait_until(lambda: port_free(self.port), timeout=15),
                   "port still busy after the first server stopped")

    # --------------------------------------------------------- RT10
    def rt10_full_launcher_taskkill(self):
        print("== RT10: full launcher + taskkill -> port freed ==")
        launcher = self.start_exe([])
        try:
            ok = wait_until(
                lambda: get_json("/api/health", self.port)[0] == 200,
                timeout=90)
            self.check("RT10 launcher becomes healthy", ok,
                       "no /api/health in 90 s\nlauncher log tail:\n"
                       + tail_log(self.data_dir, LAUNCHER_LOG)
                       + "\nserver log tail:\n"
                       + tail_log(self.data_dir, SERVER_LOG))
            st, ver = get_json("/api/version", self.port)
            self.check("RT10 version + frozen flag",
                       st == 200
                       and ver.get("version") == self.expected_version
                       and ver.get("frozen") is True,
                       "version=%r" % (ver,))
            child_pid = netstat_owner_pid(self.port)
            self.check("RT10 a server child owns the port",
                       child_pid is not None
                       and child_pid != launcher.pid,
                       "owner=%r launcher=%s" % (child_pid,
                                                 launcher.pid))
            # Hard-kill ONLY the launcher PID (never /IM: that would
            # kill the child outright and prove nothing about the
            # watchdog).
            rc = taskkill_pid(launcher.pid)
            try:
                launcher.wait(timeout=10)
            except Exception:
                pass
            # NB (run #14): on Windows os.kill(pid, 0) still
            # reports a dead child as alive while the parent
            # holds its handle, so pid_alive() cannot prove the
            # launcher is gone here; the Popen exit status is
            # the reliable signal. taskkill rc is reported so a
            # real kill failure stays visible instead of silent.
            self.check("RT10 launcher is gone after taskkill",
                       launcher.poll() is not None,
                       "launcher still running (taskkill rc=%r, "
                       "poll=%r)" % (rc, launcher.poll()))
            # Release our handle to the dead launcher before the
            # watchdog wait (run #15): on Windows a dead
            # process's object lives until the last handle
            # closes, and the child's watchdog (OpenProcess)
            # would keep seeing it as alive — a real parent
            # holds no handle after the launcher dies.
            try:
                launcher.close()
            except Exception:
                pass
        finally:
            if launcher.poll() is None:
                taskkill_pid(launcher.pid)
        freed = wait_until(lambda: port_free(self.port), timeout=30)
        self.check("RT5 (after RT10) port freed by the watchdog",
                   freed,
                   "port still busy 30 s after the launcher was "
                   "taskkilled (watchdog did not free it)\nport owner "
                   "now: %r\nserver log tail:\n"
                   % (netstat_owner_pid(self.port),)
                   + tail_log(self.data_dir, SERVER_LOG))

    def run(self):
        assert os.path.isfile(self.exe), \
            "EXE not found: " + self.exe
        assert port_free(self.port), "port %d busy before the run" % self.port
        self.rt3_foreign_listener()
        assert port_free(self.port), "port %d busy after RT3" % self.port
        self.rt4_two_servers()
        assert port_free(self.port), "port %d busy after RT4" % self.port
        self.rt10_full_launcher_taskkill()
        assert port_free(self.port), "port %d busy after RT10" % self.port
        print("runtime_test: %d/%d RT checks PASS"
              % (len([r for r in self.results if r[1]]),
                 len(self.results)))
        return 0


def self_check():
    """Pure-helper validation (runs on any platform)."""
    sample = (
        "Active Connections\r\n"
        "  Proto  Local Address          Foreign Address        State           PID\r\n"
        "  TCP    127.0.0.1:8765         0.0.0.0:0              LISTENING       1234\r\n"
        "  TCP    127.0.0.1:9000         0.0.0.0:0              LISTENING       9999\r\n"
        "  TCP    127.0.0.1:8765         127.0.0.1:50000        ESTABLISHED     1234\r\n")
    assert parse_netstat_listeners(sample) == [1234], \
        parse_netstat_listeners(sample)
    assert parse_netstat_listeners(sample, port=9000) == [9999]
    assert parse_netstat_listeners("no listeners here") == []
    tmp = tempfile.mkdtemp(prefix="sf-rt-check-")
    assert probe_log_events(tmp) == []
    with open(os.path.join(tmp, LAUNCHER_LOG), "w",
              encoding="utf-8") as f:
        f.write("StudyFlow launcher: plain line\n")
        f.write('{"decision": "foreign", "pid": 42}\n')
        f.write("not json {\n")
    assert probe_log_events(tmp) == [
        {"decision": "foreign", "pid": 42}]
    print("runtime_test --check: pure helpers OK")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Headless runtime tests for the built StudyFlow "
                    "EXE (Windows runner).")
    parser.add_argument("--exe", default="",
                        help="path to StudyFlow.exe")
    parser.add_argument("--expected-version", default="",
                        help="version /api/version must report "
                             "(default: version.json next to the repo)")
    parser.add_argument("--data-dir", default="",
                        help="throwaway KONKUR_DATA_DIR (default: "
                             "a fresh temp dir)")
    parser.add_argument("--port", type=int, default=None,
                        help="Port for the whole run (default: "
                             "KONKUR_PORT env, else 8765). CI uses "
                             "18765: the GitHub runner has a squatter "
                             "on 8765 (CI #20). The port is passed to "
                             "the children via KONKUR_PORT, never as "
                             "--port: the frozen EXE drops --port args.")
    parser.add_argument("--check", action="store_true",
                        help="validate the pure helpers only, on any "
                             "platform")
    args = parser.parse_args(argv)
    if args.check:
        return self_check()
    if sys.platform != "win32":
        print("runtime_test: SKIP — Windows-only "
              "(no EXE/taskkill/netstat here)", file=sys.stderr)
        return 3
    exe = args.exe
    if not exe:
        parser.error("--exe is required on Windows")
    expected = args.expected_version
    if not expected:
        root = os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))
        with open(os.path.join(root, "version.json"),
                  encoding="utf-8") as f:
            expected = json.load(f)["version"]
    data_dir = args.data_dir or tempfile.mkdtemp(prefix="sf-rt-")
    os.makedirs(data_dir, exist_ok=True)
    port = resolve_port(args.port)
    print("runtime_test: exe=%s expected=%s data=%s port=%s"
          % (exe, expected, data_dir, port))
    if sys.platform == "win32":
        # Ignore Ctrl+C in this process: CI runs #9-#12 were all
        # hit ~3 s in by a Ctrl+C delivered to the step's console
        # process group (no script error, no timeout). Ignoring
        # the event keeps the test alive; a real step
        # cancellation still ends the run via TerminateProcess
        # after the runner's grace period.
        import signal
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        return RT(exe, expected, data_dir, port).run()
    except AssertionError as exc:
        print("RUNTIME TEST FAILED: {}".format(exc))
        return 1
    except KeyboardInterrupt:
        # An external Ctrl+C killed the step (CI runs #9/#10: the
        # runner terminated the step ~3 s into RT3 while the
        # launcher's modal dialog was up). Say so plainly instead
        # of dumping a bare traceback.
        print("RUNTIME TEST INTERRUPTED: external Ctrl+C — the "
              "step was killed from outside the script (see CI "
              "runs #9/#10); no RT check itself failed.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
