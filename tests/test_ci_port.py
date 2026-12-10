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
        # The foreign listener and every probe use the test port.
        self.assertIn("str(self.port)", src)
        self.assertIn("port_free(self.port)", src)
        self.assertIn("netstat_owner_pid(self.port)", src)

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
        # Both the smoke step and the runtime step use the test port.
        self.assertIn(
            "smoke_test.py --mode server --exe "
            "dist\\StudyFlow\\StudyFlow.exe --expected-version "
            "${{ steps.version.outputs.version }} --port 18765", wf)
        self.assertIn(
            "runtime_test.py --exe dist\\StudyFlow\\StudyFlow.exe "
            "--expected-version "
            "${{ steps.version.outputs.version }} --port 18765", wf)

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


if __name__ == "__main__":
    unittest.main()
