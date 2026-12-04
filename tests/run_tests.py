#!/usr/bin/env python3
"""StudyFlow in-repo test suite (audit §5 item 3.5, v1.11.20).

Standard library only. Run from the tree root:

    python3 tests/run_tests.py

Covers: the state schema/merge (srv.common), the self-updater
validation (srv.update), the sync-provider seam (server), and the
bilingual golden rules over all 318 seed boxes (public/data.json +
public/i18n.js). Exits non-zero on any failure.
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.dirname(HERE)
sys.path.insert(0, TREE)
# The data dir must be a throwaway BEFORE server is imported (the
# module resolves it at import time).
os.environ["KONKUR_DATA_DIR"] = tempfile.mkdtemp(prefix="sf-tests-")

if __name__ == "__main__":
    loader = unittest.TestLoader()
    suite = loader.discover(HERE, pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
