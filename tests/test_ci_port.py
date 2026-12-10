#!/usr/bin/env python3
"""StudyFlow CI test-port tests — v1.11.104 (CI #20).

CI run #20 failed twice the same way: the in-build smoke test died
because something on the GitHub Windows runner holds port 8765
(accepts TCP, never answers /api/health). The CI smoke + runtime
tests now run the whole desktop stack on test port 18765 via
KONKUR_PORT (the frozen EXE drops --port args, so the port travels
in the child env). The product default stays 8765.

Run from the tree root (tests/run_tests.py discovers test_*.py).
Live tests use throwaway ports (18765/18766) and throwaway
KONKUR_DATA_DIRs; the real %APPDATA%\\KonkurApp is never touched.

v1.11.105 (CI #21): RT3 runs on its OWN port (--rt3-port, default
port - 1) because RT3's foreign listener (`python -m http.server`,
HTTP/1.0 — the SERVER closes first) leaves server-side TIME_WAIT
sockets on its port after it is terminated; the --server bind
(SO_EXCLUSIVEADDRUSE on Windows, no SO_REUSEADDR) cannot rebind
that port until TIME_WAIT clears, while port_free() still reports
"free" (a TCP connect is refused). CI #21 failed exactly that way
(RT4's first --server could not bind 18765 after RT3's listener
died). The live tests below prove the trap and run the real
RT3-then-RT4 sequence against a shim EXE on Linux.
"""
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(TREE, "desktop"))
import smoke_test  # noqa: E402
import runtime_test  # noqa: E402

TEST_PORT = 18765


