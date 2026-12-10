#!/usr/bin/env python3
"""StudyFlow launcher tests — v1.11.103 stuck-own-backend recovery
(desktop/launcher.py).

The 10 Dec failure: a stuck StudyFlow server held 8765 without
answering /api/health, the launcher spawned a shadow child that
could never be reached, and the healthy child was killed while the
stuck holder survived. The launcher now heals exactly that case:
when the port probe says "foreign", it identifies the occupant PID
+ command line and — if and only if the process is provably our own
backend (StudyFlow.exe --server, or python running server.py) AND it
does not answer /api/health — stops it, waits for the port to free,
and spawns fresh (single retry). Anything else refuses exactly as
before: never kill a stranger.

Run from the tree root (tests/run_tests.py discovers test_*.py).
Headless: the launcher module imports stdlib only at module level.
Live tests use throwaway ports (18771/18772) and restore the
launcher's PORT/HEALTH_URL/VERSION_URL constants afterwards.
"""
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(TREE, "desktop"))
import launcher  # noqa: E402


class TestOwnBackendClassifier_11103(unittest.TestCase):
    """is_own_backend(): the proof rule for the recovery path."""

    def test_frozen_server_child_is_own(self):
        self.assertTrue(launcher.is_own_backend(
            "StudyFlow.exe", r"C:\Program Files\StudyFlow\StudyFlow.exe --server"))
        self.assertTrue(launcher.is_own_backend(
            "studyflow.exe", "StudyFlow.exe --server"))

    def test_frozen_launcher_is_not_a_backend(self):
        # The launcher itself is StudyFlow.exe WITHOUT --server and
        # never listens — it must never be killed as a "backend".
        self.assertFalse(launcher.is_own_backend(
            "StudyFlow.exe", r"C:\Program Files\StudyFlow\StudyFlow.exe"))
        self.assertFalse(launcher.is_own_backend("StudyFlow.exe", ""))

    def test_python_server_py_is_own(self):
        self.assertTrue(launcher.is_own_backend(
            "python.exe", "python -u server.py"))
        self.assertTrue(launcher.is_own_backend(
            "python3", "/usr/bin/python3 /home/parham/konkur-local-site/server.py --port 8765"))

    def test_other_python_is_not_own(self):
        self.assertFalse(launcher.is_own_backend(
            "python.exe", "python desktop/launcher.py"))
        self.assertFalse(launcher.is_own_backend(
            "python3", "python -m http.server 8765"))
        self.assertFalse(launcher.is_own_backend("python.exe", ""))

    def test_stranger_is_not_own(self):
        self.assertFalse(launcher.is_own_backend("nginx.exe", "nginx"))
        self.assertFalse(launcher.is_own_backend("", ""))
        self.assertFalse(launcher.is_own_backend(None, None))


class TestStuckBackendRecovery_11103(unittest.TestCase):
    """try_recover_stuck_own_backend(): live, on throwaway ports."""

    PORT = 18771
    STRANGER_PORT = 18772

    def setUp(self):
        super().setUp()
        self._saved = (launcher.PORT, launcher.HEALTH_URL,
                       launcher.VERSION_URL)
        self._procs = []

    def tearDown(self):
        for proc in self._procs:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except Exception:
                        proc.kill()
                        proc.wait(timeout=10)
            except Exception:
                pass
        launcher.PORT, launcher.HEALTH_URL, launcher.VERSION_URL = self._saved
        super().tearDown()

    def _patch_port(self, port):
        launcher.PORT = port
        launcher.HEALTH_URL = "http://127.0.0.1:%d/api/health" % port
        launcher.VERSION_URL = "http://127.0.0.1:%d/api/version" % port

    def _port_free(self, port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                return False
        except OSError:
            return True

    def _wait_port_busy(self, port, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self._port_free(port):
                return True
            time.sleep(0.25)
        return False

    def _wait_port_free(self, port, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._port_free(port):
                return True
            time.sleep(0.25)
        return False

    def _write_fake_server_py(self, port):
        """A process whose cmdline proves it is our backend (a file
        named server.py) but which listens on the port and never
        answers /api/health — the stuck holder of the 10 Dec failure."""
        d = tempfile.mkdtemp(prefix="sf-11103-fake-")
        path = os.path.join(d, "server.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write("import socket, time\n"
                    "s = socket.socket()\n"
                    "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
                    "s.bind(('127.0.0.1', %d))\n"
                    "s.listen(5)\n"
                    "time.sleep(120)\n" % port)
        return path

    def test_recovery_kills_stuck_own_backend(self):
        port = self.PORT
        self.assertTrue(self._wait_port_free(port, 10),
                        "port %d busy before the recovery test" % port)
        self._patch_port(port)
        fake_py = self._write_fake_server_py(port)
        proc = subprocess.Popen(
            [sys.executable, fake_py],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._procs.append(proc)
        self.assertTrue(self._wait_port_busy(port, 10),
                        "fake stuck backend never started listening")
        probe = launcher.probe_port()
        self.assertEqual(probe["status"], "foreign")
        self.assertIsNone(probe.get("health"))
        self.assertEqual(probe.get("pid"), proc.pid)
        self.assertTrue(launcher.is_own_backend(
            launcher.process_image(proc.pid),
            launcher.process_cmdline(proc.pid)))
        recovered, detail = launcher.try_recover_stuck_own_backend(probe)
        self.assertTrue(recovered, detail)
        self.assertIsNotNone(proc.poll(),
                             "stuck own backend is still alive after recovery")
        self.assertTrue(self._wait_port_free(port, 10),
                        "port %d still busy after recovery" % port)
        # The port is free now: a fresh probe says so.
        self.assertEqual(launcher.probe_port()["status"], "free")

    def test_recovery_refuses_stranger(self):
        port = self.STRANGER_PORT
        self.assertTrue(self._wait_port_free(port, 10),
                        "port %d busy before the stranger test" % port)
        self._patch_port(port)
        proc = subprocess.Popen(
            [sys.executable, "-m", "http.server", str(port)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._procs.append(proc)
        self.assertTrue(self._wait_port_busy(port, 10),
                        "stranger server never started listening")
        probe = launcher.probe_port()
        self.assertEqual(probe["status"], "foreign")
        recovered, detail = launcher.try_recover_stuck_own_backend(probe)
        self.assertFalse(recovered, detail)
        self.assertIsNone(proc.poll(),
                          "stranger was killed — recovery must never "
                          "kill a process it cannot prove is ours")
        self.assertFalse(self._port_free(port),
                         "stranger port freed — it must stay untouched")

    def test_recovery_refuses_healthy_backend(self):
        # An occupant that answers /api/health is attached to, never
        # killed — even if it were our backend.
        recovered, detail = launcher.try_recover_stuck_own_backend(
            {"health": {"ok": True, "port": 8765}, "pid": 1234})
        self.assertFalse(recovered)
        self.assertIn("answers /api/health", detail)

    def test_recovery_refuses_unknown_pid(self):
        recovered, detail = launcher.try_recover_stuck_own_backend(
            {"health": None, "pid": None})
        self.assertFalse(recovered)
        self.assertIn("no owner PID", detail)

    def test_process_cmdline_and_image(self):
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._procs.append(proc)
        try:
            cmdline = launcher.process_cmdline(proc.pid)
            self.assertIn("time.sleep(30)", cmdline)
            image = launcher.process_image(proc.pid)
            self.assertTrue(image.lower().startswith("python"),
                            "unexpected image: %r" % image)
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            self._procs.remove(proc)


if __name__ == "__main__":
    unittest.main()