class TestCIPort_11104(unittest.TestCase):
    """v1.11.104 — CI smoke + runtime tests run on test port 18765."""

    def setUp(self):
        super().setUp()
        self._tmp = []

    def tearDown(self):
        for d in self._tmp:
            try:
                import shutil
                shutil.rmtree(d, ignore_errors=True)
            except Exception:
                pass
        super().tearDown()

    # ---------------------------------------------------------- helpers

    def _port_free(self, port, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port),
                                             timeout=1.0):
                    return False
            except OSError:
                return True
            time.sleep(0.5)
        return False

    def _write_shim(self, dying=False):
        """A fake EXE that mimics the frozen bundle: accepts
        --server, DROPS any --port arg (launcher.py sets
        sys.argv = ["server.py"]), and serves via server.py — so the
        port can only arrive through KONKUR_PORT in the env."""
        d = tempfile.mkdtemp(prefix="sf-11104-shim-")
        self._tmp.append(d)
        path = os.path.join(d, "fake-exe")
        if dying:
            src = ("#!/usr/bin/env python3\n"
                   "import sys; sys.exit(1)\n")
        else:
            src = ("#!/usr/bin/env python3\n"
                   "import os, runpy, sys\n"
                   "sys.argv = ['server.py']\n"
                   "sys.path.insert(0, %r)\n"
                   "runpy.run_path(os.path.join(%r, 'server.py'), "
                   "run_name='__main__')\n" % (TREE, TREE))
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)
        os.chmod(path, 0o755)
        return path

    # --------------------------------------------------- static wiring

    def test_smoke_test_port_plumbing(self):
        with open(os.path.join(TREE, "desktop", "smoke_test.py"),
                  encoding="utf-8") as f:
            src = f.read()
        # --port option exists; the port travels to the child in the
        # KONKUR_PORT env var, never as a --port argument.
        self.assertIn('"--port"', src)
        self.assertIn("KONKUR_PORT=str(port)", src)
        self.assertIn("TEST_PORT = 18765", src)
        # wait_health fails fast when the child already exited.
        self.assertIn("def wait_health(timeout, proc=None)", src)
        self.assertIn("proc.poll() is not None", src)

    def test_runtime_test_port_plumbing(self):
        with open(os.path.join(TREE, "desktop", "runtime_test.py"),
                  encoding="utf-8") as f:
            src = f.read()
        self.assertIn('"--port"', src)
        self.assertIn("TEST_PORT = 18765", src)
        self.assertIn("KONKUR_PORT=str(port)", src)
        # 1.11.105 (CI #21): RT3 runs on its own port — the foreign
        # listener and every RT3 probe use rt3_port, not self.port.
        self.assertIn('"--rt3-port"', src)
        self.assertIn("MAIN_PORT = 18766", src)
        self.assertIn("def resolve_rt3_port", src)
        self.assertIn("str(self.rt3_port)", src)
        self.assertIn("port_free(self.rt3_port)", src)
        self.assertIn("netstat_owner_pid(self.rt3_port)", src)

    def test_build_bat_passes_test_port(self):
        with open(os.path.join(TREE, "desktop", "build.bat"),
                  encoding="utf-8") as f:
            bat = f.read()
        self.assertIn("--port 18765", bat)

    def test_workflow_diagnostic_before_build_and_test_port(self):
        with open(os.path.join(
                TREE, ".github", "workflows", "build-windows.yml"),
                encoding="utf-8") as f:
            wf = f.read()
        # The diagnostic step runs BEFORE the build (a later step
        # would be skipped when the build fails) and never fails.
        self.assertIn("Report port 8765 listeners", wf)
        self.assertLess(wf.index("Report port 8765 listeners"),
                        wf.index("Build (PyInstaller"))
        self.assertIn("Get-NetTCPConnection -LocalPort 8765", wf)
        self.assertIn("continue-on-error: true", wf)
        # The smoke step still uses test port 18765; the runtime
        # step uses --port 18766 (RT4/RT5/RT10) with --rt3-port
        # 18765 (RT3's foreign listener) since 1.11.105 (CI #21).
        self.assertIn(
            "smoke_test.py --mode server --exe "
            "dist\\StudyFlow\\StudyFlow.exe --expected-version "
            "${{ steps.version.outputs.version }} --port 18765", wf)
        self.assertIn(
            "runtime_test.py --exe dist\\StudyFlow\\StudyFlow.exe "
            "--expected-version "
            "${{ steps.version.outputs.version }} --port 18766 "
            "--rt3-port 18765", wf)

    # -------------------------------------------------- resolve_port()

    def test_resolve_port_units(self):
        for mod in (smoke_test, runtime_test):
            with self.subTest(mod=mod.__name__):
                self.assertEqual(mod.resolve_port(18765), 18765)
                self.assertEqual(mod.resolve_port(0), 8765)
                self.assertEqual(mod.resolve_port(70000), 8765)
                with mock.patch.dict(os.environ, {}, clear=True):
                    self.assertEqual(mod.resolve_port(None), 8765)
                with mock.patch.dict(
                        os.environ, {"KONKUR_PORT": "18765"}):
                    self.assertEqual(mod.resolve_port(None), 18765)
                with mock.patch.dict(
                        os.environ, {"KONKUR_PORT": "abc"}):
                    self.assertEqual(mod.resolve_port(None), 8765)

    # ------------------------------------------------------ live runs

    def test_live_smoke_on_test_port(self):
        port = TEST_PORT
        self.assertTrue(self._port_free(port, 10),
                        "port %d busy before the live smoke test" % port)
        shim = self._write_shim()
        proc = subprocess.run(
            [sys.executable,
             os.path.join(TREE, "desktop", "smoke_test.py"),
             "--mode", "server", "--exe", shim,
             "--port", str(port)],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0,
                         proc.stdout + proc.stderr)
        self.assertIn("SMOKE server: PASS", proc.stdout)
        self.assertTrue(self._port_free(port, 10),
                        "port %d still busy after the smoke run" % port)

    def test_live_smoke_fail_fast_on_dead_child(self):
        # A child that exits immediately must fail in seconds, not
        # after the full 60 s health timeout (1.11.104 fail-fast).
        port = TEST_PORT + 1
        self.assertTrue(self._port_free(port, 10),
                        "port %d busy before the fail-fast test" % port)
        dying = self._write_shim(dying=True)
        t0 = time.time()
        proc = subprocess.run(
            [sys.executable,
             os.path.join(TREE, "desktop", "smoke_test.py"),
             "--mode", "server", "--exe", dying,
             "--port", str(port), "--timeout", "60"],
            capture_output=True, text=True, timeout=120)
        elapsed = time.time() - t0
        self.assertEqual(proc.returncode, 1,
                         proc.stdout + proc.stderr)
        self.assertIn("SMOKE server: FAIL", proc.stdout)
        self.assertIn("process exited with code 1", proc.stdout)
        self.assertLess(elapsed, 20,
                        "fail-fast did not fire: %.1fs" % elapsed)

    def test_runtime_check_passes(self):
        proc = subprocess.run(
            [sys.executable,
             os.path.join(TREE, "desktop", "runtime_test.py"),
             "--check"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0,
                         proc.stdout + proc.stderr)
        self.assertIn("pure helpers OK", proc.stdout)


class TestCIPort_11105(unittest.TestCase):
    """v1.11.105 — RT3 runs on its own port (CI #21 TIME_WAIT)."""

    RT3_PORT = 18773
    MAIN_PORT = 18774

    def setUp(self):
        super().setUp()
        self._tmp = []

    def tearDown(self):
        for d in self._tmp:
            try:
                import shutil
                shutil.rmtree(d, ignore_errors=True)
            except Exception:
                pass
        super().tearDown()

    # ---------------------------------------------------------- helpers

    def _mktemp(self, prefix):
        d = tempfile.mkdtemp(prefix=prefix)
        self._tmp.append(d)
        return d

    def _pick_free_port(self):
        """A port that is bindable right now (no stale TIME_WAIT):
        bind(0) picks one, close, return it."""
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]
        finally:
            s.close()

    def _port_free(self, port, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port),
                                             timeout=1.0):
                    return False
            except OSError:
                return True
            time.sleep(0.5)
        return False

    def _write_rt_shim(self, stub_dir):
        """A fake EXE that mimics the frozen bundle for the RT live
        test: --server runs server.py (dropping any --port arg, with
        sys.frozen=True so /api/version reports frozen=true); any
        other invocation runs launcher.py (with the webview stub on
        sys.path — check_ui_imports() only does `import webview`)."""
        d = self._mktemp("sf-11105-shim-")
        path = os.path.join(d, "fake-exe")
        src = ("#!/usr/bin/env python3\n"
               "import os, runpy, sys\n"
               "TREE = %r\n"
               "STUB_DIR = %r\n"
               "def _drop_port_args(argv):\n"
               "    out = []\n"
               "    skip_next = False\n"
               "    for a in argv:\n"
               "        if skip_next:\n"
               "            skip_next = False\n"
               "            continue\n"
               "        if a == '--port':\n"
               "            skip_next = True\n"
               "            continue\n"
               "        if a.startswith('--port='):\n"
               "            continue\n"
               "        out.append(a)\n"
               "    return out\n"
               "argv = _drop_port_args(sys.argv[1:])\n"
               "sys.path.insert(0, TREE)\n"
               "if '--server' in argv:\n"
               "    sys.frozen = True\n"
               "    sys.argv = ['server.py']\n"
               "    runpy.run_path(os.path.join(TREE, 'server.py'), "
               "run_name='__main__')\n"
               "else:\n"
               "    sys.path.insert(0, STUB_DIR)\n"
               "    sys.argv = ['StudyFlow.exe']\n"
               "    runpy.run_path(os.path.join(TREE, 'desktop', "
               "'launcher.py'), run_name='__main__')\n"
               % (TREE, stub_dir))
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)
        os.chmod(path, 0o755)
        return path

    def _write_fakes(self):
        """taskkill + netstat + webview stub for the Linux RT live
        test. RT's netstat_owner_pid() shells out to `netstat -ano`
        and parses Windows-format lines, so the fake prints those
        lines for real 127.0.0.1 LISTEN sockets (via /proc/net/tcp).
        taskkill is a safety net (RT3's launcher exits at fatal(),
        so it is normally never called)."""
        d = self._mktemp("sf-11105-fakes-")
        # taskkill /F /PID <pid> -> kill -9 <pid>
        tk = os.path.join(d, "taskkill")
        with open(tk, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n"
                    "# Fake taskkill for the Linux RT live test.\n"
                    "pid=\"\"\n"
                    "prev=\"\"\n"
                    "for a in \"$@\"; do\n"
                    "  if [ \"$prev\" = \"/PID\" ]; then pid=\"$a\"; fi\n"
                    "  prev=\"$a\"\n"
                    "done\n"
                    "[ -n \"$pid\" ] && kill -9 \"$pid\" 2>/dev/null\n"
                    "exit 0\n")
        os.chmod(tk, 0o755)
        # netstat -ano -> Windows-format LISTENING lines.
        ns = os.path.join(d, "netstat")
        with open(ns, "w", encoding="utf-8") as f:
            f.write("#!/usr/bin/env python3\n"
                    "\"\"\"Fake `netstat -ano` for the Linux RT live test:\n"
                    "Windows-format LISTENING lines for real 127.0.0.1\n"
                    "sockets, derived from /proc/net/tcp.\"\"\"\n"
                    "import os\n"
                    "def _inodes():\n"
                    "    found = {}\n"
                    "    try:\n"
                    "        with open('/proc/net/tcp', encoding='utf-8') as fh:\n"
                    "            lines = fh.readlines()[1:]\n"
                    "    except OSError:\n"
                    "        return found\n"
                    "    for line in lines:\n"
                    "        parts = line.split()\n"
                    "        if len(parts) < 10 or parts[3] != '0A':\n"
                    "            continue\n"
                    "        ip_hex, port_hex = parts[1].rsplit(':', 1)\n"
                    "        if ip_hex.upper() != '0100007F':\n"
                    "            continue\n"
                    "        found.setdefault(int(port_hex, 16), set()).add(parts[9])\n"
                    "    return found\n"
                    "def _pid_for_inode(inode):\n"
                    "    for pid in os.listdir('/proc'):\n"
                    "        if not pid.isdigit():\n"
                    "            continue\n"
                    "        fd_dir = os.path.join('/proc', pid, 'fd')\n"
                    "        try:\n"
                    "            fds = os.listdir(fd_dir)\n"
                    "        except OSError:\n"
                    "            continue\n"
                    "        for fd in fds:\n"
                    "            try:\n"
                    "                target = os.readlink(os.path.join(fd_dir, fd))\n"
                    "            except OSError:\n"
                    "                continue\n"
                    "            if target == 'socket:[%s]' % inode:\n"
                    "                return int(pid)\n"
                    "    return None\n"
                    "print('Active Connections')\n"
                    "print('  Proto  Local Address          Foreign Address        State           PID')\n"
                    "for port in sorted(_inodes()):\n"
                    "    for inode in sorted(_inodes()[port]):\n"
                    "        pid = _pid_for_inode(inode)\n"
                    "        if pid is not None:\n"
                    "            print('  TCP    127.0.0.1:%d         0.0.0.0:0              LISTENING       %d' % (port, pid))\n")
        os.chmod(ns, 0o755)
        # webview stub: check_ui_imports() only imports the module.
        with open(os.path.join(d, "webview.py"), "w",
                  encoding="utf-8") as f:
            f.write("\"\"\"Minimal pywebview stub for the Linux RT live test.\n"
                    "RT3 exits at fatal() before any window is created,\n"
                    "so only the import needs to succeed.\"\"\"\n"
                    "def create_window(*args, **kwargs):\n"
                    "    raise RuntimeError('no window on headless Linux')\n")
        return d

    # --------------------------------------------------- the TIME_WAIT trap

    def test_time_wait_blocks_rebind_after_http_server(self):
        # The CI #21 mechanism, proven live: an http.server that is
        # probed and then killed leaves server-side TIME_WAIT on its
        # port; a fresh bind WITHOUT SO_REUSEADDR then fails with
        # EADDRINUSE even though a TCP connect is refused (so
        # port_free() reports "free" while bind() fails).
        port = self._pick_free_port()
        s0 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s0.bind(("127.0.0.1", port))
        except OSError as exc:
            self.fail("picked port %d is not bindable before the "
                      "test (%s) — stale TIME_WAIT?" % (port, exc))
        finally:
            s0.close()
        srv = subprocess.Popen(
            [sys.executable, "-m", "http.server", str(port),
             "--bind", "127.0.0.1"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.time() + 15
            bound = False
            while time.time() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", port),
                                                 timeout=1.0):
                        bound = True
                        break
                except OSError:
                    time.sleep(0.25)
            self.assertTrue(bound, "http.server did not bind in 15 s")
            import http.client
            for _ in range(3):
                c = http.client.HTTPConnection("127.0.0.1", port,
                                             timeout=2)
                c.request("GET", "/api/health")
                r = c.getresponse()
                r.read()
                c.close()
                self.assertEqual(r.status, 404,
                                 "http.server should 404 /api/health")
        finally:
            srv.terminate()
            try:
                srv.wait(timeout=10)
            except subprocess.TimeoutExpired:
                srv.kill()
                srv.wait(timeout=5)
        # Connect is refused now (port_free says "free")...
        self.assertTrue(self._port_free(port, 10),
                        "port %d still accepting after the listener "
                        "died" % port)
        # ...but a fresh bind WITHOUT SO_REUSEADDR must fail.
        failed = 0
        last_exc = None
        for _ in range(3):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.bind(("127.0.0.1", port))
            except OSError as exc:
                failed += 1
                last_exc = exc
            finally:
                s.close()
        self.assertEqual(
            failed, 3,
            "expected all 3 binds to fail with EADDRINUSE (server-side "
            "TIME_WAIT); %d failed, last error: %r — the trap did not "
            "reproduce on this platform" % (failed, last_exc))

    # --------------------------------------------------- the port split

    def test_rt3_rt4_port_split(self):
        # Static: the split exists in runtime_test.py.
        with open(os.path.join(TREE, "desktop", "runtime_test.py"),
                  encoding="utf-8") as f:
            src = f.read()
        self.assertIn("TEST_PORT = 18765", src)
        self.assertIn("MAIN_PORT = 18766", src)
        self.assertIn('"--rt3-port"', src)
        self.assertIn("def resolve_rt3_port", src)
        self.assertIn("self.rt3_port", src)
        # Live: RT resolves the two ports and envs correctly.
        data_dir = self._mktemp("sf-11105-rt-data-")
        rt = runtime_test.RT("StudyFlow.exe", "1.11.105", data_dir,
                             port=18766)
        self.assertEqual(rt.port, 18766)
        self.assertEqual(rt.rt3_port, 18765)
        self.assertNotEqual(rt.port, rt.rt3_port)
        self.assertEqual(rt.env["KONKUR_PORT"], "18766")
        self.assertEqual(rt._env_for(18765)["KONKUR_PORT"], "18765")
        self.assertEqual(rt._env_for(18766)["KONKUR_PORT"], "18766")
        # Explicit --rt3-port wins over the default (port - 1).
        rt2 = runtime_test.RT("StudyFlow.exe", "1.11.105", data_dir,
                              port=18766, rt3_port=18770)
        self.assertEqual(rt2.rt3_port, 18770)
        # Default ports: 8765 -> RT3 on 8764.
        rt3 = runtime_test.RT("StudyFlow.exe", "1.11.105", data_dir)
        self.assertEqual(rt3.port, 8765)
        self.assertEqual(rt3.rt3_port, 8764)
        # resolve_rt3_port units.
        self.assertEqual(runtime_test.resolve_rt3_port(None, 18766),
                         18765)
        self.assertEqual(runtime_test.resolve_rt3_port(18765, 18766),
                         18765)
        self.assertEqual(runtime_test.resolve_rt3_port(0, 18766),
                         18765)
        self.assertEqual(runtime_test.resolve_rt3_port(70000, 18766),
                         18765)
        # Workflow: RT step passes both ports; smoke stays on 18765.
        with open(os.path.join(
                TREE, ".github", "workflows", "build-windows.yml"),
                encoding="utf-8") as f:
            wf = f.read()
        self.assertIn("--port 18766 --rt3-port 18765", wf)
        self.assertIn(
            "smoke_test.py --mode server --exe "
            "dist\\StudyFlow\\StudyFlow.exe --expected-version "
            "${{ steps.version.outputs.version }} --port 18765", wf)

    # --------------------------------------------------- live RT3 -> RT4

    def test_live_rt3_then_rt4_sequence(self):
        # The CI #21 failure sequence, run live on Linux against the
        # shim EXE: RT3's foreign listener dies leaving TIME_WAIT on
        # its port, then RT4's first --server must still become
        # healthy — because it binds the OTHER port. (RT10 is not
        # run here: it needs a real window/WebView2.)
        rt3_port, main_port = self.RT3_PORT, self.MAIN_PORT
        self.assertTrue(self._port_free(rt3_port, 10),
                        "RT3 port %d busy before the test" % rt3_port)
        self.assertTrue(self._port_free(main_port, 10),
                        "main port %d busy before the test" % main_port)
        fakes = self._write_fakes()
        shim = self._write_rt_shim(fakes)
        data_dir = self._mktemp("sf-11105-rt-data-")
        rt = runtime_test.RT(shim, "1.11.105", data_dir,
                             port=main_port, rt3_port=rt3_port)
        old_path = os.environ.get("PATH", "")
        old_display = os.environ.pop("DISPLAY", None)
        os.environ["PATH"] = fakes + os.pathsep + old_path
        try:
            rt.rt3_foreign_listener()
            self.assertTrue(
                self._port_free(rt3_port, 10),
                "RT3 port %d still busy after RT3" % rt3_port)
            rt.rt4_two_servers()
            self.assertTrue(
                self._port_free(main_port, 10),
                "main port %d still busy after RT4" % main_port)
        finally:
            os.environ["PATH"] = old_path
            if old_display is not None:
                os.environ["DISPLAY"] = old_display
        names = [n for n, ok, _ in rt.results]
        self.assertIn("RT3 launcher logged decision=foreign", names)
        self.assertIn("RT3 foreign event names the listener pid",
                      names)
        self.assertIn("RT4 first --server becomes healthy", names)
        self.assertIn("RT4 first --server version matches", names)
        self.assertIn("RT4 second --server exits (bind fails)", names)
        self.assertTrue(all(ok for _, ok, _ in rt.results),
                        "RT3/RT4 results: %r" % (rt.results,))


if __name__ == "__main__":
    unittest.main()
