"""Server-side tests for the v1.11.20 split (audit §5 item 3.5) and the
sync-provider seam (audit §5 item 3.6a), plus the bilingual golden
rules over all 318 seed boxes.

Run via:  python3 tests/run_tests.py   (from the tree root)
"""
import ast
import glob
import http.client
import io
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile

TREE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TREE)
os.environ.setdefault("KONKUR_DATA_DIR", tempfile.mkdtemp(prefix="sf-tests-"))

import server  # noqa: E402
from srv import common, google_sync, repository, update as update_mod  # noqa: E402

def _version_at_least(version, floor):
    """v1.11.70 (M3, relative pins): compare dotted versions numerically.

    The old per-batch tests pinned version.json to ONE exact version
    ("1.11.63", "1.11.64", ...) and that version's notes markers; both
    went stale at the next bump because version.json is rewritten
    wholesale per version by design. Batches now pin a FLOOR (the
    version and build date never go backwards) and the live consistency
    pin — GET /api/version == version.json — lives in
    TestAudit2Batch3_1170. The same policy holds for i18n counts below:
    exact len(fa) == N pins became len(fa) >= N floors (the batch's
    count, capped at the count after Batch 7's deliberate removal of
    7 dead keys, 1442 -> 1439); key-presence and fa == en parity
    assertions are untouched — they are the real coverage.
    """
    def _parts(v):
        return tuple(int(x) for x in str(v).split("."))
    return _parts(version) >= _parts(floor)


def _find_css_contradictions(css):
    """v1.11.72 (Batch 5, L28): the contradiction lint, as a helper so
    the D2 test and the Batch 5 tests share one implementation.

    Returns the contradictory (selector, property) pairs in `css`:
    the same property with different values in two base definitions
    of one selector, AND the same property with different values
    twice inside ONE rule. The old code collapsed each rule into a
    dict first (props[k] = v), so the second declaration inside one
    rule silently overwrote the first and was never compared — the
    `.link-editor` align-items:center/align-items:stretch pair
    passed the lint for that reason. A property repeated with the
    SAME value is NOT a contradiction (documented Batch 7 deviation:
    this is a contradiction lint, not a strict one-definition count).
    """
    seen = {}
    conflicts = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        sel = m.group(1).strip()
        if sel.startswith("@"):
            continue
        props = {}
        in_rule = {}
        for decl in m.group(2).split(";"):
            if ":" in decl:
                k, v = decl.split(":", 1)
                k = k.strip()
                v = v.strip()
                if k in in_rule and in_rule[k] != v:
                    conflicts.append("%s: %s (%s vs %s, same rule)"
                                     % (sel, k, in_rule[k], v))
                in_rule[k] = v
                props[k] = v
        for part in sel.split(","):
            p = part.strip()
            if not p:
                continue
            for k, v in props.items():
                if p in seen and k in seen[p] and seen[p][k] != v:
                    conflicts.append("%s: %s (%s vs %s)"
                                     % (p, k, seen[p][k], v))
                seen.setdefault(p, {})[k] = v
    return conflicts


class TestStateSchema(unittest.TestCase):
    def test_new_keys_accepted(self):
        merged = common.merge_state({
            "testLog": [{"d": "2026-11-25", "solved": 5, "correct": 4,
                         "wrong": 1, "src": "book"}],
            "errorNotebook": {"calc": True},
            "errorLog": [],
            "chapterSR": {"calc-c1": {"last": "2026-11-25", "interval": 1,
                                      "ease": 2.5}},
            "geminiHistory": [],
        })
        self.assertEqual(len(merged["testLog"]), 1)
        self.assertTrue(merged["errorNotebook"]["calc"])
        self.assertEqual(merged["chapterSR"]["calc-c1"]["interval"], 1)

    def test_unknown_keys_and_wrong_types_dropped(self):
        merged = common.merge_state({"bogus": 1, "testLog": "not-a-list",
                                     "version": "x"})
        self.assertNotIn("bogus", merged)
        self.assertEqual(merged["testLog"], [])  # falls back to default
        self.assertEqual(merged["version"], 1)

    def test_state_round_trip(self):
        data = dict(common.DEFAULT_STATE)
        data["testLog"] = [{"d": "2026-11-25", "topic": "calc-c1-l1",
                            "solved": 3, "correct": 2, "wrong": 1,
                            "src": "box"}]
        server.save_state(data)
        loaded = server.load_state()
        self.assertEqual(loaded["testLog"], data["testLog"])

    def test_exam_date_fix_still_live(self):
        # 1.11.18: examDateText must compute from ex.date via jalaliParts,
        # never from the stored jalaliFa/jalaliEn strings.
        with open(os.path.join(TREE, "public", "app.js"),
                  encoding="utf-8") as f:
            app = f.read()
        self.assertIn("jalaliParts(ex.date)", app)


class TestUsefulTime(unittest.TestCase):
    """v1.11.21: useful time (تایم مفید) — stored independently of real
    time, never exceeding it, never invented for old records."""

    def test_useful_key_in_schema_and_defaults(self):
        self.assertIn("usefulMinutes", common.STATE_KEY_TYPES)
        self.assertIn("usefulMinutes", common.DEFAULT_STATE)
        self.assertEqual(common.DEFAULT_STATE["usefulMinutes"], {})

    def test_useful_round_trip(self):
        data = dict(common.DEFAULT_STATE)
        data["actualMinutes"] = {"b001": 7200}
        data["usefulMinutes"] = {"b001": 5400}
        server.save_state(data)
        loaded = server.load_state()
        self.assertEqual(loaded["usefulMinutes"], {"b001": 5400})
        self.assertEqual(loaded["actualMinutes"], {"b001": 7200})

    def test_useful_not_clamped_to_real_on_merge(self):
        # v1.11.78 (Real/Useful redesign): useful > real is WARN-ONLY,
        # never clamped — the entered value is stored exactly as
        # entered. (Was: clamped to the stored real total; the old
        # assertion `merged["usefulMinutes"]["b001"] == 3600` pinned
        # that clamp, which the redesign deliberately removes.)
        merged = common.merge_state({
            "actualMinutes": {"b001": 3600},
            "usefulMinutes": {"b001": 99999, "b002": 1800},
        })
        self.assertEqual(merged["usefulMinutes"]["b001"], 99999)
        self.assertEqual(merged["usefulMinutes"]["b002"], 1800)

    def test_invalid_useful_entries_dropped(self):
        merged = common.merge_state({
            "actualMinutes": {"b001": 3600},
            "usefulMinutes": {"b001": "abc", "b002": -5, "b003": None},
        })
        self.assertNotIn("b001", merged["usefulMinutes"])
        self.assertNotIn("b002", merged["usefulMinutes"])
        self.assertNotIn("b003", merged["usefulMinutes"])

    def test_session_useful_clamped_to_session_seconds(self):
        merged = common.merge_state({
            "timerSessions": [
                {"boxId": "b001", "seconds": 3600, "source": "timer",
                 "useful": 9999},
                {"boxId": "b001", "seconds": 1800, "source": "manual",
                 "useful": "x"},
                {"boxId": "b001", "seconds": 1800, "source": "timer",
                 "useful": None},
            ],
        })
        sessions = merged["timerSessions"]
        self.assertEqual(sessions[0]["useful"], 3600)
        self.assertIsNone(sessions[1]["useful"])
        self.assertIsNone(sessions[2]["useful"])

    def test_old_state_without_useful_stays_absent(self):
        # A pre-1.11.21 state has no usefulMinutes key at all — the
        # merge must not invent one with a value.
        merged = common.merge_state({"actualMinutes": {"b001": 3600}})
        self.assertEqual(merged["usefulMinutes"], {})


class TestUpdater(unittest.TestCase):
    def _make_zip(self, names, version="1.11.20"):
        bio = io.BytesIO()
        with zipfile.ZipFile(bio, "w") as zf:
            for n in names:
                body = ('{"version": "%s"}' % version if n == "version.json"
                        else "x")
                zf.writestr(n, body)
        path = os.path.join(tempfile.mkdtemp(), "t.zip")
        with open(path, "wb") as f:
            f.write(bio.getvalue())
        return path

    def test_valid_zip_accepted(self):
        # v1.11.65 (Batch 6): UPDATE_REQUIRED grew — srv/telegram.py,
        # srv/backup.py, srv/repository.py, srv/google_sync.py are all
        # required now, so a "valid" zip must contain them.
        names = ["server.py", "public/index.html", "public/app.js",
                 "srv/__init__.py", "srv/common.py", "srv/gemini.py",
                 "srv/update.py", "srv/telegram.py", "srv/backup.py",
                 "srv/repository.py", "srv/google_sync.py",
                 "version.json"]
        v, err = update_mod.validate_update_zip(self._make_zip(names))
        self.assertIsNone(err)
        self.assertEqual(v["version"], "1.11.20")

    def test_zip_without_telegram_rejected(self):
        # v1.11.65 (Batch 6): a zip with every other required file but
        # no srv/telegram.py must be refused — server.py imports it
        # unconditionally and the installer wipes the app folder first.
        names = ["server.py", "public/index.html", "public/app.js",
                 "srv/__init__.py", "srv/common.py", "srv/gemini.py",
                 "srv/update.py", "srv/backup.py",
                 "srv/repository.py", "srv/google_sync.py",
                 "version.json"]
        v, err = update_mod.validate_update_zip(self._make_zip(names))
        self.assertIsNotNone(err)
        self.assertIn("srv/telegram.py", err)

    def test_zip_without_srv_modules_rejected(self):
        names = ["server.py", "public/index.html", "public/app.js",
                 "version.json"]
        v, err = update_mod.validate_update_zip(self._make_zip(names))
        self.assertIsNotNone(err)
        self.assertIn("srv/common.py", err)

    def test_zip_missing_server_rejected(self):
        names = ["public/index.html", "public/app.js", "srv/__init__.py",
                 "srv/common.py", "srv/gemini.py", "srv/update.py",
                 "version.json"]
        v, err = update_mod.validate_update_zip(self._make_zip(names))
        self.assertIsNotNone(err)

    def test_zip_with_dotdot_path_rejected(self):
        names = ["server.py", "public/index.html", "public/app.js",
                 "srv/__init__.py", "srv/common.py", "srv/gemini.py",
                 "srv/update.py", "version.json", "../evil.txt"]
        v, err = update_mod.validate_update_zip(self._make_zip(names))
        self.assertIsNotNone(err)

    def test_code_backup_round_trip(self):
        meta = update_mod.create_code_backup()
        self.assertIn("name", meta)
        names = [b["name"] for b in update_mod.list_code_backups()]
        self.assertIn(meta["name"], names)


class TestSyncProvider(unittest.TestCase):
    def test_google_provider_registered(self):
        p = server.get_sync_provider()
        self.assertEqual(p.name, "google")
        self.assertTrue(callable(p.pull) and callable(p.push))

    def test_unknown_provider_raises(self):
        with self.assertRaises(KeyError):
            server.get_sync_provider("nope")

    def test_provider_is_interface(self):
        self.assertTrue(issubclass(server.GoogleSyncProvider,
                                   server.SyncProvider))


class TestGoldenSeed(unittest.TestCase):
    """Bilingual golden rules over all 318 seed boxes (audit §5 item 3.5):
    every box renders a title, a subject name and a Jalali date in both
    languages, with no undefined/empty value."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(TREE, "public", "data.json"),
                  encoding="utf-8") as f:
            cls.seed = json.load(f)
        with open(os.path.join(TREE, "public", "i18n.js"),
                  encoding="utf-8") as f:
            cls.i18n = f.read()

    def test_318_boxes(self):
        self.assertEqual(len(self.seed["boxes"]), 318)

    def test_every_box_has_required_fields(self):
        for b in self.seed["boxes"]:
            for k in ("id", "title", "subject", "date", "start", "end"):
                self.assertTrue(b.get(k), "box %s missing %s"
                                % (b.get("id"), k))

    def test_unique_ids(self):
        ids = [b["id"] for b in self.seed["boxes"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_dates_in_programme_range(self):
        for b in self.seed["boxes"]:
            self.assertTrue("2026-10-24" <= b["date"] <= "2026-12-18",
                            b["id"])

    def test_subjects_have_english_names(self):
        subjects = sorted({b["subject"] for b in self.seed["boxes"]})
        m = re.search(r"const SUBJECT_EN = \{(.*?)\n\};", self.i18n, re.S)
        self.assertIsNotNone(m, "SUBJECT_EN not found in i18n.js")
        for s in subjects:
            self.assertIn('"%s"' % s, m.group(1),
                          "no English name for subject %s" % s)

    def test_no_2110_total_claimed(self):
        # The گسسته 2110 figure is unverified and must never be a total
        # anywhere: not in KNOWN_BOOK_TOTALS, not as a book's
        # known_total_tests. (A comment explaining WHY it is excluded
        # may mention it — that is a disclosure, not a claim.)
        with open(os.path.join(TREE, "public", "app.js"),
                  encoding="utf-8") as f:
            app = f.read()
        self.assertNotIn("disc: 2110", app)
        self.assertNotIn("disc:2110", app)
        for name in ("public/testbook.json", "public/testbook-seed.json"):
            with open(os.path.join(TREE, name), encoding="utf-8") as f:
                books = json.load(f)
            disc = next((b for b in books.get("books", [])
                         if b.get("id") == "disc"), None)
            self.assertIsNotNone(disc, "%s has no disc book" % name)
            self.assertNotIn("known_total_tests", disc)
class TestQaTop10(unittest.TestCase):
    """v1.11.23 — QA audit top-10 fixes (report §14)."""

    def test_bug001_wrong_typed_known_key_listed(self):
        self.assertEqual(common.state_wrong_typed_keys({"done": "bad-string"}),
                         ["done"])
        self.assertEqual(common.state_wrong_typed_keys({"tests": [1]}),
                         ["tests"])

    def test_bug001_unknown_keys_not_listed(self):
        # Unknown keys are harmless (sanitize drops them, the stored
        # value survives) — only wrong-typed KNOWN keys are rejected.
        self.assertEqual(common.state_wrong_typed_keys({"bogus": 1}), [])
        self.assertEqual(common.state_wrong_typed_keys({}), [])

    def test_bug002_two_tabs_keep_both_ticks(self):
        # Report repro: tab B ticks b171 and saves; stale tab A ticks
        # b172 and saves — final done must contain BOTH.
        old = dict(common.DEFAULT_STATE)
        old["done"] = {"b171": True}
        new = {"done": {"b172": True}}
        merged = common.merge_state_update_scoped(old, new)
        self.assertEqual(merged["done"], {"b171": True, "b172": True})

    def test_bug002_untick_false_wins(self):
        # Un-tick writes false (never delete) — the merge keeps it.
        old = dict(common.DEFAULT_STATE)
        old["done"] = {"b171": True}
        merged = common.merge_state_update_scoped(old, {"done": {"b171": False}})
        self.assertEqual(merged["done"], {"b171": False})
        self.assertFalse(merged["done"]["b171"])

    def test_bug002_cross_box_tests_preserved(self):
        old = dict(common.DEFAULT_STATE)
        old["tests"] = {"b171": {"completed": 5, "correct": 4}}
        old["actualMinutes"] = {"b171": 3600}
        new = {"tests": {"b172": {"completed": 3, "correct": 3}},
               "actualMinutes": {"b172": 1800}}
        merged = common.merge_state_update_scoped(old, new)
        self.assertEqual(merged["tests"]["b171"]["completed"], 5)
        self.assertEqual(merged["tests"]["b172"]["completed"], 3)
        self.assertEqual(merged["actualMinutes"], {"b171": 3600, "b172": 1800})

    def test_bug002_stale_null_never_wipes_running_timer(self):
        old = dict(common.DEFAULT_STATE)
        old["activeTimer"] = {"boxId": "b171", "status": "running",
                              "startedAt": 1, "accumulated": 0,
                              "sessionStartedAt": 1}
        old["actualMinutes"] = {"b171": 100}
        # Stale tab (never saw the timer) saves activeTimer null and
        # the same real total: the running timer must survive.
        merged = common.merge_state_update_scoped(
            old, {"activeTimer": None, "actualMinutes": {"b171": 100}})
        self.assertEqual(merged["activeTimer"], old["activeTimer"])
        # The timer-owning tab stops it: it banks more real seconds in
        # the same save — the null is accepted.
        merged = common.merge_state_update_scoped(
            old, {"activeTimer": None, "actualMinutes": {"b171": 250}})
        self.assertIsNone(merged["activeTimer"])

    def test_bug002_non_merged_keys_stay_whole_replace(self):
        # usefulMinutes has a real client-side deletion (clear useful)
        # that a key-level merge would resurrect — it stays whole
        # replace, as before (documented scoping decision).
        old = dict(common.DEFAULT_STATE)
        old["usefulMinutes"] = {"b171": 1800}
        merged = common.merge_state_update_scoped(old, {"usefulMinutes": {"b172": 900}})
        self.assertEqual(merged["usefulMinutes"], {"b172": 900})

    def _restore_setup(self):
        """Fake BASE + CODE_BACKUP_DIR for restore_code_backup tests.
        Returns (base, backups_dir, restore). The caller must restore
        the patched module attributes."""
        base = tempfile.mkdtemp(prefix="sf-base-")
        backups = tempfile.mkdtemp(prefix="sf-codebackups-")
        for rel in update_mod.UPDATE_REQUIRED:
            p = os.path.join(base, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write("real")
        with open(os.path.join(base, "sentinel.txt"), "w",
                  encoding="utf-8") as f:
            f.write("do-not-wipe")
        return base, backups

    def test_bug008_traversal_rejected_and_tree_intact(self):
        base, backups = self._restore_setup()
        decoy = tempfile.mkdtemp(prefix="sf-decoy-")
        for rel in update_mod.UPDATE_REQUIRED:
            p = os.path.join(decoy, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write("decoy")
        old_base, old_dir = update_mod.BASE, update_mod.CODE_BACKUP_DIR
        try:
            update_mod.BASE = base
            update_mod.CODE_BACKUP_DIR = backups
            # A listed backup must exist for the allowlist path; the
            # traversal name must NOT be in it.
            good = os.path.join(backups, "code-backup-good")
            os.makedirs(good, exist_ok=True)
            ok, err = update_mod.restore_code_backup("../../decoy")
            self.assertFalse(ok)
            self.assertTrue(os.path.isfile(os.path.join(base, "sentinel.txt")),
                            "traversal attempt must not wipe the tree")
            self.assertTrue(os.path.isfile(os.path.join(base, "server.py")))
        finally:
            update_mod.BASE = old_base
            update_mod.CODE_BACKUP_DIR = old_dir

    def test_bug008_incomplete_backup_verified_before_wipe(self):
        base, backups = self._restore_setup()
        bad = os.path.join(backups, "code-backup-bad")
        os.makedirs(bad, exist_ok=True)
        with open(os.path.join(bad, "server.py"), "w",
                  encoding="utf-8") as f:
            f.write("partial")
        old_base, old_dir = update_mod.BASE, update_mod.CODE_BACKUP_DIR
        try:
            update_mod.BASE = base
            update_mod.CODE_BACKUP_DIR = backups
            ok, err = update_mod.restore_code_backup("code-backup-bad")
            self.assertFalse(ok)
            # The bad backup holds only server.py; the error must name
            # a missing required file (public/app.js) and the tree must
            # still be intact (validated BEFORE any wipe).
            self.assertIn("public/app.js", err)
            self.assertTrue(os.path.isfile(os.path.join(base, "sentinel.txt")),
                            "failed rollback must not wipe the tree")
            self.assertTrue(os.path.isfile(os.path.join(base, "server.py")))
        finally:
            update_mod.BASE = old_base
            update_mod.CODE_BACKUP_DIR = old_dir

    def test_bug022_guard_sees_useful_timer_testlog(self):
        st = dict(common.DEFAULT_STATE)
        st["usefulMinutes"] = {"bX": 1800}
        self.assertTrue(server._box_has_user_data(st, "bX"))
        st = dict(common.DEFAULT_STATE)
        st["timerSessions"] = [{"boxId": "bX", "seconds": 3600,
                                "source": "timer"}]
        self.assertTrue(server._box_has_user_data(st, "bX"))
        st = dict(common.DEFAULT_STATE)
        st["testLog"] = [{"d": "2026-11-25", "box": "bX", "solved": 5,
                          "correct": 4, "wrong": 1, "src": "box"}]
        self.assertTrue(server._box_has_user_data(st, "bX"))

    def test_bug022_guard_errorlog_only_is_not_box_data(self):
        # errorLog entries carry no box reference (subject-scoped), so
        # they cannot make a box "hold user data" — and absorb never
        # deletes errorLog entries, so no loss path exists for them.
        st = dict(common.DEFAULT_STATE)
        st["errorLog"] = [{"id": "err-1", "d": "2026-11-25",
                           "subject": "حسابان", "source": "کتاب",
                           "q": "12", "type": "مفهومی", "note": "",
                           "step": 0, "nextReview": "2026-11-26",
                           "reviews": 0}]
        self.assertFalse(server._box_has_user_data(st, "bX"))


class TestQaBatch2(unittest.TestCase):
    """v1.11.24 — QA audit batch 2 fixes (report §14, BUG-010..019)."""

    # ---------- BUG-010: zip caps ----------
    def _zip_bytes(self, entries):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries:
                zf.writestr(name, data)
        return buf.getvalue()

    def _validate_bytes(self, data):
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as f:
            f.write(data)
            path = f.name
        try:
            return update_mod.validate_update_zip(path)
        finally:
            os.unlink(path)

    def test_bug010_single_file_over_20mb_refused(self):
        # 21 MB of zeros compresses to ~21 KB on disk — the cap is on
        # the EXPANDED size, read from the central directory.
        version, err = self._validate_bytes(
            self._zip_bytes([("server.py", b"0" * (21 * 1024 * 1024))]))
        self.assertIsNone(version)
        self.assertIn("۲۰ مگابایت", err)

    def test_bug010_total_over_100mb_refused(self):
        entries = [("f%03d.txt" % i, b"0" * (1024 * 1024))
                   for i in range(101)]
        version, err = self._validate_bytes(self._zip_bytes(entries))
        self.assertIsNone(version)
        self.assertIn("۱۰۰ مگابایت", err)

    def test_bug010_over_5000_entries_refused(self):
        entries = [("f%05d.txt" % i, b"x") for i in range(5001)]
        version, err = self._validate_bytes(self._zip_bytes(entries))
        self.assertIsNone(version)
        self.assertIn("۵۰۰۰", err)

    def test_bug010_small_valid_zip_passes(self):
        entries = [(r, b"# ok") for r in update_mod.UPDATE_REQUIRED]
        entries.append(("version.json",
                        json.dumps({"version": "9.9.9",
                                    "build_date": "2026-11-25"}).encode()))
        version, err = self._validate_bytes(self._zip_bytes(entries))
        self.assertIsNone(err)
        self.assertEqual(version["version"], "9.9.9")

    # ---------- BUG-011: one rule for immutable fields ----------
    def test_bug011_combined_update_with_topic_is_400(self):
        # The audit repro: title + topic together used to 200 and
        # silently drop the topic.
        status, body = server.box_api_update(
            {"id": "b171", "title": "New title", "topic": "physics"})
        self.assertEqual(status, 400)
        self.assertIn("topic", body.get("error", ""))

    def test_bug011_topic_only_is_400(self):
        status, body = server.box_api_update(
            {"id": "b171", "topic": "physics"})
        self.assertEqual(status, 400)
        self.assertIn("topic", body.get("error", ""))

    def test_bug011_is_test_combined_is_400(self):
        status, body = server.box_api_update(
            {"id": "b171", "title": "x", "is_test": True})
        self.assertEqual(status, 400)
        self.assertIn("is_test", body.get("error", ""))

    def test_bug011_title_only_update_ok(self):
        status, body = server.box_api_update(
            {"id": "b171", "title": "عنوان تازه"})
        self.assertEqual(status, 200)
        self.assertTrue(body.get("ok"))

    def test_bug011_custom_box_topic_allowed(self):
        # The 400 is for PROGRAMME boxes only — a custom box owns its
        # topic/is_test and may change them.
        st = dict(common.DEFAULT_STATE)
        st["custom_boxes"] = [{"id": "custom-1", "title": "تست دستی",
                               "date": "2026-11-25", "start": "10:00",
                               "end": "11:00", "subject": "حسابان",
                               "is_test": False}]
        server.save_state(st)
        status, body = server.box_api_update(
            {"id": "custom-1", "topic": "chem-c1-s1", "is_test": True})
        self.assertEqual(status, 200)
        self.assertTrue(body.get("ok"))

    # ---------- BUG-012: https-only redirects ----------
    def test_bug012_http_redirect_refused(self):
        handler = common._HttpsOnlyRedirectHandler()
        req = urllib.request.Request("https://example.com/a")
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(req, None, 302, "Found", {},
                                     "http://evil.example/x")

    def test_bug012_https_redirect_allowed(self):
        handler = common._HttpsOnlyRedirectHandler()
        req = urllib.request.Request("https://example.com/a")
        # v1.11.28 (QA BUG-043): the redirect handler now resolves the
        # target host (SSRF guard). This test is about the SCHEME guard,
        # so DNS is stubbed to a public IP — the sandbox resolver maps
        # every name to the 198.18/15 benchmarking range (non-global),
        # which would reject the redirect for an unrelated reason.
        real_getaddrinfo = socket.getaddrinfo
        socket.getaddrinfo = lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "",
             ("93.184.216.34", 0))]
        try:
            new_req = handler.redirect_request(req, None, 302, "Found", {},
                                               "https://ok.example/b")
        finally:
            socket.getaddrinfo = real_getaddrinfo
        self.assertIsNotNone(new_req)
        self.assertEqual(new_req.get_full_url(), "https://ok.example/b")

    def test_bug012_relative_redirect_stays_https(self):
        # A relative Location resolves against the (https) request URL.
        handler = common._HttpsOnlyRedirectHandler()
        req = urllib.request.Request("https://example.com/a")
        real_getaddrinfo = socket.getaddrinfo
        socket.getaddrinfo = lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "",
             ("93.184.216.34", 0))]
        try:
            new_req = handler.redirect_request(req, None, 302, "Found", {},
                                               "https://example.com/b")
        finally:
            socket.getaddrinfo = real_getaddrinfo
        self.assertIsNotNone(new_req)

    # ---------- BUG-013: nested state validation + length caps ----------
    def test_bug013_merge_drops_garbage_nested(self):
        # The audit repro values, verbatim.
        merged = common.merge_state({
            "tests": {"b171": None},
            "actualMinutes": {"b171": "60"},
            "done": {"b171": "yes"},
            "tests_total": {"b171": -5},
        })
        self.assertEqual(merged["tests"], {})
        self.assertEqual(merged["actualMinutes"], {})
        self.assertEqual(merged["done"], {})
        self.assertEqual(merged["tests_total"], {})

    def test_bug013_merge_keeps_valid_nested(self):
        merged = common.merge_state({
            "tests": {"b172": {"completed": 5, "correct": 3}},
            "actualMinutes": {"b172": 120},
            "done": {"b172": True},
            "tests_total": {"b172": 25},
        })
        self.assertEqual(merged["tests"]["b172"]["completed"], 5)
        self.assertEqual(merged["actualMinutes"]["b172"], 120)
        self.assertTrue(merged["done"]["b172"])
        self.assertEqual(merged["tests_total"]["b172"], 25)

    def test_bug013_long_text_truncated_in_state_path(self):
        merged = common.merge_state({
            "edits": {"b171": {"title": "x" * 2000, "note": "y" * 6000}},
        })
        self.assertEqual(len(merged["edits"]["b171"]["title"]), 500)
        self.assertEqual(len(merged["edits"]["b171"]["note"]), 5000)
        # A 2 MB title can no longer grow state.json to 6.3 MB.
        self.assertLess(len(json.dumps(merged)), 100000)

    def test_bug013_box_api_create_rejects_long_title(self):
        status, body = server.box_api_create({
            "title": "شیمی: " + "x" * 600, "date": "2026-11-25",
            "start": "10:00", "end": "11:00"})
        self.assertEqual(status, 400)
        self.assertIn("طولانی", body.get("error", ""))

    def test_bug013_merge_keeps_bug002_deep_merge(self):
        # BUG-013 touches merge_state — the BUG-002 scoped deep merge
        # (merge_state_update_scoped) must still work exactly as before.
        old = dict(common.DEFAULT_STATE)
        old["done"] = {"b171": True}
        merged = common.merge_state_update_scoped(old, {"done": {"b172": True}})
        self.assertEqual(merged["done"], {"b171": True, "b172": True})

    # ---------- BUG-019: lock-free network phases ----------
    def test_bug019_apply_map_diff(self):
        # Phase-B sets win; removals apply only when fresh == snapshot.
        self.assertEqual(
            server._apply_map_diff({"a": 1, "b": 2, "c": 3},
                                   {"a": 10, "c": 3},
                                   {"a": 1, "b": 2, "c": 3}),
            {"a": 10, "c": 3})
        # A concurrent writer's newer value wins over a phase-B removal.
        self.assertEqual(
            server._apply_map_diff({"a": 1, "b": 99},
                                   {"a": 10},
                                   {"a": 1, "b": 2}),
            {"a": 10, "b": 99})

    def test_bug019_apply_set_diff(self):
        self.assertEqual(
            server._apply_set_diff({1, 2, 3}, {1, 3, 4}, {1, 2, 3}),
            {1, 3, 4})
        # A member added concurrently during phase B is never removed.
        self.assertEqual(
            server._apply_set_diff({1, 2, 3, 9}, {1, 3}, {1, 2, 3}),
            {1, 3, 9})


class TestQaBatch3(unittest.TestCase):
    """v1.11.25 — QA audit batch 3 fixes (report §14, BUG-020, 021, 023,
    024, 025, 026, 028, 029). BUG-023 and the BUG-026/029/021 frontends
    live in verify1125.js (jsdom); the server-side bugs live here and
    in verify1125_driver.py. Every test builds its own programme/state
    fixtures and tearDown removes them, so the shared temp data dir
    stays clean for the other classes (which rely on the shipped seed
    when no calendar_data.json exists)."""

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def tearDown(self):
        self._reset()

    def _seed_prog(self):
        with open(os.path.join(TREE, "public", "data.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    def _state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    # ---------- BUG-020: ambiguous exact match creates nothing ----------
    def test_bug020_ambiguous_exact_match_creates_no_box(self):
        # Two boxes share the exact (date+start+title) triple — the
        # audit repro. The pull used to create a THIRD duplicate box.
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
            {"id": "b901", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
        ], "uid_map": {}, "tombstone_uids": [], "tombstone_box_ids": [],
            "meta": {}}
        server.save_programme(prog)
        server.save_state(self._state())
        ev = {"uid": "ev-amb", "title": "حسابان: جلسه",
              "date": "2026-11-24", "start": "12:30", "end": "14:00"}
        summary = server.merge_calendar_events([ev], set(), "test",
                                               apply=True)
        after = server.load_programme()
        self.assertEqual(len(after["boxes"]), 2)
        self.assertEqual(summary.get("added"), 0)
        self.assertNotIn("ev-amb", after.get("uid_map") or {})

    def test_bug020_ambiguous_event_stays_in_last_feed(self):
        # The skipped event must still be recorded, so the reconnect
        # picker can suggest it.
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
            {"id": "b901", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
        ], "uid_map": {}, "tombstone_uids": [], "tombstone_box_ids": [],
            "meta": {}}
        server.save_programme(prog)
        server.save_state(self._state())
        ev = {"uid": "ev-amb", "title": "حسابان: جلسه",
              "date": "2026-11-24", "start": "12:30", "end": "14:00"}
        server.merge_calendar_events([ev], set(), "test", apply=True)
        feed = (server.load_programme().get("meta") or {}).get("last_feed") or []
        self.assertEqual([e.get("uid") for e in feed], ["ev-amb"])

    def test_bug020_unambiguous_exact_match_still_links(self):
        # The fix must not break the normal first-time link: exactly
        # ONE exact match still links.
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
        ], "uid_map": {}, "tombstone_uids": [], "tombstone_box_ids": [],
            "meta": {}}
        server.save_programme(prog)
        server.save_state(self._state())
        ev = {"uid": "ev-one", "title": "حسابان: جلسه",
              "date": "2026-11-24", "start": "12:30", "end": "14:00"}
        summary = server.merge_calendar_events([ev], set(), "test",
                                               apply=True)
        after = server.load_programme()
        self.assertEqual(len(after["boxes"]), 1)
        self.assertEqual(summary.get("added"), 0)
        self.assertEqual((after.get("uid_map") or {}).get("ev-one"), "b900")

    # ---------- BUG-021: delete + recreate splits history ----------
    def _b021_fixture(self, duplicate_has_data=False):
        # b006 (2026-11-24 12:30, seed) is orphaned; the pull created
        # b901 for the recreated event ev-new (new title, same slot).
        prog = self._seed_prog()
        prog["boxes"] = [b for b in prog["boxes"]]
        for b in prog["boxes"]:
            if b["id"] == "b006":
                b["orphaned"] = True
        prog["boxes"].append(
            {"id": "b901", "title": "حسابان: جلسه تازه",
             "date": "2026-11-24", "start": "12:30", "end": "14:00",
             "subject": "حسابان"})
        prog["uid_map"] = {"ev-new": "b901"}
        prog["tombstone_uids"] = []
        prog["tombstone_box_ids"] = []
        prog["meta"] = {"last_feed": [
            {"uid": "ev-new", "title": "حسابان: جلسه تازه",
             "date": "2026-11-24", "start": "12:30", "end": "14:00"}]}
        server.save_programme(prog)
        st = self._state(tests={"b006": {"completed": 10, "correct": 7}})
        if duplicate_has_data:
            st["tests"]["b901"] = {"completed": 3, "correct": 2}
        server.save_state(st)

    def test_bug021_payload_suggests_recreated_event(self):
        self._b021_fixture()
        payload = server.unlinked_calendar_payload()
        ub = next((x for x in payload["unlinked_boxes"]
                   if x["id"] == "b006"), None)
        self.assertIsNotNone(ub)
        self.assertEqual(ub.get("suggested_event_uid"), "ev-new")
        self.assertEqual(ub.get("suggested_event_title"),
                         "حسابان: جلسه تازه")
        # The recreated event is LINKED (to the duplicate), so it must
        # NOT appear in the unlinked-events list — the box-side
        # suggestion is the only way to reach it.
        self.assertEqual(payload["unlinked_events"], [])

    def test_bug021_no_suggestion_when_duplicate_has_data(self):
        # The suggestion must never swallow real work: when the
        # duplicate holds user data, nothing is suggested (the user
        # chooses by hand; reconnect would 409).
        self._b021_fixture(duplicate_has_data=True)
        payload = server.unlinked_calendar_payload()
        ub = next((x for x in payload["unlinked_boxes"]
                   if x["id"] == "b006"), None)
        self.assertIsNotNone(ub)
        self.assertNotIn("suggested_event_uid", ub)

    def test_bug021_reconnect_absorbs_duplicate_keeps_history(self):
        self._b021_fixture()
        status, body = server.box_api_reconnect(
            {"boxId": "b006", "uid": "ev-new"})
        self.assertEqual(status, 200)
        self.assertEqual(body.get("absorbed"), "b901")
        prog = server.load_programme()
        ids = [b["id"] for b in prog["boxes"]]
        self.assertIn("b006", ids)
        self.assertNotIn("b901", ids)
        b006 = next(b for b in prog["boxes"] if b["id"] == "b006")
        self.assertEqual(b006["title"], "حسابان: جلسه تازه")
        self.assertNotIn("orphaned", b006)
        self.assertEqual((prog.get("uid_map") or {}).get("ev-new"), "b006")
        # The old box's history survives the merge.
        st = server.load_state()
        self.assertEqual((st.get("tests") or {}).get("b006"),
                         {"completed": 10, "correct": 7})

    # ---------- BUG-024: corrupt programme must fail loudly ----------
    def test_bug024_corrupt_programme_raises_and_preserves(self):
        self._reset()
        with open(server.CALENDAR_DATA_FILE, "w", encoding="utf-8") as f:
            f.write("{broken json")
        with self.assertRaises(server.ProgrammeCorruptError):
            server.load_programme()
        corrupt = [f for f in os.listdir(server.DATA_DIR)
                   if f.startswith("calendar_data.json.corrupt-")]
        self.assertEqual(len(corrupt), 1)
        # The corrupt file is still on disk (preserved, not deleted).
        self.assertTrue(os.path.isfile(server.CALENDAR_DATA_FILE))

    def test_bug024_corrupt_programme_restores_from_backup(self):
        # A verified programme backup restores it — the raise only
        # happens when NO backup exists.
        prog = self._seed_prog()
        server.save_programme(prog)
        with open(server.CALENDAR_DATA_FILE, "w", encoding="utf-8") as f:
            f.write("{broken json")
        restored = server.load_programme()
        self.assertEqual(len(restored["boxes"]), 318)

    def test_bug024_first_install_still_uses_seed(self):
        # No file at all (first install) still falls back to the
        # shipped seed — the raise is only for a corrupt EXISTING file.
        self._reset()
        prog = server.load_programme()
        self.assertEqual(len(prog["boxes"]), 318)

    # ---------- BUG-025: push state backup + recovery ----------
    def test_bug025_save_push_state_creates_push_backup(self):
        ps = {"event_map": {"b006": "ev-new"}, "ical_map": {},
              "created_event_ids": [], "app_edited_at": {},
              "last_pushed": {}, "pending": [], "conflicts": [],
              "last_push": None, "done_synced": {}}
        server.save_push_state(ps)
        versions = server.list_local_versions("push")
        self.assertEqual(len(versions), 1)
        entry, backup = server.newest_verified_backup("push")
        self.assertIsNotNone(entry)
        self.assertEqual(backup.get("event_map"), {"b006": "ev-new"})

    def test_bug025_corrupt_push_state_restores_from_backup(self):
        ps = {"event_map": {"b006": "ev-new"}, "ical_map": {},
              "created_event_ids": [], "app_edited_at": {},
              "last_pushed": {}, "pending": [], "conflicts": [],
              "last_push": None, "done_synced": {}}
        server.save_push_state(ps)
        with open(server.GOOGLE_PUSH_FILE, "w", encoding="utf-8") as f:
            f.write("{broken json")
        restored = server.load_push_state()
        self.assertEqual(restored.get("event_map"), {"b006": "ev-new"})
        corrupt = [f for f in os.listdir(server.DATA_DIR)
                   if f.startswith("google_push_state.json.corrupt-")]
        self.assertEqual(len(corrupt), 1)

    def test_bug025_backup_status_counts_push(self):
        ps = {"event_map": {"b006": "ev-new"}, "ical_map": {},
              "created_event_ids": [], "app_edited_at": {},
              "last_pushed": {}, "pending": [], "conflicts": [],
              "last_push": None, "done_synced": {}}
        server.save_push_state(ps)
        payload = server.backup_status_payload()
        self.assertGreaterEqual(
            payload["local"].get("push_backups", 0), 1)

    # ---------- BUG-028: manifest trust anchor is the repo ----------
    def test_bug028_foreign_repo_zip_refused(self):
        man, err = update_mod.validate_manifest({
            "version": "1.11.25",
            "zip_url": "https://raw.githubusercontent.com/eviluser/"
                       "studyflow/main/releases/studyflow-v1.11.25.zip",
            "sha256": "a" * 64})
        self.assertIsNone(man)
        self.assertIn("zip", err)

    def test_bug028_foreign_host_zip_refused(self):
        man, err = update_mod.validate_manifest({
            "version": "1.11.25",
            "zip_url": "https://example.com/releases/studyflow.zip",
            "sha256": "a" * 64})
        self.assertIsNone(man)

    def test_bug028_official_zip_accepted(self):
        man, err = update_mod.validate_manifest({
            "version": "1.11.25",
            "zip_url": "https://raw.githubusercontent.com/ParhammPm/"
                       "studyflow/main/releases/studyflow-v1.11.25.zip",
            "sha256": "a" * 64,
            "notes": "x"})
        self.assertIsNone(err)
        self.assertEqual(man["version"], "1.11.25")

    def test_bug028_manifest_url_pinned_before_fetch(self):
        # A manifest URL at another user's repo is refused BEFORE any
        # network call — the fetch is never attempted.
        real_open = update_mod.open_https_url

        def _boom(*a, **k):
            raise AssertionError("fetch attempted for a foreign manifest")
        update_mod.open_https_url = _boom
        try:
            man, err = update_mod.fetch_manifest(
                "https://raw.githubusercontent.com/eviluser/studyflow/"
                "main/latest.json")
        finally:
            update_mod.open_https_url = real_open
        self.assertIsNone(man)
        self.assertIn("ParhammPm", err)


class TestUnusedImports(unittest.TestCase):
    """v1.11.26 — QA BUG-033 linter: after the server.py split (1.11.20)
    dead imports and unused re-exports lingered in server.py and
    srv/update.py. This AST check runs on every suite run so the next
    split cannot leave the same debt. The allowlist holds intentional
    re-exports: names the module does not use itself but a test or a
    verify driver reaches as server.<name>."""

    # server.py names kept as re-exports on purpose (see class docstring).
    # v1.11.38 (P3-10/P3-11 split): BACKUP_DIR, STATE_SCHEMA_VERSION,
    # newest_verified_backup and _google_request are reached as
    # server.<name> by tests/drivers; _apply_done_from_google and
    # DEFAULT_GOOGLE_CLIENT_ID likewise.
    SERVER_REEXPORT_ALLOWLIST = {
        "sanitize_state", "BACKUP_DIR", "STATE_SCHEMA_VERSION",
        "newest_verified_backup", "_google_request",
        "_apply_done_from_google", "DEFAULT_GOOGLE_CLIENT_ID"}

    def _unused(self, path):
        # v1.11.65 (Batch 6, C8): STRICT now — the old regex counted a
        # name mentioned in a comment or docstring as "used", so a dead
        # import survived as long as a comment named it (the C8 loophole:
        # SYNC_LOCK / merge_state / DEFAULT_STATE / AUTO_UPDATE_ACTIVE /
        # secrets were all mentioned in comments). Only real AST Name /
        # Attribute uses count now.
        with open(path, encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        imported = {}
        used = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        imported[(a.asname or a.name).split(".")[0]] = node.lineno
                else:
                    for a in node.names:
                        if a.name != "*":
                            imported[a.asname or a.name] = node.lineno
            elif isinstance(node, ast.Name):
                used.add(node.id)
            elif isinstance(node, ast.Attribute):
                used.add(node.attr)
        return [n for n in imported if n not in used]

    def test_no_unused_imports(self):
        # v1.11.65 (Batch 6, C8): srv/backup.py and srv/google_sync.py
        # join the checked list (their dead imports were found there).
        for rel in ("server.py", "srv/common.py", "srv/gemini.py",
                    "srv/update.py", "srv/backup.py", "srv/google_sync.py"):
            dead = self._unused(os.path.join(TREE, rel))
            if rel == "server.py":
                dead = [d for d in dead
                        if d not in self.SERVER_REEXPORT_ALLOWLIST]
            self.assertEqual(
                dead, [],
                "%s has unused imports: %s" % (rel, dead))

    def test_strict_check_ignores_comments(self):
        # The C8 loophole, pinned: a name that appears ONLY in a comment
        # or docstring must still be reported as unused.
        import tempfile
        src = ("import secrets  # secrets is used below, honest\n"
               "\"\"\"secrets, merge_state — see the docs.\"\"\"\n"
               "x = 1\n")
        with tempfile.NamedTemporaryFile(
                "w", suffix=".py", delete=False,
                encoding="utf-8") as f:
            f.write(src)
            path = f.name
        try:
            self.assertEqual(self._unused(path), ["secrets"])
        finally:
            os.unlink(path)

    def test_reexport_allowlist_stays_real(self):
        # Every allowlisted name must still be imported by server.py
        # AND reached as server.<name> from a test or a verify driver —
        # otherwise the entry is stale and the import should go.
        ext = ""
        for p in glob.glob(os.path.join(TREE, "tests", "*.py")):
            with open(p, encoding="utf-8") as f:
                ext += f.read()
        # v1.11.70 (L32): the scratch dir is resolved by walking
        # UP from TREE (or from the STUDYFLOW_SCRATCH env var), not
        # relative to TREE — the old ../.scratch path resolved inside
        # the audit's tree COPY (~/workspace/.scratch/audit1167/),
        # which has no verify drivers, so the test failed there with
        # a false red. The walk finds ~/workspace/.scratch from the
        # main tree and from any copy under it. A copy OUTSIDE the
        # workspace (e.g. /tmp) cannot walk up to it, so the
        # conventional ~/workspace/.scratch location is tried next.
        # If no scratch dir with verify drivers is reachable at all,
        # only the in-repo tests are scanned — and a name used only
        # by the drivers is then UNVERIFIABLE here, not stale: the
        # main-tree run (where the drivers are found) still checks
        # it, so the copy run stays green without weakening the
        # main-tree check.
        scratch = os.environ.get("STUDYFLOW_SCRATCH")
        if scratch is None:
            d = TREE
            while True:
                cand = os.path.join(d, ".scratch")
                if (os.path.isdir(cand)
                        and glob.glob(os.path.join(cand, "verify*.py"))):
                    scratch = cand
                    break
                parent = os.path.dirname(d)
                if parent == d:
                    break
                d = parent
        if scratch is None:
            cand = os.path.join(os.path.expanduser("~"), "workspace",
                                ".scratch")
            if (os.path.isdir(cand)
                    and glob.glob(os.path.join(cand, "verify*.py"))):
                scratch = cand
        drivers_found = False
        if scratch and os.path.isdir(scratch):
            for p in glob.glob(os.path.join(scratch, "verify*.py")):
                with open(p, encoding="utf-8") as f:
                    ext += f.read()
            drivers_found = True
        for name in self.SERVER_REEXPORT_ALLOWLIST:
            self.assertTrue(
                hasattr(server, name),
                "allowlisted re-export %s is no longer imported" % name)
            if "server." + name in ext:
                continue
            if drivers_found:
                self.fail("allowlisted re-export %s is used nowhere"
                          % name)
            # No verify drivers reachable from this location: a
            # driver-only name cannot be checked here.


class TestQaBatch4(unittest.TestCase):
    """v1.11.26 — QA audit batch 4 fixes (report §14, BUG-030–039).
    The frontend bugs (BUG-034, 035, 036, 037, 038) live in
    verify1126.js (jsdom); BUG-031's restore snapshot and BUG-032's
    resolve-conflict live in verify1126_driver.py (live HTTP). The
    server-side units live here. Every test builds its own fixtures
    and tearDown removes them, so the shared temp data dir stays clean
    for the other classes."""

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def tearDown(self):
        self._reset()

    def _state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    # ---------- BUG-030: _read_json distinguishes the three cases ----
    def _reader(self, body, length=None, headers=None):
        h = server.Handler.__new__(server.Handler)
        h.headers = dict(headers) if headers is not None else {
            "Content-Length": str(len(body) if length is None else length)}
        h.rfile = io.BytesIO(body)
        return h

    def test_bug030_invalid_json_is_400_json_invalid(self):
        h = self._reader(b"{bad")
        with self.assertRaises(server._BadJsonBody) as cm:
            h._read_json()
        self.assertEqual(cm.exception.status, 400)
        self.assertEqual(cm.exception.message, "JSON نامعتبر")

    def test_bug030_empty_body_is_400_empty(self):
        h = self._reader(b"", length=0)
        with self.assertRaises(server._BadJsonBody) as cm:
            h._read_json()
        self.assertEqual(cm.exception.status, 400)
        self.assertEqual(cm.exception.message, "بدنه خالی")

    def test_bug030_missing_length_is_400_empty(self):
        h = self._reader(b"", headers={})
        with self.assertRaises(server._BadJsonBody) as cm:
            h._read_json()
        self.assertEqual(cm.exception.status, 400)
        self.assertEqual(cm.exception.message, "بدنه خالی")

    def test_bug030_oversized_body_is_413(self):
        h = self._reader(b"", length=11 * 1024 * 1024)
        with self.assertRaises(server._BadJsonBody) as cm:
            h._read_json()
        self.assertEqual(cm.exception.status, 413)

    def test_bug030_non_dict_json_is_400(self):
        # A JSON array used to be returned as-is and the handler then
        # crashed on .get — now it is rejected as invalid JSON.
        h = self._reader(b"[1, 2]")
        with self.assertRaises(server._BadJsonBody) as cm:
            h._read_json()
        self.assertEqual(cm.exception.status, 400)
        self.assertEqual(cm.exception.message, "JSON نامعتبر")

    def test_bug030_valid_json_still_read(self):
        h = self._reader(b'{"kind": "state"}')
        self.assertEqual(h._read_json(), {"kind": "state"})

    # ---------- BUG-031: restore snapshots first; STATE_LOCK ----------
    def test_bug031_state_lock_is_reentrant(self):
        # The restore handler calls _invalidate_push_tracking() (which
        # takes STATE_LOCK) from inside its own STATE_LOCK section —
        # that nested acquisition must never deadlock.
        self.assertTrue(server.STATE_LOCK.acquire(timeout=5))
        try:
            self.assertTrue(server.STATE_LOCK.acquire(timeout=5))
        finally:
            server.STATE_LOCK.release()
            server.STATE_LOCK.release()

    def test_bug031_force_snapshot_always_creates_a_version(self):
        # The pre-restore snapshot uses create_backup(kind, force=True):
        # it must leave a backup version holding the CURRENT content
        # even when an identical-content backup already exists (the
        # non-force path just returns the existing entry). Note the
        # filename carries second precision, so two force snapshots in
        # the same second may share a filename — what matters is the
        # content being there, not a distinct name.
        st = self._state(done={"b001": True})
        server.save_state(st)
        v1 = server.create_backup("state", force=True)
        self.assertIsNotNone(v1)
        v2 = server.create_backup("state", force=True)
        self.assertIsNotNone(v2)
        entry = None
        for v in server.list_local_versions("state"):
            if v.get("file") == v2["file"]:
                entry = v
                break
        self.assertIsNotNone(entry)
        restored = server.verify_backup_entry(entry)
        self.assertEqual((restored.get("done") or {}).get("b001"), True)

    def test_bug031_snapshot_preserves_pre_restore_content(self):
        # The snapshot mechanism itself: a backup taken before a
        # change still holds the old content afterwards.
        server.save_state(self._state(done={"b001": True}))
        snap = server.create_backup("state", force=True)
        server.save_state(self._state(done={"b001": False}))
        entry = None
        for v in server.list_local_versions("state"):
            if v.get("file") == snap["file"]:
                entry = v
                break
        self.assertIsNotNone(entry)
        restored = server.verify_backup_entry(entry)
        self.assertEqual((restored.get("done") or {}).get("b001"), True)

    # ---------- BUG-039: stale uid_map link after event-map delete ----
    def test_bug039_box_uid_resolves_from_uid_map(self):
        prog = {"boxes": [], "uid_map": {"ev172@google.com": "b172"},
                "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        self.assertEqual(server._box_uid(prog, "b172"), "ev172@google.com")
        self.assertIsNone(server._box_uid(prog, "b999"))

    def test_bug039_second_push_does_not_redelete(self):
        # The audit repro: b172 is linked ONLY via the pull's uid_map
        # (never pushed, so no event_map entry). Delete it in the app
        # and push twice with a fake google_api. The first push DELETEs
        # once and must drop the uid_map link; the second push must
        # make NO Google call and report removed: 0 (before the fix it
        # resolved the dead event again and counted a second DELETE).
        prog = {"boxes": [
            {"id": "b172", "title": "فیزیک: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "فیزیک"},
        ], "uid_map": {"ev172@google.com": "b172"},
            "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        server.save_state(self._state(deleted=["b172"]))
        server.save_push_state({
            "event_map": {},
            "ical_map": {"ev172@google.com": "ev172"},
            "created_event_ids": [], "last_pushed": {},
            "app_edited_at": {}, "pending": [], "done_synced": {}})
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"access_token": "x", "refresh_token": "y"})
        calls = []
        real_api = server.google_api

        def _fake(method, path, body=None):
            calls.append((method, path))
            if method == "DELETE":
                return {}
            raise AssertionError(
                "unexpected google call %s %s" % (method, path))
        server.google_api = _fake
        try:
            r1 = server.push_to_google(manual=True)
            self.assertTrue(r1.get("ok"), r1)
            self.assertEqual(r1["summary"]["removed"], 1)
            self.assertEqual(
                [c for c in calls if c[0] == "DELETE"],
                [("DELETE", "/calendars/primary/events/ev172")])
            self.assertNotIn("ev172@google.com",
                             server.load_programme().get("uid_map") or {})
            self.assertNotIn("ev172@google.com",
                             server.load_push_state().get("ical_map") or {})
            calls.clear()
            r2 = server.push_to_google(manual=True)
            self.assertTrue(r2.get("ok"), r2)
            self.assertEqual(r2["summary"]["removed"], 0)
            self.assertEqual(calls, [])
        finally:
            server.google_api = real_api


class TestDeleteRetry1127(unittest.TestCase):
    """v1.11.27 — user-reported dashboard-delete bug (25 Nov): deleting
    a task from the dashboard queued the auto-push, but when the Google
    event id could not be resolved the deletion loop silently dropped
    the tracking and the push still reported ok: True with zero errors
    — the event survived forever with no signal anywhere. The fix
    records the failure in errors (so last_push carries it and the
    Calendar tab shows it) and keeps the deletion pending so the next
    auto-push retries it."""

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def tearDown(self):
        self._reset()

    def _state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _fixture(self, uid):
        # A pull-linked programme box (uid_map link only, no event_map
        # entry) whose event id does NOT end in @google.com, so the
        # convention fallback cannot resolve it either.
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
        ], "uid_map": {uid: "b900"},
            "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        server.save_push_state({
            "event_map": {}, "ical_map": {}, "created_event_ids": [],
            "last_pushed": {}, "app_edited_at": {"b900": 1000.0},
            "pending": ["b900"], "done_synced": {}, "last_push": None})
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"access_token": "x", "refresh_token": "y"})

    def test_unresolvable_delete_reports_error_and_stays_pending(self):
        # Dashboard path: state.deleted + note_app_edits, exactly like
        # saveState() does. Refresh finds nothing, so the event id
        # cannot resolve — the push must report the failure instead of
        # ok: True, and the deletion must stay pending for a retry.
        self._fixture("ev-900-plain")
        old = server.load_state()
        new = dict(old)
        new["deleted"] = ["b900"]
        merged = common.merge_state_update_scoped(old, new)
        saved = server.save_state(merged)
        server.note_app_edits(old, saved)
        self.assertIn("b900", server.load_push_state().get("pending") or [])
        calls = []
        real_api = server.google_api
        real_refresh = server.refresh_event_id_map

        def _fake(method, path, body=None):
            calls.append((method, path))
            raise AssertionError(
                "unexpected google call %s %s" % (method, path))

        def _empty_refresh(time_min, time_max, base=None):
            return {}
        server.google_api = _fake
        server.refresh_event_id_map = _empty_refresh
        try:
            r = server.push_to_google(manual=True)
        finally:
            server.google_api = real_api
            server.refresh_event_id_map = real_refresh
        self.assertFalse(r.get("ok"), r)
        self.assertEqual(r["summary"]["error_count"], 1, r)
        self.assertEqual(r["summary"]["removed"], 0, r)
        self.assertIn("حسابان: جلسه", r["summary"]["errors"][0], r)
        self.assertEqual(calls, [])
        ps = server.load_push_state()
        self.assertIn("b900", ps.get("pending") or [], ps)
        self.assertFalse((ps.get("last_push") or {}).get("ok"))
        self.assertIn("حسابان: جلسه",
                      (ps.get("last_push") or {}).get("error") or "")
        # The pull link is kept too: a later successful resolution
        # still knows which event this box was.
        self.assertIn("ev-900-plain",
                      server.load_programme().get("uid_map") or {})

    def test_retry_deletes_when_event_becomes_resolvable(self):
        # First push: unresolvable, error recorded, still pending.
        # Then the event shows up in the day's list: the second push
        # retries the resolution and DELETEs it for real.
        self._fixture("ev-900-plain")
        server.save_state(self._state(deleted=["b900"]))
        calls = []
        real_api = server.google_api
        real_refresh = server.refresh_event_id_map
        refresh_map = {}

        def _fake(method, path, body=None):
            calls.append((method, path))
            return {}

        def _refresh(time_min, time_max, base=None):
            return dict(refresh_map)
        server.google_api = _fake
        server.refresh_event_id_map = _refresh
        try:
            r1 = server.push_to_google(manual=True)
            self.assertFalse(r1.get("ok"), r1)
            self.assertIn("b900", server.load_push_state().get("pending") or [])
            self.assertEqual(
                [c for c in calls if c[0] == "DELETE"], [])
            # The event appears in Google's day list.
            refresh_map["ev-900-plain"] = "ev-900"
            calls.clear()
            r2 = server.push_to_google(manual=True)
            self.assertTrue(r2.get("ok"), r2)
            self.assertEqual(r2["summary"]["removed"], 1, r2)
            self.assertEqual(
                [c for c in calls if c[0] == "DELETE"],
                [("DELETE", "/calendars/primary/events/ev-900")])
            self.assertNotIn("b900",
                             server.load_push_state().get("pending") or [])
            self.assertNotIn("ev-900-plain",
                             server.load_programme().get("uid_map") or {})
        finally:
            server.google_api = real_api
            server.refresh_event_id_map = real_refresh

    def test_no_link_at_all_stays_silent(self):
        # The refinement's other side: a deleted box with NO link of
        # any kind (never linked, never created, or already deleted and
        # cleaned up — the BUG-039 second push, or a pull-orphaned box
        # whose event is already gone) has no Google event to delete.
        # The push must stay silent-ok and drop the tracking — no
        # error, no retry, no Google call.
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
        ], "uid_map": {},
            "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        server.save_state(self._state(deleted=["b900"]))
        server.save_push_state({
            "event_map": {}, "ical_map": {}, "created_event_ids": [],
            "last_pushed": {}, "app_edited_at": {"b900": 1000.0},
            "pending": ["b900"], "done_synced": {}, "last_push": None})
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"access_token": "x", "refresh_token": "y"})
        calls = []
        real_api = server.google_api

        def _fake(method, path, body=None):
            calls.append((method, path))
            raise AssertionError(
                "unexpected google call %s %s" % (method, path))
        server.google_api = _fake
        try:
            r = server.push_to_google(manual=True)
        finally:
            server.google_api = real_api
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["summary"]["error_count"], 0, r)
        self.assertEqual(r["summary"]["removed"], 0, r)
        self.assertEqual(calls, [])
        self.assertNotIn("b900",
                         server.load_push_state().get("pending") or [])

    def test_resolvable_delete_still_deletes_and_reports_ok(self):
        # Happy path, unchanged: a @google.com uid resolves through
        # the convention even with an empty refresh, DELETE is issued
        # and the push reports ok with no errors.
        self._fixture("ev-900@google.com")
        server.save_state(self._state(deleted=["b900"]))
        calls = []
        real_api = server.google_api
        real_refresh = server.refresh_event_id_map

        def _fake(method, path, body=None):
            calls.append((method, path))
            return {}

        def _empty_refresh(time_min, time_max, base=None):
            return {}
        server.google_api = _fake
        server.refresh_event_id_map = _empty_refresh
        try:
            r = server.push_to_google(manual=True)
        finally:
            server.google_api = real_api
            server.refresh_event_id_map = real_refresh
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["summary"]["error_count"], 0, r)
        self.assertEqual(r["summary"]["removed"], 1, r)
        self.assertEqual(
            [c for c in calls if c[0] == "DELETE"],
            [("DELETE", "/calendars/primary/events/ev-900")])
        self.assertNotIn("b900",
                         server.load_push_state().get("pending") or [])


class TestQaBatch5(unittest.TestCase):
    """v1.11.28 — QA batch 5 (BUG-040–049, all Low). BUG-040 is
    frontend-only (jsdom suite verify1128); the rest are covered
    here, with live HTTP proofs in verify1128_driver.py."""

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json",
                     "calendar_config.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def tearDown(self):
        self._reset()
        from srv import gemini as gemini_mod
        gemini_mod._GEMINI_CALL_TIMES.clear()

    def _merge_fixture(self, n_boxes=4, feed_uids=("ev-171",)):
        # n boxes on one day, all pull-linked; the feed carries only
        # feed_uids' events (same values as their boxes, so no update).
        boxes = []
        uid_map = {}
        for i in range(n_boxes):
            bid = "b17%d" % (i + 1)
            boxes.append({"id": bid, "title": "حسابان: جلسه %d" % (i + 1),
                          "date": "2026-11-24", "start": "12:30",
                          "end": "14:00", "subject": "حسابان"})
            uid_map["ev-17%d" % (i + 1)] = bid
        prog = {"boxes": boxes, "uid_map": uid_map,
                "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        events = []
        for uid in feed_uids:
            b = next(x for x in boxes if uid_map[uid] == x["id"])
            events.append({"uid": uid, "title": b["title"],
                           "date": b["date"], "start": b["start"],
                           "end": b["end"]})
        return events

    def test_bug041_skipped_pending_counted(self):
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
        ], "uid_map": {"ev-900@google.com": "b900"},
            "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        st = dict(common.DEFAULT_STATE)
        st["done"] = {}
        server.save_state(st)
        server.save_push_state({
            "event_map": {}, "ical_map": {}, "created_event_ids": [],
            "last_pushed": {}, "app_edited_at": {}, "pending": ["b900"],
            "done_synced": {}, "last_push": None})
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"access_token": "x", "refresh_token": "y"})
        real_list = google_sync._list_google_events
        google_sync._list_google_events = lambda a, b: {
            "ev-900@google.com": {"done": True, "title": "حسابان: جلسه"}}
        try:
            applied, conflicts, err, skipped = server.sync_done_from_google()
        finally:
            google_sync._list_google_events = real_list
        self.assertEqual((applied, conflicts, err, skipped),
                         (0, 0, None, 1))
        # The local tick is untouched — skipping never reverts it.
        self.assertNotIn("b900", server.load_state().get("done") or {})

    def test_bug042_suspicious_feed_keeps_links(self):
        events = self._merge_fixture(n_boxes=4, feed_uids=("ev-171",))
        s = server.merge_calendar_events(events, set(), "test", apply=True)
        self.assertTrue(s.get("suspicious_feed"), s)
        self.assertEqual(s.get("orphaned_blocked"), 3, s)
        self.assertEqual(s.get("unlinked"), 0, s)
        prog = server.load_programme()
        self.assertEqual(len(prog.get("uid_map") or {}), 4, prog.get("uid_map"))
        self.assertEqual([b["id"] for b in prog["boxes"]
                          if b.get("orphaned")], [])
        self.assertEqual(
            sorted((prog.get("meta") or {}).get("feed_guard_blocked") or []),
            ["b172", "b173", "b174"])

    def test_bug042_small_orphan_still_applies(self):
        events = self._merge_fixture(n_boxes=2, feed_uids=("ev-171",))
        s = server.merge_calendar_events(events, set(), "test", apply=True)
        self.assertFalse(s.get("suspicious_feed"), s)
        self.assertEqual(s.get("unlinked"), 1, s)
        prog = server.load_programme()
        self.assertNotIn("ev-172", prog.get("uid_map") or {})
        self.assertTrue(next(b for b in prog["boxes"]
                             if b["id"] == "b172").get("orphaned"))

    def test_bug042_repeat_confirms_genuine_deletion(self):
        events = self._merge_fixture(n_boxes=4, feed_uids=("ev-171",))
        s1 = server.merge_calendar_events(events, set(), "test", apply=True)
        self.assertTrue(s1.get("suspicious_feed"), s1)
        s2 = server.merge_calendar_events(events, set(), "test", apply=True)
        self.assertFalse(s2.get("suspicious_feed"), s2)
        self.assertEqual(s2.get("unlinked"), 3, s2)
        prog = server.load_programme()
        self.assertEqual(len(prog.get("uid_map") or {}), 1, prog.get("uid_map"))
        self.assertEqual(
            (prog.get("meta") or {}).get("feed_guard_blocked"), None)

    def test_bug043_private_ips_rejected(self):
        for url in ("http://127.0.0.1:8765/",
                    "https://127.0.0.1:8765/x",
                    "https://169.254.169.254/latest/meta-data/",
                    "https://10.0.0.5/",
                    "https://192.168.1.1/",
                    "https://localhost:8765/",
                    "https://[::1]/"):
            with self.assertRaises(ValueError, msg=url):
                common.validate_public_url(url)

    def test_bug043_public_ip_literal_allowed(self):
        self.assertTrue(common.validate_public_url("https://8.8.8.8/"))

    def test_bug043_open_https_url_rejects_loopback_before_connect(self):
        req = urllib.request.Request("https://127.0.0.1:8765/",
                                     method="GET")
        with self.assertRaises(ValueError):
            common.open_https_url(req, timeout=5)

    def test_bug045_two_flows_both_survive(self):
        import urllib.parse as _up
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"client_id": server.DEFAULT_GOOGLE_CLIENT_ID,
             "client_secret": "sec", "access_token": "",
             "refresh_token": "", "expires_at": 0,
             "account_email": "", "connected_at": "", "last_error": None,
             "pending_state": "", "pending_state_ts": 0,
             "pending_verifier": "", "pending_flows": {}})

        def _state_of(url):
            return _up.parse_qs(_up.urlparse(url).query)["state"][0]
        url1 = server.build_auth_url()
        url2 = server.build_auth_url()
        st1, st2 = _state_of(url1), _state_of(url2)
        self.assertNotEqual(st1, st2)
        flows = server.load_oauth().get("pending_flows") or {}
        self.assertIn(st1, flows)
        self.assertIn(st2, flows)
        self.assertNotEqual(flows[st1].get("verifier"),
                            flows[st2].get("verifier"))
        # The FIRST flow still exchanges after the second was created.
        real_req = google_sync._google_request
        real_api = google_sync.google_api
        google_sync._google_request = lambda *a, **k: (
            200, {"access_token": "a1", "refresh_token": "r1",
                  "expires_in": 3600})
        google_sync.google_api = lambda *a, **k: {"id": "parham2021.m@gmail.com"}
        try:
            cfg = server.exchange_code("code-1", st1)
            self.assertEqual(cfg.get("access_token"), "a1")
            # And the second flow is still valid afterwards.
            cfg2 = server.exchange_code("code-2", st2)
            self.assertEqual(cfg2.get("access_token"), "a1")
        finally:
            google_sync._google_request = real_req
            google_sync.google_api = real_api

    def test_bug046_masked_key_leaks_nothing(self):
        from srv.gemini import masked_key
        key = "AIzaSyD-1234567890abcdefghij"
        self.assertEqual(masked_key(key), "••••••••")
        self.assertNotIn(key[:4], masked_key(key))
        self.assertNotIn(key[-4:], masked_key(key))
        self.assertEqual(masked_key(""), "")

    def test_bug046_request_uses_header_not_query(self):
        from srv import gemini as gemini_mod
        gemini_mod._GEMINI_CALL_TIMES.clear()
        with open(gemini_mod.KEY_FILE, "w", encoding="utf-8") as f:
            f.write("AIzaSyD-testkey1234")
        seen = {}
        real_open = gemini_mod.open_https_url

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(
                    {"candidates": [{"content": {"parts": [
                        {"text": "OK"}]}}]}).encode("utf-8")

        def _fake_open(req, timeout=None):
            seen["url"] = req.get_full_url()
            seen["headers"] = dict(req.header_items())
            return _Resp()
        gemini_mod.open_https_url = _fake_open
        try:
            r = gemini_mod._gemini_request("gemini-2.5-flash", "hi")
        finally:
            gemini_mod.open_https_url = real_open
        self.assertTrue(r.get("ok"), r)
        self.assertNotIn("?key=", seen["url"])
        self.assertNotIn("AIzaSyD-testkey1234", seen["url"])
        self.assertEqual(seen["headers"].get("X-goog-api-key"),
                         "AIzaSyD-testkey1234")

    def test_bug047_version_string_and_headers(self):
        self.assertEqual(server.Handler.version_string(None), "StudyFlow")
        with open(os.path.join(TREE, "server.py"), encoding="utf-8") as f:
            src = f.read()
        # v1.11.67 (PR1): _send_json gained an optional headers param
        # (the seq response headers ride through it).
        block = src[src.index("def end_headers(self):"):
                    src.index("def _send_json(self, status, obj, headers=None):")]
        for header in ("X-Content-Type-Options", "X-Frame-Options",
                       "Content-Security-Policy"):
            self.assertIn(header, block)

    def test_bug048_request_semaphore_caps_at_10(self):
        sem = server._REQUEST_SEMAPHORE
        got = [sem.acquire(blocking=False) for _ in range(10)]
        self.assertTrue(all(got))
        self.assertFalse(sem.acquire(blocking=False))
        for _ in range(10):
            sem.release()

    def test_bug048_gemini_cap(self):
        from srv import gemini as gemini_mod
        gemini_mod._GEMINI_CALL_TIMES.clear()
        for _ in range(gemini_mod.GEMINI_MAX_CALLS_PER_MINUTE):
            self.assertIsNone(gemini_mod.check_gemini_rate_limit())
        self.assertIsNotNone(gemini_mod.check_gemini_rate_limit())


class TestQaBatch6(unittest.TestCase):
    """v1.11.29 — QA batch 6 (BUG-050–054 + PI-01–PI-04). BUG-050/052/053
    and PI-03 are frontend-only (live jsdom proofs in verify1129.js);
    the server-side items and the static shape checks are covered here,
    with live HTTP proofs in verify1129_driver.py."""

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json",
                     "calendar_config.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def tearDown(self):
        self._reset()

    def _i18n_keys(self):
        with open(os.path.join(TREE, "public", "i18n.js"),
                  encoding="utf-8") as f:
            src = f.read()
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_bug050_compact_row_css(self):
        with open(os.path.join(TREE, "public", "styles.css"),
                  encoding="utf-8") as f:
            css = f.read()
        self.assertNotIn(".summary { display: none; }", css)
        self.assertNotIn("#resetBtn { display: none; }", css)
        self.assertIn(".topbar { flex-wrap: wrap; }", css)
        self.assertIn(".summary { display: block; flex: 1 1 100%; "
                      "order: 5; font-size: var(--fs-small); }", css)

    def test_bug051_dead_keys_absent(self):
        fa, en = self._i18n_keys()
        for k in ("testsLine", "anOverdue", "wrNextExam", "issNone",
                  "anSubjTrendEmpty"):
            self.assertNotIn(k, fa)
            self.assertNotIn(k, en)
        # 991 - 5 removed + 2 added (PI-04) = 988 in both languages;
        # v1.11.30 (product batch 1) adds 33 keys (Dey builder 19,
        # connection health 6, two-number hero 2, now/next 6) = 1021;
        # v1.11.31 (product batch 2) adds 7 keys (useful prompt 2,
        # backlog centre 2, raw-label + range chip 3) = 1028;
        # v1.11.32 (product batch 3) adds 17 keys (close day 10,
        # details toggle 2, weighted readiness 3, chapter bulk 2)
        # = 1045; v1.11.33 (product batch 4) adds 23 keys (speed 6,
        # rules card 10, search 6, analytics index 1) = 1068;
        # v1.11.34 (testbook drill-down) adds 2 keys (back-to-chapter,
        # back-to-book) = 1070; v1.11.35 (product batch 5) adds 29
        # keys (error-notebook bridge 8, exam plan 6, Gemini week 7,
        # focus mode 5, nav groups 3) = 1099; v1.11.36 (Today tab)
        # adds 3 keys (tabToday, dashTodayLink, dashTomorrowLink) = 1102;
        # v1.11.37 (product batch 6) adds 13 keys (connection labels 5,
        # SR grades + ease + label 5, prerequisite pills + issue 3) = 1115;
        # v1.11.38 (product batch 7) adds 29 keys (exam simulation 19,
        # daily goal + streak 10) = 1144; v1.11.40 (product batch 8)
        # adds 45 keys (exam-day 13, reverse planning 14, fatigue 2,
        # personal bests 6, coverage map 10) = 1189; v1.11.41 (UI-audit
        # batch 1) adds 25 keys (modal a11y 5, toasts 5, Jalali inputs 4,
        # dashboard summary 8, past filter 3) = 1214; v1.11.42 (UI-audit
        # batch 2) adds 12 keys (trend empty 1, 4-week range 1, pick-book
        # 1, active filters 1, calendar steps 6, file picker 2) = 1226;
        # v1.11.43 (UI-audit batch 3) adds 39 keys (preview 7, nudge 4,
        # palette 6, exam-night 7, week-vs 5, mini-hero 2, why-label 1,
        # focus 5, week-strip 1, backlogRestore 1) = 1266;
        # v1.11.44 (UI-audit bug batch) adds 1 key (anTrendLegacyNote) = 1266.
        # v1.11.45 (bug-hunt U-08) removes 64 dead keys and adds 2
        # (fcVerdictUnknown, errUnknownServer) = 1224.
        # v1.11.52 (Phase 2a) adds 46 keys = 1270.
        # v1.11.55 (Phase 3a) adds 26 keys = 1296;
        # v1.11.56 (bulk delete) adds 18 keys = 1314.
        # v1.11.57 (Phase 3b) adds 4 keys = 1318.
        # v1.11.58 (Phase 3c) adds 15 keys = 1333.
        # v1.11.59 removes 3 dead keys = 1330.
        # v1.11.60 (Batch 1) adds 1 key (tmLeaveWhileRunning) = 1331.
        # v1.11.61 (Batch 2) adds 2 keys (bdDeleteFailed, pastCollapseAll) = 1333.
        # v1.11.62 (Batch 3) adds 33 keys (rlSpacing*, postProg*, stage*, cd*, anSleep*, sleepRemindToast) = 1366.
        # v1.11.63 (Batch 4) adds 31 keys (exComp*, exTarget*, exSub*, exBudget*, yesterday*, exWeekVenue, dashKpiPace, sd*, boxTestsSummary*, step*, nbLiveClassToast, class*, daySubjTitle) = 1393.
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)

    def test_bug052_trend_gate(self):
        with open(os.path.join(TREE, "public", "analytics.js"),
                  encoding="utf-8") as f:
            src = f.read()
        # v1.11.44 (audit bug 2): the gate survives, now on the
        # tick-date rates (firstRate/secondRate) instead of the
        # scheduled-day rates (first.real/second.real).
        self.assertIn("!(firstRate === 0 && secondRate === 0)", src)

    def test_bug053_planned_bar_token(self):
        with open(os.path.join(TREE, "public", "styles.css"),
                  encoding="utf-8") as f:
            css = f.read()
        # v1.11.42 (UI-audit batch 2, item 19): the audit's exact fills —
        # dark #3a3a55, light #9aa3b2 — replace the 1.11.29 values.
        # v1.11.45 (bug-hunt U-03): fills darkened to >= 3:1 vs the card
        # surface in both themes (dark #7d7da8, light #67707e).
        self.assertIn("--an-bar-planned: #7a68c8;", css)
        self.assertIn("--an-bar-planned: #8b7fd6;", css)
        self.assertIn(".an-bar-p { fill: var(--an-bar-planned);", css)
        self.assertIn(".an-swatch.an-bar-p { background: "
                      "var(--an-bar-planned);", css)

    def test_bug054_limits_bilingual(self):
        with open(os.path.join(TREE, "public", "app.js"),
                  encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn('limits: "Max output', src)
        self.assertEqual(
            src.count('limits: { fa: "حداکثر خروجی ۶۴ هزار توکن / '
                      '۱ میلیون توکن", en: "Max output 64K / 1M tokens" }'),
            4)
        self.assertIn("function gmLimitsText(limits)", src)
        self.assertIn('gmLimitsText(info.limits)', src)
        self.assertNotIn("از Carbon در کدنویسی", src)

    def test_pi01_install_auto_concurrent(self):
        import threading
        import time
        from http.server import ThreadingHTTPServer
        real_check = server.run_update_check
        real_download = server.download_and_install_auto
        started = []
        try:
            def slow_check():
                time.sleep(0.4)
                return {"ok": True, "update_available": True,
                        "version": "9.9.9", "zip_url": "https://x/y.zip",
                        "sha256": "0" * 64}

            def fake_download(manifest):
                started.append(manifest["version"])
                time.sleep(0.2)
                # Mimic the real finally: release under the lock.
                with update_mod.AUTO_UPDATE_LOCK:
                    update_mod.AUTO_UPDATE_ACTIVE["running"] = False

            server.run_update_check = slow_check
            server.download_and_install_auto = fake_download
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            port = httpd.server_address[1]
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                results = []

                def post():
                    req = urllib.request.Request(
                        "http://127.0.0.1:%d/api/update/install-auto"
                        % port, data=b"", method="POST")
                    try:
                        with urllib.request.urlopen(req, timeout=10) as r:
                            results.append(r.status)
                    except urllib.error.HTTPError as exc:
                        results.append(exc.code)

                ts = [threading.Thread(target=post) for _ in range(2)]
                for t in ts:
                    t.start()
                for t in ts:
                    t.join(timeout=15)
                self.assertEqual(sorted(results), [200, 409])
                self.assertEqual(started, ["9.9.9"])
                # The flag is released by the fake download's finally,
                # so a later check that finds no update releases the
                # claim instead of wedging the endpoint.
                for t in ts:
                    self.assertFalse(t.is_alive())
            finally:
                httpd.shutdown()
                httpd.server_close()
        finally:
            server.run_update_check = real_check
            server.download_and_install_auto = real_download
            with update_mod.AUTO_UPDATE_LOCK:
                update_mod.AUTO_UPDATE_ACTIVE["running"] = False

    def test_pi02_staging_zip_name_unique(self):
        names = [update_mod.staging_zip_name("update")
                 for _ in range(500)]
        self.assertEqual(len(set(names)), 500)
        for n in names:
            self.assertRegex(
                n, r"^update-\d{8}-\d{6}-\d{3}-[0-9a-f]{8}\.zip$")
        auto = update_mod.staging_zip_name("auto-update")
        self.assertRegex(
            auto, r"^auto-update-\d{8}-\d{6}-\d{3}-[0-9a-f]{8}\.zip$")

    def _tombstone_fixture(self):
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
        ], "uid_map": {},
            "tombstone_uids": ["ev-900@google.com", "ev-901@google.com"],
            "tombstone_box_ids": ["b900"], "meta": {}}
        server.save_programme(prog)
        return prog

    def test_pi04_clear_tombstones(self):
        self._tombstone_fixture()
        st, pl = server.clear_calendar_tombstones()
        self.assertEqual(st, 200)
        self.assertEqual(pl["cleared_uids"], 2)
        self.assertEqual(pl["cleared_boxes"], 1)
        prog = server.load_programme()
        self.assertEqual(prog.get("tombstone_uids"), [])
        self.assertEqual(prog.get("tombstone_box_ids"), [])
        # Idempotent: clearing again clears nothing.
        st, pl = server.clear_calendar_tombstones()
        self.assertEqual((st, pl["cleared_uids"], pl["cleared_boxes"]),
                         (200, 0, 0))
        # A verified programme backup was taken before the mutation.
        self.assertTrue(any(f.startswith("programme-")
                            for f in os.listdir(server.BACKUP_DIR)))

    def test_pi04_unlinked_payload_reports_tombstones(self):
        self._tombstone_fixture()
        pl = server.unlinked_calendar_payload()
        self.assertEqual(pl["tombstones"], 2)
        server.clear_calendar_tombstones()
        self.assertEqual(
            server.unlinked_calendar_payload()["tombstones"], 0)

    def test_pi04_cleared_uid_pulls_again(self):
        self._tombstone_fixture()
        # A different title from the existing b900 box, so the merge
        # cannot exact-match it to that box — the only thing standing
        # between the event and a new box is the tombstone.
        ev = {"uid": "ev-900@google.com", "title": "حسابان: جلسه تازه",
              "date": "2026-11-24", "start": "12:30", "end": "14:00"}
        before = server.merge_calendar_events([ev], set(), "test",
                                             apply=True)
        self.assertEqual(before.get("skipped_tombstone"), 1)
        self.assertEqual(before.get("added"), 0)
        server.clear_calendar_tombstones()
        after = server.merge_calendar_events([ev], set(), "test",
                                            apply=True)
        self.assertEqual(after.get("added"), 1)
        self.assertEqual(after.get("skipped_tombstone"), 0)


class TestProductBatch1(unittest.TestCase):
    """v1.11.30 — product review batch 1, P1-1 (tick dates).

    state.done[boxId] is now a tick with a date: {"d": "YYYY-MM-DD"}
    (the study day the box was ticked), the legacy `true` (done before
    dates were recorded — done, date unknown, never fabricated and
    never dropped), or `false` (explicitly unticked). Every server
    consumer reads truthiness, so the two-way Google done sync works
    unchanged; the sanitizer is the one place that had to learn the
    new shape (it used to drop every non-boolean done value).
    """

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        # A fixture programme saved by save_programme leaves a verified
        # backup behind; load_programme restores THAT instead of the
        # shipped 318-box seed, so later classes (BUG-011 needs b171)
        # would see a 2-box programme. Clear it like TestDeleteRetry1127.
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def tearDown(self):
        self._reset()

    def test_done_date_shape_survives_sanitize(self):
        merged = common.merge_state({"done": {
            "b1": {"d": "2026-11-25"}, "b2": True, "b3": False,
            "b4": {"d": "not-a-date"}, "b5": 123, "b6": {"x": 1},
            "b7": {"d": "2026-02-30"}, "b8": {"d": "2026-11-25", "extra": 1},
        }})
        self.assertEqual(merged["done"]["b1"], {"d": "2026-11-25"})
        self.assertIs(merged["done"]["b2"], True)
        self.assertIs(merged["done"]["b3"], False)
        self.assertEqual(merged["done"]["b8"], {"d": "2026-11-25"})
        for bad in ("b4", "b5", "b6", "b7"):
            self.assertNotIn(bad, merged["done"])

    def test_done_merge_replaces_per_box(self):
        old = {"done": {"b1": {"d": "2026-11-20"}, "b2": True, "b3": False}}
        new = {"done": {"b1": {"d": "2026-11-25"}, "b2": False,
                       "b4": {"d": "2026-11-25"}}}
        merged = common.merge_state_update_scoped(old, new)
        self.assertEqual(merged["done"]["b1"], {"d": "2026-11-25"})
        self.assertIs(merged["done"]["b2"], False)
        self.assertIs(merged["done"]["b3"], False)  # untouched box survives
        self.assertEqual(merged["done"]["b4"], {"d": "2026-11-25"})

    def _done_fixture(self):
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
            {"id": "b901", "title": "فیزیک: جلسه", "date": "2026-11-24",
             "start": "15:00", "end": "16:30", "subject": "فیزیک"},
        ], "uid_map": {"ev-900@google.com": "b900",
                       "ev-901@google.com": "b901"},
            "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        st = dict(common.DEFAULT_STATE)
        st["done"] = {"b900": False, "b901": {"d": "2026-11-24"}}
        server.save_state(st)
        server.save_push_state({
            "event_map": {}, "ical_map": {}, "created_event_ids": [],
            "last_pushed": {}, "app_edited_at": {}, "pending": [],
            "done_synced": {"b900": False, "b901": True}, "last_push": None})
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"access_token": "x", "refresh_token": "y"})

    def _live(self, done900, done901):
        return {
            "ev-900@google.com": {"id": "e900", "title": "حسابان: جلسه",
                                  "date": "2026-11-24", "start": "12:30",
                                  "end": "14:00", "done": done900},
            "ev-901@google.com": {"id": "e901", "title": "فیزیک: جلسه",
                                  "date": "2026-11-24", "start": "15:00",
                                  "end": "16:30", "done": done901},
        }

    def test_done_pull_applies_both_directions(self):
        self._done_fixture()
        applied, conflicts, err, skipped = server._apply_done_from_google(
            self._live(True, False))
        self.assertEqual((applied, conflicts, err, skipped), (2, 0, None, 0))
        done = server.load_state()["done"]
        self.assertIs(done["b900"], True)   # Google tick: legacy True (no date)
        self.assertIs(done["b901"], False)  # Google un-tick: false, key kept
        self.assertIn("b901", done)
        self.assertEqual(server.load_push_state()["done_synced"],
                         {"b900": True, "b901": False})

    def test_done_pull_skips_pending_tick(self):
        # BUG-041 still holds with the new shape: a local tick waiting
        # to be pushed is never reverted by the pull.
        self._done_fixture()
        ps = server.load_push_state()
        ps["pending"] = ["b900"]
        server.save_push_state(ps)
        applied, conflicts, err, skipped = server._apply_done_from_google(
            self._live(True, False))
        self.assertEqual((applied, skipped), (1, 1))
        done = server.load_state()["done"]
        self.assertIs(done["b900"], False)  # local tick preserved
        self.assertIs(done["b901"], False)

    def test_done_pull_noop_without_oauth(self):
        self._done_fixture()
        os.unlink(server.GOOGLE_OAUTH_FILE)
        self.assertEqual(server.sync_done_from_google(), (0, 0, None, 0))


class TestProductBatch2(unittest.TestCase):
    """v1.11.31 — product review batch 2, P1-10 (box edits via the API).

    POST /api/boxes/* is now the single box-edit path (the server is
    the validation reference: length caps, zero-length, BUG-011 topic
    rule) and GET /api/boxes is what loadAll loads (the effective
    boxes: seed + edits overlay + custom). The dashboard DELETE path
    is untouched — box_api_delete still tombstones via state.deleted,
    exactly like the UI's delete, and the push then deletes the Google
    event (v1.11.12 / v1.11.27 delete-retry).
    """

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def setUp(self):
        self._reset()

    def tearDown(self):
        self._reset()

    def _fixture(self):
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
            {"id": "b901", "title": "فیزیک: جلسه", "date": "2026-11-24",
             "start": "15:00", "end": "16:30", "subject": "فیزیک"},
        ], "uid_map": {}, "tombstone_uids": [], "tombstone_box_ids": [],
            "meta": {}}
        server.save_programme(prog)
        return prog

    def test_create_round_trip(self):
        self._fixture()
        st, res = server.box_api_create({
            "title": "مرور شیمی", "date": "2026-11-26", "start": "10:00",
            "end": "11:30", "subject": "عمومی", "topic": "مرور شیمی",
            "is_test": False, "tests_total": 0, "note": "", "type": "normal"})
        self.assertEqual(st, 200)
        self.assertTrue(res["box"]["id"].startswith("custom-"))
        self.assertEqual(res["box"]["title"], "مرور شیمی")
        self.assertTrue(res["box"]["is_custom"])
        listed = server._public_boxes_list(server.load_programme(),
                                           server.load_state())
        self.assertIn(res["box"]["id"], [b["id"] for b in listed])

    def test_create_rejects_empty_title_and_zero_length(self):
        self._fixture()
        st, res = server.box_api_create({
            "title": "   ", "date": "2026-11-26", "start": "10:00",
            "end": "11:30"})
        self.assertEqual(st, 400)
        st, res = server.box_api_create({
            "title": "x", "date": "2026-11-26", "start": "10:00",
            "end": "10:00"})
        self.assertEqual(st, 400)

    def test_update_programme_box_writes_overlay(self):
        self._fixture()
        st, res = server.box_api_update({
            "id": "b900", "title": "حسابان: جلسه — ویرایش‌شده"})
        self.assertEqual(st, 200)
        self.assertEqual(res["box"]["title"], "حسابان: جلسه — ویرایش‌شده")
        state = server.load_state()
        self.assertEqual(state["edits"]["b900"]["title"],
                         "حسابان: جلسه — ویرایش‌شده")
        # The public list (what GET /api/boxes serves) shows the edit.
        listed = server._public_boxes_list(server.load_programme(), state)
        b900 = next(b for b in listed if b["id"] == "b900")
        self.assertEqual(b900["title"], "حسابان: جلسه — ویرایش‌شده")

    def test_update_programme_box_rejects_topic(self):
        # BUG-011 still enforced: topic/is_test are immutable on
        # programme boxes — the frontend must not send them (efSave
        # sends topic only for custom boxes).
        self._fixture()
        st, res = server.box_api_update({"id": "b900", "topic": "x"})
        self.assertEqual(st, 400)
        self.assertIn("topic", res["error"])

    def test_update_moves_box(self):
        self._fixture()
        st, res = server.box_api_update({
            "id": "b900", "date": "2026-11-27", "start": "12:00",
            "end": "13:00"})
        self.assertEqual(st, 200)
        self.assertEqual(res["box"]["date"], "2026-11-27")
        self.assertEqual(res["box"]["start"], "12:00")
        self.assertEqual(res["box"]["end"], "13:00")
        state = server.load_state()
        self.assertEqual(state["edits"]["b900"]["date"], "2026-11-27")

    def test_update_custom_box_topic_round_trips(self):
        self._fixture()
        _, created = server.box_api_create({
            "title": "مرور شیمی", "date": "2026-11-26", "start": "10:00",
            "end": "11:30", "subject": "عمومی", "topic": "مرور شیمی",
            "is_test": False, "tests_total": 0, "note": "", "type": "normal"})
        cid = created["box"]["id"]
        st, res = server.box_api_update({
            "id": cid, "title": "مرور شیمی — ویرایش‌شده", "topic": "فصل ۲"})
        self.assertEqual(st, 200)
        self.assertEqual(res["box"]["topic"], "فصل ۲")
        self.assertEqual(res["box"]["title"], "مرور شیمی — ویرایش‌شده")

    def test_delete_tombstones_without_touching_programme(self):
        # The delete path P1-10 must not have rerouted: box_api_delete
        # still tombstones via state.deleted, and the programme file
        # keeps the box (only the public list hides it).
        prog = self._fixture()
        st, res = server.box_api_delete({"id": "b900"})
        self.assertEqual(st, 200)
        self.assertEqual(res, {"ok": True, "id": "b900"})
        self.assertIn("b900", server.load_state()["deleted"])
        self.assertEqual([b["id"] for b in server.load_programme()["boxes"]],
                         ["b900", "b901"])
        listed = server._public_boxes_list(server.load_programme(),
                                           server.load_state())
        self.assertNotIn("b900", [b["id"] for b in listed])

    def test_public_boxes_list_is_effective(self):
        # GET /api/boxes serves seed + edits + custom in one list, so
        # loadAll never needs the static data.json seed.
        self._fixture()
        _, created = server.box_api_create({
            "title": "مرور شیمی", "date": "2026-11-26", "start": "10:00",
            "end": "11:30", "subject": "عمومی", "topic": "مرور شیمی",
            "is_test": False, "tests_total": 0, "note": "", "type": "normal"})
        server.box_api_update({"id": "b901", "title": "فیزیک: جلسه — ویرایش‌شده"})
        listed = server._public_boxes_list(server.load_programme(),
                                           server.load_state())
        by_id = {b["id"]: b for b in listed}
        self.assertEqual(len(listed), 3)
        self.assertEqual(by_id["b901"]["title"], "فیزیک: جلسه — ویرایش‌شده")
        self.assertTrue(by_id[created["box"]["id"]]["is_custom"])
        self.assertFalse(by_id["b900"]["is_custom"])


class TestProductBatch3(unittest.TestCase):
    """v1.11.32 — product review batch 3, P2-1..P2-5.

    P2-1 «بستن روز»: the day flag is computed from the boxes by the
    close-day flow and recorded in state.daysDone — the manual tick
    (setDayDone) is gone. P2-2: collapsible state is kept in memory
    per container. P2-3: two-mode box card. P2-4: weighted exam
    readiness (equal weights while all budget question counts are
    null, unlinked topics explicit zeros). P2-5: bulk test-count
    entry — one save button, per-chapter bulk, title inference.
    The live behaviour is proven in verify1132.js (jsdom) and
    verify1132_driver.py (live HTTP); these tests pin the
    server-side halves and the source markers.
    """

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def setUp(self):
        self._reset()

    def tearDown(self):
        self._reset()

    def _app_js(self):
        with open(os.path.join(TREE, "public", "app.js"),
                  encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        with open(os.path.join(TREE, "public", "i18n.js"),
                  encoding="utf-8") as f:
            src = f.read()
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_close_day_keys_present(self):
        fa, en = self._i18n_keys()
        for k in ("closeDayBtn", "closeDayTitle", "closeDayUnfinished",
                  "cdToTomorrow", "cdToFirstGap", "cdHide", "cdNoTomorrow",
                  "cdNoGap", "cdConfirm", "cdAllDone", "detailsBtn",
                  "detailsHide", "exNoBook", "exReadWeightsEqual",
                  "exReadWeighted", "bulkChapterTitle", "bulkChapterHint"):
            self.assertIn(k, fa)
            self.assertIn(k, en)

    def test_days_done_in_schema_and_defaults(self):
        self.assertIn("daysDone", common.STATE_KEY_TYPES)
        self.assertIn("daysDone", common.DEFAULT_STATE)
        self.assertEqual(common.DEFAULT_STATE["daysDone"], {})

    def test_close_day_record_round_trip(self):
        # P2-1: the close-day record (flag + hidden choices) survives
        # the state merge and a save/load cycle.
        data = common.merge_state({
            "daysDone": {"2026-11-26": True},
            "backlogHidden": {"custom-cb1": True},
        })
        server.save_state(data)
        loaded = server.load_state()
        self.assertTrue(loaded["daysDone"]["2026-11-26"])
        self.assertTrue(loaded["backlogHidden"]["custom-cb1"])

    def test_no_manual_day_tick(self):
        # P2-1: the lying tick is gone — no setter anywhere, and the
        # day tick renders as display-only text.
        src = self._app_js()
        self.assertNotIn("function setDayDone", src)
        self.assertNotIn("setDayDone(", src)
        self.assertIn('const wrap = document.createElement("span");',
                      src)
        self.assertIn("function applyCloseDay(date) {", src)
        self.assertIn("function openCloseDay(date) {", src)
        self.assertIn("function gapTomorrow(box) {", src)
        self.assertIn("function gapForDay(box, d) {", src)

    def test_collapsible_state_memory_markers(self):
        # P2-2: per-container open state kept in memory (COLL_OPEN)
        # and restored after a render.
        src = self._app_js()
        self.assertIn("const COLL_OPEN = {};", src)
        self.assertIn(
            "function attachCollapsible(container, itemSelector, "
            "collapsed, key) {", src)
        self.assertIn('const k = key || (container.id ? "id:" '
                      '+ container.id : null);', src)
        self.assertIn("apply(k ? !!COLL_OPEN[k] : false);", src)

    def test_two_mode_card_markers(self):
        # P2-3: compact row + details row + the toggle state.
        src = self._app_js()
        self.assertIn("const BOX_DETAILS_OPEN = new Set();", src)
        self.assertIn('class="part-compact"', src)
        self.assertIn('class="timer-row part-details', src)
        self.assertIn('class="btn details-btn"', src)
        self.assertIn("function saveBoxTests(b, completed, correct, "
                      "total) {", src)
        self.assertIn('class="btn t-save"', src)

    def test_weighted_readiness_markers(self):
        # P2-4: weighted by budget question count; unlinked topics
        # are explicit zeros; equal weights while every count is null.
        # v1.11.42 (UI-audit batch 2, item 12): with NO question count
        # entered at all, pct was null (the UI showed «—») — a 0% would
        # read as "0% ready" when the denominator does not exist yet.
        # v1.11.95 (Audit UI 1204, gap 3) SUPERSEDES the 1.11.42 rule:
        # the equal-weight share (done / counted) is the honest number
        # — pct is null ONLY for a budget-less exam (no topics at all,
        # zb-1), where there is genuinely nothing to judge.
        src = self._app_js()
        self.assertIn("let doneW = 0, totalW = 0, nolink = 0;", src)
        self.assertIn("pct: anyWeight ? Math.round(doneW / totalW * 100) : Math.round(done / counted * 100),", src)
        self.assertIn("weighted: anyWeight, unweighted: !anyWeight, "
                      "nolink, nolinkSubjects", src)
        self.assertIn("function examNoBookText(r) {", src)
        self.assertIn('class="budget-readiness"', src)
        with open(os.path.join(TREE, "public", "exams.json"),
                  encoding="utf-8") as f:
            exams = json.load(f)
        total = with_q = 0
        for e in exams.get("exams", []):
            for s in e.get("budget", []):
                for ch in s.get("chapters", []):
                    for tp in ch.get("topics", []):
                        total += 1
                        if isinstance(tp.get("questions"), (int, float)):
                            with_q += 1
        self.assertEqual(total, 180)
        self.assertEqual(with_q, 0)

    def test_bulk_entry_markers(self):
        # P2-5: chapter bulk + exact-sum splits + title inference
        # (explicit number only; «پارت X از N» never infers N).
        # v1.11.70 (L22): distributeCapped was dead (no call site)
        # and is gone; distributeExact is the only split left.
        src = self._app_js()
        self.assertIn("function distributeExact(n, weights) {", src)
        self.assertNotIn("function distributeCapped(", src)
        self.assertIn('bulk.className = "bulk-chapter";', src)
        self.assertIn("function inferTestsTotalFromTitle(title) {", src)
        self.assertIn("/پارت\\s*[۰-۹0-9]+\\s*از\\s*[۰-۹0-9]+\\s*تست/"
                      ".test(t)", src)
        self.assertIn("(b.tests_total || inferTestsTotalFromTitle("
                      "b.title))", src)
        self.assertIn("(cb.tests_total || inferTestsTotalFromTitle("
                      "cb.title))", src)

    def test_bulk_test_totals_land_in_state(self):
        # P2-5a: sequential tests_total writes (the one-save-button
        # path, box by box) land in state.tests_total.
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
            {"id": "b901", "title": "فیزیک: جلسه", "date": "2026-11-24",
             "start": "15:00", "end": "16:30", "subject": "فیزیک"},
        ], "uid_map": {}, "tombstone_uids": [], "tombstone_box_ids": [],
            "meta": {}}
        server.save_programme(prog)
        for bid, total in (("b900", 40), ("b901", 30)):
            st, res = server.box_api_update({"id": bid,
                                             "tests_total": total})
            self.assertEqual(st, 200)
            self.assertEqual(res["box"]["tests_total"], total)
        st = server.load_state()
        self.assertEqual(st["tests_total"]["b900"], 40)
        self.assertEqual(st["tests_total"]["b901"], 30)


class TestProductBatch4(unittest.TestCase):
    """v1.11.33 — product review batch 4, P2-6..P2-10.

    P2-6 speed metric (real stored data only: tests + real minutes).
    P2-7 rules card on the dashboard (warnings + day jumps, never
    programme changes). P2-8 Overview tab removed («هفته پیش‌رو» and
    the print button moved to the dashboard). P2-9 global search.
    P2-10 collapsible Analytics sections + sticky index. The live
    behaviour is proven in verify1133.js (jsdom) and
    verify1133_driver.py (live HTTP); these tests pin the server-side
    halves and the source markers.
    """

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def setUp(self):
        self._reset()

    def tearDown(self):
        self._reset()

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    NEW_KEYS = ("spTestsPerHour", "spMinPerTest", "spTitle", "fcSpeedNow",
                "fcSpeedNeed", "fcEnterDuration", "exExamDuration",
                "rlTitle", "rlNoGeneral", "rlGeom", "rlGeomTarget",
                "rlViolations", "rlGoToDay", "rlAllOk", "rlNoViolations",
                "dashPrintBtn", "gsPh", "gsNoResults",  # rlExamDay deleted in v1.11.45 (U-08)
                "gsBox", "gsExam", "gsTopic", "anIndexTitle")

    def test_i18n_keys_present_and_parity(self):
        fa, en = self._i18n_keys()
        for k in self.NEW_KEYS:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        # Parity must hold at the new count — no key in one language only.
        self.assertEqual(fa, en)

    def test_overview_tab_removed_dashboard_has_new_nodes(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertNotIn('id="tab-overview"', html)
        self.assertNotIn('data-tab="overview"', html)
        # v1.11.41 (UI-audit batch 1): the 7-day list is gone — the
        # dashboard summary is the KPI row + today line + next 3 days.
        for node in ('id="dashRules"', 'id="dashKpis"',
                     'id="dashTodayLine"', 'id="dashNext3"',
                     'id="dashPrintBtn"', 'id="globalSearch"',
                     'id="anIndex"', 'id="xfDuration"'):
            self.assertIn(node, html)

    def test_app_js_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        for marker in ("function speedOf(", "function speedText(",
                       "function renderRulesCard(",
                       "function programmeRuleViolations(",
                       "function globalSearchResults(",
                       "function globalSearchJump(",
                       "function wireGlobalSearch(", "durationMin"):
            self.assertIn(marker, src)
        # v1.11.70 (L22): renderNext7Into/next7Html were dead (the
        # Dashboard shows tomorrow only since 1.11.63) and are gone.
        self.assertNotIn("function renderNext7Into(", src)
        self.assertNotIn("function next7Html(", src)
        self.assertNotIn("function renderOverview(", src)
        self.assertNotIn("function renderDashExams(", src)
        tabs = re.search(r"const TABS = \[(.*?)\];", src).group(1)
        self.assertNotIn('"overview"', tabs)

    def test_analytics_js_markers(self):
        src = self._read(os.path.join("public", "analytics.js"))
        for marker in ("function anWireSections(",
                       "function anSpeedCardHtml(",
                       'details.an-sec', 'an-sec-sum'):
            self.assertIn(marker, src)

    def test_programme_issues_flags_over2(self):
        # Server-side twin of the rules list: 3 boxes of one subject on
        # one day is a violation; 2 is not.
        prog = {"boxes": [
            {"id": "b910", "title": "فیزیک ۱", "date": "2026-11-24",
             "start": "09:00", "end": "10:30", "subject": "فیزیک"},
            {"id": "b911", "title": "فیزیک ۲", "date": "2026-11-24",
             "start": "11:00", "end": "12:30", "subject": "فیزیک"},
            {"id": "b912", "title": "فیزیک ۳", "date": "2026-11-24",
             "start": "13:00", "end": "14:30", "subject": "فیزیک"},
        ], "uid_map": {}, "tombstone_uids": [], "tombstone_box_ids": [],
            "meta": {}}
        server.save_programme(prog)
        st = server.load_state()
        issues = server.programme_issues(prog, st, "2026-11-24")
        kinds = [i["kind"] for i in issues]
        self.assertIn("over2", kinds)
        over2 = [i for i in issues if i["kind"] == "over2"][0]
        self.assertEqual(over2["subject"], "فیزیک")
        self.assertEqual(over2["count"], 3)
        del prog["boxes"][2]
        server.save_programme(prog)
        issues = server.programme_issues(prog, st, "2026-11-24")
        self.assertNotIn("over2", [i["kind"] for i in issues])

    def test_speed_inputs_round_trip(self):
        # The two inputs of the speed metric — solved tests and real
        # timer minutes (state.actualMinutes, the per-box total seconds
        # timerTotalSeconds() reads) — survive a state save/load
        # unchanged.
        st = server.load_state()
        st["tests"] = {"b920": {"completed": 24, "correct": 18}}
        st["actualMinutes"] = {"b920": 3600}
        st["timerSessions"] = [{"boxId": "b920", "seconds": 3600,
                                "start": "2026-11-24T10:00:00"}]
        server.save_state(st)
        st2 = server.load_state()
        self.assertEqual(st2["tests"]["b920"]["completed"], 24)
        self.assertEqual(st2["actualMinutes"]["b920"], 3600)
        self.assertEqual(st2["timerSessions"][0]["seconds"], 3600)


class TestTestbookDrillDown(unittest.TestCase):
    """v1.11.34 — testbook 3-level drill-down + bulk row total-only.

    User spec (25 Nov): L1 book shows only its chapters (summary per
    chapter), L2 chapter shows only its sections, L3 section shows the
    full existing section detail. Breadcrumb «کتاب تست > book > chapter
    > section», every part clickable, plus a Back button one level up.
    Display/navigation only — no data logic change. The per-chapter
    bulk row («ورود انبوه فصل») keeps ONLY the total field: solved,
    correct and the derived wrong are removed; apply distributes just
    the total (exact-sum proportional split); per-section solved/
    correct/wrong stay editable only in the section detail. The live
    behaviour is proven in verify1134.js (jsdom) and
    verify1134_driver.py (live HTTP); these tests pin the seed, the
    source markers and the server-side round-trip.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_version_is_1_11_63(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.63" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.63.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        import json
        with open(os.path.join(TREE, "version.json"), encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.63"))


    def test_i18n_new_keys_and_parity(self):
        # v1.11.70 (M3): "navGroupSystem" used to be in the key list
        # below, but Batch 7 (1.11.66) renamed the sidebar groups and
        # removed it — its absence is now pinned by
        # TestBatch7_1166.test_i18n_parity_1439_new_keys.
        fa, en = self._i18n_keys()
        for k in ("errNbPromptTitle", "errNbPromptCount", "errNbPromptAdd",
                  "errNbReviewBoxBtn", "errNbReviewBoxDone",
                  "errNbReviewBoxExists", "errNbReviewBoxNoGap",
                  "anInsightErrNb", "exPlanTitle", "exPlanWeakChapters",
                  "exPlanSuggested", "exPlanSuggestions", "exPlanApplyAll",
                  "exPlanNoWeak", "gmWeekTitle", "gmWeekEmpty", "gmWeekNoKey",
                  "gmWeekGoSettings", "gmWeekFull", "gmWeekGoGemini",
                  "anInsightGemini", "focusTitle", "focusNext", "focusDone",
                  "focusExit", "focusNoBox", "renderFailed"):
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertEqual(fa, en)

    def test_seed_structure_unchanged(self):
        import json
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            tb = json.load(f)
        by_id = {b["id"]: b for b in tb["books"]}
        self.assertEqual(set(by_id), {"calc", "chem", "phys", "disc", "geom"})
        self.assertEqual(len(by_id["calc"]["chapters"]), 12)
        self.assertEqual(len(by_id["calc"]["chapters"][0]["topics"]), 14)
        self.assertEqual(len(by_id["chem"]["chapters"]), 10)
        self.assertEqual(len(by_id["phys"]["chapters"]), 6)
        self.assertEqual(len(by_id["disc"]["chapters"]), 9)  # v1.11.51: + «تکالیف انصاری»
        self.assertEqual(len(by_id["geom"]["chapters"]), 11)
        self.assertEqual(sum(len(c["topics"])
                             for c in by_id["geom"]["chapters"]), 104)
        self.assertEqual(tb.get("legacy"), {})

    def test_app_js_drill_down_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        for marker in (
                "let bookNav = { bookId: null, chapterId: null, topicId: null };",
                "function chapterStats(topics) {",
                "function renderBookCrumb(book, ch, tp) {",
                "function chapterCard(book, ch, topics) {",
                "function bookSectionRow(tp) {",
                "function renderBookChapters(book) {",
                "function renderBookChapter(book, ch) {",
                "function renderBookSection(book, ch, tp) {",
                "function renderBookView(bookId) {",
                "function jumpToTopic(topicId) {",
                'attachCollapsible(topicsWrap, ".book-topic", 6, "book:" + book.id + ":ch:" + ch.id);'):
            self.assertIn(marker, src)
        # No flat chapter <details> rendering left in renderBookView.
        self.assertNotIn('det.className = "topic";', src)
        # Bulk row is total-only.
        self.assertIn('class="bc-total"', src)
        self.assertNotIn("bc-solved", src)
        self.assertNotIn("bc-correct", src)
        self.assertIn("const totals = distributeExact(total, ch.topics.map(tp => tp.tests_total || 0));", src)
        # L3 still reuses the full section detail incl. per-section
        # correct/wrong.
        self.assertIn("function bookTopicRow(tp) {", src)
        self.assertIn('class="bt-manual-c"', src)
        self.assertIn('class="bt-manual-w"', src)

    def test_html_css_chrome(self):
        html = self._read(os.path.join("public", "index.html"))
        for node in ('id="bookCrumb"', 'id="bookBack"', 'id="bookChapters"',
                     'id="bookTitle"', 'id="bookStats"'):
            self.assertIn(node, html)
        css = self._read(os.path.join("public", "styles.css"))
        for cls in (".breadcrumb {", ".book-chapter-card {",
                    ".book-section-row {"):
            self.assertIn(cls, css)

    def test_testbook_round_trip_with_bulk_total(self):
        # The bulk-total write path: totals distributed across a
        # chapter round-trip through the server, and the per-section
        # manual solved/correct survive that write untouched.
        import json
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            tb = json.load(f)
        calc = next(b for b in tb["books"] if b["id"] == "calc")
        ch1 = calc["chapters"][0]
        ch1["topics"][0]["tests_total"] = 58
        ch1["topics"][1]["tests_total"] = 82
        for tp in ch1["topics"][2:]:
            tp["tests_total"] = 0
        ch1["topics"][0]["manual_solved"] = 3
        ch1["topics"][0]["manual_correct"] = 2
        server.save_testbook(tb)
        tb2 = server.load_testbook()
        self.assertTrue(server.valid_testbook(tb2))
        ch1b = next(b for b in tb2["books"] if b["id"] == "calc")["chapters"][0]
        self.assertEqual(sum(tp.get("tests_total") or 0 for tp in ch1b["topics"]), 140)
        self.assertEqual(ch1b["topics"][0]["manual_solved"], 3)
        self.assertEqual(ch1b["topics"][0]["manual_correct"], 2)


class TestProductBatch5(unittest.TestCase):
    """v1.11.35 — product batch 5 (P2-11–P2-13 + P3-1–P3-2)."""

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def test_error_notebook_bridge_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        for marker in (
                "function errNbAddMany(subject, source, count, type) {",
                "const ERRNB_PROMPT = {};",
                "function errNbPromptCount(b) {",
                "function wireErrNbPrompt(slot, b) {",
                "async function createErrNbReviewBox(due) {",
                "ERRNB_PROMPT[b.id] = { subject: b.subject, source: b.title || \"\", wrongAt: oldWrong };",
                "BOX_DETAILS_OPEN.add(b.id);",
                'rbBtn.textContent = t("errNbReviewBoxBtn");'):
            self.assertIn(marker, src)
        # The bridge never switches the notebook on: no write to
        # state.errorNotebook anywhere in the new code path.
        self.assertNotIn("state.errorNotebook[s] = true", src.replace(
            "if (cb.checked) state.errorNotebook[s] = true; else delete state.errorNotebook[s];", ""))

    def test_exam_plan_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        for marker in (
                "function bookIdForSubject(subject) {",
                "function weakChaptersForSubject(subject, limit) {",
                "function examCompensationPlan(ex) {",
                "function examPlanHtml(ex) {",
                "async function applyExamPlan(plan) {",
                "'<div class=\"exam-plan-wrap\">' + examPlanHtml(ex) + '</div>' +",
                'card.querySelector(".ex-plan-apply")'):
            self.assertIn(marker, src)

    def test_gemini_week_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        for marker in (
                "async function renderGeminiCard() {",
                "const latest = (state.geminiHistory || [])[0] || null;",
                "renderGeminiCard();"):
            self.assertIn(marker, src)
        # The dashboard card never fabricates an analysis: it only
        # renders the saved history entry, and the empty state is honest.
        self.assertIn('t("gmWeekEmpty")', src)
        self.assertIn('t("gmWeekNoKey")', src)
        # Analytics insights point to the saved analysis + error types.
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn('t("anInsightGemini")', an)
        self.assertIn('t("anInsightErrNb")', an)
        self.assertIn("errNbEnabled(e.subject)", an)

    def test_focus_mode_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        for marker in (
                "let focusBoxId = null;",
                "function openFocus() {",
                "function closeFocus() {",
                "function focusNext() {",
                "function renderFocus() {",
                'document.getElementById("focusOverlay")',
                'if (e.key === "Escape")'):
            self.assertIn(marker, src)
        html = self._read(os.path.join("public", "index.html"))
        for node in ('id="focusOverlay"', 'id="focusInner"',
                     'id="dashFocusBtn"'):
            self.assertIn(node, html)

    def test_grouped_nav_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("function renderNavBadges() {", src)
        self.assertIn("renderNavBadges();", src)
        self.assertIn('document.getElementById("navRemainingBadge")', src)
        self.assertIn('document.getElementById("navExamsBadge")', src)
        # v1.11.66 (Batch 7, Group 13 item 2): the third badge.
        self.assertIn('document.getElementById("navAsgBadge")', src)
        html = self._read(os.path.join("public", "index.html"))
        # v1.11.95 (Audit UI 1204, gap 16): Stitch has no nav group
        # labels — the three .nav-label divs are gone (the tab order
        # below is unchanged). The old merged-group keys are gone too.
        for grp in ("navGroupDaily", "navGroupContent",
                    "navGroupAnalysisSystem", "navAnalysis",
                    "navGroupSystem"):
            self.assertNotIn('data-i18n="%s"' % grp, html)
        # Tabs in the spec order (v1.11.57 IA: 12 -> 10 — gemini
        # lives inside Analytics, backup inside Settings): dashboard,
        # program, remaining, assignments, testbook, exams, analytics,
        # calendar, settings. ("today" leads the nav but is not in
        # this list, as before.) v1.11.66 (Batch 7, Group 13 item 1):
        # assignments moved after remaining.
        tabs = ['data-tab="dashboard"', 'data-tab="program"',
                'data-tab="remaining"', 'data-tab="assignments"',
                'data-tab="testbook"', 'data-tab="exams"',
                'data-tab="analytics"', 'data-tab="calendar"',
                'data-tab="settings"']
        pos = [html.index(t) for t in tabs]
        self.assertTrue(all(p >= 0 for p in pos))
        self.assertEqual(pos, sorted(pos))
        self.assertIn('id="navRemainingBadge"', html)
        self.assertIn('id="navExamsBadge"', html)
        self.assertIn('id="navAsgBadge"', html)
        # The model test lab is a collapsed <details> at the end of
        # the Gemini section inside the Analytics tab (v1.11.57 IA),
        # and the key input exists exactly once (the key is managed
        # in Settings only).
        self.assertIn('<details class="gemini-box gm-lab" id="gmLabBox">', html)
        self.assertEqual(html.count('id="geminiKeyInput"'), 1)
        self.assertIn('id="dashGemini"', html)
        css = self._read(os.path.join("public", "styles.css"))
        for cls in (".nav-badge {", ".focus-overlay {", ".gemini-card",
                    ".exam-plan {", ".errnb-prompt {"):
            self.assertIn(cls, css)


class TestTodayTab(unittest.TestCase):
    """v1.11.36 — new «امروز» (Today) tab; Dashboard becomes a clean
    overview. View-only move: same renderers, same element ids, no
    state-shape change."""

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        with open(os.path.join(TREE, "public", "i18n.js"),
                  encoding="utf-8") as f:
            src = f.read()
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_i18n_new_keys_and_parity(self):
        fa, en = self._i18n_keys()
        for k in ("tabToday", "dashTodayLink"):  # dashTomorrowLink deleted in v1.11.45 (U-08, dead key)
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertEqual(fa, en)

    def test_today_tab_first_in_daily_group(self):
        html = self._read(os.path.join("public", "index.html"))
        # v1.11.94 (Stitch D4): داشبورد is the first tab of the روزانه
        # group (before «امروز»); the other daily tabs keep their order.
        # v1.11.66 (Batch 7, Group 13): assignments moved out of the
        # daily group into محتوا, after remaining.
        pos = [html.index(t) for t in ('data-tab="dashboard"',
                                       'data-tab="today"',
                                       'data-tab="program"',
                                       'data-tab="remaining"')]
        self.assertTrue(all(p >= 0 for p in pos))
        self.assertEqual(pos, sorted(pos))
        self.assertLess(html.index('data-tab="remaining"'),
                        html.index('data-tab="assignments"'))
        self.assertIn('<section id="tab-today" hidden>', html)

    def test_moved_ids_live_in_today_section_not_dashboard(self):
        html = self._read(os.path.join("public", "index.html"))
        dash = html[html.index('<section id="tab-dashboard">'):
                    html.index('<section id="tab-today"')]
        today = html[html.index('<section id="tab-today"'):
                     html.index('<section id="tab-program"')]
        moved = ('id="dashNowNext"', 'id="dashHeroProgress"',
                 'id="daySummaryCards"', 'id="todayBoxes"',
                 'id="dashFocusBtn"', 'id="dashDateLine"',
                 'id="dashTodayTests"', 'id="dashTodayActual"',
                 'id="dashTodayUseful"', 'id="dashStudyDayNote"')
        for node in moved:
            self.assertIn(node, today)
            self.assertNotIn(node, dash)
        # v1.11.41 (UI-audit batch 1): the dashboard's small links
        # + overall-backlog button are gone — the summary is the KPI
        # row + today line + next 3 days, and none of it is today detail.
        for node in ('id="dashKpis"', 'id="dashTodayLine"',
                     'id="dashNext3"'):
            self.assertIn(node, dash)
            self.assertNotIn(node, today)
        for node in ('id="dashTodayLink"', 'id="dashTomorrowLink"',
                     'id="dashOverdueBtn"'):
            self.assertNotIn(node, dash)
            self.assertNotIn(node, today)
        # Overview content stays on the dashboard.
        # v1.11.63 (Batch 4, dashboard declutter): «دسترسی سریع» is
        # gone (the sidebar does the job); «شروع روز» is the new
        # first-thing card.
        for node in ('id="dashConnHealth"', 'id="dashRules"',
                     'id="dashGemini"', 'id="dashExams"',
                     'id="dashNext3"', 'id="dashStartDay"',
                     'id="dashPrintBtn"'):
            self.assertIn(node, dash)
        self.assertNotIn('id="dashQuickNav"', dash)
        self.assertNotIn('id="dashWeekVs"', dash)
        self.assertNotIn('id="dashPersonalBest"', dash)

    def test_routing_includes_today_default_still_dashboard(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn('const TABS = ["dashboard", "today", "program"',
                      src)
        self.assertIn('"dashboard", "today", "program", "classes", "assignments"',
                      src)
        self.assertIn("function renderToday() {", src)
        # v1.11.65 (Batch 6, L-PERF4): renderAll renders only the active
        # tab now — the old ungated line is gone; the dashboard and
        # today renders are gated on currentTab instead.
        self.assertIn('if (currentTab === "dashboard") renderDashboard();',
                      src)
        self.assertIn('if (currentTab === "today") renderToday();', src)
        # Default landing unchanged.
        self.assertIn('let currentTab = "dashboard";', src)
        self.assertIn('if (!raw) return { tab: "dashboard" };', src)

    def test_day_summary_is_today_only(self):
        src = self._read(os.path.join("public", "app.js"))
        body = src[src.index("function renderDaySummary() {"):
                   src.index("function renderDaySummary() {") + 600]
        self.assertIn('daySumCardHtml(TODAY, "sumToday", false, true)',
                      body)
        self.assertNotIn("sumTomorrow", body)
        self.assertNotIn("day-sum-cal", body)

    def test_no_new_state_keys(self):
        # The tab is a view: renderToday introduces no persisted key.
        src = self._read(os.path.join("public", "app.js"))
        for key in ("todayTab", "todayState", "dashToday"):
            self.assertNotIn('state.' + key, src)


class TestProductBatch6(unittest.TestCase):
    """v1.11.37 — product batch 6 (P3-3 to P3-7): hero/day-summary
    merge, calendar pill in the title row, single box-connection row
    + solved-count source label, adaptive SR (grades + ease + budget
    topics), prerequisite chain (view → homework → test → review).
    The live behaviour is proven in verify1137.js (jsdom) and
    verify1137_driver.py (live HTTP); these tests pin the source
    markers and the i18n count."""

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_i18n_new_keys_and_parity(self):
        fa, en = self._i18n_keys()
        for k in ("bkLinkBudget", "bkLinkBook", "bkLinkNone",
                  "bkSrcBoxes", "bkSrcManual", "issPrereq",
                  "srGradeRemembered", "srGradeHard", "srGradeForgot",
                  "srEase", "srMarkReview", "prereqReady",
                  "prereqNotReady"):
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertEqual(fa, en)

    def test_p3_3_day_summary_keeps_buckets_and_pvu_only(self):
        src = self._read(os.path.join("public", "app.js"))
        body = src[src.index("function daySumCardHtml("):
                   src.index("function renderDaySummary() {")]
        # The TODAY (withProgress) card no longer builds the duplicated
        # progress rows — they live only in the hero now.
        self.assertNotIn('row("sumProgress"', body)
        self.assertNotIn('row("sumRemaining"', body)
        self.assertNotIn('row("sumBoxesDoneLabel"', body)
        # Buckets stay; the total goes (v1.11.79, UI audit L06): the
        # day total now lives only in the hero's remaining number.
        self.assertNotIn('row("sumTotal"', body)
        self.assertIn('row("sumClass"', body)
        self.assertIn('row("sumGeneral"', body)
        self.assertIn('row("sumTest"', body)
        self.assertIn('row("sumStudy"', body)
        # v1.11.63 (Batch 4, dashboard declutter): the Pvu triple bar
        # is gone — the hero keeps the live day numbers and the card
        # is per-subject details now (planned, done/total, tests).
        self.assertNotIn('class="day-pvu"', body)
        self.assertNotIn('pvuRow(', body)
        self.assertIn('day-subj-rows', body)
        self.assertIn('t("daySubjTitle")', body)
        self.assertIn('t("boxTestsSummary"', body)

    def test_p3_4_calendar_pill_in_title_row(self):
        src = self._read(os.path.join("public", "app.js"))
        css = self._read(os.path.join("public", "styles.css"))
        # All three .part builders render the status inside .part-top.
        self.assertEqual(src.count("connStatusBoxHtml(b) + calAddToCalBtnHtml(b)"), 3)
        self.assertNotIn(".part > .conn-corner", css)
        self.assertNotIn(".part > .cal-add-btn", css)
        self.assertNotIn("padding-top: 58px", css)
        self.assertIn(".part-top .conn-corner", css)
        self.assertIn(".part-top .cal-add-btn", css)
        # v1.11.52 (U7): the density one-liner was folded into the
        # multi-line base .part rule — same padding (U6 tokenized the
        # 12px/8px to var(--s3)/var(--s2)), one definition.
        self.assertIn("  padding: 10px var(--s3) var(--s2);", css)

    def test_p3_5_single_connection_row_and_source_label(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("function boxConnRowHtml(b) {", src)
        self.assertIn("function bookLinksInnerHtml(links) {", src)
        self.assertIn('t("bkLinkBudget")', src)
        self.assertIn('t("bkLinkBook")', src)
        self.assertIn("data-action='edit-topic'", src)
        # The floating topic title is gone from the part-card time row.
        self.assertNotIn("(linkInfo ? ' · ' + esc(topicTitle(linkInfo.topic)) : \"\")", src)
        # The solved count shows its source in the test book.
        self.assertIn('t("bkSrcManual")', src)
        self.assertIn('t("bkSrcBoxes")', src)

    def test_p3_6_adaptive_sr_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("function srApplyGrade(cur, grade, acc) {", src)
        self.assertIn("function markChapterReviewed(chapterId, grade) {", src)
        self.assertIn("function chapterAccuracy(chapter) {", src)
        self.assertIn("SR_UNREVIEWED_DUE_DAYS = 7", src)
        self.assertIn("function markBudgetTopicReviewed(subject, name, grade) {", src)
        self.assertIn('return "budget:" + (subject || "") + "|" + (name || "");', src)
        self.assertIn("function budgetSrDue() {", src)
        self.assertIn("function budgetSrControlHtml(subject, name) {", src)
        self.assertIn("SR_EASE_MIN = 1.3", src)
        self.assertIn("SR_EASE_MAX = 3.0", src)

    def test_p3_7_prerequisite_chain_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("function isViewingBox(b) {", src)
        self.assertIn("function boxChapterId(b) {", src)
        self.assertIn("function viewedChapters() {", src)
        self.assertIn("function testBoxReady(b) {", src)
        self.assertIn('class="prereq-pill', src)
        self.assertIn("testBoxReady(b) !== false", src)
        self.assertIn('kind: "prereq"', src)
        self.assertIn('t("issPrereq"', src)


class TestProductBatch7(unittest.TestCase):
    """v1.11.38 — product review batch 7, P3-8–P3-12."""

    def setUp(self):
        server.save_state(dict(common.DEFAULT_STATE))

    def tearDown(self):
        server.save_state(dict(common.DEFAULT_STATE))

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    NEW_KEYS = ("simTitle", "simPickExam", "simDuration", "simMin",
                "simStart", "simTimeLeft", "simFinishSave", "simExitNoSave",
                "simExitConfirm", "simSaved", "simOverwriteConfirm",
                "simTimeout", "simNoBudget", "simPerSubject", "simRawScore",
                "simBudgetMin", "simSimulated", "simNoExam", "simNegMark",
                "goalTitle", "goalSet", "goalKindUseful", "goalKindBoxes",
                "goalSave", "goalMet", "goalDoneOf", "goalStreak",
                "goalStreakNone", "goalUnset")

    def test_i18n_sim_goal_keys_and_parity(self):
        fa, en = self._i18n_keys()
        for k in self.NEW_KEYS:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertEqual(fa, en)

    def test_p3_8_sim_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        for fn in ("function simExamList(", "function simSubjects(",
                   "function simTotalQuestions(", "function simDurationMin(",
                   "function simSubjectBudgetMin(", "function simRawScore(",
                   "function openSimSetup(", "function startSim(",
                   "function simTick(", "function renderSim(",
                   "function stopSimSilent(", "function exitSim(",
                   "function finishSim("):
            self.assertIn(fn, app)
        # The saved result is marked simulated and a real result is only
        # overwritten after a confirm; the tab guard lives in applyRoute.
        self.assertIn("simulated: true", app)
        self.assertIn('t("simOverwriteConfirm")', app)
        self.assertIn("if (sim && sim.timerId && r.tab", app)
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="simOverlay"', html)

    def test_p3_9_goal_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        for fn in ("function dailyGoalOf(", "function goalTargetOf(",
                   "function doneBoxesOn(", "function usefulSecsOn(",
                   "function todayGoalProgress(", "function goalMetOn(",
                   "function goalStreak(", "function renderDailyGoal("):
            self.assertIn(fn, app)
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="dailyGoalCard"', html)
        # Default goal: 8 useful hours; the goal only counts and displays.
        self.assertEqual(common.DEFAULT_STATE.get("dailyGoal"),
                         {"kind": "useful", "minutes": 480})
        self.assertIs(common.STATE_KEY_TYPES.get("dailyGoal"), dict)

    def test_p3_10_router_tables(self):
        self.assertEqual(len(server.GET_ROUTES), 44)   # 22 routes x2 (v1.11.64: +/api/telegram-status)
        self.assertEqual(len(server.POST_ROUTES), 78)  # 39 routes x2 (1.11.100, 9 Dec 2026: +/api/calendar/cleanup-preview + /api/calendar/cleanup-delete)
        self.assertIs(server.GET_ROUTES["/api/state"],
                      server.Handler._get_api_state)
        self.assertIs(server.POST_ROUTES["/api/calendar/push"],
                      server.Handler._post_api_calendar_push)
        # do_GET/do_POST are dispatch-only now — no route literal inside.
        src = self._read("server.py")
        get_src = src[src.index("    def do_GET(self):"):
                      src.index("    def _get_api_health(self):")]
        self.assertIn("GET_ROUTES.get(path)", get_src)
        self.assertNotIn('"/api/state"', get_src)
        post_src = src[src.index("    def do_POST(self):"):
                       src.index("    def _post_api_state(self):")]
        self.assertIn("POST_ROUTES.get(path)", post_src)
        self.assertNotIn('"/api/state"', post_src)

    def test_p3_11_read_migrate_split(self):
        from srv import repository
        # A current state file: read_state never writes, migrate_state
        # does not rewrite it either.
        server.save_state(dict(common.DEFAULT_STATE))
        before = os.stat(server.STATE_FILE).st_mtime_ns
        data, status = repository.read_state()
        self.assertEqual(status, "ok")
        self.assertEqual(os.stat(server.STATE_FILE).st_mtime_ns, before)
        merged = repository.migrate_state(data)
        self.assertEqual(merged.get("version"),
                         common.STATE_SCHEMA_VERSION)
        self.assertEqual(os.stat(server.STATE_FILE).st_mtime_ns, before)
        # A stale version IS rewritten once, to the current schema.
        stale = dict(common.DEFAULT_STATE)
        stale["version"] = 0
        server.atomic_write_json(server.STATE_FILE, stale)
        merged = repository.migrate_state(stale)
        self.assertEqual(merged.get("version"),
                         common.STATE_SCHEMA_VERSION)
        with open(server.STATE_FILE, encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk.get("version"),
                         common.STATE_SCHEMA_VERSION)

    def test_p3_12_subjects_table_and_date_module(self):
        i18n = self._read(os.path.join("public", "i18n.js"))
        self.assertIn("// SUBJECTS_TABLE_BEGIN", i18n)
        self.assertIn("// SUBJECTS_TABLE_END", i18n)
        self.assertIn("function jalaliLabel(dateStr) {", i18n)
        self.assertIn("function subjMeta(name) {", i18n)
        self.assertIn("function subjType(name) {", i18n)
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("return jalaliLabel(dateStr);", app)
        from srv.repository import load_subjects
        from srv.google_sync import derive_subject_topic
        rows = load_subjects()
        self.assertEqual(len(rows), 16)
        self.assertEqual(sum(1 for r in rows if r.get("core")), 9)
        names = [r["fa"] for r in rows]
        for s in ("حسابان", "شیمی", "فیزیک", "هندسه", "گسسته",
                  "ادبیات", "فارسی", "عربی", "دینی", "زبان"):
            self.assertIn(s, names)
        self.assertEqual(derive_subject_topic("حسابان: جلسه ۱"),
                         ("حسابان", "جلسه ۱"))
        self.assertEqual(derive_subject_topic("کلاس شیمی — فصل ۲")[0],
                         "شیمی")
        # Standalone "فارسی" now derives the real subject (was: whole title).
        self.assertEqual(derive_subject_topic("مرور فارسی")[0], "فارسی")


class TestProductBatch8(unittest.TestCase):
    """v1.11.40 — product review batch 8 (the last approved batch):
    P3-13 sync as a real interface + Link Store, and the 5 creative
    ideas (exam-day mode, reverse planning, efficiency-drop detection,
    personal bests, Konkur coverage map)."""

    def setUp(self):
        server.save_state(dict(common.DEFAULT_STATE))

    def tearDown(self):
        # Same reset as TestDeleteRetry1127._reset: the push test saves
        # a 2-box programme, and without clearing the backups the next
        # load_programme would restore that fixture instead of the
        # shipped 318-box seed (b171 would 404 in TestQaBatch2).
        server.save_state(dict(common.DEFAULT_STATE))
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    NEW_KEYS = ("exdTitle", "exdToday", "exdPresence",
                "exdStart", "exdVenue", "exdVenuePh", "exdBring",
                "exdBringCard", "exdBringPen", "exdBringId", "exdResult",
                "exdQuestions", "revTitle", "revPick", "revTarget",
                "revUncovered", "revNone", "revPlan", "revApply",
                "revApplied", "revNoplan", "revDays", "revCoverage",
                "revNeed", "revPartial", "fatTitle",
                "fatBody", "pbTitle", "pbDay", "pbWeek", "pbChapter",
                "pbNone", "pbUseful", "covTitle", "covFull", "covPartial",
                "covNone", "covNodata", "covBooks", "covGeneral",
                "covGeometry")  # covShow/covHide deleted in v1.11.45 (U-08)

    def test_i18n_batch8_keys_and_parity(self):
        fa, en = self._i18n_keys()
        self.assertEqual(len(self.NEW_KEYS), 41)  # v1.11.45: 4 batch-8 keys deleted as dead (U-08)
        for k in self.NEW_KEYS:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertEqual(fa, en)

    def test_exam_pack_state_key(self):
        self.assertEqual(common.DEFAULT_STATE["examPack"], {})
        self.assertIs(common.STATE_KEY_TYPES["examPack"], dict)
        merged = common.merge_state(
            {"examPack": {"maz-5": {"bringCard": True, "bringPen": False}}})
        self.assertTrue(merged["examPack"]["maz-5"]["bringCard"])
        self.assertFalse(merged["examPack"]["maz-5"]["bringPen"])
        # Wrong type falls back to the default, like every other key.
        self.assertEqual(common.merge_state({"examPack": "x"})["examPack"], {})
        data = dict(common.DEFAULT_STATE)
        data["examPack"] = {"maz-5": {"bringCard": True}}
        server.save_state(data)
        self.assertEqual(server.load_state()["examPack"],
                         {"maz-5": {"bringCard": True}})

    def test_link_store_resolve_priority(self):
        from srv.google_sync import LinkStore
        store = LinkStore({"u1": "b1"}, {"b1": "ev-map"}, {"u1": "ev-ical"})
        # event_map wins over ical_map and over the convention.
        self.assertEqual(store.resolve("b1", "u1"), "ev-map")
        store2 = LinkStore({}, {}, {"u1": "ev-ical"})
        self.assertEqual(store2.resolve("b9", "u1"), "ev-ical")
        # @google.com convention: the event id is the uid minus suffix.
        store3 = LinkStore({}, {}, {})
        self.assertEqual(store3.resolve("b9", "ev-900@google.com"), "ev-900")
        self.assertIsNone(store3.resolve("b9", "ev-900-plain"))
        self.assertIsNone(store3.resolve("b9", None))
        self.assertIsNone(store3.resolve(None, None))

    def test_link_store_prefetch_once(self):
        from srv.google_sync import LinkStore
        calls = []

        def _refresh(time_min, time_max, base=None):
            calls.append((time_min, time_max))
            return {"u-new": "ev-new"}

        store = LinkStore({}, {}, {}, refresh_fn=_refresh)
        n = store.prefetch_window("2026-11-24T00:00:00+03:30",
                                  "2026-12-19T00:00:00+03:30")
        self.assertEqual(n, 1)
        self.assertEqual(store.ical_map.get("u-new"), "ev-new")
        self.assertEqual(store.resolve("bx", "u-new"), "ev-new")
        # Same window again: no second list call.
        self.assertEqual(store.prefetch_window("2026-11-24T00:00:00+03:30",
                                              "2026-12-19T00:00:00+03:30"), 0)
        self.assertEqual(len(calls), 1)
        # A different window lists again.
        store.prefetch_window("2026-12-19T00:00:00+03:30",
                              "2027-01-01T00:00:00+03:30")
        self.assertEqual(len(calls), 2)

    def test_link_store_note_created_and_drop(self):
        from srv.google_sync import LinkStore
        uid_map, emap, imap = {}, {}, {}
        store = LinkStore(uid_map, emap, imap)
        store.note_created("b1", "ev-1", "u1@google.com")
        self.assertEqual(emap, {"b1": "ev-1"})
        self.assertEqual(imap, {"u1@google.com": "ev-1"})
        self.assertEqual(uid_map, {"u1@google.com": "b1"})
        store.drop("b1", "u1@google.com")
        self.assertEqual(emap, {})
        self.assertEqual(imap, {})
        self.assertEqual(uid_map, {})

    def test_provider_interface(self):
        from srv.google_sync import (SyncProvider, GoogleSyncProvider,
                                     get_provider)
        base = SyncProvider()
        args = {"list_events": (None, None), "create_event": (None,),
                "update_event": (None, None), "delete_event": (None,),
                "read_done": (None,), "write_done": (None, None)}
        for name, a in args.items():
            with self.assertRaises(NotImplementedError):
                getattr(base, name)(*a)
        calls = []

        def _fake(method, path, body=None):
            calls.append((method, path, body))
            if method == "GET" and path.startswith("/calendars/primary/events/ev-"):
                return {"extendedProperties": {"private": {"studyflow.done": "1"}}}
            return {"id": "ev-new"}

        prov = GoogleSyncProvider(api=_fake)
        self.assertIsInstance(get_provider(), GoogleSyncProvider)
        self.assertEqual(prov.create_event({"summary": "x"})["id"], "ev-new")
        self.assertEqual(calls[-1][0], "POST")
        self.assertEqual(calls[-1][1], "/calendars/primary/events")
        prov.update_event("ev-1", {"summary": "y"})
        self.assertEqual(calls[-1][:2],
                         ("PATCH", "/calendars/primary/events/ev-1"))
        prov.delete_event("ev-1")
        self.assertEqual(calls[-1][:2],
                         ("DELETE", "/calendars/primary/events/ev-1"))
        self.assertTrue(prov.read_done("ev-1"))
        prov.write_done("ev-1", False)
        self.assertEqual(calls[-1][2]["extendedProperties"]["private"],
                         {"studyflow.done": "0"})

    def test_provider_list_events(self):
        from srv.google_sync import GoogleSyncProvider
        real_api = google_sync.google_api

        def _fake(method, path, body=None):
            return {"items": [
                {"iCalUID": "u1@google.com", "id": "ev1", "summary": "T",
                 "start": {"dateTime": "2026-11-24T12:30:00+03:30"},
                 "end": {"dateTime": "2026-11-24T14:00:00+03:30"},
                 "extendedProperties": {"private": {"studyflow.done": "0"}}}]}

        google_sync.google_api = _fake
        try:
            out = GoogleSyncProvider().list_events(
                "2026-11-24T00:00:00+03:30", "2026-11-25T00:00:00+03:30")
        finally:
            google_sync.google_api = real_api
        self.assertEqual(out["u1@google.com"]["id"], "ev1")
        self.assertFalse(out["u1@google.com"]["done"])

    def test_push_prefetches_window_once(self):
        # N+1 fix: TWO deleted boxes whose events cannot be resolved
        # must trigger exactly ONE window list call (the old per-box
        # refresh called once per box). Modelled on TestDeleteRetry1127.
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
            {"id": "b901", "title": "فیزیک: جلسه", "date": "2026-11-24",
             "start": "14:30", "end": "16:00", "subject": "فیزیک"},
        ], "uid_map": {"ev-900-plain": "b900", "ev-901-plain": "b901"},
            "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        st = dict(common.DEFAULT_STATE)
        st["deleted"] = ["b900", "b901"]
        server.save_state(st)
        server.save_push_state({
            "event_map": {}, "ical_map": {}, "created_event_ids": [],
            "last_pushed": {}, "app_edited_at": {"b900": 1000.0, "b901": 1000.0},
            "pending": ["b900", "b901"], "done_synced": {}, "last_push": None})
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"access_token": "x", "refresh_token": "y"})
        calls = []
        refresh_calls = []
        real_api = server.google_api
        real_refresh = server.refresh_event_id_map

        def _fake(method, path, body=None):
            calls.append((method, path))
            raise AssertionError(
                "unexpected google call %s %s" % (method, path))

        def _counting_refresh(time_min, time_max, base=None):
            refresh_calls.append((time_min, time_max))
            return {}
        server.google_api = _fake
        server.refresh_event_id_map = _counting_refresh
        try:
            r = server.push_to_google(manual=True)
        finally:
            server.google_api = real_api
            server.refresh_event_id_map = real_refresh
        self.assertFalse(r.get("ok"), r)
        self.assertEqual(r["summary"]["error_count"], 2, r)
        self.assertEqual(r["summary"]["removed"], 0, r)
        self.assertEqual(calls, [])
        # The whole window was read exactly once for both boxes.
        self.assertEqual(len(refresh_calls), 1, refresh_calls)
        ps = server.load_push_state()
        self.assertIn("b900", ps.get("pending") or [])
        self.assertIn("b901", ps.get("pending") or [])

    def test_batch8_frontend_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        for fn in ("function renderExamDay(", "function examDayTimes(",
                   "function todaysExam(", "function buildReversePlan(",
                   "function reverseCoverage(", "function applyReversePlan(",
                   "function renderReversePlannerInto(",
                   "function fatigueSignal(", "function renderFatigueCard(",
                   "function personalBests(", "function renderPersonalBests(",
                   "function coverageMapData(", "function renderCoverageMapInto(",
                   "function covCellClass("):
            self.assertIn(fn, app)
        html = self._read(os.path.join("public", "index.html"))
        for el in ('id="examDayCard"', 'id="dashFatigue"',
                   # v1.11.63 (Batch 4, dashboard declutter): the
                   # personal-bests card moved to Analytics.
                   'id="anPersonalBestCard"'):
            self.assertIn(el, html)
        css = self._read(os.path.join("public", "styles.css"))
        for cls in (".exam-day-card", ".fatigue-card", ".pb-title",
                    ".cov-map", ".rev-plan", ".cov-full", ".cov-partial",
                    ".cov-none", ".cov-nodata"):
            self.assertIn(cls, css)
        # No rank/taraz estimation anywhere in the new code.
        self.assertNotIn("taraz", app[app.index("function personalBests("):
                                      app.index("function renderPersonalBests(")])


class TestUIAuditBatch1(unittest.TestCase):
    """v1.11.41 — UI/UX audit batch 1 (§16 items 1–6, 8–10; item 7
    mobile skipped, app is desktop-only): modal cap + a11y, toasts,
    Jalali inputs, dashboard summary, chart merge, exams invert,
    delete confirm + Undo, past grouped by day."""

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    NEW_KEYS = ("closeBtn", "toastBoxDone", "toastSaved", "toastSyncDone",
                "toastNotSaved", "jalaliInvalid", "timeInvalid",
                "jalaliPh", "timePh", "stDeleteConfirm", "stDeleted",
                "undoBtn", "dashKpiNextExam", "dashKpiProgress",
                "dashKpiOverdue", "dashKpiWeek", "dashWeekPrev",
                "dashNext3", "dashTodaySummary", "pastFilterAll",
                "pastSearchPh", "exCatsTitle", "dashKpiToday",
                "dashKpiPastSub", "pastSubjectFilter")

    def test_i18n_batch1_keys_and_parity(self):
        fa, en = self._i18n_keys()
        self.assertEqual(len(self.NEW_KEYS), 25)
        for k in self.NEW_KEYS:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertEqual(fa, en)

    def test_modal_structure_and_cap(self):
        html = self._read(os.path.join("public", "index.html"))
        css = self._read(os.path.join("public", "styles.css"))
        # All nine modals + the Ctrl+K palette (v1.11.52, U5): role +
        # aria-modal + labelled heading. The palette's close is Esc /
        # backdrop, so closeBtn stays 9.
        # v1.11.82 (UI-audit batch 3, L26): 9 → 10 — the confirm modal.
        # v1.11.100 (9 Dec 2026): 10 → 11 — the calendar-cleanup modal.
        self.assertEqual(html.count('role="dialog"'), 11)
        self.assertEqual(html.count('aria-modal="true"'), 11)
        # v1.11.82 (UI-audit batch 3, L26): 8 → 9 — the confirm
        # modal adds its own ✕ button.
        # v1.11.100 (9 Dec 2026): 9 → 10 — the cleanup modal's ✕.
        self.assertEqual(html.count('data-i18n-aria="closeBtn"'), 10)
        # 90vh cap + internal scroll + sticky footer (item 1).
        self.assertIn("max-height: 90vh", css)
        self.assertIn(".modal-body", css)
        self.assertIn(".modal-foot", css)
        self.assertIn("overflow-y: auto", css)

    def test_toast_system(self):
        app = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="toastWrap"', html)
        self.assertIn("function showToast(", app)
        # A failed save is a distinct error state, not a silent pill.
        self.assertIn('pill.classList.add("pill-err")', app)
        self.assertIn('t("toastNotSaved")', app)
        # Ticking a box to done toasts (it used to be silent).
        self.assertIn('showToast(t("toastBoxDone"))', app)
        # Regression (loop 1141): the undo button used an undefined
        # token var(--on-accent, #fff) — the token is --accent-ink.
        css = self._read(os.path.join("public", "styles.css"))
        self.assertNotIn("var(--on-accent", css)
        self.assertIn("color: var(--accent-ink)", css)

    def test_jalali_inputs(self):
        app = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        an = self._read(os.path.join("public", "analytics.js"))
        # No Gregorian date / 12-hour time input is left anywhere.
        self.assertNotIn('type="date"', html)
        self.assertNotIn('type="time"', html)
        self.assertNotIn('type="date"', an)
        # The four places use the Jalali text inputs + the shared
        # parse/format helpers; storage stays Gregorian ISO.
        for fn in ("function enDigits(", "function jalaliInputText(",
                   "function parseJalaliInput(", "function parseTime24("):
            self.assertIn(fn, app)
        self.assertIn("jalaliInputText(b.date)", app)
        self.assertIn("parseJalaliInput(dateRaw)", app)
        self.assertIn("parseJalaliInput(dateRaw)", app)
        self.assertIn("jalaliInputText(AN.from", an)
        self.assertIn("parseJalaliInput(s)", an)

    def test_dashboard_is_a_summary(self):
        app = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="dashKpis"', html)
        self.assertIn('id="dashTodayLine"', html)
        self.assertIn('id="dashNext3"', html)
        # The 7-day detail list and the old overdue button are gone.
        self.assertNotIn('id="dashNext7"', html)
        self.assertNotIn('id="dashOverdueBtn"', html)
        self.assertNotIn("dashOverdueBtn", app)
        self.assertIn("function renderDashKpis(", app)
        self.assertIn("function renderNext3Into(", app)
        self.assertIn('t("dashTodaySummary"', app)

    def test_analytics_chart_merge_and_label_fix(self):
        an = self._read(os.path.join("public", "analytics.js"))
        # The three near-identical hours charts are gone; the grouped
        # planned/actual/useful Pvu card is the single chart.
        self.assertNotIn('t("anChHours")', an)
        self.assertNotIn('t("anChActualVsSched")', an)
        self.assertNotIn('t("anChActualVsUseful")', an)
        self.assertIn("function anRenderPvu(", an)
        self.assertIn("function anTripleBars(", an)
        # Tall-bar labels go inside the bar instead of clipping.
        self.assertIn("function anValLabel(", an)
        self.assertIn("an-val-in", an)
        self.assertIn("anValLabel((x + 1 + bw / 2)", an)

    def test_exams_layout_inverted(self):
        app = self._read(os.path.join("public", "app.js"))
        # The groups render into the wide detail pane; the big dashed
        # empty box the cats view opened with is gone.
        self.assertIn('cats.className = "exams-cats"', app)
        self.assertNotIn('examDetailEmptyHtml("exSelectCatHint")', app)

    def test_subject_delete_confirm_and_undo(self):
        app = self._read(os.path.join("public", "app.js"))
        # v1.11.82 (UI-audit batch 3, L26): the ask is the in-app
        # confirm modal now, not the native confirm().
        self.assertIn('confirmModal(t("stDeleteConfirm"', app)
        self.assertIn('showToast(t("stDeleted"', app)
        self.assertIn('label: t("undoBtn")', app)
        self.assertIn("ms: 5000", app)

    def test_past_grouped_by_day(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('det.className = "past-day"', app)
        self.assertIn('id = "pastSubjectFilter"', app)
        self.assertIn('id = "pastSearch"', app)
        self.assertIn('t("pastFilterAll")', app)
        self.assertIn('t("pastSearchPh")', app)
        # The flat list + its 6-item collapse are gone.
        self.assertNotIn("attachCollapsible(undoneList", app)

    def test_modal_keyboard_accessibility(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function closeOpenModal(", app)
        self.assertIn("function modalFocusable(", app)
        self.assertIn("new MutationObserver(", app)
        self.assertIn('e.key === "Escape"', app)
        self.assertIn('e.key === "Tab"', app)
        self.assertIn("modalReturnFocus", app)

    def test_edit_warnings_use_jalali_date(self):
        app = self._read(os.path.join("public", "app.js"))
        # Regression (loop 1141): renderEditWarnings read the raw
        # efDate value — Jalali text since item 4 — and passed it to
        # dayIssues, which compares Gregorian ISO dates, so the live
        # overlap warning never fired. It must convert first.
        self.assertIn("parseJalaliInput(dateRaw)", app)
        fn = app[app.index("function renderEditWarnings()"):]
        fn = fn[:fn.index("function wireEditWarnings()")]
        self.assertIn('const date = parseJalaliInput(dateRaw);', fn)
        self.assertIn("dayIssues(date,", fn)

    def test_close_buttons_no_literal_labels(self):
        html = self._read(os.path.join("public", "index.html"))
        # Regression (loop 1141): the modal ✕ buttons carried
        # literal aria-label/title="بستن" alongside the data-i18n
        # attributes. The i18n attributes already drive both labels
        # in both languages via applyStaticI18n.
        # v1.11.82 (UI-audit batch 3, L26): 8 → 9 — the confirm
        # modal adds its own ✕ button.
        # v1.11.100 (9 Dec 2026): 9 → 10 — the cleanup modal's ✕.
        self.assertEqual(html.count('data-i18n-aria="closeBtn"'), 10)
        self.assertNotIn('aria-label="بستن"', html)
        self.assertNotIn('title="بستن"', html)

    def test_close_day_static_footer(self):
        app = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        # The Apply/Cancel buttons live in the static sticky footer,
        # not in the re-rendered body HTML.
        self.assertIn('id="closeDayApplyBtn"', html)
        self.assertIn('id="closeDayCancelBtn"', html)
        self.assertIn('getElementById("closeDayApplyBtn").onclick', app)
        self.assertNotIn("closeDayApplyBtn\") + esc(t(", app)


class TestUIAuditBatch2(unittest.TestCase):
    """v1.11.42 — UI/UX audit batch 2 (§16 items 11–20): 4-week trend
    default + empty state, readiness «—», assignment dropdowns,
    collapsible Analytics filters + chips, KPI grid, testbook
    «حل‌شده از مجموع», 3-step calendar connect, tab indicator +
    renamed tabs, planned-bar contrast, Jalali backup dates +
    styled file inputs."""

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    NEW_KEYS = ("anEmptyTrend", "anRange4Weeks", "asgPickBookFirst",
                "anActiveFilters", "calMore", "calStepConnected",
                "calStepNotConnected", "calStepSet", "calStepNotSet",
                "calStepReady", "filePickBtn", "fileNone")

    def test_i18n_batch2_keys_and_parity(self):
        fa, en = self._i18n_keys()
        self.assertEqual(len(self.NEW_KEYS), 12)
        for k in self.NEW_KEYS:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertEqual(fa, en)

    def test_trend_default_four_weeks_and_empty_state(self):
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn('range: "4weeks"', an)
        self.assertIn('if (s.range === "week") s.range = "4weeks";', an)
        self.assertIn('if (AN.range === "4weeks") return { from: addDays(TODAY, -27), to: TODAY };', an)
        self.assertIn('weekly.length < 2', an)
        self.assertIn('t("anEmptyTrend")', an)
        self.assertIn('AN.range = isAll ? "4weeks" : "all";', an)

    def test_readiness_equal_share_when_unweighted(self):
        # v1.11.42 pinned pct null while no question count existed.
        # v1.11.95 (Audit UI 1204, gap 3) SUPERSEDES it: the
        # equal-weight share is the honest number; null is reserved
        # for a budget-less exam.
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("pct: anyWeight ? Math.round(doneW / totalW * 100) : Math.round(done / counted * 100),", app)
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn('(r0.pct == null ? "—" : FA_PCT(r0.pct))', an)

    def test_assignment_dropdowns_disabled_until_book(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('t("asgPickBookFirst")', app)
        self.assertIn("chSel.disabled = !book;", app)
        self.assertIn("tpSel.disabled = !book;", app)
        # Regression (verify1142): the prevBook preservation forced
        # bookSel back to "none" on every subject change, so the
        # auto-matched book in asgBookOptions never took effect and
        # the dropdowns stayed disabled for every subject.
        # v1.11.45 (bug-hunt F-07): the book is preserved only when the
        # subject is unchanged (prevBook is null on a subject change).
        self.assertIn('if (prevBook && has(bookSel, prevBook) && prevBook !== "none") bookSel.value = prevBook;', app)

    def test_filters_collapse_and_chips(self):
        html = self._read(os.path.join("public", "index.html"))
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn('id="anFiltersToggle"', html)
        self.assertIn('id="anFiltersBody"', html)
        self.assertIn('id="anActiveChips"', html)
        self.assertIn("function anRenderChips()", an)
        self.assertIn("function anActiveFiltersList()", an)
        self.assertIn("filtersOpen: false", an)

    def test_kpi_grid_and_testbook_totals(self):
        css = self._read(os.path.join("public", "styles.css"))
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("#anKpis.stat-grid { grid-template-columns: repeat(6, minmax(0, 1fr)); }", css)
        self.assertIn("#anKpis .sc-sub { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }", css)
        self.assertIn("const known = bookKnownTotal(book);", app)
        self.assertIn("const tot = st.total || known;", app)
        # v1.11.66 (Batch 7, D2): the split .book-chapter-card rule
        # (text-align/margin + padding) merged into one definition.
        self.assertIn(".book-chapter-card { text-align: start; width: 100%; "
                      "margin: 6px 0; padding: var(--s2) var(--s3); }", css)

    def test_calendar_three_steps_and_tabs(self):
        html = self._read(os.path.join("public", "index.html"))
        css = self._read(os.path.join("public", "styles.css"))
        app = self._read(os.path.join("public", "app.js"))
        self.assertEqual(html.count('class="cal-step"'), 3)
        self.assertEqual(html.count('class="cal-more"'), 2)
        self.assertIn('id="calStep1Status"', html)
        self.assertIn('id="calStep2Status"', html)
        self.assertIn('id="calStep3Status"', html)
        self.assertIn('t.setAttribute("aria-current", "page")', app)
        self.assertIn('t.removeAttribute("aria-current")', app)
        # v1.11.95 (Audit UI 1204, gap 17): the 4px nav-active bar is
        # gone (Stitch has none) — the active row is a 10% tint only.
        self.assertNotIn("border-inline-start-width: 4px;", css)
        i18n = self._read(os.path.join("public", "i18n.js"))
        # v1.11.66 (Batch 7, Group 13 item 5): «برنامه ماهانه» → «برنامه».
        self.assertIn('tabProgram: "برنامه"', i18n)
        self.assertIn('tabCalendar: "تقویم"', i18n)

    def test_planned_bar_contrast_and_jalali_backup_dates(self):
        css = self._read(os.path.join("public", "styles.css"))
        app = self._read(os.path.join("public", "app.js"))
        # v1.11.45 (bug-hunt U-03): fills darkened for >= 3:1 contrast.
        self.assertIn("--an-bar-planned: #8b7fd6;", css)
        self.assertIn("--an-bar-planned: #7a68c8;", css)
        self.assertNotIn("--an-bar-planned: #222236;", css)
        self.assertNotIn("--an-bar-planned: #d7dce3;", css)
        self.assertIn("function fmtBackupTsJalali(iso) {", app)
        self.assertIn("fmtBackupTsJalali(v.ts_iso)", app)
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('class="file-pick"', html)
        self.assertEqual(html.count('class="file-pick-name"'), 2)
        self.assertIn('.file-pick input[type="file"]', css)


class TestUIAuditBatch3(unittest.TestCase):
    """v1.11.43 — UI/UX audit batch 3 (§16 items 21–22 + §17 ideas 1–10):
    Persian digits everywhere, useful-time suggestion persisted in
    state, sticky mini-hero, «چرا این باکس؟» budget label, smart
    compensation preview, exam-night mode, floating mini-timer pill,
    week strip, week-vs-last-week, Ctrl+K palette, assignment focus
    mode, gentle nudge. Plus the trivial backlogRestore key (missing
    since 1.11.31) and the hidden-past [object Object] date fix."""

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    NEW_KEYS = ("sugPreviewTitle", "sugPreviewDayTotal", "sugPreviewMoved",
                "sugPreviewConfirm", "sugPreviewAllTitle",
                "sugPreviewAllConfirm", "sugPreviewCancel",
                "nudgeMissed", "nudgeDone", "nudgeTomorrow", "nudgeHide",
                "cmdkPh", "cmdkBoxes", "cmdkExams",  # cmdkTitle deleted in v1.11.45 (U-08)
                "cmdkTopics", "cmdkHint",
                "exNightTitle", "exNightSleep", "exNightSleepCheck",
                "exNightRemind", "exNightRemindOn", "exNightRemindToast",
                "exNightAllDone",
                "dashWeekThis", "dashWeekMore", "dashWeekLess",
                "dashWeekSame", "dashWeekEmpty",
                "miniHero", "miniHeroNoNext", "boxWhyTitle",
                "asgFocusStart", "asgFocusCorrect", "asgFocusWrong",
                "asgFocusFinish", "asgFocusCount",
                "weekStripTitle", "backlogRestore")

    def test_i18n_batch3_keys_and_parity(self):
        fa, en = self._i18n_keys()
        self.assertEqual(len(self.NEW_KEYS), 38)  # v1.11.45: cmdkTitle deleted as dead (U-08)
        for k in self.NEW_KEYS:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertEqual(fa, en)

    def test_i18n_bug_batch_key_and_parity(self):
        # v1.11.44 (audit bug 2): the legacy-tick note key exists in both
        # languages; total key count was 1224 at 1.11.51, 1270 at 1.11.52 (+46), 1296 at 1.11.55 (+26),
        # 1314 at 1.11.56 (+18), 1318 at 1.11.57 (+4), 1333 at 1.11.58 (+15),
        # 1330 at 1.11.59 (-3 dead keys), 1331 at 1.11.60 (+1), 1333 at
        # 1.11.61 (+2), 1366 at 1.11.62 (+33), 1393 at 1.11.63 (+31).
        fa, en = self._i18n_keys()
        self.assertIn("anTrendLegacyNote", fa)
        self.assertIn("anTrendLegacyNote", en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertEqual(fa, en)

    def test_useful_prompt_and_nudge_hidden_in_schema_and_defaults(self):
        # v1.11.43 (§16 item 22 + §17 idea 10): both new state keys are
        # in the schema (sanitize_state drops unknown keys) and have
        # their defaults; a round trip through save/load keeps them.
        self.assertIn("usefulPrompt", common.STATE_KEY_TYPES)
        self.assertIn("usefulPrompt", common.DEFAULT_STATE)
        self.assertIsNone(common.DEFAULT_STATE["usefulPrompt"])
        self.assertIn("nudgeHidden", common.STATE_KEY_TYPES)
        self.assertIn("nudgeHidden", common.DEFAULT_STATE)
        self.assertEqual(common.DEFAULT_STATE["nudgeHidden"], {})
        data = dict(common.DEFAULT_STATE)
        data["usefulPrompt"] = {"boxId": "b001", "seconds": 5400}
        data["nudgeHidden"] = {"b002": "2026-11-26"}
        server.save_state(data)
        loaded = server.load_state()
        self.assertEqual(loaded["usefulPrompt"],
                         {"boxId": "b001", "seconds": 5400})
        self.assertEqual(loaded["nudgeHidden"], {"b002": "2026-11-26"})

    def test_persian_digits_helpers_and_seed(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("const faDigits = (s) =>", app)
        self.assertIn("const fmtTimeFa = (hm) => faDigits(hm);", app)
        # fmtDuration now uses Persian digits in fa mode (retires the
        # v1.11.28 Western-digit exception for Analytics).
        self.assertIn('return faDigits(h + "', app)
        self.assertIn("return faDigits(String(mm).padStart(2, \"0\")", app)
        # The shipped testbook seed uses Persian digits in chapter titles.
        seed = self._read(os.path.join("public", "testbook-seed.json"))
        self.assertIn("\u0641\u0635\u0644 \u06f1", seed)
        self.assertNotIn("\u0641\u0635\u0644 1", seed)

    def test_mini_hero_nudge_and_pill_elements(self):
        html = self._read(os.path.join("public", "index.html"))
        for el in ('id="miniHero"', 'id="todayNudges"',
                   'id="floatTimerPill"', 'id="floatTimerText"',
                   'id="floatTimerStop"'):
            self.assertIn(el, html)
        app = self._read(os.path.join("public", "app.js"))
        for fn in ("function renderMiniHero()",
                   "function updateMiniHeroVisibility()",
                   "function wireMiniHero()",
                   "function renderTodayNudges()",
                   "function todayNudgeList()",
                   "function wireFloatTimer()"):
            self.assertIn(fn, app)
        css = self._read(os.path.join("public", "styles.css"))
        for rule in (".mini-hero {", ".nudge-card {", ".float-timer {"):
            self.assertIn(rule, css)
        # The mini-hero sticks below the topbar, never under it.
        self.assertIn(".mini-hero { position: sticky; top: var(--topbar-h);",
                      css)

    def test_why_label_only_when_linked(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("let BUDGET_LINK_CACHE = null;", app)
        self.assertIn("function budgetLinkForBox(b) {", app)
        self.assertIn("function budgetLabelText(info) {", app)
        self.assertIn('class="why-link"', app)
        self.assertIn("openExamDetail(why.exam.id)", app)
        self.assertIn("BUDGET_LINK_CACHE = null;", app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".why-link {", css)

    def test_compensation_preview(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("const DAY_CAP_MIN = 14 * 60;", app)
        self.assertIn("let sugPreview = null;", app)
        self.assertIn("function sugPreviewPanel() {", app)
        self.assertIn("function sugDayTotal(dayIso, extraMins) {", app)
        self.assertIn('t("sugPreviewDayTotal"', app)
        # The single-move button opens the preview; the preview's
        # confirm does the move.
        self.assertIn("sugPreview = { kind: \"single\", s };", app)
        # applyAllSuggestions no longer has its own confirm() — the
        # all-preview IS the confirmation (its loop is unchanged).
        self.assertIn("async function applyAllSuggestions() {\n"
                      "  const sug = backlogSuggestions(5);\n"
                      "  if (!sug.length) return;\n"
                      "  // v1.11.52 (I-6): remember the pre-apply backup before moving anything.\n"
                      "  const undoPoint = await bulkUndoPoint();\n"
                      "  let moved = 0, skipped = 0;", app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".sug-preview {", css)
        self.assertIn(".sug-preview-moved {", css)

    def test_exam_night_mode(self):
        app = self._read(os.path.join("public", "app.js"))
        for fn in ("function examNightStart(ex) {",
                   "function examNightSleep(ex) {",
                   "function examNightAllDone(ex) {",
                   "function examNightSlimHtml(ex) {",
                   "function examNightFullHtml(ex) {",
                   "function wireExamNight(container, ex) {",
                   "function renderExamNightEve() {",
                   "function checkExamNightReminder() {"):
            self.assertIn(fn, app)
        # Sleep = exam start − 9.5h (08:00 → 22:30).
        self.assertIn("timeToMinutes(examNightStart(ex)) - 570", app)
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="dashExamNight"', html)
        # The exam-day card's night button + panel are rendered by
        # renderExamDay (app.js), not static HTML.
        self.assertIn('id="examDayNightBtn"', app)
        self.assertIn('id="examDayNightPanel"', app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".exd-all-done {", css)
        self.assertIn(".exn-remind.on {", css)

    def test_week_strip_and_week_vs(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function weekStripEl(byDay) {", app)
        self.assertIn("function renderWeekVsCard(sharedIds) {", app)
        # v1.11.81 (Audit UI Batch 2, H04): the week-vs card respects
        # the Analytics shared filters (realSecsInWeekFiltered).
        self.assertIn("function realSecsInWeekFiltered(satIso, ids) {", app)
        self.assertIn("function realSecsInWeek(satIso) {", app)
        # v1.11.63 (Batch 4, dashboard declutter): the week-vs card
        # moved to Analytics (its home) — same renderer, new element.
        self.assertIn('id="anWeekVsCard"', self._read(
            os.path.join("public", "index.html")))
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".week-strip-row {", css)
        self.assertIn(".wv-title {", css)
        self.assertNotIn(".weekvs-card {", css)

    def test_cmdk_palette(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function globalSearchGrouped(q) {", app)
        self.assertIn("function globalSearchResults(q) {", app)
        self.assertIn("g.boxes.concat(g.exams, g.topics, g.asgs, g.errnbs).slice(0, 8)", app)
        for fn in ("function openCmdk(prefill) {",
                   "function closeCmdk() {",
                   "function renderCmdk() {",
                   "function wireCmdk() {"):
            self.assertIn(fn, app)
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="cmdkOverlay"', html)
        # v1.11.52 (U5): the palette IS a dialog now (role + aria-modal
        # + tabindex + labelled), so it counts in the dialog total (8).
        self.assertIn('<div class="cmdk" role="dialog" aria-modal="true" tabindex="-1" data-i18n-aria="cmdkLabel">',
                      html)
        self.assertIn('<div id="cmdkOverlay" class="cmdk-overlay" hidden>',
                      html)
        self.assertIn('id="cmdkInput"', html)
        self.assertIn('id="cmdkResults"', html)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".cmdk-overlay {", css)
        self.assertIn(".cmdk-row.cmdk-sel {", css)

    def test_assignment_focus_mode(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("let focusAsg = false;", app)
        self.assertIn("function openFocusForAssignment(boxId) {", app)
        self.assertIn('t("asgFocusCount"', app)
        self.assertIn('class="asg-focus-btn"', app)
        self.assertIn('t("asgFocusStart")', app)
        self.assertIn("focus-finish", app)
        # Next is hidden in assignment mode; the box is looked up in
        # the whole programme, not today's list.
        self.assertIn("(focusAsg ? '' : '<button class=\"btn focus-next\">'",
                      app)
        self.assertIn("allBoxes().find(x => x.id === focusBoxId)", app)

    def test_hidden_past_date_not_object(self):
        # v1.11.43 (item 21 sweep): gregToJalali returns {day, month,
        # text} — the hidden-past row passed the whole object to esc()
        # and rendered "[object Object]". The row now uses .text.
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("esc(gregToJalali(b.date).text)", app)
        self.assertNotIn("esc(gregToJalali(b.date))", app)


class TestBugHunt1145(unittest.TestCase):
    """v1.11.45 — full bug-hunt cycle, backend half. Every test pins
    one fix from the cycle (file:line root causes in the task)."""

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "calendar_config.json",
                     "b2_config.json", "update_config.json",
                     "backup_meta.json", "gemini_key.txt"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        with server.CLOUD_SYNC._lock:
            server.CLOUD_SYNC.conflict = None
        server.save_state(dict(common.DEFAULT_STATE))

    def setUp(self):
        self._reset()

    def tearDown(self):
        self._reset()

    def _state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _handler(self, body):
        h = server.Handler.__new__(server.Handler)
        h._read_json = lambda: body
        sent = []
        h._send_json = lambda status, obj: sent.append((status, obj))
        return h, sent

    def _lock_held(self):
        """True when STATE_LOCK is held by another thread right now
        (STATE_LOCK is an RLock: a non-blocking acquire from another
        thread fails while the owner holds it)."""
        import threading
        got = []

        def _try():
            ok = server.STATE_LOCK.acquire(blocking=False)
            got.append(ok)
            if ok:
                server.STATE_LOCK.release()

        t = threading.Thread(target=_try)
        t.start()
        t.join()
        return not got[0]

    def _push_fixture(self, uid):
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
        ], "uid_map": {uid: "b900"},
            "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        server.save_push_state({
            "event_map": {}, "ical_map": {}, "created_event_ids": [],
            "last_pushed": {}, "app_edited_at": {"b900": 1000.0},
            "pending": ["b900"], "done_synced": {}, "last_push": None})
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"access_token": "x", "refresh_token": "y"})
        old = server.load_state()
        new = dict(old)
        new["deleted"] = ["b900"]
        merged = common.merge_state_update_scoped(old, new)
        saved = server.save_state(merged)
        server.note_app_edits(old, saved)

    # ---------- B-01: corrupt expires_at (BUG-004 class) ----------
    def test_bug004_corrupt_expires_at_returns_json(self):
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"client_id": "c", "client_secret": "s",
             "access_token": "x", "refresh_token": "y",
             "expires_at": "not-a-number"})
        st = google_sync.masked_oauth_status()
        self.assertEqual(st["expires_at"], 0)
        self.assertTrue(google_sync._token_expired(
            google_sync.load_oauth()))
        h, sent = self._handler({})
        h._get_api_calendar_oauth_status()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], 200)
        self.assertEqual(sent[0][1]["oauth"]["expires_at"], 0)

    # ---------- B-02: corrupt interval_minutes ----------
    def test_corrupt_interval_minutes_returns_json(self):
        server.atomic_write_json(
            server.CALENDAR_CONFIG_FILE,
            {"ics_url": "", "interval_minutes": "abc",
             "enabled": False})
        cfg = server.load_calendar_config()
        self.assertEqual(
            server.masked_calendar_config(cfg)["interval_minutes"], 30)
        h, sent = self._handler({})
        h._get_api_calendar_config()
        self.assertEqual(sent[0][0], 200)
        self.assertEqual(sent[0][1]["interval_minutes"], 30)

    # ---------- B-03: corrupt programme must 500, never seed ----------
    def test_data_json_corrupt_programme_is_500_not_seed(self):
        with open(server.CALENDAR_DATA_FILE, "w", encoding="utf-8") as f:
            f.write("{broken json")
        h, sent = self._handler({})
        h._get_data_json()
        self.assertEqual(sent[0][0], 500)
        self.assertIn("خراب", sent[0][1].get("error", ""))
        self.assertNotIn("boxes", sent[0][1])
        # Wrong-shaped JSON (valid, but no boxes list) is the same 500.
        server.atomic_write_json(server.CALENDAR_DATA_FILE,
                                 {"boxes": "nope"})
        h, sent = self._handler({})
        h._get_data_json()
        self.assertEqual(sent[0][0], 500)
        # Missing file (first install) still serves the shipped seed.
        os.unlink(server.CALENDAR_DATA_FILE)
        h, sent = self._handler({})
        h._get_data_json()
        self.assertEqual(sent[0][0], 200)
        self.assertEqual(len(sent[0][1]["boxes"]), 318)

    # ---------- B-04: done-pull apply holds STATE_LOCK ----------
    def test_done_pull_apply_does_not_clobber_concurrent_tick(self):
        import threading
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
            {"id": "b901", "title": "فیزیک: جلسه", "date": "2026-11-24",
             "start": "15:00", "end": "16:30", "subject": "فیزیک"},
        ], "uid_map": {"ev-900": "b900", "ev-901": "b901"},
            "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        server.save_push_state({
            "event_map": {}, "ical_map": {}, "created_event_ids": [],
            "last_pushed": {}, "app_edited_at": {}, "pending": [],
            "done_synced": {}, "conflicts": [], "last_push": None})
        server.save_state(self._state())
        live = {"ev-900": {"done": True, "title": "حسابان: جلسه",
                           "date": "2026-11-24", "start": "12:30",
                           "end": "14:00"}}
        real_load_state = google_sync.load_state
        apply_loaded = threading.Event()
        apply_go = threading.Event()
        paused = [False]

        def _paused_load_state():
            if not paused[0]:
                paused[0] = True
                apply_loaded.set()
                apply_go.wait(timeout=10)
            return real_load_state()

        google_sync.load_state = _paused_load_state
        result = []

        def _apply():
            result.append(google_sync._apply_done_from_google(live))

        t = threading.Thread(target=_apply)
        try:
            t.start()
            self.assertTrue(apply_loaded.wait(timeout=10),
                            "apply never reached load_state")
            # A tick landing mid-apply (the POST /api/state shape:
            # load + merge + save under STATE_LOCK) must BLOCK until
            # the apply commits — it must not slip in and be lost.
            def _tick():
                with server.STATE_LOCK:
                    old = server.load_state()
                    merged = common.merge_state_update_scoped(
                        old, {"done": {"b901": True}})
                    server.save_state(merged)

            u = threading.Thread(target=_tick)
            u.start()
            import time
            time.sleep(0.5)
            self.assertTrue(u.is_alive(),
                            "tick finished while the apply was mid-flight: "
                            "the apply is not holding STATE_LOCK")
            apply_go.set()
            t.join(timeout=15)
            u.join(timeout=15)
        finally:
            google_sync.load_state = real_load_state
            apply_go.set()
        self.assertFalse(t.is_alive())
        self.assertFalse(u.is_alive())
        self.assertEqual(result[0][0], 1, result)  # one done applied
        done = server.load_state().get("done") or {}
        self.assertTrue(bool(done.get("b900")), done)
        self.assertTrue(bool(done.get("b901")), done)

    # ---------- B-06: unresolvable delete, event already gone ----------
    def test_unresolvable_delete_already_gone_in_google_drops_tracking(self):
        self._push_fixture("ev-900-plain")
        real_api = server.google_api
        real_refresh = server.refresh_event_id_map

        def _fake(method, path, body=None):
            raise AssertionError(
                "unexpected google call %s %s" % (method, path))

        def _populated_refresh(time_min, time_max, base=None):
            # The window lists OTHER events — the prefetch ran and
            # found events — but not this box's event.
            return {"other-uid": "ev-other"}

        server.google_api = _fake
        server.refresh_event_id_map = _populated_refresh
        try:
            r = server.push_to_google(manual=True)
            r2 = server.push_to_google(manual=True)
        finally:
            server.google_api = real_api
            server.refresh_event_id_map = real_refresh
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["summary"]["removed"], 1, r)
        self.assertEqual(r["summary"]["error_count"], 0, r)
        ps = server.load_push_state()
        self.assertNotIn("b900", ps.get("pending") or [])
        self.assertNotIn("b900", ps.get("app_edited_at") or {})
        self.assertNotIn("b900", ps.get("last_pushed") or {})
        self.assertNotIn("ev-900-plain",
                         server.load_programme().get("uid_map") or {})
        # A second push must not count it removed again.
        self.assertTrue(r2.get("ok"), r2)
        self.assertEqual(r2["summary"]["removed"], 0, r2)

    # ---------- B-07: programme range skips a bad date ----------
    def test_programme_range_skips_bad_date(self):
        from datetime import date as _date
        prog = {"boxes": [
            {"id": "b1", "title": "x", "date": "not-a-date",
             "start": "09:00", "end": "10:00"},
            {"id": "b2", "title": "x", "date": "2026-11-24",
             "start": "09:00", "end": "10:00"},
            {"id": "b3", "title": "x", "date": "2026-12-01",
             "start": "09:00", "end": "10:00"},
            {"id": "b4", "title": "x", "date": "2026-13-45",
             "start": "09:00", "end": "10:00"},
        ], "uid_map": {}, "tombstone_uids": [], "tombstone_box_ids": [],
            "meta": {}}
        server.save_programme(prog)
        first, last = server._programme_range()
        self.assertEqual((first, last),
                         (_date(2026, 11, 24), _date(2026, 12, 1)))
        # All dates bad: falls back to today+180d, never raises.
        prog["boxes"] = [dict(b, date="junk") for b in prog["boxes"]]
        server.save_programme(prog)
        from datetime import datetime as _dt
        from srv.common import TEHRAN
        first, last = server._programme_range()
        self.assertEqual(first, _dt.now(tz=TEHRAN).date())
        self.assertEqual((last - first).days, 180)

    # ---------- B-08: corrupt configs preserved (BUG-009) ----------
    def test_corrupt_calendar_config_preserved(self):
        with open(server.CALENDAR_CONFIG_FILE, "w", encoding="utf-8") as f:
            f.write("{broken json")
        cfg = server.load_calendar_config()
        self.assertEqual(cfg["interval_minutes"], 30)
        corrupt = [f for f in os.listdir(server.DATA_DIR)
                   if f.startswith("calendar_config.json.corrupt-")]
        self.assertEqual(len(corrupt), 1)
        # The corrupt bytes are still on disk, not overwritten.
        with open(server.CALENDAR_CONFIG_FILE, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{broken json")

    def test_corrupt_oauth_b2_update_configs_preserved(self):
        from srv import backup as backup_mod
        with open(server.GOOGLE_OAUTH_FILE, "w", encoding="utf-8") as f:
            f.write("{broken json")
        cfg = server.load_oauth()
        self.assertEqual(cfg["client_id"],
                         server.DEFAULT_GOOGLE_CLIENT_ID)
        with open(server.B2_CONFIG_FILE, "w", encoding="utf-8") as f:
            f.write("{broken json")
        self.assertIsNone(backup_mod.load_b2_config())
        with open(update_mod.UPDATE_CONFIG_FILE, "w", encoding="utf-8") as f:
            f.write("{broken json")
        ucfg = update_mod.load_update_config()
        self.assertEqual(ucfg["manifest_url"],
                         update_mod.DEFAULT_MANIFEST_URL)
        for name in ("google_oauth.json", "b2_config.json",
                     "update_config.json"):
            corrupt = [f for f in os.listdir(server.DATA_DIR)
                       if f.startswith(name + ".corrupt-")]
            self.assertEqual(len(corrupt), 1, name)

    # ---------- B-09: cloud restore snapshots under lock ----------
    def test_cloud_restore_takes_snapshot_under_lock(self):
        # Write the pre-restore state DIRECTLY (not via save_state, so
        # no backup of it exists yet) — the restore itself must be the
        # thing that snapshots it.
        server.atomic_write_json(server.STATE_FILE,
                                 self._state(done={"b1": True}))
        before = len(server.list_local_versions("state"))
        new_state = self._state(done={"b2": True})
        raw = json.dumps(new_state, ensure_ascii=False).encode("utf-8")
        key = "konkur-backup/state-20261126-120000-abcdef12.json"
        digest = server.sha256_bytes(raw)
        seen = []

        class _FakeB2Client:
            def __init__(self, cfg):
                pass

            def get_json(self, k):
                return {"state": {"key": key, "sha256": digest,
                                  "ts": 1234567890}}

            def get_object(self, k):
                return raw

        server.atomic_write_json(
            server.B2_CONFIG_FILE,
            {"endpoint": "s3.us-west-000.backblazeb2.com",
             "key_id": "x", "application_key": "y",
             "bucket": "konkur-backup", "enabled": True})
        real_b2mod = server.b2mod
        real_create = server.create_backup
        import types
        server.b2mod = types.SimpleNamespace(B2Client=_FakeB2Client)

        def _spy_create(kind, force=False):
            seen.append(self._lock_held())
            return real_create(kind, force=force)

        server.create_backup = _spy_create
        try:
            h, sent = self._handler({"kind": "state", "key": key})
            h._post_api_backup_restore_cloud()
        finally:
            server.b2mod = real_b2mod
            server.create_backup = real_create
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], 200, sent)
        self.assertTrue(sent[0][1].get("ok"), sent)
        self.assertEqual(server.load_state().get("done"), {"b2": True})
        # A snapshot of the pre-restore state was taken first.
        self.assertGreater(len(server.list_local_versions("state")), before)
        found_old = False
        for v in server.list_local_versions("state"):
            data = server.verify_backup_entry(v)
            if data is not None and data.get("done") == {"b1": True}:
                found_old = True
        self.assertTrue(found_old)
        # ...and the snapshot ran while STATE_LOCK was held.
        self.assertEqual(seen, [True], seen)

    # ---------- B-10: Gemini prompt cap + default max tokens ----------
    def test_gemini_prompt_over_cap_is_400(self):
        from srv import gemini as gemini_mod
        with open(gemini_mod.KEY_FILE, "w", encoding="utf-8") as f:
            f.write("test-key")
        real_req = server._gemini_request

        def _boom(*a, **k):
            raise AssertionError("Google must not be called for an "
                                 "oversized prompt")

        server._gemini_request = _boom
        try:
            h, sent = self._handler({"prompt": "x" * 20001})
            h._post_api_gemini()
        finally:
            server._gemini_request = real_req
        self.assertEqual(sent[0][0], 400, sent)
        self.assertIn("طولانی", sent[0][1].get("error", ""))

        def _fake_ok(*a, **k):
            return {"ok": True, "text": "hi", "kind": None,
                    "code": None, "message": ""}

        server._gemini_request = _fake_ok
        try:
            h, sent = self._handler({"prompt": "x" * 20000})
            h._post_api_gemini()
        finally:
            server._gemini_request = real_req
        self.assertEqual(sent[0][0], 200, sent)
        self.assertEqual(sent[0][1], {"text": "hi"})

    def test_gemini_chat_path_defaults_max_tokens(self):
        from srv import gemini as gemini_mod
        gemini_mod._GEMINI_CALL_TIMES.clear()
        with open(gemini_mod.KEY_FILE, "w", encoding="utf-8") as f:
            f.write("test-key")
        seen = {}
        real_open = gemini_mod.open_https_url

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(
                    {"candidates": [{"content": {"parts": [
                        {"text": "OK"}]}}]}).encode("utf-8")

        def _fake_open(req, timeout=None):
            seen["body"] = json.loads(req.data.decode("utf-8"))
            return _Resp()

        gemini_mod.open_https_url = _fake_open
        try:
            r = gemini_mod._gemini_request("gemini-2.5-flash", "hi")
        finally:
            gemini_mod.open_https_url = real_open
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(
            seen["body"]["generationConfig"]["maxOutputTokens"],
            gemini_mod.GEMINI_DEFAULT_MAX_TOKENS)

    # ---------- B-11: Gemini 200 with non-dict JSON ----------
    def test_gemini_non_dict_json_is_model_error(self):
        from srv import gemini as gemini_mod
        gemini_mod._GEMINI_CALL_TIMES.clear()
        with open(gemini_mod.KEY_FILE, "w", encoding="utf-8") as f:
            f.write("test-key")
        real_open = gemini_mod.open_https_url

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'["not", "a", "dict"]'

        gemini_mod.open_https_url = lambda req, timeout=None: _Resp()
        try:
            r = gemini_mod._gemini_request("gemini-2.5-flash", "hi")
        finally:
            gemini_mod.open_https_url = real_open
        self.assertFalse(r.get("ok"), r)
        self.assertEqual(r.get("kind"), "model")

    # ---------- B-12: B2 SSRF guard ----------
    def test_b2_private_endpoint_rejected(self):
        import b2 as b2mod
        for endpoint in ("10.0.0.5", "127.0.0.1", "192.168.1.1"):
            client = b2mod.B2Client(
                {"endpoint": endpoint, "key_id": "x",
                 "application_key": "y", "bucket": "b"})
            with self.assertRaises(b2mod.B2Error) as ctx:
                client.list_objects()
            self.assertIn("غیرعمومی", str(ctx.exception))

    # ---------- B-13: DEFAULT_STATE covers the schema ----------
    def test_default_state_covers_schema_keys(self):
        missing = [k for k in common.STATE_KEY_TYPES
                   if k not in common.DEFAULT_STATE]
        self.assertEqual(missing, [])

    # ---------- B-14: log length caps, newest kept ----------
    def test_merge_truncates_huge_logs(self):
        merged = common.merge_state({
            "testLog": [{"n": i} for i in range(5000)],
            "errorLog": [{"n": i} for i in range(5000)],
            "timerSessions": [{"seconds": i} for i in range(5000)],
            "geminiHistory": [{"id": str(i)} for i in range(50)],
        })
        self.assertEqual(len(merged["testLog"]), 2000)
        self.assertEqual(merged["testLog"][0]["n"], 3000)
        self.assertEqual(merged["testLog"][-1]["n"], 4999)
        self.assertEqual(len(merged["errorLog"]), 2000)
        self.assertEqual(len(merged["timerSessions"]), 2000)
        self.assertEqual(len(merged["geminiHistory"]), 20)
        self.assertEqual(merged["geminiHistory"][0]["id"], "30")
        self.assertEqual(merged["geminiHistory"][-1]["id"], "49")

    # ---------- B-15: no phantom subject from a bare title ----------
    def test_box_create_title_without_subject_no_phantom(self):
        st, res = server.box_api_create({
            "title": "مرور شیمی", "date": "2026-11-26",
            "start": "10:00", "end": "11:30",
            "is_test": False, "tests_total": 0, "note": "",
            "type": "normal"})
        self.assertEqual(st, 200, res)
        self.assertEqual(res["box"]["subject"], "عمومی")
        # A title whose prefix IS a known subject still resolves it.
        st, res = server.box_api_create({
            "title": "حسابان: جلسه", "date": "2026-11-26",
            "start": "12:00", "end": "13:30",
            "is_test": False, "tests_total": 0, "note": "",
            "type": "normal"})
        self.assertEqual(st, 200, res)
        self.assertEqual(res["box"]["subject"], "حسابان")

    # ---------- B-16: resolve-conflict with B2 disabled ----------
    def test_resolve_conflict_b2_disabled_keeps_conflict(self):
        server.atomic_write_json(
            server.B2_CONFIG_FILE,
            {"endpoint": "s3.us-west-000.backblazeb2.com",
             "key_id": "x", "application_key": "y",
             "bucket": "konkur-backup", "enabled": False})
        with server.CLOUD_SYNC._lock:
            server.CLOUD_SYNC.conflict = {"kind": "state"}
        try:
            h, sent = self._handler({"kind": "state"})
            h._post_api_backup_resolve_conflict()
        finally:
            pass
        self.assertEqual(sent[0][0], 400, sent)
        with server.CLOUD_SYNC._lock:
            self.assertIsNotNone(server.CLOUD_SYNC.conflict)
            self.assertEqual(server.CLOUD_SYNC.conflict.get("kind"),
                             "state")
        # Positive control: with B2 enabled the upload succeeds and
        # only then is the conflict cleared.
        puts = []

        class _FakeB2Client:
            def __init__(self, cfg):
                pass

            def get_json(self, k):
                return {}

            def put_object(self, k, raw, content_type="application/json"):
                puts.append(k)
                return True

        server.atomic_write_json(
            server.B2_CONFIG_FILE,
            {"endpoint": "s3.us-west-000.backblazeb2.com",
             "key_id": "x", "application_key": "y",
             "bucket": "konkur-backup", "enabled": True})
        real_b2mod = server.b2mod
        import types
        server.b2mod = types.SimpleNamespace(B2Client=_FakeB2Client)
        try:
            h, sent = self._handler({"kind": "state"})
            h._post_api_backup_resolve_conflict()
        finally:
            server.b2mod = real_b2mod
            with server.CLOUD_SYNC._lock:
                server.CLOUD_SYNC.conflict = None
        self.assertEqual(sent[0][0], 200, sent)
        self.assertTrue(sent[0][1].get("uploaded"), sent)
        self.assertEqual(len(puts), 2)  # versioned object + manifest
        with server.CLOUD_SYNC._lock:
            self.assertIsNone(server.CLOUD_SYNC.conflict)

    # ---------- B-19: pending flow with a bad ts prunes ----------
    def test_pending_flow_bad_ts_pruned(self):
        import time
        cfg = {"pending_flows": {
            "st-bad": {"verifier": "v", "ts": "garbage"},
            "st-old": {"verifier": "v", "ts": int(time.time()) - 900},
            "st-ok": {"verifier": "v", "ts": int(time.time())}},
            "pending_state": "st-legacy",
            "pending_state_ts": "also-bad",
            "pending_verifier": "v"}
        flows = google_sync._pending_flows(cfg)
        self.assertNotIn("st-bad", flows)
        self.assertNotIn("st-old", flows)
        self.assertNotIn("st-legacy", flows)
        self.assertIn("st-ok", flows)

    # ---------- B-20: corrupt push state, no backup, surfaced ----------
    def test_corrupt_push_state_no_backup_surfaces_reset(self):
        for f in os.listdir(server.DATA_DIR):
            if f.startswith("google_push_state.json.corrupt-"):
                os.unlink(os.path.join(server.DATA_DIR, f))
        with open(server.GOOGLE_PUSH_FILE, "w", encoding="utf-8") as f:
            f.write("{broken json")
        ps = server.load_push_state()
        self.assertEqual(ps.get("event_map"), {})
        last = ps.get("last_push") or {}
        self.assertFalse(last.get("ok", True))
        self.assertIn("بازنشانی", last.get("error") or "")
        payload = server.push_status_payload()
        self.assertIn("بازنشانی",
                      (payload.get("last_push") or {}).get("error") or "")
        corrupt = [f for f in os.listdir(server.DATA_DIR)
                   if f.startswith("google_push_state.json.corrupt-")]
        # v1.11.60 (L-DATA2): load_push_state runs twice here (directly
        # + via push_status_payload) and the corrupt file is never
        # rewritten, so it is preserved twice; with ms + counter names
        # the two copies no longer collide into one file. Count by
        # content, not by an exact file count.
        self.assertGreaterEqual(len(corrupt), 1)
        self.assertTrue(any(
            open(os.path.join(server.DATA_DIR, f),
                 encoding="utf-8").read() == "{broken json"
            for f in corrupt))

    # ---------- B-05 (documenting test only, NO code change) ----------
    def test_daysDone_two_tabs_documented(self):
        # daysDone (and usefulMinutes, topicLinks, boxBookLinks, ...)
        # are deliberately NOT in _MERGED_STATE_KEYS: the frontend
        # genuinely DELETES entries from them (app.js unmarks days,
        # clears useful, unlinks books), and a key-level merge would
        # resurrect the deleted entry on the next save — even
        # single-tab. So a stale tab's save whole-replaces them: the
        # other tab's newer entries are lost. This test pins that
        # current behaviour explicitly (do NOT "fix" it by adding
        # daysDone to _MERGED_STATE_KEYS).
        self.assertNotIn("daysDone", common._MERGED_STATE_KEYS)
        old = self._state(
            daysDone={"2026-11-25": True, "2026-11-26": True},
            usefulMinutes={"b1": 600})
        stale_tab = dict(old)
        stale_tab["daysDone"] = {"2026-11-25": True}  # 26th unmarked
        stale_tab["usefulMinutes"] = {}               # cleared
        merged = common.merge_state_update_scoped(old, stale_tab)
        self.assertEqual(merged["daysDone"], {"2026-11-25": True})
        self.assertEqual(merged["usefulMinutes"], {})


class TestDarkRedesign1146(unittest.TestCase):
    """v1.11.46 — professional dark-mode redesign (CSS/theme only).

    The accent is Iris Violet, the surfaces are a deep plum-slate ramp,
    the fonts are bundled locally, and the done-state / heatmap opacity
    contrast failures are gone. No logic, API or feature changes.
    """

    def _css(self):
        with open(os.path.join(TREE, "public", "styles.css"),
                  encoding="utf-8") as f:
            return f.read()

    def test_dark_tokens(self):
        css = self._css()
        for token in (
                "--bg: #141120;", "--surface: #201e2d;",
                "--surface-2: #262338;", "--surface-3: #322e47;",
                "--header-bg: #1c1a29;", "--sidebar-bg: #1c1a29;",
                "--surface-modal: #262338;", "--input: #0f0c1b;",
                "--placeholder: #7e8aa0;",
                "--heat-lv1: #362e5e;", "--heat-lv2: #403678;",
                "--heat-lv3: #50419e;", "--heat-lv3-text: #ffffff;",
                "--text: #e6dff5;", "--text-2: #c9c4d5;",
                "--muted: #a49dbd;", "--border: #3a3454;",
                "--border-strong: #5b5478;",
                "--accent: #5b48b8;", "--accent-ink: #ffffff;",
                "--info: #6ea8d8;", "--orange: #d98a4b;",
                "--success: #5cbf7a;", "--danger: #e88383;",
                "--warning: #e0a83f;",
                "--card-pad: 14px 16px;", "--card-pad-lg: 16px 20px;",
                "--an-bar-stroke: #141120;"):
            self.assertIn(token, css)
        # The neon lime accent is gone from the token (it survives only
        # in a comment explaining the replacement).
        self.assertNotIn("--accent: #c8f542;", css)
        # The U-03 planned-bar fill is unchanged (still >= 3:1).
        self.assertIn("--an-bar-planned: #8b7fd6;", css)

    def test_light_tokens_redesigned_1147(self):
        css = self._css()
        # v1.11.93 (D4): the light accent is the SAME Iris as dark mode;
        # accent text uses the dark Iris.
        self.assertIn("--accent: #5b48b8;", css)
        self.assertIn("--accent-text: #432d9f;", css)
        self.assertIn("--accent-ink: #ffffff;", css)
        self.assertNotIn("--accent: #0e7490;", css)
        self.assertIn("--bg: #fdf8ff;", css)
        self.assertIn("--header-bg: #f1ebff;", css)
        self.assertIn("--surface-modal: #ffffff;", css)
        self.assertIn("--input: #f7f1ff;", css)
        self.assertIn("--placeholder: #5f6f80;", css)
        self.assertIn("--muted: #5b6776;", css)
        self.assertIn("--focus-ring: #432d9f;", css)
        self.assertIn("--disabled-text: #75828f;", css)
        self.assertIn("--exam-maz: #432d9f;", css)
        self.assertIn("--subject-geometry: #432d9f;", css)
        self.assertIn("--heat-lv1: #c8beea;", css)
        self.assertIn("--heat-lv3: #6f5cc4;", css)

    def test_done_state_and_heatmap_have_no_opacity(self):
        css = self._css()
        for rule in (".part.done { opacity", ".exam-card.st-done { opacity",
                     ".sub-row.done .sub-name { text-decoration: line-through; opacity",
                     ".cov-nodata { background: var(--surface-muted); opacity",
                     ".an-heat-lv1 { background: var(--accent); opacity"):
            self.assertNotIn(rule, css)
        self.assertIn(
            ".part.done .part-title { text-decoration: line-through; "
            "color: var(--text-2); }", css)
        self.assertIn(
            ".an-heat-lv1 { background: var(--heat-lv1);", css)
        self.assertIn(
            ".an-heat-lv3 { background: var(--heat-lv3); "
            "color: var(--heat-lv3-text);", css)

    def test_fonts_bundled_and_shipped(self):
        import os
        for name in ("Vazirmatn.woff2", "Inter.woff2",
                     "MaterialSymbolsRounded.woff2"):
            p = os.path.join(TREE, "public", "fonts", name)
            self.assertTrue(os.path.isfile(p), name)
            with open(p, "rb") as f:
                self.assertEqual(f.read(4), b"wOF2", name)
        css = self._css()
        self.assertIn('src: url("fonts/Vazirmatn.woff2")', css)
        self.assertIn('src: url("fonts/Inter.woff2")', css)
        self.assertIn('src: url("fonts/MaterialSymbolsRounded.woff2")',
                      css)
        with open(os.path.join(TREE, "tools", "make_release.py"),
                  encoding="utf-8") as f:
            maker = f.read()
        self.assertIn('"public/fonts/Vazirmatn.woff2"', maker)
        self.assertIn('"public/fonts/Inter.woff2"', maker)
        # v1.11.94 (dashboard): the icon font is a shipped asset too —
        # styles.css references it and the release zip must contain it,
        # or an in-app update restarts with raw ligature strings.
        self.assertIn('"public/fonts/MaterialSymbolsRounded.woff2"',
                      maker)

    def test_button_input_nav_table_modal_tokens(self):
        css = self._css()
        # v1.11.54 (DC-1): .btn-ghost and .field-ok are dead (audit
        # DC-1, re-verified zero references) — removed, so the 1.11.46
        # presence pins become absence pins.
        self.assertNotIn(".btn-ghost", css)
        self.assertIn(".btn-danger:hover {", css)
        self.assertIn("::placeholder { color: var(--placeholder);", css)
        self.assertIn('input[aria-invalid="true"]', css)
        self.assertNotIn("field-ok", css)
        self.assertIn("background: var(--header-bg);", css)
        self.assertIn("border-inline-end: 1px solid var(--border-strong);",
                      css)
        self.assertIn("color: var(--accent-text);", css)
        self.assertIn("background: var(--surface-3);", css)
        self.assertIn("background: var(--surface-modal);", css)
        self.assertGreaterEqual(css.count("padding: var(--card-pad);"), 8)
        self.assertGreaterEqual(css.count("padding: var(--card-pad-lg);"), 4)
        self.assertIn("font-family: var(--font-fa);", css)
        self.assertIn("--fs-caption: 12px;", css)


class TestLightRedesign1147(unittest.TestCase):
    """v1.11.47 — professional light-mode redesign (CSS/theme only).

    Same design system as the dark mode (v1.11.46, restyled v1.11.93
    D4): the accent fill is the same Iris #5b48b8 in both themes;
    accent text/borders use the dark Iris --accent-text #432d9f in
    light (same hue family).
    Light surfaces, placeholder, muted and disabled-text are all AA.
    No logic, API or feature changes.
    """

    def _css(self):
        with open(os.path.join(TREE, "public", "styles.css"),
                  encoding="utf-8") as f:
            return f.read()

    def test_accent_is_same_teal_both_themes(self):
        css = self._css()
        # One accent fill, both themes; no petrol anywhere.
        self.assertIn("--accent: #5b48b8;", css)
        self.assertNotIn("#0e7490", css)
        self.assertNotIn("petrol", css)
        # Accent-text: dark value is the light Iris; light is the dark Iris.
        self.assertIn("--accent-text: #c9beff;", css)
        self.assertIn("--accent-text: #432d9f;", css)
        # Fills that carry accent-ink text keep the fill (white ink on Iris).
        self.assertIn(
            ".btn-primary { background: var(--accent); "
            "color: var(--accent-ink);", css)
        self.assertIn("--accent-ink: #ffffff;", css)

    def test_light_surfaces_are_distinct(self):
        css = self._css()
        self.assertIn("--bg: #fdf8ff;", css)
        self.assertIn("--surface: #ffffff;", css)
        self.assertIn("--surface-2: #f7f1ff;", css)
        self.assertIn("--header-bg: #f1ebff;", css)
        self.assertIn("--sidebar-bg: #f1ebff;", css)
        # Inputs sit on a subtly different surface from white cards.
        self.assertIn("--input: #f7f1ff;", css)
        self.assertIn("--surface-modal: #ffffff;", css)

    def test_accent_text_used_for_text_and_borders(self):
        css = self._css()
        # Active nav, KPI numbers, links, badges, focus borders and chart
        # strokes all read through --accent-text (AA in light, identical
        # to --accent in dark).
        for rule in (
                ".nav-item.active {",
                "color: var(--accent-text);",
                "border-inline-start-color: var(--accent-text);",
                ".an-bar-d { fill: var(--accent-text); }",
                ".an-ln-done { stroke: var(--accent-text); }",
                "accent-color: var(--accent-text);",
                ".cmdk input { width: 100%; font: inherit; padding: var(--s2) 10px; "
                "border: 1px solid var(--border); border-radius: var(--r-md); "
                "background: var(--input);"):
            self.assertIn(rule, css)
        # No accent-coloured text is left on the unreadable fill value:
        # every `color: var(--accent)` became `color: var(--accent-text)`.
        self.assertNotIn("color: var(--accent);", css)
        self.assertNotIn("color: var(--accent)", css.replace(
            "color: var(--accent-text)", "").replace(
            "color: var(--accent-ink)", "").replace(
            "color: var(--accent-soft)", ""))

    def test_dark_tokens_unchanged(self):
        css = self._css()
        for token in (
                "--bg: #141120;", "--surface: #201e2d;",
                "--surface-2: #262338;", "--surface-3: #322e47;",
                "--header-bg: #1c1a29;", "--sidebar-bg: #1c1a29;",
                "--surface-modal: #262338;", "--input: #0f0c1b;",
                "--placeholder: #7e8aa0;",
                "--text: #e6dff5;", "--text-2: #c9c4d5;",
                "--muted: #a49dbd;", "--border: #3a3454;",
                "--border-strong: #5b5478;",
                "--an-bar-planned: #8b7fd6;",
                "--an-bar-stroke: #141120;"):
            self.assertIn(token, css)

    def test_light_contrast_values(self):
        # Ratios recomputed here (WCAG 2.1) from the light token values;
        # the full table is asserted in verify1147.js too.
        def lum(hexs):
            h = hexs.lstrip("#")
            r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))

            def f(c):
                return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            r, g, b = f(r), f(g), f(b)
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        def ratio(a, b):
            la, lb = lum(a), lum(b)
            return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)

        def blend(fg, bg, alpha):
            f = [int(fg[i:i + 2], 16) for i in (1, 3, 5)]
            b = [int(bg[i:i + 2], 16) for i in (1, 3, 5)]
            return "#%02x%02x%02x" % tuple(
                round(f[i] * alpha + b[i] * (1 - alpha)) for i in range(3))

        accent_text = "#432d9f"
        for bg in ("#ffffff", "#fdf8ff", "#f7f1ff", "#ece5fb", "#f1ebff",
                   blend("#5b48b8", "#ffffff", 0.14),
                   blend("#5b48b8", "#f1ebff", 0.14)):
            self.assertGreaterEqual(ratio(accent_text, bg), 4.5, bg)
        self.assertGreaterEqual(ratio("#5b6776", "#f1ebff"), 4.5)
        self.assertGreaterEqual(ratio("#5f6f80", "#f7f1ff"), 4.5)
        self.assertGreaterEqual(ratio("#ffffff", "#5b48b8"), 4.5)


class TestPhase1_1148(unittest.TestCase):
    """v1.11.48 — Phase-1 core of the full audit (12 items).

    F2 flush-before-refresh, F1 single 14 h cap, U1 dark danger text,
    CQ-01 Jalali label, I-1 two-number remaining, I-8 sleep guard,
    I-3 «not enough data», P-1 forecast end date, I-4 sim Esc/backdrop,
    P-4 next-box reminder, P-7 shortcuts guide, IA tab rename.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_day_cap_constant_everywhere(self):
        # F1: one DAY_CAP_MIN = 14*60 in app.js and server.py; no
        # leftover 12 h literal in any of the five paths.
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("const DAY_CAP_MIN = 14 * 60;", app)
        self.assertNotIn("> 720", app)
        self.assertNotIn("12 * 60", app)
        self.assertNotIn("Math.min(12,", app)
        self.assertNotIn('max="12"', app)
        srv = self._read("server.py")
        self.assertIn("DAY_CAP_MIN = 14 * 60", srv)
        self.assertIn("if total > DAY_CAP_MIN:", srv)

    def test_server_cap_14h(self):
        # F1, server side: 13 h on a day does NOT trip the warning any
        # more; 15 h does. The kind name stays the historical "over12h".
        st = server.load_state()
        for boxes, want in (
            ([{"id": "b930", "title": "فیزیک ۱", "date": "2026-11-24",
               "start": "09:00", "end": "22:00", "subject": "فیزیک"}], False),
            ([{"id": "b931", "title": "فیزیک ۱", "date": "2026-11-24",
               "start": "08:00", "end": "23:00", "subject": "فیزیک"}], True),
        ):
            prog = {"boxes": boxes, "uid_map": {}, "tombstone_uids": [],
                    "tombstone_box_ids": [], "meta": {}}
            server.save_programme(prog)
            kinds = [i["kind"] for i in
                     server.programme_issues(prog, st, "2026-11-24")]
            self.assertEqual("over12h" in kinds, want, boxes)

    def test_dark_danger_token_aa(self):
        # U1: dark danger text is #e88383 (>= AA on card/surface-2);
        # fills and the light theme are unchanged.
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("--danger: #e88383;", css)
        self.assertIn("--danger-text: #e88383;", css)
        self.assertIn("--danger: #b42318;", css)  # light, unchanged
        self.assertIn("--danger-soft: rgba(224, 110, 110, .13);", css)

        def lum(h):
            r, g, b = (int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))

            def f(c):
                return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            r, g, b = f(r), f(g), f(b)
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        def ratio(a, b):
            la, lb = lum(a), lum(b)
            return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)
        self.assertGreaterEqual(ratio("#e88383", "#201e2d"), 4.5)
        self.assertGreaterEqual(ratio("#e88383", "#262338"), 4.5)

    def test_i18n_new_keys_1148(self):
        # 19 new keys (I-3 reuses the existing anQNotEnough), parity
        # 1270/1270 (1.11.52).
        fa, en = self._i18n_keys()
        for k in ("issLateNight", "heroDoable", "heroDayDone",
                  "dashForecastEarly", "dashForecastLate",
                  "dashForecastRate", "nbReminderToast",
                  "setRemindTitle", "setNextBoxReminder",
                  "setNextBoxReminderNote", "scTitle", "scOpen",
                  "scSearch", "scClose", "scNavigate", "scSelect",
                  "scTick", "scTimer", "scHelp"):
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertEqual(fa, en)

    def test_ia_rename(self):
        src = self._read(os.path.join("public", "i18n.js"))
        self.assertIn('tabOverdue: "عقب‌افتادگی‌ها",', src)
        self.assertIn('tabOverdue: "Backlog",', src)
        self.assertIn('tabAnalytics: "تحلیل",', src)
        self.assertIn('tabAnalytics: "Analysis",', src)
        self.assertNotIn('tabOverdue: "گذشته",', src)
        self.assertNotIn('tabAnalytics: "تاریخچه و تحلیل",', src)

    def test_f2_flush_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("function flushSaves(", "function flushTestbook(",
                       "function runSaveState(", "function runSaveTestbook(",
                       "await flushSaves();", "await flushTestbook();",
                       "savePending = true"):
            self.assertIn(marker, app)

    def test_cq01_jalali_label(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("jalaliLabel(up.date).text", app)
        self.assertNotIn("jalaliText(up.date)", app)

    def test_i1_i8_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("function remainingDoableMinutes(",
                       "function heroRemainingText(", "heroDoable",
                       "heroDayDone", 'kind: "lateNight"',
                       'studyDayMinutes("23:30")', "issLateNight"):
            self.assertIn(marker, app)

    def test_i3_not_enough_data(self):
        # Every gated quality indicator has a «not enough data» branch.
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertGreaterEqual(an.count('t("anQNotEnough")'), 8)

    def test_p1_forecast_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("function forecastEndDate(", "dashForecastEarly",
                       "dashForecastLate", "dashForecastRate",
                       "if (k.title) btn.title = k.title;"):
            self.assertIn(marker, app)

    def test_i4_sim_esc_backdrop(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('if (e.target.id === "simOverlay") exitSim();', app)
        self.assertIn('if (sim && simOv && !simOv.hidden) { exitSim(); return; }',
                      app)

    def test_p4_reminder_markers_and_schema(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("function checkNextBoxReminder(",
                       "checkNextBoxReminder();", "nbReminderToast",
                       "state.nextBoxRemind", "nextBoxReminded",
                       "o.onClick", "onClick: jump"):
            self.assertIn(marker, app)
        # The server schema must accept both new keys, or the toggle
        # and the per-box-per-day map would be dropped on save.
        self.assertIs(common.DEFAULT_STATE["nextBoxRemind"], True)
        self.assertEqual(common.DEFAULT_STATE["nextBoxReminded"], {})
        self.assertIs(common.STATE_KEY_TYPES["nextBoxRemind"], bool)
        self.assertIs(common.STATE_KEY_TYPES["nextBoxReminded"], dict)
        merged = common.merge_state({"nextBoxRemind": False,
                                     "nextBoxReminded": {"b1": "2026-11-26"}})
        self.assertIs(merged["nextBoxRemind"], False)
        self.assertEqual(merged["nextBoxReminded"], {"b1": "2026-11-26"})

    def test_p7_shortcuts_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("function openShortcutsModal(",
                       "function closeShortcutsModal(",
                       'else if (id === "shortcutsModal") closeShortcutsModal();',
                       '"shortcutsModal"', 'e.key === "؟"',
                       "setDone(cur, !isDone(cur))", "timerStart(box.id)"):
            self.assertIn(marker, app)
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="shortcutsModal"', html)
        self.assertIn('id="shortcutsBtn"', html)
        self.assertIn('id="shortcutsBody"', html)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".sc-row", css)


class TestGeometryBook1149(unittest.TestCase):
    """v1.11.49 — new test book «هندسه جامع» (geometry).

    Source: the user's book TOC (~/workspace/user/files/upload.pdf),
    transcribed at ~/workspace/.scratch/geometry-jaame-toc.md.
    11 chapters, 104 exams (آزمون ۱ تا ۱۰۴); each chapter's sections
    are that chapter's exams with their topic names. Chapter 12
    (پاسخنامه کلیدی) is NOT included. Every section total is null and
    the book has no known total — no counts are invented; the user
    enters them later via the per-chapter bulk entry.
    """

    def _load(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return json.load(f)

    def _geom(self, data):
        books = data.get("books", [])
        geom = [b for b in books if b.get("id") == "geom"]
        self.assertEqual(len(geom), 1, "exactly one geom book")
        return geom[0]

    def test_geom_book_in_both_seed_files(self):
        # public/testbook.json and public/testbook-seed.json stay
        # identical (the release ships only the seed; the chat zip
        # ships both).
        for rel in ("public/testbook.json", "public/testbook-seed.json"):
            data = self._load(rel)
            self.assertEqual([b["id"] for b in data["books"]],
                             ["chem", "calc", "phys", "disc", "geom"])
            geom = self._geom(data)
            self.assertEqual(geom["name"], "هندسه جامع")
            self.assertEqual(len(geom["chapters"]), 11)
            secs = [t for c in geom["chapters"] for t in c["topics"]]
            self.assertEqual(len(secs), 104)
            self.assertNotIn("known_total_tests", geom)
            self.assertTrue(all(t.get("tests_total") is None for t in secs),
                            "no section total invented — all null")
            self.assertFalse(any("پاسخنامه" in c["title"]
                                 for c in geom["chapters"]),
                             "chapter 12 (answer key) must not be included")

    def test_geom_exam_numbers_contiguous_and_unique(self):
        data = self._load("public/testbook-seed.json")
        geom = self._geom(data)
        ids, nums = [], []
        for ci, ch in enumerate(geom["chapters"], start=1):
            self.assertEqual(ch["id"], "geom-c%d" % ci)
            self.assertTrue(ch["title"].startswith("فصل "),
                            ch["title"])
            for t in ch["topics"]:
                ids.append(t["id"])
                # Title carries the book's own exam number in Persian
                # digits: «آزمون ۱: …» … «آزمون ۱۰۴: …».
                m = re.match(r"آزمون ([۰-۹]+): ", t["title"])
                self.assertIsNotNone(m, t["title"])
                nums.append(int("".join(
                    str("۰۱۲۳۴۵۶۷۸۹".index(d)) for d in m.group(1))))
        self.assertEqual(sorted(nums), list(range(1, 105)))
        self.assertEqual(len(set(ids)), 104, "duplicate section ids")

    def test_geom_titles_cannot_infer_totals(self):
        # inferTestsTotalFromTitle only fires on «N تست» in a title;
        # no geom title may contain «تست» at all.
        data = self._load("public/testbook-seed.json")
        geom = self._geom(data)
        for ch in geom["chapters"]:
            self.assertNotIn("تست", ch["title"])
            for t in ch["topics"]:
                self.assertNotIn("تست", t["title"])

    def test_geom_wired_into_subject_maps(self):
        # bookOfSubject / bookIdForSubject map هندسه -> geom (same
        # pattern as گسسته -> disc); KNOWN_BOOK_TOTALS stays
        # حسابان 3489 / شیمی 3000 only — no invented geom total, and
        # the excluded گسسته 2110 stays out.
        with open(os.path.join(TREE, "public", "app.js"),
                  encoding="utf-8") as f:
            app = f.read()
        self.assertIn('if (/هندسه/.test(subject)) return "geom";', app)
        self.assertIn('if (s.indexOf("هندسه") >= 0) return "geom";', app)
        self.assertIn('const KNOWN_BOOK_TOTALS = { calc: 3489, chem: 3000 };',
                      app)

    def test_seed_merge_for_existing_v2_files(self):
        # loadAll appends whole seed books missing by id into an
        # existing v2 testbook.json (previously the seed was only
        # consulted for the v1 migration, so an existing v2 file
        # would never see the new book).
        with open(os.path.join(TREE, "public", "app.js"),
                  encoding="utf-8") as f:
            app = f.read()
        self.assertIn("v1.11.49: a new seed book", app)
        self.assertIn("if (!have.has(sb.id)) {", app)
        # The flag must be set BEFORE saveTestbook(): it refuses
        # while !testbookLoaded, so without this the merge would run
        # in memory on every boot but never persist to the file.
        # v1.11.64 (Batch 5, L-DATA4): the merge moved into
        # mergeTestbookSeed(); the call site keeps the same rule.
        self.assertIn("if (mergeTestbookSeed(TESTBOOK, seed)) { testbookLoaded = true; saveTestbook(); }",
                      app)


class TestTodayFix1150(unittest.TestCase):
    """v1.11.50 — Today tab shows ALL tasks + the task-field save crash.

    Part 1: no «show more» on Today — the collapse call is gone from
    renderToday, the list scrolls inside one card (#todayBoxes
    .today-scroll: 560px cap, themed scrollbar, sticky day-tick).
    Part 2: the probe (~/workspace/.scratch/probe1150-crash.js)
    reproduced the reported «edit -> save -> half-built page» with
    7 malformed shapes; the fix is defensive hardening at every
    proven throw site + a renderAll catch, and a flushSaves rename
    (the beacon version shadowed the async F2 one, so F2's fix was
    dead code in production).
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def test_today_no_collapse(self):
        # renderToday must not collapse today's list at all — no
        # attachCollapsible call on the Today element.
        app = self._read(os.path.join("public", "app.js"))
        rt = app[app.index("function renderToday()"):]
        rt = rt[:rt.index("function renderTodayNudges()")]
        self.assertNotIn('attachCollapsible(el, ".part"', rt)
        # The function itself stays for the other lists.
        self.assertIn("function attachCollapsible(", app)

    def test_today_scroll_card(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="todayBoxes" class="today-scroll"', html)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("#todayBoxes.today-scroll {", css)
        self.assertIn("max-height: 560px;", css)
        self.assertIn("#todayBoxes.today-scroll > .day-tick {", css)
        self.assertIn("position: sticky;", css)
        self.assertIn("scrollbar-color: var(--border-strong) transparent;",
                      css)

    def test_render_all_has_catch(self):
        app = self._read(os.path.join("public", "app.js"))
        ra = app[app.index("function renderAll()"):]
        ra = ra[:ra.index("// ---- Summary ----")]
        self.assertIn("} catch (e) {", ra)
        self.assertIn('showToast(t("renderFailed")', ra)
        self.assertIn("renderToday();", ra)

    def test_flush_saves_single_declaration(self):
        # Exactly one async flushSaves; the beacon version is renamed.
        app = self._read(os.path.join("public", "app.js"))
        self.assertEqual(len(re.findall(r"function flushSaves\(", app)), 1)
        self.assertIn("function flushSavesBeacon() {", app)
        self.assertIn('window.addEventListener("pagehide", flushSavesBeacon);',
                      app)
        self.assertNotIn('window.addEventListener("pagehide", flushSaves);',
                         app)

    def test_state_normalizer_present(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function ensureStateMaps() {", app)
        self.assertIn("ensureStateMaps(); // v1.11.50", app)
        # loadAll + refreshDataFromServer + renderAll each call it.
        self.assertGreaterEqual(app.count("ensureStateMaps();"), 3)

    def test_guarded_save_paths(self):
        app = self._read(os.path.join("public", "app.js"))
        # saveBoxTests / setBoxTests normalize a non-dict tests entry.
        self.assertIn('if (!cur || typeof cur !== "object" || Array.isArray(cur)) cur = { completed: 0, correct: 0 };',
                      app)
        # isDone / doneDate / setDone guard a null state.done.
        self.assertIn("return !!(state.done && state.done[b.id]);", app)
        # minutesBetween returns 0 for a null/invalid start or end
        # (v1.11.73, L12: HH:MM validation first, no more coercing a
        # bad side to midnight via parseInt || 0 + overnight wrap).
        self.assertIn("if (!validHHMM(start) || !validHHMM(end)) return 0;",
                      app)
        # testLog iterations skip non-dict entries.
        self.assertIn("if (e && e.d && ids.has(e.topic)", app)
        # linkedTopicIdCached accepts a box object (save paths pass b).
        self.assertIn('linkedTopicIdCached(b), src: "box"', app)

    def test_analytics_null_date_guard(self):
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn("if (!sd) return;", an)

    def test_render_failed_i18n_key(self):
        # The renderAll catch toasts t("renderFailed") — the key must
        # exist in both languages (parity is pinned by the 1393-count
        # tests; here we pin the key itself).
        src = self._read(os.path.join("public", "i18n.js"))
        self.assertIn('renderFailed: "نمایش صفحه با خطا مواجه شد', src)
        self.assertIn('renderFailed: "The page failed to render', src)


class TestAnsariChapter1151(unittest.TestCase):
    """v1.11.51 — new chapter «تکالیف انصاری» in the discrete book.

    User-specified, exactly: ONE chapter «تکالیف انصاری» in disc, 20
    sections, each section = one homework session of استاد انصاری,
    each tests_total = 30 (user-supplied — each session is 30 tests;
    chapter total 20 x 30 = 600 by arithmetic, nothing else invented).
    Section titles use ordinal WORDS, not numerals, exactly per the
    user's example «تکالیف جلسه اول». NO notes/description field was
    added — the user explicitly dropped it («اون توضیحات بیخیال شو
    کامل»); section fields follow the existing topic shape exactly.
    The 1.11.49 seed-merge only added whole seed BOOKS missing by id,
    so a chapter inside an existing book would never arrive — the
    merge now also appends seed CHAPTERS missing by id into existing
    books, without touching existing chapters or any user counts.
    """

    EXPECTED_TITLES = [
        "تکالیف جلسه اول", "تکالیف جلسه دوم", "تکالیف جلسه سوم",
        "تکالیف جلسه چهارم", "تکالیف جلسه پنجم", "تکالیف جلسه ششم",
        "تکالیف جلسه هفتم", "تکالیف جلسه هشتم", "تکالیف جلسه نهم",
        "تکالیف جلسه دهم", "تکالیف جلسه یازدهم", "تکالیف جلسه دوازدهم",
        "تکالیف جلسه سیزدهم", "تکالیف جلسه چهاردهم",
        "تکالیف جلسه پانزدهم", "تکالیف جلسه شانزدهم",
        "تکالیف جلسه هفدهم", "تکالیف جلسه هجدهم",
        "تکالیف جلسه نوزدهم", "تکالیف جلسه بیستم",
    ]

    def _load(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return json.load(f)

    def _ansari(self, data):
        disc = [b for b in data.get("books", []) if b.get("id") == "disc"]
        self.assertEqual(len(disc), 1, "exactly one disc book")
        chs = [c for c in disc[0]["chapters"] if c.get("id") == "disc-c9"]
        self.assertEqual(len(chs), 1, "exactly one disc-c9 chapter")
        return chs[0]

    def test_ansari_chapter_in_both_seed_files(self):
        # public/testbook.json and public/testbook-seed.json stay
        # identical.
        for rel in ("public/testbook.json", "public/testbook-seed.json"):
            data = self._load(rel)
            disc = [b for b in data["books"] if b.get("id") == "disc"][0]
            self.assertEqual(len(disc["chapters"]), 9)
            ch = self._ansari(data)
            self.assertEqual(ch["title"], "تکالیف انصاری")
            self.assertEqual(len(ch["topics"]), 20)
            self.assertEqual([t["title"] for t in ch["topics"]],
                             self.EXPECTED_TITLES)
            self.assertTrue(all(t.get("tests_total") == 30
                                for t in ch["topics"]),
                            "every session is 30 tests, user-supplied")
            self.assertEqual(sum(t["tests_total"] for t in ch["topics"]),
                             600)
            ids = [t["id"] for t in ch["topics"]]
            self.assertEqual(ids, ["disc-c9-s%d" % (i + 1)
                                   for i in range(20)])
            self.assertEqual(len(set(ids)), 20, "duplicate section ids")
            # No invented totals anywhere else in the chapter.
            self.assertNotIn("known_total_tests", disc)

    def test_ansari_titles_use_ordinal_words_not_numerals(self):
        # The user gave the word form («تکالیف جلسه اول»); no section
        # title may carry a numeral, Persian or Latin.
        data = self._load("public/testbook-seed.json")
        ch = self._ansari(data)
        for t in ch["topics"]:
            self.assertNotRegex(t["title"], r"[0-9۰-۹]")

    def test_ansari_sections_follow_existing_topic_shape(self):
        # Exactly the existing topic fields — no new note/description
        # field was added (the user dropped «توضیحات» entirely).
        data = self._load("public/testbook-seed.json")
        ch = self._ansari(data)
        for t in ch["topics"]:
            self.assertEqual(set(t.keys()),
                             {"id", "title", "tests_total",
                              "manual_solved", "manual_correct",
                              "manual_wrong", "mastery", "status", "note"})
            self.assertEqual(t["manual_solved"], 0)
            self.assertEqual(t["manual_correct"], 0)
            self.assertEqual(t["manual_wrong"], 0)
            self.assertEqual(t["mastery"], "")
            self.assertEqual(t["status"], "")
            self.assertEqual(t["note"], "")

    def test_chapter_merge_for_existing_books(self):
        # loadAll appends seed CHAPTERS missing by id into existing
        # books (the 1.11.49 merge only handled whole books).
        with open(os.path.join(TREE, "public", "app.js"),
                  encoding="utf-8") as f:
            app = f.read()
        self.assertIn("v1.11.51: a new seed CHAPTER", app)
        self.assertIn("const haveCh = new Set(book.chapters.map(c => c.id));",
                      app)
        self.assertIn("if (!haveCh.has(sc.id)) {", app)
        # The book-level merge and its save rule stay intact.
        self.assertIn("if (!have.has(sb.id)) {", app)
        # v1.11.64 (Batch 5, L-DATA4): the merge moved into
        # mergeTestbookSeed(); the call site keeps the same rule.
        self.assertIn("if (mergeTestbookSeed(TESTBOOK, seed)) { testbookLoaded = true; saveTestbook(); }",
                      app)
        # KNOWN_BOOK_TOTALS stays حسابان 3489 / شیمی 3000 only — the
        # chapter's 600 is arithmetic from the user's own numbers, not
        # a book total, and the excluded گسسته 2110 stays out.
        self.assertIn('const KNOWN_BOOK_TOTALS = { calc: 3489, chem: 3000 };',
                      app)


class TestPhase2a_1152(unittest.TestCase):
    """v1.11.52 — Phase 2a of the full audit (functional + UI items).

    F3 box-create idempotency (a lost response no longer duplicates the
    box), F4 server guard for reversed time ranges, CQ-02 errorLog cap,
    CQ-03 catch-all 500 JSON in server dispatch, I-2 done-collapse,
    I-5 shared emptyState, I-6 bulk-undo point, I-7 useful-pending
    chip, P-3 sessions log, P-5 printable stage report, P-6 search
    groups, P-8 box swap, UX-7 backlog hours, U2–U13 (contrast,
    spacing scale, density fold, z-index + border tokens).
    Code-quality items (D/DC/MQ/NM) are NOT here — v1.11.53.
    """

    NEW_KEYS_1152 = (
        "doneExpand", "pastDoneViewFull", "pastDoneViewCompact",
        "esTodayHint", "esTodayAction", "esAnHint", "esAnAction",
        "bulkUndo", "bulkUndone", "bulkApplied",
        # v1.11.77 (audit #4, Q-401): "bulkUndoFail" deleted — unused.
        "usefulPendingChip", "sessTodayTitle", "sessAnTitle",
        "sessEmpty", "sessManual", "sessNoBox", "sessColBox",
        "sessColSpan", "sessColReal", "sessColUseful", "sessColEff",
        "stageReportBtn", "stageReportTitle", "stagePrint",
        "stageWeakTopics", "stageNoWeak", "stageNoForecast",
        "stagePrevResults", "stageNoPrev", "stageNoSuggestions",
        "stageColExam", "stageColDate", "cmdkAsgs", "cmdkErrNbs",
        "gsAsg", "gsErrNb", "swapBoxBtn", "swapConfirm", "swapDone",
        "swapNone", "swapFail", "backlogHours", "backlogHoursShort",
        "cmdkLabel", "loadingApp",
    )

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def setUp(self):
        self._reset()

    def tearDown(self):
        self._reset()

    def _fixture(self):
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
            {"id": "b901", "title": "فیزیک: جلسه", "date": "2026-11-24",
             "start": "15:00", "end": "16:30", "subject": "فیزیک"},
        ], "uid_map": {}, "tombstone_uids": [], "tombstone_box_ids": [],
            "meta": {}}
        server.save_programme(prog)
        return prog

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    # ---- F3: box-create idempotency ----
    def test_f3_same_client_id_returns_existing_box(self):
        self._fixture()
        payload = {"title": "مرور شیمی", "date": "2026-11-26",
                   "start": "10:00", "end": "11:30", "subject": "عمومی",
                   "client_id": "cid-test-1152-a"}
        st1, res1 = server.box_api_create(dict(payload))
        self.assertEqual(st1, 200)
        self.assertNotIn("duplicate", res1)
        st2, res2 = server.box_api_create(dict(payload))
        self.assertEqual(st2, 200)
        self.assertTrue(res2.get("duplicate"))
        self.assertEqual(res2["box"]["id"], res1["box"]["id"])
        customs = server.load_state().get("custom_boxes") or []
        self.assertEqual(
            len([b for b in customs
                 if b.get("client_id") == "cid-test-1152-a"]), 1,
            "one box per client_id — the retry must not duplicate")

    def test_f3_client_id_too_long_rejected_and_empty_is_none(self):
        self._fixture()
        st, res = server.box_api_create({
            "title": "x", "date": "2026-11-26", "start": "10:00",
            "end": "11:30", "client_id": "c" * 65})
        self.assertEqual(st, 400)
        self.assertIn("client_id", res["error"])
        st, res = server.box_api_create({
            "title": "بدون کلید", "date": "2026-11-26", "start": "10:00",
            "end": "11:30", "client_id": "   "})
        self.assertEqual(st, 200)
        self.assertIsNone(res["box"].get("client_id"))

    def test_f3_client_id_visible_in_public_list(self):
        self._fixture()
        _, res = server.box_api_create({
            "title": "مرور شیمی", "date": "2026-11-26", "start": "10:00",
            "end": "11:30", "client_id": "cid-test-1152-b"})
        listed = server._public_boxes_list(server.load_programme(),
                                           server.load_state())
        found = [b for b in listed if b["id"] == res["box"]["id"]]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].get("client_id"), "cid-test-1152-b")

    def test_f3_client_create_function_in_app_js(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function createBoxIdempotent(payload) {", app)
        self.assertIn('"cid-" + Date.now().toString(36)', app)
        self.assertIn("client_id", app)

    # ---- F4: server guard for reversed time ranges ----
    def test_f4_reversed_range_rejected_on_create(self):
        self._fixture()
        st, res = server.box_api_create({
            "title": "x", "date": "2026-11-26", "start": "10:00",
            "end": "09:00"})
        self.assertEqual(st, 400)
        self.assertIn("معکوس", res["error"])

    def test_f4_short_overnight_range_still_allowed(self):
        self._fixture()
        st, res = server.box_api_create({
            "title": "شبانه", "date": "2026-11-26", "start": "23:00",
            "end": "01:00"})
        self.assertEqual(st, 200)
        self.assertEqual(res["box"]["start"], "23:00")
        self.assertEqual(res["box"]["end"], "01:00")

    def test_f4_reversed_range_rejected_on_update(self):
        self._fixture()
        st, res = server.box_api_update({
            "id": "b900", "start": "10:00", "end": "09:00"})
        self.assertEqual(st, 400)
        self.assertIn("معکوس", res["error"])

    # ---- CQ-02: errorLog cap ----
    def test_cq02_error_log_capped_at_2000(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertEqual(app.count(
            "if (state.errorLog.length > 2000) state.errorLog.length = 2000;"),
            2, "both unshift sites (errNbAdd + errNbAddMany) cap at 2000")

    # ---- CQ-03: catch-all in server dispatch ----
    def test_cq03_unexpected_handler_error_returns_500_json(self):
        import threading
        from http.server import ThreadingHTTPServer
        real_create = server.box_api_create
        try:
            def boom(payload):
                raise RuntimeError("boom-1152")
            server.box_api_create = boom
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            port = httpd.server_address[1]
            threading.Thread(target=httpd.serve_forever,
                             daemon=True).start()
            try:
                body = json.dumps({"title": "x", "date": "2026-11-26",
                                   "start": "10:00", "end": "11:30"}
                                  ).encode("utf-8")
                req = urllib.request.Request(
                    "http://127.0.0.1:%d/api/boxes/create" % port,
                    data=body, method="POST",
                    headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=10) as r:
                        self.fail("expected a 500, got %d" % r.status)
                except urllib.error.HTTPError as exc:
                    self.assertEqual(exc.code, 500)
                    payload = json.loads(exc.read().decode("utf-8"))
                    self.assertEqual(payload, {"error": "خطای داخلی سرور"})
            finally:
                httpd.shutdown()
                httpd.server_close()
        finally:
            server.box_api_create = real_create

    # ---- I-2 / I-5 / I-6 / I-7 / P-3 / P-5 / P-6 / P-8 / UX-7 markers ----
    def test_i2_done_collapse_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("const PART_EXPANDED = new Set();",
                       "done-compact", "done-mark", "done-expand-btn",
                       "PAST_DONE_COMPACT", "past-done-toggle",
                       "pastDoneViewFull", "pastDoneViewCompact"):
            self.assertIn(marker, app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".part.done-compact {", css)
        self.assertIn(".done-mark {", css)

    def test_i5_shared_empty_state(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("function emptyStateHtml(o) {",
                       "function emptyState(o) {",
                       "function wireEmptyState(container, onAction) {",
                       "emptyState({ title: t(\"noBoxDay\")"):
            self.assertIn(marker, app)
        # Regression (found by verify1152): the Today empty-state action
        # navigated to tab "programme" — not a tab (the tab is "program"),
        # so normalizeRoute fell back to the dashboard and the button
        # went nowhere useful.
        self.assertNotIn('navigate({ tab: "programme" })', app)
        self.assertIn('navigate({ tab: "program" })', app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".empty-state {", css)
        self.assertIn(".es-title {", css)
        self.assertIn(".es-hint {", css)

    def test_i6_bulk_undo_point(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("async function bulkUndoPoint() {",
                       "function bulkUndoToast(point, doneMsg) {",
                       "/api/backup/restore",
                       "bulkUndoPoint()"):
            self.assertIn(marker, app)
        # All four bulk applies capture an undo point.
        self.assertEqual(app.count("bulkUndoPoint()"), 5,
                         "4 call sites + the definition")

    def test_i7_useful_pending_chip(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="usefulPendingChip"', html)
        self.assertIn('class="pill-useful-pending"', html)
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function renderUsefulPendingChip() {", app)
        self.assertIn("function jumpToUsefulPending() {", app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".pill-useful-pending {", css)

    def test_p3_sessions_log(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("function sessionStudyDay(s) {",
                       "function sessionTableHtml(list) {",
                       "function renderTodaySessions(el) {",
                       "sess-details", "sess-table"):
            self.assertIn(marker, app)
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="anSessionsCard"', html)
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn("function anRenderSessions() {", an)

    def test_p5_stage_report(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("function examReadinessBySubject(ex) {",
                       "function examWeakestTopics(ex, n) {",
                       "function examPrevResults(ex) {",
                       "function stageReportHtml(ex) {",
                       "function openStageReport(exId) {",
                       "function closeStageReport() {",
                       "function printStageReport() {",
                       "printing-stage-report",
                       "stageReportBtn"):
            self.assertIn(marker, app)
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="stageReportOverlay"', html)
        self.assertIn('id="stageReportInner"', html)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".stage-report-inner {", css)
        self.assertIn("body.printing-stage-report .app {", css)

    def test_p6_search_covers_assignments_and_error_notebook(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn(
            "return g.boxes.concat(g.exams, g.topics, g.asgs, g.errnbs)"
            ".slice(0, 8);", app)
        self.assertIn('g.asgs.map(r => ({ r, group: "cmdkAsgs" }))', app)
        self.assertIn(
            'g.errnbs.map(r => ({ r, group: "cmdkErrNbs" }))', app)
        self.assertIn('asg: "gsAsg", errnb: "gsErrNb"', app)
        self.assertIn('row.id = "err-row-" + e.id', app)

    def test_p8_swap_box(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("function suggestBoxSwap(b) {",
                       "swap-box-btn", "swapConfirm", "swapDone",
                       "swapNone", "swapFail"):
            self.assertIn(marker, app)

    def test_ux7_backlog_hours(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function backlogCountHours(list) {", app)
        self.assertIn('t("backlogHours", { n: FA(n), h: FA(bh.hours) })',
                      app)
        self.assertIn('FA(bh.hours) + t("backlogHoursShort")', app)
        # Regression (found by verify1152): renderRemaining called
        # backlogCountHours(undonePast) BEFORE the `const undonePast`
        # declaration — a temporal-dead-zone ReferenceError that broke
        # every renderAll (the catch fell back to Today-only). The
        # list must be computed before its first use.
        self.assertLess(
            app.index("const undonePast = allBoxes()"),
            app.index("backlogCountHours(undonePast)"),
            "undonePast must be declared before backlogCountHours reads it")

    # ---- U2–U13 ----
    def test_u2_out_of_programme_days_full_opacity(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertNotIn("opacity: .35", css)
        self.assertIn(".cal-cell:disabled { cursor: default; }", css)
        self.assertIn(".cal-cell .c {", css)
        self.assertIn("color: var(--muted);", css)

    def test_u3_modal_focus_return(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("modalReturnFallback", app)
        self.assertIn("function describeFocusTarget(el) {", app)
        # Regression (found by verify1152, live): a synchronous restore
        # in modalClosed is detached by the popstate re-render that
        # follows an Esc close — the restore must be deferred one task
        # and the target re-queried against the fresh DOM.
        self.assertIn("let modalRestoreTimer = null;", app)
        self.assertIn("modalRestoreTimer = setTimeout(() => {", app)
        self.assertIn("if (openModalBack()) return; // another modal opened meanwhile", app)

    def test_u4_loading_state_on_first_paint(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('data-i18n="loadingApp"', html)
        # v1.11.66 (Batch 7, L-UI7): one static line in each of the 10
        # first-paint containers — the 2 original (#dashKpis, #todayBoxes)
        # plus the 8 heavy-tab containers (#calGrid, #assignmentsList,
        # #bookCardsTb, #remainingList, #examsStart, #calLog,
        # #bkStateVersions, #anKpis). v1.11.80 adds the 11th
        # (#clsTableWrap); v1.11.88 replaces the table with two
        # calendars and keeps the single loading line in #clsCalTop.
        # v1.11.90 adds the 12th (#remindersRoot).
        self.assertEqual(html.count('data-i18n="loadingApp"'), 12)

    def test_u5_palette_dialog_semantics(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn(
            '<div class="cmdk" role="dialog" aria-modal="true" '
            'tabindex="-1" data-i18n-aria="cmdkLabel">', html)
        app = self._read(os.path.join("public", "app.js"))
        self.assertNotIn("Deliberately WITHOUT role=\"dialog\"", app)

    def test_u6_spacing_scale(self):
        css = self._read(os.path.join("public", "styles.css"))
        # v1.11.66 (Batch 7, C1): --s7: 22px had 0 references and was
        # removed; S2 adds --s9: 48px for the 48px page bottom of main.
        self.assertNotIn("--s7:", css)
        self.assertIn("--s9: 48px;", css)
        # Spot-checks: the real scale is used in declarations now.
        # v1.11.94 (Stitch D4): the topbar padding is 0 var(--s8)
        # (24px page padding) now — the old var(--s1) var(--s5) was the
        # pre-redesign topbar padding.
        self.assertIn("padding: 0 var(--s8);", css)
        self.assertIn("gap: var(--s2);", css)
        # 10px/6px have no token and stay literal.
        self.assertIn("10px", css)

    def test_u7_density_folded_and_print_merged(self):
        css = self._read(os.path.join("public", "styles.css"))
        # The density :root override is gone (values live in :root now).
        # v1.11.94 (Stitch D4): the shell tokens are 240px / 56px now
        # (were 232px / 52px) — same assertion, new literal values.
        self.assertNotIn(":root { --sidebar-w: 240px;", css)
        self.assertIn("--sidebar-w: 240px;", css)
        self.assertIn("--topbar-h: 56px;", css)
        # The 52px topbar survives only as the short-viewport rule.
        self.assertIn("@media (max-height: 800px) {", css)
        # Exactly two print blocks: the merged shared one + the
        # dashboard/an-index one (different purpose).
        self.assertEqual(css.count("@media print {"), 2)
        # Former duplicates are single definitions now.
        self.assertEqual(css.count(".book-link-chip {"), 1)
        self.assertEqual(css.count(".link-editor {"), 1)
        # (the 1024px media query has its own .week-strip rule —
        # that one is conditional, not a duplicate definition).
        self.assertEqual(css.count(".week-strip { display: grid;"), 1)
        self.assertNotIn(".week-strip { margin-bottom: 10px; }", css)
        # .part is one definition (was three: two base + density).
        self.assertEqual(css.count(".part {"), 1)
        self.assertIn("position: relative;", css)

    def test_u8_eleven_px_floor(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertNotIn("font-size: 11px", css)
        self.assertIn("font-size: var(--fs-caption)", css)

    def test_u9_zoodbist_contrast(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("--exam-zoodbist: #fc836c;", css)
        self.assertNotIn("--exam-zoodbist: #d9739e;", css)

    def test_u10_topbar_search_on_input_surface(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".topbar-search input {", css)
        block = css[css.index(".topbar-search input {"):
                    css.index("}", css.index(".topbar-search input {"))]
        self.assertIn("background: var(--input);", block)

    def test_u11_disabled_ghost_buttons_use_token(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertNotIn("opacity: .45", css)
        self.assertIn("color: var(--disabled-text);", css)

    def test_u12_z_index_token_scale(self):
        css = self._read(os.path.join("public", "styles.css"))
        for tok in ("--z-sticky: 5;", "--z-nav: 30;", "--z-backdrop: 35;",
                    "--z-sidebar: 40;", "--z-modal: 50;",
                    "--z-palette: 60;", "--z-menu: 80;", "--z-toast: 100;",
                    "--z-focus: 200;"):
            self.assertIn(tok, css)
        # No literal z-index left except the day-tick's local 2
        # (comments stripped first — the :root comment mentions it).
        import re as _re
        css_nc = _re.sub(r"/\*.*?\*/", "", css, flags=_re.S)
        lits = _re.findall(r"z-index:\s*(\d+)", css_nc)
        self.assertEqual(lits, ["2"])

    def test_u13_semantic_border_tokens(self):
        css = self._read(os.path.join("public", "styles.css"))
        for tok in ("--danger-border:", "--orange-border:"):
            self.assertEqual(css.count(tok), 2,
                             "one per theme for %s" % tok)
        # v1.11.66 (Batch 7, C2): --info-border had 0 references and
        # was removed — no definition, no consumer (comments stripped:
        # the removal notes still name the token).
        import re as _re
        css_nc = _re.sub(r"/\*.*?\*/", "", css, flags=_re.S)
        self.assertEqual(css_nc.count("--info-border"), 0)
        self.assertIn("border-color: var(--danger-border);", css)
        self.assertIn("border-color: var(--orange-border);", css)

    def test_i18n_1152_keys_and_parity(self):
        fa, en = self._i18n_keys()
        # v1.11.77 (audit #4, Q-401): bulkUndoFail deleted —
        # unused, so the list is one shorter.
        self.assertEqual(len(self.NEW_KEYS_1152), 45)
        for k in self.NEW_KEYS_1152:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)


class TestUsefulDefault1153(unittest.TestCase):
    """v1.11.53 — useful-time default 100% (user request, 26 Nov 23:45).

    Stopping a timer records the just-stopped session at 100% (no
    prompt any more); ticking a box done with real time recorded and
    no useful yet records useful = real in full. An explicit useful
    value is never overwritten, no-real-time boxes stay «ثبت نشده»,
    and already-completed boxes are not backfilled. The prompt UI
    stays for a pending prompt loaded from an older state, with 100%
    marked as its default chip. No code-quality items (D/DC/MQ/NM)
    here — those are v1.11.54. Live behaviour is covered by
    verify1153.js (jsdom); these tests pin the source markers, the
    version, i18n parity and the server round-trip.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    # v1.11.54: the version/notes pin moved to TestPhase2b_1154, then
    # v1.11.55 moved it to TestPhase3a_1155 (the latest batch owns it).
    # The 1.11.53 useful-default behaviour is
    # still pinned by the marker + round-trip tests below.
    def test_version_is_current(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.63" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.63.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.63"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_timer_stop_records_default_no_prompt(self):
        # v1.11.78 (Real/Useful redesign): the 1.11.53 100% useful fill
        # is REMOVED — a timer stop banks real time only; it never
        # writes useful. The duration default covers useful, so a
        # stopped box is never left «ثبت نشده». (Was: the stop filled
        # the box's remaining room at 100% via `stopped` + room/fill;
        # those markers pinned the fill, which the redesign
        # deliberately removes.)
        src = self._read(os.path.join("public", "app.js"))
        self.assertNotIn("let stopped = null; // v1.11.53", src)
        self.assertNotIn("const room = Math.max(0, timerTotalSeconds(at.boxId) - usefulTotalSeconds(at.boxId));", src)
        self.assertNotIn("const fill = Math.min(room, stopped.seconds || 0);", src)
        self.assertNotIn("if (fill > 0) timerAddUsefulSecs(at.boxId, fill);", src)
        # The stop still banks the real seconds and creates the session.
        self.assertIn("state.actualMinutes[at.boxId] = (state.actualMinutes[at.boxId] || 0) + secs;", src)
        # No prompt is created at a timer stop any more.
        self.assertNotIn("? null : { boxId: at.boxId, seconds: secs };", src)
        self.assertNotIn("state.usefulPrompt = (sessNow", src)

    def test_setdone_default_guards(self):
        # v1.11.78 (Real/Useful redesign): the 1.11.53 tick-done useful
        # fill is REMOVED — ticking a box writes nothing to useful.
        # The duration default covers useful, so a ticked box is never
        # left «ثبت نشده». (Was: the false -> true transition filled
        # useful = real when real was recorded and useful was not;
        # those markers pinned the fill, which the redesign
        # deliberately removes.)
        src = self._read(os.path.join("public", "app.js"))
        self.assertNotIn("if (timerTotalSeconds(b.id) > 0 && usefulTotalSeconds(b.id) <= 0) {", src)
        self.assertNotIn("v1.11.53: useful default 100%", src)
        # setDone still stamps the dated tick on the transition.
        self.assertIn('state.done[b.id] = { d: TODAY }; showToast(t("toastBoxDone"));', src)

    def test_prompt_default_chip(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("up-chip up-chip-default\" data-pct=\"100\"", src)
        self.assertIn("up-chip\" data-pct=\"75\"", src)
        self.assertIn("up-chip\" data-pct=\"50\"", src)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".useful-prompt .up-chip-default { border-color: var(--accent-text); background: var(--accent-soft); }", css)

    def test_no_new_i18n_keys_parity_1393(self):
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)

    def test_useful_prompt_schema_unchanged(self):
        src = self._read(os.path.join("srv", "common.py"))
        self.assertIn('"usefulPrompt": None,', src)
        self.assertIn('"usefulPrompt": (dict, type(None)),', src)

    def test_1152_preservation_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        for marker in ("function renderUsefulPendingChip() {",
                       "function bulkUndoPoint() {",
                       "function stageReportHtml(ex) {",
                       "function createBoxIdempotent(payload) {",
                       "function renderTodaySessions(el) {",
                       "function suggestBoxSwap(b) {"):
            self.assertIn(marker, src)

    def test_server_round_trips_default_useful(self):
        # The server must store a useful value exactly as the client
        # recorded it (warn-only since v1.11.78, never a rewrite).
        data = dict(common.DEFAULT_STATE)
        data["actualMinutes"] = {"b900": 3600}
        data["usefulMinutes"] = {"b900": 3600}
        server.save_state(data)
        loaded = server.load_state()
        self.assertEqual(loaded["usefulMinutes"], {"b900": 3600})
        self.assertEqual(loaded["actualMinutes"], {"b900": 3600})
        # And a box with no useful recorded stays unrecorded.
        data2 = dict(common.DEFAULT_STATE)
        data2["actualMinutes"] = {"b901": 1800}
        data2["usefulMinutes"] = {}
        server.save_state(data2)
        loaded2 = server.load_state()
        self.assertEqual(loaded2["usefulMinutes"], {})


class TestPhase2b_1154(unittest.TestCase):
    """v1.11.54 — Phase 2b of the full audit: code quality ONLY.

    No features, no behaviour changes, no UI changes, no i18n changes.
    D-1/D-2 shared push helpers, D-3 anChartGrid (5 sites — the audit
    counted 3), D-4 shared public-box dicts, D-5 _require_b2, D-6
    _DebouncedWorker, D-7 _finish_update_install, DC-1 dead-code
    removal (31 CSS classes + 2 functions; b-maz/b-school/b-zoodbist
    SKIPPED — live via 'b-' + ex.group), MQ-1 splits (push_to_google
    482 → 238 lines, sanitize_nested_state, partCard, anRenderInsights),
    NM-1 merge_state_update_scoped. Live behaviour is covered by
    verify1154.js (jsdom); these tests pin the source markers, the
    refactored helpers' behaviour, the dead-code absence and the
    version + i18n parity.
    """

    DEAD_CSS = ("acc-line", "bc-name", "bc-val", "book-chip", "book-summary",
                "btn-ghost", "cal-month", "dash-links", "dash-nearest",
                "dash-overdue", "dcount", "dn-label", "dn-meta", "dn-title",
                "dnum", "field-ok", "legacy-block", "num-input", "ok-msg",
                "ovw-exam-col", "ovw-exam-col-title", "ovw-exams-cols",
                "sb-name", "sb-val", "slash", "subj-bar", "wd-badge",
                "wd-count", "wd-date", "wd-name", "week-day")

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    # v1.11.55: the version/notes pin moved to TestPhase3a_1155 (the
    # latest batch owns it).
    def test_i18n_parity_unchanged(self):
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)

    def test_refactored_helpers_exist(self):
        srv = self._read("server.py")
        for marker in ("def _drop_push_link(",
                       "def _push_update_event(",
                       "def _push_deletions(",
                       "def _push_creates_updates(",
                       "def _push_done(",
                       "def _require_b2(self):",
                       "def _finish_update_install(self, staged):",
                       "class PushSync(_DebouncedWorker):",
                       "def _custom_box_dict(cb):",
                       "def _programme_box_dict(pb, ov, tests_total, uid):"):
            self.assertIn(marker, srv)
        self.assertIn("class _DebouncedWorker:",
                      self._read(os.path.join("srv", "common.py")))
        self.assertIn("class CloudSync(_DebouncedWorker):",
                      self._read(os.path.join("srv", "backup.py")))
        for name in ("_sanitize_tests_entries", "_sanitize_edits_overlay",
                     "_sanitize_custom_boxes", "_sanitize_subjects_links_sr",
                     "_sanitize_logs", "_sanitize_id_lists_results"):
            self.assertIn("def {}(data):".format(name),
                          self._read(os.path.join("srv", "common.py")))
        self.assertIn("function anChartGrid(",
                      self._read(os.path.join("public", "analytics.js")))
        self.assertIn("function anComputeInsights(list) {",
                      self._read(os.path.join("public", "analytics.js")))
        self.assertIn("function partCardCollapsed(div, b, idx) {",
                      self._read(os.path.join("public", "app.js")))

    def test_old_merge_name_gone_new_name_live(self):
        for rel in ("server.py", os.path.join("srv", "common.py"),
                    os.path.join("tests", "test_server.py")):
            src = self._read(rel)
            self.assertIsNone(re.search(r"\bmerge_state_update\b", src), rel)
            self.assertIn("merge_state_update_scoped", src)
        # The scoped merge still behaves exactly as before.
        old = {"done": {"b1": True}, "tests": {"b1": {"completed": 2}},
               "usefulMinutes": {"b1": 10}}
        new = {"done": {"b2": False}, "tests": {"b1": {"completed": 5}},
               "usefulMinutes": {"b2": 20}}
        merged = common.merge_state_update_scoped(old, new)
        self.assertEqual(merged["done"], {"b1": True, "b2": False})
        self.assertEqual(merged["tests"]["b1"]["completed"], 5)
        self.assertEqual(merged["usefulMinutes"], {"b2": 20})

    def test_dead_code_absent(self):
        css = self._read(os.path.join("public", "styles.css"))
        for name in self.DEAD_CSS:
            self.assertNotIn("." + name, css, name)
        # The kept half of the subj-bar rules: .an-hbar-fill stays.
        self.assertIn(".an-hbar-fill.subj-math", css)
        # SKIPPED (live): the b-* exam badges built as 'b-' + ex.group.
        for name in ("b-maz", "b-school", "b-zoodbist"):
            self.assertIn(".type-badge." + name, css, name)
        # Dead functions: def only, no callers anywhere.
        self.assertNotIn("_next_day_iso",
                         self._read(os.path.join("srv", "google_sync.py")))
        self.assertNotIn("goToTomorrowInCalendar",
                         self._read(os.path.join("public", "app.js")))
        # The D-5/D-7 guards now live in exactly one place each.
        srv = self._read("server.py")
        self.assertEqual(srv.count("cloud module unavailable"), 1)
        self.assertEqual(srv.count("install_update_zip(staged)"), 1)

    def test_drop_push_link(self):
        emap = {"b1": "e1", "b2": "e2"}
        last = {"b1": {"title": "T"}, "b2": {"title": "U"}}
        done = {"b1": True, "b2": False}
        errors = []
        server._drop_push_link(emap, last, done, errors, "b1", "T")
        self.assertEqual(emap, {"b2": "e2"})
        self.assertEqual(last, {"b2": {"title": "U"}})
        self.assertEqual(done, {"b2": False})
        self.assertEqual(
            errors,
            ["رویداد «T» در گوگل پیدا نشد — پیوندش برداشته شد"])

    def test_push_update_event(self):
        class FakeProvider:
            def __init__(self, mode):
                self.mode = mode

            def update_event(self, eid, body):
                if self.mode == "gone":
                    raise server.GoogleNotFound("gone")
                if self.mode == "error":
                    raise ValueError("boom")

        self.assertEqual(
            server._push_update_event(FakeProvider("ok"), "e1", {}, "T"),
            ("ok", None))
        self.assertEqual(
            server._push_update_event(FakeProvider("gone"), "e1", {}, "T"),
            ("gone", None))
        self.assertEqual(
            server._push_update_event(FakeProvider("error"), "e1", {}, "T"),
            ("error", "به‌روز «T»: boom"))

    def test_custom_and_programme_box_dicts(self):
        cb = {"id": "c1", "title": "تست", "subject": "حسابان",
              "topic": "حد", "date": "2026-11-27", "start": "09:00",
              "end": "10:00", "is_test": True, "tests_total": 30,
              "note": "n", "type": "normal", "client_id": "k1"}
        d = server._custom_box_dict(cb)
        self.assertEqual(d["id"], "c1")
        self.assertEqual(d["tests_total"], 30)
        self.assertTrue(d["is_custom"])
        self.assertIsNone(d["uid"])
        self.assertFalse(d["connected"])
        self.assertEqual(d["client_id"], "k1")
        pb = {"id": "b1", "title": "کلاس", "subject": "فیزیک",
              "topic": "دینامیک", "date": "2026-11-27", "start": "09:00",
              "end": "10:00", "is_test": False, "tests_total": 40,
              "note": "", "type": "class"}
        d = server._programme_box_dict(pb, {"title": "ویرایش"}, 25, "uid1")
        self.assertEqual(d["title"], "ویرایش")
        self.assertEqual(d["tests_total"], 25)
        self.assertFalse(d["is_custom"])
        self.assertTrue(d["connected"])
        d = server._programme_box_dict(pb, {}, 0, None)
        self.assertEqual(d["title"], "کلاس")
        self.assertFalse(d["connected"])
        d = server._programme_box_dict(
            dict(pb, orphaned=True), {}, 0, "uid1")
        self.assertFalse(d["connected"])

    def test_push_to_google_split(self):
        src = self._read("server.py").split("\n")
        start = next(i for i, l in enumerate(src)
                     if l.startswith("def push_to_google("))
        end = next(i for i in range(start + 1, len(src))
                   if src[i].startswith("def note_app_edits("))
        # Was 482 lines at the audit; the three phase-B loops moved out.
        self.assertLess(end - start, 300)
        self.assertGreater(end - start, 150)

    def test_sanitize_helpers_behaviour(self):
        data = dict(common.DEFAULT_STATE)
        data["tests"] = {"b1": {"completed": 3, "correct": 2},
                         "b2": "garbage",
                         "b3": {"completed": -1, "correct": "x"}}
        data["edits"] = {"b1": {"title": "x" * 600, "bogus": 1}}
        data["custom_boxes"] = [{"id": "c1", "title": "  "},
                                {"id": "c2", "title": "ok", "tests_total": -5,
                                 "date": "2026-11-25", "start": "09:00",
                                 "end": "10:30"}]
        data["testLog"] = [{"d": "2026-11-25"}, "garbage"]
        data["examResults"] = {"ex1": {"note": "n" * 6000}}
        out = common.sanitize_nested_state(data)
        self.assertNotIn("b2", out["tests"])
        self.assertNotIn("completed", out["tests"]["b3"])
        self.assertNotIn("bogus", out["edits"]["b1"])
        self.assertEqual(len(out["edits"]["b1"]["title"]), 500)
        self.assertEqual([b["id"] for b in out["custom_boxes"]], ["c2"])
        self.assertNotIn("tests_total", out["custom_boxes"][0])
        self.assertEqual(out["testLog"], [{"d": "2026-11-25"}])
        self.assertEqual(len(out["examResults"]["ex1"]["note"]), 5000)

    def test_debounced_worker(self):
        from srv import backup as backup_mod
        ps = server.PushSync()
        cs = backup_mod.CloudSync()
        self.assertIsInstance(ps, common._DebouncedWorker)
        self.assertIsInstance(cs, common._DebouncedWorker)
        self.assertEqual(ps._wait_timeout, 3600)
        self.assertEqual(cs._wait_timeout, 60)
        self.assertTrue(hasattr(ps, "_event") and hasattr(ps, "_immediate"))
        self.assertTrue(hasattr(cs, "_lock"))
        self.assertEqual(cs.last_synced_sha,
                         {"state": None, "testbook": None, "programme": None})


class TestPhase3a_1155(unittest.TestCase):
    """v1.11.55 — Phase 3a of the full audit: product + UX + performance.

    P-9 exam-week bar, P-10 «از دیروز تا حالا», UX-1 one primary action
    per page, UX-8 global breadcrumb, UX-6 G-prefix navigation, F5 sim
    persistence, F6 Dey builder overlap check, PERF-01/02/03, U14 old
    class names, U15 accent-as-text rule (comment only). The big
    structural items (IA restructure, generalized programme builder,
    cross-stage trends) and PR1/PR2/PR3 are NOT in this version.
    Live behaviour is covered by verify1155.js (jsdom); these tests pin
    the source markers, the sim schema/sanitizer and the version + i18n
    parity.
    """

    # v1.11.63 (Batch 4, L-UI3): yesterdayLine/yesterdayLess/
    # yesterdayMore are gone — the card is titled labeled rows now
    # (yesterdayTitle/yesterdayDoneLbl/yesterdayBacklogLbl/
    # yesterdayLessWord/yesterdayMoreWord); yesterdaySame stays.
    PHASE3A_KEYS = ("simResumed", "deyPreExisting", "deyExistingTag",
                    "exWeekTitle", "exWeekCoverage", "exWeekRemaining",
                    "exWeekSleep", "exWeekReview", "exWeekResultTitle",
                    "exWeekResultBtn", "yesterdaySame", "ux1StartCurrent",
                    "ux1StartResume", "ux1StopTimer", "ux1BestSug",
                    "ux1NearestExam", "scGoHint", "scGoToday", "scGoDash",
                    "scGoProg", "scGoExams", "scGoAnalytics",
                    "scGoRemaining")

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.63" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.63.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.63"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_phase3a_keys_and_parity(self):
        fa, en = self._i18n_keys()
        for k in self.PHASE3A_KEYS:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertEqual(len(self.PHASE3A_KEYS), 23)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)

    def test_sim_schema_and_sanitize(self):
        from srv import common
        self.assertIn("sim", common.DEFAULT_STATE)
        self.assertIsNone(common.DEFAULT_STATE["sim"])
        self.assertEqual(common.STATE_KEY_TYPES["sim"], (dict, type(None)))
        # A valid sim survives the sanitizer untouched.
        good = {"examId": "maz-5", "endsAt": 1795000000000,
                "rows": {"حسابان": {"correct": 3, "wrong": 1, "unanswered": 2}}}
        data = dict(common.DEFAULT_STATE)
        data["sim"] = json.loads(json.dumps(good))
        self.assertEqual(common.sanitize_nested_state(data)["sim"], good)
        # Malformed sims drop to None (never repaired, never kept).
        for bad in ({"endsAt": 1, "rows": {}},
                    {"examId": "maz-5", "rows": {}},
                    {"examId": "maz-5", "endsAt": "soon", "rows": {}},
                    {"examId": "", "endsAt": 1, "rows": {"a": {}}},
                    {"examId": "maz-5", "endsAt": 1, "rows": "nope"},
                    "not-a-dict", 42):
            data = dict(common.DEFAULT_STATE)
            data["sim"] = bad
            self.assertIsNone(common.sanitize_nested_state(data)["sim"],
                              msg=repr(bad))
        # Negative / non-numeric row counts clamp to 0, rows survive.
        data = dict(common.DEFAULT_STATE)
        data["sim"] = {"examId": "maz-5", "endsAt": 1,
                       "rows": {"حسابان": {"correct": -2, "wrong": "x"}}}
        out = common.sanitize_nested_state(data)["sim"]
        self.assertEqual(out["rows"]["حسابان"],
                         {"correct": 0, "wrong": 0, "unanswered": 0})

    def test_sim_client_persistence_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("sim: null,", src)  # client state init
        self.assertIn("function resumeSim()", src)
        self.assertIn("state.sim = { examId, endsAt: sim.endsAt, rows };", src)
        self.assertIn("if (state.sim) { state.sim = null; saveState(); }", src)
        self.assertIn("resumeSim(); // v1.11.55 (F5)", src)

    def test_dey_builder_overlap_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        # Pre-existing boxes seed the day accounting (F6).
        self.assertIn("existingByDay", src)
        self.assertIn("const subjOf = (e) => (e.item ? e.item.subject : e.subject);", src)
        self.assertIn("advancePastExisting", src)
        self.assertIn("preExistingDays", src)
        # The seeded pseudo-entries never become generated boxes.
        # v1.11.62 (Batch 3, م-۱ ب): the filter also excludes the
        # "weekly" pseudo-entries — the F6 rule is unchanged (seeded
        # entries never become generated boxes).
        self.assertIn('byDay[d].filter(e => e.kind !== "existing" && e.kind !== "weekly")', src)
        # The preview shows existing boxes; the apply path reads d.boxes only.
        self.assertIn("deyExistingTag", src)
        self.assertIn("existing: (existingByDay[d] || []).map(b => ({ start: b.start, end: b.end, title: b.title, subject: b.subject }))", src)

    def test_perf01_cal_status_dedupe(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("async function getCalStatus()", src)
        self.assertIn("function invalidateCalStatus()", src)
        # Exactly ONE live fetch of the endpoint (inside the helper).
        self.assertEqual(src.count('fetch("/api/calendar/status")'), 1)
        # All three former call sites route through it.
        self.assertIn("const st = await getCalStatus();", src)
        self.assertGreaterEqual(src.count("getCalStatus()"), 4)
        self.assertGreaterEqual(src.count("invalidateCalStatus();"), 7)

    def test_perf02_timer_tick_cheap(self):
        src = self._read(os.path.join("public", "app.js"))
        m = re.search(r"function updateTimerDisplays\(\) \{(.*?)\n\}\nsetInterval\(updateTimerDisplays, 1000\);",
                      src, re.S)
        self.assertIsNotNone(m, "updateTimerDisplays body not found")
        body = m.group(1)
        # One merged list per tick, shared by chip + pill (comments
        # stripped first — the early-return comment names allBoxes()).
        code = re.sub(r"//[^\n]*", "", body)
        self.assertEqual(code.count("allBoxes()"), 1)
        self.assertNotIn("allBoxes().find", code)
        # No timer: hide both live surfaces and return early.
        self.assertIn("if (!at) {", body)
        self.assertIn("return;", body)
        # The exam-night reminder is gated to once per 60 s.
        self.assertIn("_lastExamNightCheck", body)

    def test_perf03_save_dedupe(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("let lastSentStateBody = null;", src)
        self.assertIn("if (body === lastSentStateBody) {", src)
        self.assertIn("lastSentStateBody = body;", src)

    def test_p9_exam_week_markers(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="dashExamWeek"', html)
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("function renderExamWeek()", src)
        self.assertIn("function examWeekRemainingBoxes(ex)", src)
        self.assertIn("examWeekReviewed", src)
        self.assertIn("renderExamWeek();", src)

    def test_p10_yesterday_markers(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="dashYesterday"', html)
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("function renderYesterdayLine()", src)
        self.assertIn("function fmtHM(secs)", src)
        self.assertIn("renderYesterdayLine();", src)

    def test_ux1_one_primary_per_page(self):
        html = self._read(os.path.join("public", "index.html"))
        # New primaries exist.
        for bid in ("dashStartCurrentBtn", "todayStartCurrentBtn",
                    "pastBestSugBtn", "examsNearestBtn"):
            self.assertIn('id="%s"' % bid, html)
        # Demoted page buttons are plain btn (not btn-primary).
        # v1.11.66 (Batch 7, M1 + خ-۴): bkNowBtn demoted (Settings has
        # one primary: updCheckBtn); asgAddBtn demoted (the Assignments
        # page-primary is asgFirstBtn now).
        # v1.11.82 (UI-audit batch 3, C12): calConnectBtn left this
        # list — it is a kept primary now (see below); the 1.11.66
        # runtime toggle still leaves exactly one lime button.
        for bid in ("dashFocusBtn", "bkSaveBtn",
                    "calImportApplyBtn", "saveKeyBtn", "updInstallFileBtn",
                    "updInstallAutoBtn", "gmTestAllBtn", "anCsvBtn",
                    "bkNowBtn", "asgAddBtn"):
            m = re.search(r'<button class="([^"]*)" id="%s"' % bid, html)
            self.assertIsNotNone(m, bid)
            self.assertNotIn("btn-primary", m.group(1), bid)
        # Merged-section primaries (v1.11.57 IA): the Gemini ask
        # button stays filled accent, but is NOT the page's primary any
        # more — Analytics already has one (anPrintBtn). (bkNowBtn left
        # this group in v1.11.66 — demoted to a plain btn, see above.)
        for bid in ("analyzeBtn",):
            m = re.search(r'<button class="([^"]*)" id="%s"' % bid, html)
            self.assertIsNotNone(m, bid)
            self.assertIn("btn-primary", m.group(1), bid)
            self.assertNotIn("page-primary", m.group(1), bid)
        # Kept primaries carry the page-primary marker.
        # v1.11.66 (Batch 7, خ-۴): asgFirstBtn replaces asgAddBtn here.
        # v1.11.82 (UI-audit batch 3, C12): calConnectBtn joins them —
        # the static HTML marks both calendar buttons primary and the
        # connection-state toggle swaps which one is lime at runtime.
        for bid in ("addBoxBtn", "asgFirstBtn", "calSyncBtn",
                    "calConnectBtn", "updCheckBtn", "anPrintBtn"):
            m = re.search(r'<button class="([^"]*)" id="%s"' % bid, html)
            self.assertIsNotNone(m, bid)
            self.assertIn("btn-primary", m.group(1), bid)
            self.assertIn("page-primary", m.group(1), bid)
        # Modal/form primaries are untouched (their form's own primary).
        for bid in ("efSave", "xfSave", "closeDayApplyBtn", "addSubjectBtn"):
            m = re.search(r'<button class="([^"]*)" id="%s"' % bid, html)
            self.assertIsNotNone(m, bid)
            self.assertIn("btn-primary", m.group(1), bid)
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("function toggleCurrentBoxTimer()", src)
        self.assertIn("function refreshStartCurrentButtons()", src)
        self.assertIn("function wirePagePrimaries()", src)
        # wireOnce(el, handler) registers handler AS the click listener
        # (it receives the event, not the element) — the first draft
        # passed (b) => b.addEventListener(...), which threw on every
        # click; verify1155 caught it live.
        self.assertIn('wireOnce(document.getElementById("dashStartCurrentBtn"), toggleCurrentBoxTimer);', src)
        self.assertNotIn("b.addEventListener(\"click\", toggleCurrentBoxTimer)", src)
        self.assertIn('addCh.className = "btn btn-primary page-primary";', src)
        # fmtHM uses faDigits (FA is Number-based and strips the
        # leading zero; a bare String left Latin minutes — "۱:20").
        self.assertIn("return faDigits(Math.floor(m / 60)", src)

    def test_ux8_breadcrumb_markers(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('<nav id="crumbBar" class="crumb-bar" aria-label="breadcrumb">', html)
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("function renderBreadcrumb()", src)
        self.assertIn("renderBreadcrumb(); // v1.11.55 (UX-8)", src)
        self.assertIn("TAB_CRUMB_KEY", src)

    def test_ux6_g_prefix_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("let gNavArmedAt = 0;", src)
        self.assertIn('t: { tab: "today" }, d: { tab: "dashboard" }, p: { tab: "program" }', src)
        self.assertIn('e: { tab: "exams" }, a: { tab: "analytics" }, b: { tab: "remaining" }', src)
        # v1.11.57 (IA): G and S carry a scroll target.
        self.assertIn('g: { tab: "analytics", scroll: { type: "section", id: "anGeminiTitle" } }', src)
        self.assertIn('s: { tab: "settings" }', src)
        self.assertIn('["G then T", t("scGoToday")]', src)
        self.assertIn('["G then B", t("scGoRemaining")]', src)
        self.assertIn('["G then G", t("scGoGemini")]', src)
        self.assertIn('["G then S", t("scGoSettings")]', src)

    def test_u14_no_btn_lime(self):
        # The only remaining "btn-lime" in the app files is the U14
        # comment documenting the old name; the class itself is gone.
        # (The test file itself mentions the name — it is not counted.)
        total = 0
        for rel in ("public/app.js", "public/index.html",
                    "public/styles.css", "public/analytics.js"):
            total += self._read(rel).count("btn-lime")
        self.assertEqual(total, 1)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".btn-primary {", css)
        for rel in ("public/app.js", "public/index.html",
                    "public/styles.css", "public/analytics.js"):
            self.assertNotIn("v lime", self._read(rel))
            self.assertNotIn("v cyan", self._read(rel))

    def test_u15_accent_never_text(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertNotIn("color: var(--accent)", css)
        self.assertNotIn("color:var(--accent)", css)
        # The rule is recorded where the accent tokens are defined.
        self.assertIn("NEVER use var(--accent)", css)


class TestBulkDelete1156(unittest.TestCase):
    """v1.11.56 — bulk-delete old backlog (direct user request, 27 Nov
    2026: «قبل 30 ابان پاک شن»). Past tab section + confirm modal with a
    live count, backup first, one state POST, one push. The client-side
    matching/count/modal is covered live by verify1156.js (jsdom); these
    tests pin the version + i18n parity + client markers, and the
    server-side bulk push path: several deleted boxes in ONE push delete
    all their Google events, an unresolvable one is recorded and stays
    pending (v1.11.27), and a never-linked one is dropped silently.
    """

    BULK_KEYS = ("bdTitle", "bdNote", "bdCutoffLabel", "bdCount",
                 "bdDateless", "bdEmpty", "bdInvalidDate", "bdDeleteBtn",
                 "bdModalTitle", "bdModalBody", "bdModalBackup",
                 "bdModalDateless", "bdConfirmBtn", "bdResult",
                 "bdResultGoogle", "bdResultGoogleErr",
                 "bdResultGooglePending", "bdBackupFailed")

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.63" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.63.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.63"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_bulkdelete_keys_and_parity(self):
        fa, en = self._i18n_keys()
        for k in self.BULK_KEYS:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertEqual(len(self.BULK_KEYS), 18)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)

    def test_client_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn("let bulkCutoffIso = \"2026-11-21\";", src)
        self.assertIn("function bulkDeleteMatches(cutoffIso) {", src)
        self.assertIn("function renderBulkDeleteSection(wrap) {", src)
        self.assertIn("function openBulkDeleteModal() {", src)
        self.assertIn("function closeBulkDeleteModal() {", src)
        self.assertIn("async function applyBulkDelete() {", src)
        self.assertIn("function applyBoxDeletion(b) {", src)
        self.assertIn("applyBoxDeletion(b);", src)  # deleteBoxById reuses it
        self.assertIn("renderBulkDeleteSection(wrap);", src)
        self.assertIn('id === "bulkDeleteModal") closeBulkDeleteModal();', src)
        self.assertIn("fetch(\"/api/backup/now\", { method: \"POST\" })", src)
        self.assertIn("await flushSaves();", src)
        # v1.11.69 (Audit #2 Batch 2, L18): the bulk-delete push now
        # goes through fetchWithTimeout like the other manual push
        # sites — the bare fetch marker is retired.
        self.assertIn("fetchWithTimeout(\"/api/calendar/push\", { method: \"POST\" })", src)
        self.assertIn("if (!b.date) { dateless.push(b); return; }", src)
        # v1.11.84 (Audit UI Batch 5, P01): the cutoff applies by
        # study day (boxStudyDay, 03:30 boundary), not calendar date.
        self.assertIn("const sd = boxStudyDay(b) || b.date;", src)
        self.assertIn("if (sd < cutoffIso) matched.push(b);", src)
        self.assertIn("bulkDeleteModal", html)
        self.assertIn("bulkDeleteBody", html)
        self.assertIn("bulkDeleteConfirmBtn", html)
        self.assertIn("bulkDeleteCancelBtn", html)

    # --- server-side bulk push ---
    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def tearDown(self):
        self._reset()

    def _state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _fixture_bulk(self, links):
        # links: bid -> uid (None = never linked). @google.com uids
        # resolve through the convention; plain uids do not.
        boxes = []
        uid_map = {}
        for bid, uid in links.items():
            boxes.append({"id": bid, "title": "حسابان: جلسه " + bid,
                          "date": "2026-11-10", "start": "12:30",
                          "end": "14:00", "subject": "حسابان"})
            if uid:
                uid_map[uid] = bid
        prog = {"boxes": boxes, "uid_map": uid_map,
                "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        server.save_push_state({
            "event_map": {}, "ical_map": {}, "created_event_ids": [],
            "last_pushed": {},
            "app_edited_at": {bid: 1000.0 for bid in links},
            "pending": list(links), "done_synced": {}, "last_push": None})
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"access_token": "x", "refresh_token": "y"})

    def _push_with_fake(self):
        calls = []
        real_api = server.google_api
        real_refresh = server.refresh_event_id_map

        def _fake(method, path, body=None):
            calls.append((method, path))
            return {}

        def _empty_refresh(time_min, time_max, base=None):
            return {}
        server.google_api = _fake
        server.refresh_event_id_map = _empty_refresh
        try:
            return server.push_to_google(manual=True), calls
        finally:
            server.google_api = real_api
            server.refresh_event_id_map = real_refresh

    def test_bulk_push_deletes_all_linked_events(self):
        # Three deleted boxes, all resolvable: one push DELETEs all
        # three events and reports ok with no errors.
        self._fixture_bulk({"b901": "ev-901@google.com",
                            "b902": "ev-902@google.com",
                            "b903": "ev-903@google.com"})
        server.save_state(self._state(deleted=["b901", "b902", "b903"]))
        r, calls = self._push_with_fake()
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["summary"]["removed"], 3, r)
        self.assertEqual(r["summary"]["error_count"], 0, r)
        deletes = [p for (m, p) in calls if m == "DELETE"]
        self.assertEqual(len(deletes), 3, calls)
        for ev in ("ev-901", "ev-902", "ev-903"):
            self.assertTrue(any(ev in p for p in deletes), deletes)
        ps = server.load_push_state()
        self.assertEqual(ps.get("pending") or [], [])
        self.assertTrue((ps.get("last_push") or {}).get("ok"))

    def test_bulk_push_mixed_unresolvable_stays_pending(self):
        # Two resolvable + one pull-linked but unresolvable: the two
        # DELETEs still happen, the failure is recorded, and ONLY the
        # unresolvable one stays pending for retry.
        self._fixture_bulk({"b901": "ev-901@google.com",
                            "b902": "ev-902@google.com",
                            "b903": "ev-903-plain"})
        server.save_state(self._state(deleted=["b901", "b902", "b903"]))
        r, calls = self._push_with_fake()
        self.assertFalse(r.get("ok"), r)
        self.assertEqual(r["summary"]["removed"], 2, r)
        self.assertEqual(r["summary"]["error_count"], 1, r)
        deletes = [p for (m, p) in calls if m == "DELETE"]
        self.assertEqual(len(deletes), 2, calls)
        self.assertTrue(any("ev-901" in p for p in deletes), deletes)
        self.assertTrue(any("ev-902" in p for p in deletes), deletes)
        ps = server.load_push_state()
        self.assertEqual(ps.get("pending") or [], ["b903"], ps)
        self.assertIn("b903",
                      (ps.get("last_push") or {}).get("error") or "")
        self.assertIn("ev-903-plain",
                      server.load_programme().get("uid_map") or {})

    def test_bulk_push_unlinked_box_dropped_silently(self):
        # One linked + one never-linked: the linked event is deleted,
        # the unlinked box is dropped with no error and no Google call.
        self._fixture_bulk({"b901": "ev-901@google.com", "b902": None})
        server.save_state(self._state(deleted=["b901", "b902"]))
        r, calls = self._push_with_fake()
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["summary"]["removed"], 1, r)
        self.assertEqual(r["summary"]["error_count"], 0, r)
        deletes = [p for (m, p) in calls if m == "DELETE"]
        self.assertEqual(len(deletes), 1, calls)
        self.assertIn("ev-901", deletes[0])
        ps = server.load_push_state()
        self.assertEqual(ps.get("pending") or [], [])


if __name__ == "__main__":
    unittest.main()


class TestPhase3b_1157(unittest.TestCase):
    """v1.11.57 — Phase 3b of the full audit: IA restructure, 12 tabs -> 10.

    The Gemini tab becomes a section inside «تحلیل» (model selector,
    test lab, saved analyses all still there); the Backup tab becomes a
    section inside «تنظیمات». No feature is removed: the dashboard
    «تحلیل هفته» card, the quick-nav chip and the topbar backup pill
    jump to the merged sections; old #/gemini / #/backup hashes redirect
    there. G-prefix gains G (Gemini section) and S (Settings); testbook
    topic rows gain a «تکالیف این مبحث» link filtering Assignments.
    Live behaviour is covered by verify1157.js (jsdom); these tests pin
    the source markers, the tab structure and the version + i18n parity.
    """

    PHASE3B_KEYS = ("scGoGemini", "scGoSettings", "tbTopicAsgLink",
                    "asgTopicFilter")
    TABS_12 = ["dashboard", "today", "program", "classes",
               "assignments", "testbook", "remaining", "exams",
               "reminders", "calendar", "settings", "analytics"]

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _section(self, html, tab):
        a = html.index('<section id="tab-%s"' % tab)
        b = html.index("</section>", a)
        return html[a:b]

    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.63" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.63.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.63"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_phase3b_keys_and_parity(self):
        fa, en = self._i18n_keys()
        for k in self.PHASE3B_KEYS:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)

    def test_twelve_tabs_no_orphan_tab_ids(self):
        js = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        # The TABS list is exactly the 12 surviving tabs.
        # v1.11.90 adds "reminders" after "exams".
        m = re.search(r"const TABS = \[([^\]]+)\];", js)
        self.assertIsNotNone(m)
        tabs = re.findall(r'"(\w+)"', m.group(1))
        self.assertEqual(tabs, self.TABS_12)
        # Nav + sections: 12 each, no gemini/backup anywhere as a tab.
        # v1.11.66 (Batch 7, Group 13): assignments moved after
        # remaining in the sidebar (روزانه → محتوا group).
        self.assertEqual(re.findall(r'data-tab="(\w+)"', html),
                         ["dashboard", "today", "program", "classes",
                          "remaining", "assignments", "testbook", "exams",
                          "reminders", "analytics", "calendar", "settings"])
        self.assertEqual(len(re.findall(r'<section id="tab-(\w+)"', html)), 12)
        self.assertNotIn('id="tab-gemini"', html)
        self.assertNotIn('id="tab-backup"', html)
        self.assertNotIn('tab: "gemini"', js)
        self.assertNotIn('tab: "backup"', js)
        # The only gemini/backup tab mentions left are the legacy
        # redirect in normalizeRoute + the TABS comment documenting it,
        # and hashToRoute passing the raw segment through so the
        # redirect can see it (an old #/gemini bookmark must not
        # silently become the dashboard inside hashToRoute).
        self.assertIn('r.tab === "gemini"', js)
        self.assertIn('r.tab === "backup"', js)
        self.assertIn('const r = { tab: seg[0] || "dashboard" };', js)

    def test_gemini_section_inside_analytics(self):
        html = self._read(os.path.join("public", "index.html"))
        an = self._section(html, "analytics")
        # v1.11.82 (UI-audit batch 3, L29): geminiModelSaveBtn is gone —
        # the select auto-saves; the rest of the section is unchanged.
        for el in ("anGeminiTitle", "geminiModelSelect", "geminiModelCustom",
                   "geminiModelStatus",
                   "geminiListModelsBtn", "geminiModelsList",
                   "geminiQuestion", "analyzeBtn", "geminiOut", "gmLabBox",
                   "gmTestAllBtn", "gmTestSort", "gmTestList"):
            self.assertIn('id="%s"' % el, an, el)
        # UX-1: the Analytics page keeps exactly one .page-primary
        # (the print button); the Gemini ask button is filled, not primary.
        self.assertEqual(an.count("page-primary"), 1)
        self.assertIn('id="anPrintBtn"', an)
        m = re.search(r'<button[^>]*id="analyzeBtn"[^>]*>', an)
        self.assertIsNotNone(m)
        self.assertNotIn("page-primary", m.group(0))

    def test_backup_section_inside_settings(self):
        html = self._read(os.path.join("public", "index.html"))
        st = self._section(html, "settings")
        for el in ("setBackupTitle", "bkNowBtn", "bkDataDir", "bkLocalInfo",
                   "bkCloudInfo", "bkConflictBox", "bkStateVersions",
                   "bkTbVersions", "bkCloudVersions", "bkEndpoint",
                   "bkBucket", "bkKeyId", "bkAppKey", "bkSaveBtn",
                   "bkTestBtn", "bkClearBtn", "bkB2Status"):
            self.assertIn('id="%s"' % el, st, el)
        # UX-1: the Settings page keeps exactly one .page-primary
        # (the update check); «بکاپ الان» is filled, not primary.
        self.assertEqual(st.count("page-primary"), 1)
        self.assertIn('id="updCheckBtn"', st)
        m = re.search(r'<button[^>]*id="bkNowBtn"[^>]*>', st)
        self.assertIsNotNone(m)
        self.assertNotIn("page-primary", m.group(0))

    def test_g_prefix_and_shortcuts_guide(self):
        js = self._read(os.path.join("public", "app.js"))
        self.assertIn('g: { tab: "analytics", scroll: { type: "section", id: "anGeminiTitle" } }', js)
        self.assertIn('s: { tab: "settings" }', js)
        self.assertIn('["G then G", t("scGoGemini")]', js)
        self.assertIn('["G then S", t("scGoSettings")]', js)
        self.assertIn('navigate({ tab: "analytics", scroll: { type: "section", id: "anGeminiTitle" } })', js)
        self.assertIn('navigate({ tab: "settings", scroll: { type: "section", id: "setBackupTitle" } })', js)

    def test_topic_assignments_link(self):
        js = self._read(os.path.join("public", "app.js"))
        self.assertIn("bt-topic-asg-jump", js)
        self.assertIn("let asgTopicFilter = null;", js)
        self.assertIn('list.filter(({ box: b }) => linkedTopicId(b) === asgTopicFilter)', js)
        self.assertIn('t("tbTopicAsgLink")', js)
        self.assertIn('t("asgTopicFilter"', js)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".asg-filter-bar", css)


class TestPhase3c_1158(unittest.TestCase):
    """v1.11.58 — Phase 3c of the full audit: the LAST two Phase 3 items.

    (1) Generalized programme builder: the Dey wizard becomes the
    next-stage builder — any exam window (Dey, Bahman, Esfand…) with the
    same engine (budget + school exams + user rules). The user picks the
    target exams, a date range and the subjects; the plan previews with
    per-day load vs the cap and pre-existing boxes, and nothing is
    created until Apply. The Maz 7+8 Dey flow is unchanged (the Dey
    preset — prefix, school range and wording — is passed inline to
    buildStagePlan; the thin buildDeyPlan wrapper was removed in
    v1.11.70, L22).
    (2) Cross-stage per-subject trends in Analytics: one column per Maz
    stage, one row per subject — done-rate, useful time and pace per
    stage from real dated ticks, with a done-rate delta vs the previous
    stage; no-data stages show «—», never zeros. The exam per-subject
    table also gains coverage (attempted ÷ budget questions).
    Live behaviour is covered by verify1158.js (jsdom); these tests pin
    the source markers, the Dey wrapper and the version + i18n parity.
    """

    # v1.11.59: the 3 dead cross-stage keys (anCrossStageDone,
    # anCrossStageStage, anCrossStagePaceUnit) were removed from i18n.js
    # — they were never called via t() — so only the 12 live keys remain.
    PHASE3C_KEYS = ("stageNoSchool", "stageStartLabel", "stageEndLabel",
                    "stageSubjectsLabel", "stageBadRange", "stageDayCap",
                    "stageNoSubjects", "anCrossStageTitle", "anCrossStageNote",
                    "anCrossStageUseful",
                    "anCrossStagePace",
                    "anCrossStageCov")
    TABS_12 = ["dashboard", "today", "program", "classes",
               "assignments", "testbook", "remaining", "exams",
               "reminders", "calendar", "settings", "analytics"]

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.63" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.63.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.63"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_phase3c_keys_and_parity(self):
        fa, en = self._i18n_keys()
        for k in self.PHASE3C_KEYS:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertEqual(len(self.PHASE3C_KEYS), 12)
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)

    def test_generalized_builder_markers(self):
        js = self._read(os.path.join("public", "app.js"))
        self.assertIn("function buildStagePlan(opts) {", js)
        self.assertIn("function stageUpcomingExams() {", js)
        self.assertIn("function stageDefaultCheckedIds() {", js)
        self.assertIn('id="stageStartInput"', js)
        self.assertIn('id="stageEndInput"', js)
        self.assertIn('id="stageSubjects"', js)
        self.assertIn('t("stageBadRange")', js)
        self.assertIn('t("stageDayCap"', js)
        self.assertIn('const schoolKey = opts.schoolWarningKey || "stageNoSchool";', js)
        self.assertIn('id: "custom-stage-" + base + "-" + (n++),', js)
        # The wizard builds through the generalized planner, never the
        # Dey-only path.
        # v1.11.62 (Batch 3, م-۱ ب): the build call also carries the
        # weekly classes.
        # v1.11.84 (Audit UI Batch 5, C08): and the Dey warning key —
        # the wizard names the 13 Dey school exams, not the generic
        # stage warning.
        self.assertIn("deyPlan = buildStagePlan({ exams: ids, dailyHours: hours, start, end, subjects, weeklyClasses: stageWeeklyClasses.slice(), schoolWarningKey: \"deyMissingSchool\" });", js)

    def test_dey_wrapper_removed(self):
        # v1.11.70 (L22): the thin buildDeyPlan wrapper is gone — the
        # Dey preset (prefix, school range, warning key) is passed
        # inline to buildStagePlan by the caller. The wizard already
        # built through buildStagePlan directly (see the test above);
        # the Maz 7+8 byte-identical check (dey-compare-1162.js) now
        # calls buildStagePlan with the Dey preset inline.
        js = self._read(os.path.join("public", "app.js"))
        self.assertNotIn("function buildDeyPlan(", js)
        self.assertNotIn("buildDeyPlan({", js)
        # The wizard button still uses the deyOpen key (verify1130 pins
        # the line) and the modal still uses the deyTitle key.
        self.assertIn('deyBtn.textContent = t("deyOpen")', js)
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('data-i18n="deyTitle"', html)

    def test_cross_stage_markers(self):
        js = self._read(os.path.join("public", "analytics.js"))
        self.assertIn("function anCrossStageStages() {", js)
        self.assertIn("function anCrossStageTable() {", js)
        self.assertIn('anCard(t("anCrossStageTitle"), anCrossStageTable(), true)', js)
        self.assertIn('t("anCrossStageCov")', js)
        self.assertIn('t("anCrossStageNote")', js)
        # Coverage reads the subject's budget total, never invents one.
        self.assertIn('const total = bEntry && typeof bEntry.questions === "number" ? bEntry.questions : null;', js)

    def test_twelve_tabs_still(self):
        js = self._read(os.path.join("public", "app.js"))
        m = re.search(r"const TABS = \[([^\]]+)\];", js)
        self.assertIsNotNone(m)
        tabs = re.findall(r'"(\w+)"', m.group(1))
        self.assertEqual(tabs, self.TABS_12)


class TestI18nCleanup1159(unittest.TestCase):
    """v1.11.59 — i18n hygiene only: remove 3 dead keys left over from
    1.11.58 (anCrossStageDone, anCrossStageStage, anCrossStagePaceUnit).
    They were present in fa+en but never called via t() anywhere, so the
    cross-stage trends card (which uses only the live keys) is unchanged.
    No behaviour change of any kind.
    """

    DEAD_KEYS = ("anCrossStageDone", "anCrossStageStage",
                 "anCrossStagePaceUnit")
    LIVE_CROSS_STAGE_KEYS = ("anCrossStageTitle", "anCrossStageNote",
                             "anCrossStageUseful", "anCrossStagePace",
                             "anCrossStageCov")

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_dead_keys_absent_both_languages(self):
        fa, en = self._i18n_keys()
        for k in self.DEAD_KEYS:
            self.assertNotIn(k, fa)
            self.assertNotIn(k, en)

    def test_dead_keys_absent_from_source(self):
        src = self._read(os.path.join("public", "i18n.js"))
        for k in self.DEAD_KEYS:
            self.assertNotIn(k, src)

    def test_live_cross_stage_keys_intact(self):
        fa, en = self._i18n_keys()
        for k in self.LIVE_CROSS_STAGE_KEYS:
            self.assertIn(k, fa)
            self.assertIn(k, en)
        js = self._read(os.path.join("public", "analytics.js"))
        for k in self.LIVE_CROSS_STAGE_KEYS:
            self.assertIn('t("%s")' % k, js)

    def test_parity_1366(self):
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)

    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.63" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.63.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.63"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")


class TestBatch1_1160(unittest.TestCase):
    """v1.11.60 — Batch 1 «عددهای درست»: Groups 01+03 of the grouped audit.

    (1) F7 (High, release blocker): the 100% useful fill at timer stop
    now computes its room at BOX level, capped at the stopped session's
    seconds. (2) L-PERF1: flushSavesBeacon never beacons while the same
    kind of POST is in flight. (3) PR3: the server replaces a stored
    activeTimer only for the same session or a later-started one.
    (4) خ-۷: beforeunload warns only while a timer runs. (5) M-DATA3:
    custom boxes without a real date or valid HH:MM times are dropped
    by server sanitize + client ensureStateMaps; minutesBetween
    coerces garbage to 0. (6) L-DATA1: box_api_delete removes a custom
    row; purgeBoxState clears useful/sessions/testLog. (7) L-DATA2:
    _preserve_corrupt uses ms + counter. (8) L-DATA3: atomic_write
    fsyncs the directory. Live behaviour is covered by verify1160.js
    (jsdom) and verify1160_driver.py; these tests pin the markers,
    the merge/sanitize behaviour and the version + i18n parity.
    """

    def tearDown(self):
        server.save_state(dict(common.DEFAULT_STATE))

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.63" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.63.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.63"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_parity_1366_new_key(self):
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)
        self.assertIn("tmLeaveWhileRunning", fa)
        self.assertIn("tmLeaveWhileRunning", en)

    # ---------- F7 ----------
    def test_f7_box_level_room_markers(self):
        # v1.11.78 (Real/Useful redesign): the F7 box-level room
        # computation is GONE with the 1.11.53 100% useful fill it
        # served — a timer stop banks real only and never fills useful.
        # The session-level room it replaced stays absent too.
        js = self._read(os.path.join("public", "app.js"))
        self.assertNotIn("Math.max(0, timerTotalSeconds(at.boxId) - usefulTotalSeconds(at.boxId))", js)
        self.assertNotIn("Math.min(room, stopped.seconds || 0)", js)
        self.assertNotIn("const room = (stopped.seconds || 0) - (stopped.useful || 0);", js)
        # The BUG-038 back-fill (useful recorded while the timer ran
        # lands on the new session) is kept.
        self.assertIn("sess.useful = Math.min(sess.seconds || 0, undist);", js)

    # ---------- L-PERF1 + خ-۷ ----------
    def test_lperf1_beacon_guard_markers(self):
        js = self._read(os.path.join("public", "app.js"))
        self.assertIn("let savePostInFlight = false;", js)
        self.assertIn("let tbPostInFlight = false;", js)
        self.assertIn("if (!inFlight && navigator.sendBeacon(", js)
        # v1.11.67 (PR1): the beacon bodies carry the seq now
        # (_seq/_full/_beacon — sendBeacon cannot set headers).
        self.assertIn('post("/api/state", JSON.stringify(Object.assign({}, state, {_seq: serverSeq, _full: true, _beacon: true})), savePostInFlight);', js)
        self.assertIn('post("/api/testbook", JSON.stringify(Object.assign({}, TESTBOOK, {_seq: tbServerSeq, _full: true, _beacon: true})), tbPostInFlight);', js)

    def test_beforeunload_only_while_timer_runs(self):
        js = self._read(os.path.join("public", "app.js"))
        self.assertIn('window.addEventListener("beforeunload"', js)
        self.assertIn("if (!state.activeTimer) return;", js)
        self.assertIn('e.returnValue = t("tmLeaveWhileRunning");', js)

    # ---------- PR3 ----------
    def _timer(self, box, started, session, status="running"):
        return {"boxId": box, "startedAt": started,
                "sessionStartedAt": session, "status": status}

    def test_pr3_stale_timer_kept(self):
        old = {"activeTimer": self._timer("b1", 2000, 2000),
               "actualMinutes": {}}
        new = {"activeTimer": self._timer("b2", 1000, 1000)}
        merged = common.merge_state_update_scoped(old, new)
        self.assertEqual(merged["activeTimer"], old["activeTimer"])

    def test_pr3_newer_timer_accepted(self):
        old = {"activeTimer": self._timer("b1", 1000, 1000),
               "actualMinutes": {}}
        new = {"activeTimer": self._timer("b2", 3000, 3000)}
        merged = common.merge_state_update_scoped(old, new)
        self.assertEqual(merged["activeTimer"], new["activeTimer"])

    def test_pr3_same_session_pause_and_resume_accepted(self):
        old = {"activeTimer": self._timer("b1", 1000, 1000),
               "actualMinutes": {}}
        paused = {"activeTimer": self._timer("b1", None, 1000, "paused"),
                  "actualMinutes": {}}
        paused["activeTimer"]["accumulated"] = 300
        merged = common.merge_state_update_scoped(old, paused)
        self.assertEqual(merged["activeTimer"], paused["activeTimer"])
        resumed = {"activeTimer": self._timer("b1", 5000, 1000),
                   "actualMinutes": {}}
        merged2 = common.merge_state_update_scoped(
            {"activeTimer": paused["activeTimer"], "actualMinutes": {}},
            resumed)
        self.assertEqual(merged2["activeTimer"], resumed["activeTimer"])

    def test_pr3_null_guard_still_intact(self):
        old = {"activeTimer": self._timer("b171", 1000, 1000),
               "actualMinutes": {"b171": 100}}
        stale_null = {"activeTimer": None, "actualMinutes": {"b171": 100}}
        merged = common.merge_state_update_scoped(old, stale_null)
        self.assertEqual(merged["activeTimer"], old["activeTimer"])
        stopped_null = {"activeTimer": None, "actualMinutes": {"b171": 250}}
        merged2 = common.merge_state_update_scoped(old, stopped_null)
        self.assertIsNone(merged2["activeTimer"])

    # ---------- M-DATA3 ----------
    def test_mdata3_sanitize_drops_bad_custom_boxes(self):
        merged = common.merge_state({"custom_boxes": [
            {"id": "c-good", "title": "good", "date": "2026-11-27",
             "start": "09:00", "end": "10:30"},
            {"id": "c-nodate", "title": "no date", "date": None,
             "start": "09:00", "end": "10:30"},
            {"id": "c-badtime", "title": "bad time", "date": "2026-11-27",
             "start": "99:99", "end": "xx"},
            {"id": "c-baddate", "title": "bad date", "date": "2026-13-40",
             "start": "09:00", "end": "10:30"},
            {"id": "c-overnight", "title": "overnight ok",
             "date": "2026-11-27", "start": "23:00", "end": "01:00"},
            {"id": "c-notitle", "title": "  ", "date": "2026-11-27",
             "start": "09:00", "end": "10:30"},
        ]})
        self.assertEqual([b["id"] for b in merged["custom_boxes"]],
                         ["c-good", "c-overnight"])

    def test_mdata3_bad_box_dropped_on_save(self):
        st = dict(common.DEFAULT_STATE)
        st["custom_boxes"] = [
            {"id": "c-bad", "title": "bad", "date": None,
             "start": None, "end": None},
            {"id": "c-good", "title": "good", "date": "2026-11-27",
             "start": "09:00", "end": "10:30"},
        ]
        server.save_state(st)
        loaded = server.load_state()
        self.assertEqual([b["id"] for b in loaded["custom_boxes"]],
                         ["c-good"])

    def test_mdata3_client_markers(self):
        js = self._read(os.path.join("public", "app.js"))
        self.assertIn("function isValidBoxDate(s) {", js)
        self.assertIn("function isValidBoxTime(s) {", js)
        self.assertIn("isValidBoxDate(b.date) && isValidBoxTime(b.start) && isValidBoxTime(b.end)", js)
        self.assertIn('.split(":").map(v => parseInt(v, 10));', js)
        self.assertIn("if (mins < 0) mins = 0;", js)

    # ---------- L-DATA1 ----------
    def test_ldata1_box_api_delete_removes_custom_row(self):
        st = dict(common.DEFAULT_STATE)
        st["custom_boxes"] = [
            {"id": "custom-1", "title": "t1", "date": "2026-11-27",
             "start": "09:00", "end": "10:30"},
            {"id": "custom-2", "title": "t2", "date": "2026-11-27",
             "start": "11:00", "end": "12:00"},
        ]
        server.save_state(st)
        status, _payload = server.box_api_delete({"id": "custom-1"})
        self.assertEqual(status, 200)
        loaded = server.load_state()
        self.assertEqual([b["id"] for b in loaded["custom_boxes"]],
                         ["custom-2"])
        # The tombstone stays: a later pull can never resurrect it.
        self.assertIn("custom-1", loaded["deleted"])

    def test_ldata1_box_api_delete_unknown_is_404(self):
        status, _payload = server.box_api_delete({"id": "custom-nope"})
        self.assertEqual(status, 404)

    def test_ldata1_purge_clears_useful_sessions_testlog(self):
        js = self._read(os.path.join("public", "app.js"))
        self.assertIn('delete state.usefulMinutes[id];', js)
        self.assertIn("state.timerSessions = state.timerSessions.filter(s => !s || s.boxId !== id);", js)
        self.assertIn("state.testLog = state.testLog.filter(x => !x || x.box !== id);", js)

    # ---------- L-DATA2 ----------
    def test_ldata2_preserve_corrupt_two_in_one_second(self):
        d = tempfile.mkdtemp(prefix="sf-preserve-")
        try:
            p = os.path.join(d, "state.json")
            with open(p, "w", encoding="utf-8") as f:
                f.write("{bad json")
            dst1 = common._preserve_corrupt(p)
            dst2 = common._preserve_corrupt(p)
            self.assertIsNotNone(dst1)
            self.assertIsNotNone(dst2)
            self.assertNotEqual(dst1, dst2)
            self.assertTrue(os.path.isfile(dst1))
            self.assertTrue(os.path.isfile(dst2))
        finally:
            for f in os.listdir(d):
                os.unlink(os.path.join(d, f))
            os.rmdir(d)

    # ---------- L-DATA3 ----------
    def test_ldata3_atomic_write_fsyncs_directory(self):
        src = self._read(os.path.join("srv", "common.py"))
        self.assertIn("os.fsync(dfd)", src)
        d = tempfile.mkdtemp(prefix="sf-atomic-")
        try:
            p = os.path.join(d, "w.json")
            common.atomic_write_json(p, {"a": 1})
            with open(p, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"a": 1})
        finally:
            for f in os.listdir(d):
                os.unlink(os.path.join(d, f))
            os.rmdir(d)


class TestBatch2_1161(unittest.TestCase):
    """v1.11.61 — Batch 2 «ذخیره امن»: Groups 02+04 of the grouped audit.

    (1) M-DATA2: book-level merge in save_testbook (books absent from
    the body are preserved from disk). (2) L-PERF2: testbook saves
    serialized on tbSaveQueue. (3) L-DATA5: localBoxId() with a random
    suffix; createBoxIdempotent retries the recovery GET once.
    (4) L-PERF8: POST /api/state returns only {"ok": true}.
    (5) F8: bulkUndoPoint reads /api/backup/list as the flat array the
    server returns. (6) M-DATA1: flushSaves() returns a success
    boolean; bulk delete restores on failure. (7) M-UI7/L-UI6/L-UI8:
    Remaining tab reorder + collapse. (8) L-UI9: backup rows show
    Jalali date + size. PR1 is NOT fixed here (decision-only).
    Live behaviour is covered by verify1161.js (jsdom) and
    verify1161_driver.py; these tests pin the markers, the merge and
    the version + i18n parity.
    """

    def tearDown(self):
        server.save_state(dict(common.DEFAULT_STATE))
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            server.save_testbook(json.load(f))

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _seed_tb(self):
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.63" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.63.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.63"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_parity_1366_new_keys(self):
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)
        self.assertIn("bdDeleteFailed", fa)
        self.assertIn("bdDeleteFailed", en)
        self.assertIn("pastCollapseAll", fa)
        self.assertIn("pastCollapseAll", en)

    # ---------- M-DATA2: book-level merge ----------
    def test_mdata2_merge_preserves_absent_books(self):
        tb = self._seed_tb()
        server.save_testbook(json.loads(json.dumps(tb)))
        # A body with ONLY the calc book, one count changed.
        body = {"books": [json.loads(json.dumps(
            next(b for b in tb["books"] if b["id"] == "calc")))]}
        body["books"][0]["chapters"][0]["topics"][0]["tests_total"] = 58
        server.save_testbook(body)
        loaded = server.load_testbook()
        self.assertEqual(len(loaded["books"]), len(tb["books"]))
        calc = next(b for b in loaded["books"] if b["id"] == "calc")
        self.assertEqual(calc["chapters"][0]["topics"][0]["tests_total"], 58)
        # Every other book is preserved byte-identical from disk.
        for bid in ("chem", "phys", "disc", "geom"):
            self.assertEqual(
                next(b for b in loaded["books"] if b["id"] == bid),
                next(b for b in tb["books"] if b["id"] == bid))

    def test_mdata2_merge_missing_book_survives_live(self):
        httpd, base = self._serve()
        try:
            tb = self._seed_tb()
            st, _ = self._req(base, "POST", "/api/testbook", tb)
            self.assertEqual(st, 200)
            # A body without geom: the merge must keep it, and the
            # POST response itself must reflect the merged data.
            body = {"books": [b for b in tb["books"] if b["id"] != "geom"]}
            st, saved = self._req(base, "POST", "/api/testbook", body)
            self.assertEqual(st, 200)
            # v1.11.71 (audit #2, L13): the 200 body is slim
            # ({"ok": true}) — the stored testbook is read via GET.
            self.assertEqual(saved, {"ok": True})
            st, loaded = self._req(base, "GET", "/api/testbook")
            self.assertEqual(st, 200)
            self.assertIn("geom", [b["id"] for b in loaded["books"]])
            self.assertEqual(len(loaded["books"]), len(tb["books"]))
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_mdata2_merge_caveat_comment(self):
        src = self._read(os.path.join("srv", "repository.py"))
        self.assertIn("deliberately deleted book", src)
        self.assertIn("PR1", src)

    # ---------- L-PERF2: serialized testbook saves ----------
    def test_lperf2_tb_save_queue_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("let tbSaveQueue = Promise.resolve();", app)
        self.assertIn(
            "tbSavePromise = tbSaveQueue = tbSaveQueue.then(async () => {",
            app)
        self.assertNotIn("tbSavePromise = (async () => {", app)

    # ---------- L-PERF8: slim POST /api/state response ----------
    def test_lperf8_state_post_returns_ok_only(self):
        httpd, base = self._serve()
        try:
            st, payload = self._req(base, "POST", "/api/state",
                                    {"done": {"b1": {"d": "2026-11-26"}}})
            self.assertEqual(st, 200)
            self.assertEqual(payload, {"ok": True})
            # ...and the save itself still landed.
            st, state = self._req(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(state["done"]["b1"], {"d": "2026-11-26"})
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- F8: bulk undo point reads the array shape ----------
    def test_f8_backup_list_shape_live(self):
        server.save_state(dict(common.DEFAULT_STATE))
        httpd, base = self._serve()
        try:
            st, _ = self._req(base, "POST", "/api/backup/now", {})
            self.assertEqual(st, 200)
            st, payload = self._req(base, "GET", "/api/backup/list")
            self.assertEqual(st, 200)
            # The shape bulkUndoPoint reads: versions is a flat ARRAY
            # (the F8 bug was reading it as {"state": [...]}).
            self.assertIsInstance(payload["versions"], list)
            self.assertTrue(any(v.get("kind") == "state"
                                for v in payload["versions"]))
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_f8_bulk_undo_point_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn(
            "const entries = (Array.isArray(j && j.versions) ? j.versions : [])",
            app)
        self.assertIn(
            '.filter(v => v && v.kind === "state" && v.verified !== false);',
            app)
        self.assertNotIn("(((j && j.versions) || {}).state || [])", app)

    # ---------- M-DATA1: flushSaves reports success ----------
    def test_mdata1_flush_saves_status_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        # v1.11.71 (audit #2, L15): the initial value is false — "no
        # save ever attempted" must never read as success.
        self.assertIn("let lastSaveOk = false;", app)
        self.assertIn("return lastSaveOk;", app)
        self.assertEqual(app.count("const savedOk = await flushSaves();"), 2,
                         "applyBulkDelete + applyReversePlan")
        self.assertIn('bulkDeleteResult = t("bdDeleteFailed");', app)
        self.assertIn('bulkUndoToast(undoPoint, !savedOk ? t("toastNotSaved")',
                      app)

    # ---------- L-DATA5: local fallback ids + GET retry ----------
    def test_ldata5_local_box_id_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function localBoxId() {", app)
        self.assertEqual(app.count('"custom-" + Date.now()'), 1,
                         "only the localBoxId definition builds a bare Date.now id")
        self.assertGreaterEqual(app.count("localBoxId()"), 5,
                                "definition + 4 fallback sites")
        self.assertIn(
            "if (attempt === 0) await new Promise(r => setTimeout(r, 500));",
            app)

    # ---------- M-UI7 / L-UI6 / L-UI8: Remaining tab ----------
    def test_remaining_tab_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('det.className = "card bulk-delete-details";', app)
        self.assertEqual(app.count("renderBulkDeleteSection(wrap)"), 2,
                         "definition + the end-of-tab call only")
        self.assertIn("det.open = i < 3;", app)
        self.assertIn('collapseBtn.id = "pastCollapseAllBtn";', app)
        self.assertIn('t("pastCollapseAll")', app)
        self.assertIn('actionLabel: t("esAnAction"),', app)
        self.assertNotIn(
            "undoneList.innerHTML = '<p class=\"muted\">' + t(\"anReviewPastEmpty\") + '</p>';",
            app)

    # ---------- L-UI9: backup row id ----------
    def test_lui9_backup_row_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn(
            'const label = fmtBackupTsJalali(v.ts_iso) || (v.file || "");',
            app)
        self.assertIn('class="bk-file" title="', app)
        self.assertNotIn(
            "'<span class=\"bk-file\">' + esc(v.file) + '</span>'", app)

    # ---------- PR1 stays decision-only ----------
    def test_pr1_not_widened(self):
        # PR1 stays decision-only in this batch: the state merge keys
        # are unchanged, and no seq/ETag design was smuggled in.
        self.assertEqual(set(common._MERGED_STATE_KEYS),
                         {"done", "tests", "edits", "actualMinutes",
                          "tests_total"})
        self.assertNotIn("daysDone", common._MERGED_STATE_KEYS)


class TestBatch3_1162(unittest.TestCase):
    """v1.11.62 — Batch 3 «دی‌ماه آماده»: Groups 05+08 of the grouped audit.

    (1) M-UI2: sticky .modal-foot on the stage-builder modal.
    (2) ب-۲: spacing rule checked in the rules card. (3) ب-۴: the
    post-programme banner is a card with a build button + Maz 7
    countdown. (4) ب-۹: the daily-general check runs to programme
    end. (5) م-۱ stage builder v2 (code only — no Dey school exams
    invented): school-exam mornings free, boxes from 13:00; weekly
    classes placed first; spacing check on the output. (6) ب-۵ + م-۳
    «دفتر خواب»: every-other-night error-review row, one shared sleep
    field, sleepLog state key, sleep-vs-efficiency Analytics card.
    The seed still carries the old violations (pinned below) — the
    live calendar is the source of truth. PR1 is NOT fixed here
    (decision-only; the seq/ETag design is v1.11.67).
    Live behaviour is covered by verify1162.js (jsdom) and
    verify1162_driver.py; these tests pin the markers, the schema,
    the seed violations and the version + i18n parity.
    """

    def tearDown(self):
        server.save_state(dict(common.DEFAULT_STATE))
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            server.save_testbook(json.load(f))

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    # ---------- version + i18n ----------
    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.63" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.63.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.63"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_parity_1366_new_keys(self):
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)
        # v1.11.77 (audit #4, Q-401): "rlSpacingOk" deleted — unused.
        for k in ("rlSpacing", "rlSpacingGap",
                  "rlSpacingNone", "rlGoToWeek", "rlNoGeneralCount",
                  "postProgBuild", "postProgDaysLeft", "stageSchoolDay",
                  "stageWeeklyTitle", "stageWeeklyAdd", "stageWeeklyClass",
                  "stageWeeklyBad", "stageWeeklySkipped",
                  "stageWeeklyFrom", "stageWeeklyTo",
                  "stageSpacingTitle", "stageSpacingOk",
                  "stageSpacingSuggest", "cdReviewTitle", "cdReviewOpen",
                  "cdReviewed", "cdSleepTonight", "cdWakeToday",
                  "sleepRemindToast", "anSleepTitle", "anSleepHigh",
                  "anSleepLow", "anSleepAvg", "anSleepLate", "anSleepSame",
                  "anSleepDuration", "anSleepNote"):
            self.assertIn(k, fa)
            self.assertIn(k, en)

    # ---------- sleep state schema ----------
    def test_sleep_keys_in_schema_and_defaults(self):
        self.assertEqual(common.STATE_KEY_TYPES["sleepLog"], dict)
        self.assertEqual(common.STATE_KEY_TYPES["sleepReminded"], dict)
        self.assertEqual(common.STATE_KEY_TYPES["lastErrorReview"],
                         (str, type(None)))
        self.assertEqual(common.DEFAULT_STATE["sleepLog"], {})
        self.assertEqual(common.DEFAULT_STATE["sleepReminded"], {})
        self.assertIsNone(common.DEFAULT_STATE["lastErrorReview"])

    def test_sleep_sanitize_keeps_valid_drops_bad(self):
        st = dict(common.DEFAULT_STATE)
        st["sleepLog"] = {
            "2026-11-26": {"sleep": "00:30", "wake": "11:30"},
            "2026-11-25": {"sleep": "25:99", "wake": "11:00"},
            "not-a-date": {"sleep": "23:00"},
            "2026-11-24": "garbage",
            "2026-11-23": {"sleep": "23:45"},
        }
        st["lastErrorReview"] = "yesterday"
        common.sanitize_nested_state(st)
        self.assertEqual(st["sleepLog"]["2026-11-26"],
                         {"sleep": "00:30", "wake": "11:30"})
        # The bad time is dropped, the good wake survives.
        self.assertEqual(st["sleepLog"]["2026-11-25"], {"wake": "11:00"})
        self.assertNotIn("not-a-date", st["sleepLog"])
        self.assertNotIn("2026-11-24", st["sleepLog"])
        self.assertEqual(st["sleepLog"]["2026-11-23"], {"sleep": "23:45"})
        self.assertIsNone(st["lastErrorReview"])

    def test_sleep_late_window_is_0100_to_0559(self):
        """م-۳: 'late' is the small hours (01:00-05:59) — a 23:30 bedtime
        is an EARLY night (timeToMinutes('23:30') is 1410, so a naive
        '> 60' test wrongly called it late)."""
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn("m >= 60 && m < 360", an)
        self.assertNotIn("timeToMinutes(log[d].sleep) > 60 ? late : early", an)

    def test_sleep_keys_survive_live_state_roundtrip(self):
        httpd, base = self._serve()
        try:
            body = dict(common.DEFAULT_STATE)
            body["sleepLog"] = {"2026-11-26": {"sleep": "00:30",
                                                "wake": "11:30"}}
            body["sleepReminded"] = {"2026-11-26": True}
            body["lastErrorReview"] = "2026-11-25"
            st, _ = self._req(base, "POST", "/api/state", body)
            self.assertEqual(st, 200)
            st, loaded = self._req(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(loaded["sleepLog"],
                             {"2026-11-26": {"sleep": "00:30",
                                             "wake": "11:30"}})
            self.assertEqual(loaded["sleepReminded"],
                             {"2026-11-26": True})
            self.assertEqual(loaded["lastErrorReview"], "2026-11-25")
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- م-۱ data: no Dey school exams invented ----------
    def test_school_exams_untouched_no_dey_invented(self):
        with open(os.path.join(TREE, "public", "exams.json"),
                  encoding="utf-8") as f:
            exams = json.load(f)["exams"]
        self.assertEqual(len(exams), 35)
        school = [e for e in exams if e.get("group") == "school"]
        self.assertEqual([e["id"] for e in school],
                         ["sch-calc", "sch-lit", "sch-chem"])
        self.assertEqual([e["date"] for e in school],
                         ["2026-12-05", "2026-12-09", "2026-12-12"])
        self.assertFalse(any(e["date"] >= "2026-12-22"
                             for e in school))

    # ---------- seed violations pinned (first-boot warning) ----------
    def test_seed_violations_pinned(self):
        # The seed programme violates its own rules (the grouped
        # audit's data item): 18 max-2-parts violations and 1 day
        # over the 14 h cap, so dayIssues DOES warn on first boot.
        # The corrected programme lives only in the live Google
        # Calendar — the seed is never rebuilt from here.
        with open(os.path.join(TREE, "public", "data.json"),
                  encoding="utf-8") as f:
            boxes = json.load(f)["boxes"]
        self.assertEqual(len(boxes), 318)
        from collections import Counter, defaultdict
        from datetime import date as _date, timedelta as _td

        def _sd(b):
            dt = _date.fromisoformat(b["date"])
            if b.get("start", "00:00") < "03:30":
                dt -= _td(days=1)
            return dt.isoformat()

        def _mins(a, b):
            def _m(t):
                h, mm = t.split(":")
                return int(h) * 60 + int(mm)
            return _m(b) - _m(a)
        per = defaultdict(list)
        for b in boxes:
            per[_sd(b)].append(b)
        over2 = 0
        over14 = 0
        gen = {"زبان انگلیسی", "ادبیات", "عربی", "دینی", "زبان", "فارسی"}
        nogen = 0
        for bs in per.values():
            for n in Counter(x["subject"] for x in bs).values():
                if n > 2:
                    over2 += 1
            if sum(_mins(x["start"], x["end"]) for x in bs) > 840:
                over14 += 1
            if sum(_mins(x["start"], x["end"]) for x in bs
                   if x["subject"] in gen) < 30:
                nogen += 1
        self.assertEqual(over2, 18)
        self.assertEqual(over14, 1)
        self.assertGreaterEqual(nogen, 20)

    # ---------- markers ----------
    def test_batch3_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        an = self._read(os.path.join("public", "analytics.js"))
        html = self._read(os.path.join("public", "index.html"))
        # M-UI2: static sticky footer, buttons out of the step-2 body.
        self.assertIn('id="deyFoot"', html)
        self.assertIn('id="deyBackBtn"', html)
        self.assertIn('id="deyApplyBtn"', html)
        self.assertIn('document.getElementById("deyFoot").hidden = false;',
                      app)
        self.assertNotIn("'<button class=\"btn\" id=\"deyBackBtn\">'", app)
        # ب-۲: pure spacing check.
        self.assertIn("function spacingViolations(sessionDays, examDays)",
                      app)
        self.assertIn("const SPEC_SUBJECTS = SUBJECTS.filter", app)
        self.assertIn("function spacingSessionDays(boxes)", app)
        # ب-۴: banner card + button.
        self.assertIn('id="postProgBuildBtn"', app)
        self.assertIn("openDeyWizard", app)
        # م-۱: school mornings from 13:00, weekly classes, spacing out.
        self.assertIn("schoolExamDays.has(d) ? 13 * 60 : 11 * 60 + 30",
                      app)
        self.assertIn("let stageWeeklyClasses = [];", app)
        self.assertIn('kind: "weekly"', app)
        self.assertIn("stageSpacingTitle", app)
        # ب-۵ + م-۳: review night, shared sleep field, reminder.
        self.assertIn("isReviewNight", app)
        self.assertIn('id="cdSleepInput"', app)
        self.assertIn('id="cdWakeInput"', app)
        self.assertIn("function checkSleepReminder()", app)
        self.assertIn("setInterval(checkSleepReminder, 30000);", app)
        self.assertIn("sleepLog", app)
        # م-۳: Analytics card.
        self.assertIn("function anSleepCard()", an)
        self.assertIn('anCard(t("anSleepTitle"), anSleepCard(), true)', an)
        # PR1 caveat recorded on the new sleep keys.
        self.assertIn("PR1", open(os.path.join(
            TREE, "srv", "common.py"), encoding="utf-8").read())

    # ---------- PR1 stays decision-only ----------
    def test_pr1_not_widened(self):
        # PR1 stays decision-only in this batch: the state merge keys
        # are unchanged, and no seq/ETag design was smuggled in.
        self.assertEqual(set(common._MERGED_STATE_KEYS),
                         {"done", "tests", "edits", "actualMinutes",
                          "tests_total"})
        self.assertNotIn("daysDone", common._MERGED_STATE_KEYS)
        self.assertNotIn("sleepLog", common._MERGED_STATE_KEYS)


class TestBatch4_1163(unittest.TestCase):
    """v1.11.63 — Batch 4 «آزمون، داشبورد و امروز»: Groups 06+07 of the
    grouped audit.

    (1) PR5: the budget editor's deletes (subtopic, subject, chapter,
    topic) ask first + a 5-second «بازگردانی» undo toast; the
    stats-modal subject delete was verified already guarded (confirm
    + 5s undo, v1.11.41). (2) م-۴: after an exam result is saved, a
    toast names the weakest subject (most wrong answers) + the
    compensation plan's box count, with «مشاهده و اعمال» applying it
    through the I-6 undo point. (3) م-۵ «هدف مرحله‌ای»: an adjustable
    target % (default 80%) per subject in the stage report; the
    exam-week bar shows the subject furthest below target. Targets
    are percentages only — no rank/taraz estimation ever. (4) M-UI4:
    the «ثبت نتیجه» bar gets a «بعداً» button (hides until a result
    is recorded). (5) L-UI3: «از دیروز تا حالا» has a title + four
    labeled rows; the backlog delta is «کمتر/بیشتر» in success/
    warning colour, not an arrow. (6) L-UI4: SVG pin/moon icons in
    the exam-week bar, a «محل:» label, and the review checkbox reads
    «مرور بودجه آزمون را انجام دادم». (7) ب-۳: the next-exam KPI
    shows the forecast verdict + required pace. (8) ب-۱۰: a ticked
    box's test fields collapse to one summary line; the manual
    minute fields hide; the one-line row shows the test numbers.
    (9) Dashboard declutter: «دسترسی سریع» removed; «هفته در برابر
    هفته قبل» and «رکوردهای شخصی» moved to Analytics; «۳ روز آینده»
    is «فردا»; the Today summary card is per-subject details and the
    hero keeps the live day numbers. (10) خ-۱ «شروع روز»: the first
    undone box today + its timer + what comes after. (11) خ-۲: after
    a tick in the Today view, focus moves to the next undone box
    (smooth scroll only when out of view + 2.5s highlight). (12)
    خ-۳: the test counter is a +/− stepper with «همه درست» / «نیمی
    درست» quick buttons; the typing field stays. (13) م-۷ «کلاس
    زنده»: an optional «لینک کلاس» field in the edit modal (class
    boxes only; local-only, never pre-filled, never sent to the
    calendar), a «ورود به کلاس» button 15 minutes before the class,
    and a 15-minute reminder «کلاس زنده شروع می‌شود». PR1 is NOT
    fixed here (decision-only; the seq/ETag design is v1.11.67).
    Live behaviour is covered by verify1163.js (jsdom) and
    verify1163_driver.py; these tests pin the markers, the schema,
    the version + i18n parity.
    """

    def tearDown(self):
        server.save_state(dict(common.DEFAULT_STATE))
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            server.save_testbook(json.load(f))

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    # ---------- version + i18n ----------
    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.63" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.63.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.63"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_parity_1393_new_keys(self):
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1393)
        self.assertGreaterEqual(len(en), 1393)
        self.assertEqual(fa, en)
        for k in ("exCompToast", "exCompToastAction", "exTargetLabel",
                  "exTargetGapShort", "exWeekTargetGap",
                  "exWeekTargetTests", "exSubDelConfirm", "exSubDeleted",
                  "exBudgetDelConfirm", "exBudgetDeleted",
                  "exWeekResultLater", "yesterdayTitle",
                  "yesterdayDoneLbl", "yesterdayBacklogLbl",
                  "yesterdayLessWord", "yesterdayMoreWord",
                  "exWeekVenue", "dashKpiPace", "sdStartDay", "sdAfter",
                  "sdAllDone", "boxTestsSummary",
                  "boxTestsSummaryTotal", "stepAllCorrect",
                  "stepHalfCorrect", "nbLiveClassToast", "classJoinBtn",
                  "classLinkLabel", "classLinkPh", "classLinkBad",
                  "daySubjTitle"):
            self.assertIn(k, fa)
            self.assertIn(k, en)
        # The four removed keys are gone in both languages; the
        # no-change text stays.
        for k in ("yesterdayLine", "yesterdayLess", "yesterdayMore",
                  "dashQuickNav"):
            self.assertNotIn(k, fa)
            self.assertNotIn(k, en)
        self.assertIn("yesterdaySame", fa)
        self.assertIn("yesterdaySame", en)

    # ---------- new state schema ----------
    def test_exam_targets_and_class_links_in_schema_and_defaults(self):
        self.assertEqual(common.STATE_KEY_TYPES["examTargets"], dict)
        self.assertEqual(common.STATE_KEY_TYPES["classLinks"], dict)
        self.assertEqual(common.DEFAULT_STATE["examTargets"], {})
        self.assertEqual(common.DEFAULT_STATE["classLinks"], {})

    def test_exam_targets_sanitize_keeps_valid_drops_bad(self):
        st = dict(common.DEFAULT_STATE)
        st["examTargets"] = {
            "maz-5": {"شیمی": 90, "حسابان": 80, "فیزیک": 150,
                      "هندسه": -5, "گسسته": "high"},
            "maz-6": "garbage",
            "maz-7": {},
        }
        common.sanitize_nested_state(st)
        self.assertEqual(st["examTargets"]["maz-5"]["شیمی"], 90)
        self.assertEqual(st["examTargets"]["maz-5"]["حسابان"], 80)
        # Out of range is clamped, never dropped; a non-number is.
        self.assertEqual(st["examTargets"]["maz-5"]["فیزیک"], 100)
        self.assertEqual(st["examTargets"]["maz-5"]["هندسه"], 0)
        self.assertNotIn("گسسته", st["examTargets"]["maz-5"])
        self.assertNotIn("maz-6", st["examTargets"])
        self.assertNotIn("maz-7", st["examTargets"])

    def test_class_links_sanitize_keeps_valid_drops_bad(self):
        st = dict(common.DEFAULT_STATE)
        st["classLinks"] = {
            "box-1": "https://meet.example.com/abc",
            "box-2": "http://class.example.ir/live",
            "box-3": "meet.example.com/abc",
            "box-4": "ftp://files.example.com/x",
            "box-5": 42,
            "box-6": "https://" + "x" * 600,
        }
        common.sanitize_nested_state(st)
        self.assertEqual(st["classLinks"]["box-1"],
                         "https://meet.example.com/abc")
        self.assertEqual(st["classLinks"]["box-2"],
                         "http://class.example.ir/live")
        # No scheme, wrong scheme, non-string, over-long: all dropped.
        # A link is never guessed or repaired.
        for bid in ("box-3", "box-4", "box-5", "box-6"):
            self.assertNotIn(bid, st["classLinks"])

    def test_new_keys_survive_live_state_roundtrip(self):
        httpd, base = self._serve()
        try:
            body = dict(common.DEFAULT_STATE)
            body["examTargets"] = {"maz-5": {"شیمی": 90}}
            body["classLinks"] = {"box-1": "https://meet.example.com/abc"}
            st, _ = self._req(base, "POST", "/api/state", body)
            self.assertEqual(st, 200)
            st, loaded = self._req(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(loaded["examTargets"],
                             {"maz-5": {"شیمی": 90}})
            self.assertEqual(loaded["classLinks"],
                             {"box-1": "https://meet.example.com/abc"})
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- markers ----------
    def test_batch4_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        an = self._read(os.path.join("public", "analytics.js"))
        html = self._read(os.path.join("public", "index.html"))
        css = self._read(os.path.join("public", "styles.css"))
        # PR5: confirm + 5-second undo on the budget editor's deletes.
        self.assertIn('t("exSubDelConfirm"', app)
        self.assertIn('t("exBudgetDelConfirm"', app)
        self.assertIn('showToast(t("exSubDeleted")', app)
        self.assertIn('showToast(t("exBudgetDeleted")', app)
        # م-۴: the compensation toast right after the result save.
        self.assertIn('t("exCompToast"', app)
        self.assertIn('t("exCompToastAction"', app)
        self.assertIn("examCompensationPlan(ex)", app)
        self.assertIn("applyExamPlan(plan)", app)
        # م-۵: targets + distance line.
        self.assertIn("function examTarget(exId, subject) {", app)
        self.assertIn("function examTargetDistance(ex) {", app)
        self.assertIn("sr-target-input", app)
        self.assertIn("exw-target", app)
        self.assertIn('t("exWeekTargetGap"', app)
        # No rank/taraz estimation in the target code — targets are
        # percentages only (standing ban).
        tgt = app[app.index("function examTarget("):
                  app.index("// ---------- Exam-week bar")]
        self.assertNotIn("taraz", tgt)
        self.assertNotIn("rank", tgt)
        # M-UI4: «بعداً» on the result bar + dismissal cleared on save.
        self.assertIn('t("exWeekResultLater"', app)
        self.assertIn("resultDismissed", app)
        self.assertIn("delete state.examPack[ex.id].resultDismissed",
                      app)
        # L-UI3: titled card + labeled rows + word delta.
        self.assertIn('t("yesterdayTitle"', app)
        self.assertIn("yest-delta", app)
        self.assertIn('t("yesterdayLessWord"', app)
        self.assertIn('t("yesterdayMoreWord"', app)
        self.assertNotIn("yesterdayLine", app)
        # L-UI4: SVG icons + venue label.
        self.assertIn("function exwSvg(kind) {", app)
        self.assertIn('t("exWeekVenue"', app)
        self.assertNotIn("📍", app)
        self.assertNotIn("🛏", app)
        # ب-۳: verdict under the next-exam KPI.
        self.assertIn("dk-verdict", app)
        self.assertIn("function nextExamVerdictText(ex) {", app)
        self.assertIn('t("dashKpiPace"', app)
        # ب-۱۰: collapsed test summary + edit toggle + hidden minutes.
        self.assertIn("TESTS_EDIT_OPEN", app)
        self.assertIn("tests-summary", app)
        self.assertIn("tests-edit-btn", app)
        self.assertIn("tests-hide-btn", app)
        # خ-۱: «شروع روز» card.
        self.assertIn("function renderStartDayCard() {", app)
        self.assertIn('id="dashStartDay"', html)
        self.assertIn(".start-day-card {", css)
        # خ-۲: focus moves to the next undone box — guarded to the
        # Today view only (the tick's own card is in view there).
        self.assertIn("PENDING_NEXT_FOCUS", app)
        self.assertIn('currentTab === "today"', app)
        self.assertIn("next-focus", app)
        self.assertIn("scrollIntoView({ behavior: \"smooth\"", app)
        self.assertIn(".part.next-focus {", css)
        # خ-۳: stepper + quick buttons; the typing field stays.
        self.assertIn("step-minus", app)
        self.assertIn("step-plus", app)
        self.assertIn("step-all-correct", app)
        self.assertIn("step-half-correct", app)
        self.assertIn(".step-wrap {", css)
        self.assertIn(".tests-quick {", css)
        # م-۷: class link (local-only) + join button + 15-min reminder.
        self.assertIn('id="efClassLinkRow"', html)
        self.assertIn("function boxClassLink(b) {", app)
        self.assertIn("function classJoinVisible(b) {", app)
        self.assertIn('t("classJoinBtn"', app)
        self.assertIn('t("nbLiveClassToast"', app)
        self.assertIn('t("classLinkBad"', app)
        # The link is never sent to /api/boxes/update (whitelisted
        # fields only) — the save payload has no classLink key.
        self.assertNotIn("classLink", app[app.index(
            'const upd = { id, title, subject, date, start, end, note, type: boxType, tests_total: total };'):
            app.index('const upd = { id, title, subject, date, start, end, note, type: boxType, tests_total: total };') + 200])
        # Dashboard declutter: quick nav gone; the two cards live in
        # Analytics now; «۳ روز آینده» is «فردا».
        self.assertNotIn("dashQuickNav", app)
        self.assertNotIn("dashWeekVs", app)
        self.assertNotIn("dashPersonalBest", app)
        self.assertIn('id="anWeekVsCard"', html)
        self.assertIn('id="anPersonalBestCard"', html)
        # v1.11.81 (Audit UI Batch 2, H04): the week-vs card now takes
        # the Analytics shared-filtered box ids (null = no filter).
        self.assertIn("renderWeekVsCard(sharedActive ? new Set(sharedList.map(b => b.id)) : null);", an)
        self.assertIn("renderPersonalBests(sharedActive ? sharedList : null);", an)
        self.assertIn('data-i18n="dashNext3"', html)
        self.assertIn("for (let i = 1; i <= 1; i++) {", app)
        self.assertNotIn("for (let i = 1; i <= 3; i++) {", app)
        self.assertNotIn(".weekvs-card {", css)
        self.assertNotIn(".pb-card {", css)
        self.assertNotIn("day-pvu", css)
        self.assertNotIn("day-pvu", app)

    # ---------- PR1 stays decision-only ----------
    def test_pr1_not_widened(self):
        # PR1 stays decision-only in this batch: the state merge keys
        # are unchanged, and no seq/ETag design was smuggled in.
        self.assertEqual(set(common._MERGED_STATE_KEYS),
                         {"done", "tests", "edits", "actualMinutes",
                          "tests_total"})
        self.assertNotIn("daysDone", common._MERGED_STATE_KEYS)
        self.assertNotIn("examTargets", common._MERGED_STATE_KEYS)
        self.assertNotIn("classLinks", common._MERGED_STATE_KEYS)


class TestBatch5_1164(unittest.TestCase):
    """v1.11.64 — Batch 5 «تکالیف، کتاب تست و تحلیل»: Groups 09+10 of
    the grouped audit.

    (1) M-UI6: every assignment-form control has a real <label>.
    (2) L-DATA4: the seed merge (extracted as mergeTestbookSeed) also
    appends new topics inside an existing chapter; existing counts
    never touched. (3) ب-۶: the Assignments tab gets its own filter
    bar — subject + status + title search. (4) ب-۸: a live
    data-completeness meter in the Testbook tab + one line in
    Analytics, with a jump to the first topic without a count.
    (5) م-۲: the per-chapter bulk grid (already built) gains a paste
    mode — «عنوان مبحث: تعداد» lines land on the grid inputs,
    unmatched lines reported, never guessed. (6) The assignment →
    testbook return link was verified already present — no duplicate
    built. (7) L-UI2: the Gemini question is a <textarea rows="3">,
    the duplicated inner <h3> is gone, the model select auto-saves
    on change. (8) L-UI5: the cross-stage table's first column is
    sticky. (9) م-۶: a weekly report card on the dashboard (current
    week Sat–Fri; on Saturdays the week just ended) with a print
    button. (10) م-۸: a «ارسال به تلگرام» button on the weekly card
    sends only that report, only on click, via a new server endpoint
    (token server-side only). (11) خ-۶: a sticky bar above Analytics.
    PR1 is NOT fixed here (decision-only; the seq/ETag design is
    v1.11.67). PR7 is recorded for the next audit (no code).
    Live behaviour is covered by verify1164.js (jsdom) and
    verify1164_driver.py; these tests pin the markers, the schema,
    the version + i18n parity, and the Telegram endpoints.
    """

    def tearDown(self):
        server.save_state(dict(common.DEFAULT_STATE))
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            server.save_testbook(json.load(f))
        # The Telegram token test writes telegram_token.txt into the
        # temp data dir; remove it so later tests start unconfigured.
        try:
            os.remove(os.path.join(os.environ["KONKUR_DATA_DIR"],
                                   "telegram_token.txt"))
        except OSError:
            pass

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    # ---------- version + i18n ----------
    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.64" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.64.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.64"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_parity_1436_new_keys(self):
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1436)
        self.assertGreaterEqual(len(en), 1436)
        self.assertEqual(fa, en)
        for k in ("asgLblTitle", "asgLblDate", "asgLblSubject",
                  "asgLblType", "asgLblBook", "asgLblChapter",
                  "asgLblTopic", "asgLblTotal", "asgLblNote",
                  "asgFilterSearchPh", "asgFilterDone",
                  "asgFilterRemaining", "asgFilterClear", "asgFilterAll",
                  "tbDataMeter", "tbDataMeterLine", "tbFirstMissing",
                  "tbDataMeterDone", "bulkPasteBtn", "bulkPasteHide",
                  "bulkPastePh", "bulkPasteApply", "bulkPasteDone",
                  "bulkPasteNoMatch", "wrCardBacklog", "wrCardWeakest",
                  "wrCardNextSug", "wrCardPrint", "wrCardSendTg",
                  "wrCardViewSug", "wrTgSent", "wrTgFailed", "wrTgSetup",
                  "tgTitle", "tgNote", "tgTokenPh", "tgChatIdPh",
                  "tgSave", "tgStatusSet", "tgStatusMissing", "tgSaved",
                  "tgEmpty", "anBackTop"):
            self.assertIn(k, fa)
            self.assertIn(k, en)

    # ---------- new state schema ----------
    def test_telegram_chat_id_in_schema_and_defaults(self):
        self.assertEqual(common.STATE_KEY_TYPES["telegramChatId"], str)
        self.assertEqual(common.DEFAULT_STATE["telegramChatId"], "")

    def test_telegram_chat_id_sanitize_keeps_valid_drops_bad(self):
        st = dict(common.DEFAULT_STATE)
        st["telegramChatId"] = "123456789"
        common.sanitize_nested_state(st)
        self.assertEqual(st["telegramChatId"], "123456789")
        st["telegramChatId"] = "-987654321"
        common.sanitize_nested_state(st)
        self.assertEqual(st["telegramChatId"], "-987654321")
        for bad in ("abc", "12.5", "123456789012345678901", "12 34",
                    "123abc"):
            st["telegramChatId"] = bad
            common.sanitize_nested_state(st)
            self.assertEqual(st["telegramChatId"], "",
                             "bad chat id %r was not dropped" % bad)

    def test_telegram_chat_id_survives_live_state_roundtrip(self):
        httpd, base = self._serve()
        try:
            body = dict(common.DEFAULT_STATE)
            body["telegramChatId"] = "123456789"
            st, _ = self._req(base, "POST", "/api/state", body)
            self.assertEqual(st, 200)
            st, loaded = self._req(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(loaded["telegramChatId"], "123456789")
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- Telegram module: validation without network ----------
    def test_telegram_validation_never_touches_network(self):
        from srv import telegram as tgmod
        self.assertTrue(tgmod.valid_token(
            "123456:ABC-DEF1234567890abcdefghijklmnopqr"))
        self.assertFalse(tgmod.valid_token("not-a-token"))
        self.assertFalse(tgmod.valid_token("123:short"))
        self.assertFalse(tgmod.valid_token(""))
        self.assertTrue(tgmod.valid_chat_id("123456789"))
        self.assertTrue(tgmod.valid_chat_id("-987654321"))
        self.assertFalse(tgmod.valid_chat_id("abc"))
        self.assertFalse(tgmod.valid_chat_id(""))
        ok, err = tgmod.send_message("bad-token", "123", "hi")
        self.assertFalse(ok)
        self.assertIn("توکن", err)
        ok, err = tgmod.send_message(
            "123456:ABC-DEF1234567890abcdefghijklmnopqr", "abc", "hi")
        self.assertFalse(ok)
        self.assertIn("شناسه چت", err)
        ok, err = tgmod.send_message(
            "123456:ABC-DEF1234567890abcdefghijklmnopqr", "123", "   ")
        self.assertFalse(ok)
        self.assertIn("متن", err)

    # ---------- Telegram endpoints live ----------
    def test_telegram_endpoints_live(self):
        httpd, base = self._serve()
        try:
            st, j = self._req(base, "GET", "/api/telegram-status")
            self.assertEqual(st, 200)
            self.assertEqual(j, {"has_token": False, "has_chat_id": False})
            # A bad token is rejected and nothing is stored.
            st, j = self._req(base, "POST", "/api/telegram-token",
                              {"token": "nope", "chat_id": "123"})
            self.assertEqual(st, 400)
            st, j = self._req(base, "GET", "/api/telegram-status")
            self.assertEqual(j, {"has_token": False, "has_chat_id": False})
            # A bad chat id is rejected too.
            st, j = self._req(base, "POST", "/api/telegram-token",
                              {"token": "123456:ABC-DEF1234567890abcdefghijklmnopqr",
                               "chat_id": "abc"})
            self.assertEqual(st, 400)
            # A well-formed token + chat id are accepted; the token is
            # stored server-side only and the status exposes booleans.
            st, j = self._req(base, "POST", "/api/telegram-token",
                              {"token": "123456:ABC-DEF1234567890abcdefghijklmnopqr",
                               "chat_id": "123456789"})
            self.assertEqual(st, 200)
            self.assertTrue(j.get("ok"))
            st, j = self._req(base, "GET", "/api/telegram-status")
            self.assertEqual(j, {"has_token": True, "has_chat_id": True})
            self.assertNotIn("123456", json.dumps(j))
            st, loaded = self._req(base, "GET", "/api/state")
            self.assertEqual(loaded["telegramChatId"], "123456789")
            # Sending with a dummy token reaches Telegram (401) or the
            # network fails — either way a 502 error, never a 200 and
            # never a traceback. The token never appears in the reply.
            st, j = self._req(base, "POST", "/api/telegram-send",
                              {"text": "test"})
            self.assertEqual(st, 502)
            self.assertNotIn("ok", j)
            self.assertNotIn("123456", json.dumps(j))
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- markers ----------
    def test_batch5_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        an = self._read(os.path.join("public", "analytics.js"))
        html = self._read(os.path.join("public", "index.html"))
        css = self._read(os.path.join("public", "styles.css"))
        srv = self._read("server.py")
        # M-UI6: real labels on every assignment-form control.
        self.assertIn('data-i18n="asgLblTitle"', html)
        self.assertIn('data-i18n="asgLblSubject"', html)
        self.assertIn('data-i18n="asgLblBook"', html)
        self.assertIn('data-i18n="asgLblChapter"', html)
        self.assertIn('data-i18n="asgLblTopic"', html)
        self.assertIn('data-i18n="asgLblTotal"', html)
        # L-DATA4: the extracted merge appends missing topics by id.
        self.assertIn("function mergeTestbookSeed(tb, seed) {", app)
        self.assertIn("mergeTestbookSeed(TESTBOOK, seed)", app)
        self.assertIn("haveTp", app)
        # ب-۶: the assignments filter bar.
        self.assertIn('id="asgFilterBar"', html)
        self.assertIn("function renderAsgFilterBar() {", app)
        self.assertIn("function renderAsgList() {", app)
        self.assertIn('t("asgFilterSearchPh"', app)
        self.assertIn('t("asgFilterDone"', app)
        # ب-۸: the live data-completeness meter.
        self.assertIn("function testDataCompleteness() {", app)
        self.assertIn("function renderTestbookMeter() {", app)
        self.assertIn("function anRenderDataMeter() {", an)
        self.assertIn('id="tbDataMeter"', html)
        self.assertIn('id="anDataMeter"', html)
        self.assertIn('t("tbDataMeterLine"', app)
        # م-۲: paste mode on the bulk grid (the grid itself predates
        # this batch — bulkCountsBtn — the paste mode is the new part).
        self.assertIn("function applyBulkPaste(text, inputs) {", app)
        self.assertIn('t("bulkPasteBtn"', app)
        self.assertIn('t("bulkPasteApply"', app)
        self.assertIn("bulk-paste-wrap", app)
        self.assertIn("bulkCountsBtn", app)
        # IA return link: already present, no duplicate built.
        self.assertIn('t("goToTopic"', app)
        self.assertIn("jumpToTopic(linkId)", app)
        # L-UI2: textarea question, no duplicated h3, auto-save.
        self.assertIn('<textarea rows="3" id="geminiQuestion"', html)
        self.assertEqual(html.count('data-i18n="gmTitle"'), 1)
        self.assertIn('geminiModelSelect").addEventListener("change", async',
                      app)
        # L-UI5: sticky first column of the cross-stage table.
        self.assertIn("an-sticky-col", an)
        self.assertIn(".an-table-wrap th.an-sticky-col", css)
        # م-۶: the dashboard weekly report card + print.
        self.assertIn("function anReportWeek() {", an)
        self.assertIn("function weeklyReportData() {", an)
        self.assertIn("function renderDashWeeklyReport() {", an)
        self.assertIn("function weeklyReportText() {", an)
        self.assertIn("function printWeeklyReport() {", an)
        self.assertIn('id="dashWeeklyReport"', html)
        self.assertIn('t("wrCardPrint"', an)
        self.assertIn("renderDashWeeklyReport();", app)
        # No rank/taraz estimation in the weekly report — percentages
        # and counts only (standing ban).
        wr = an[an.index("function weeklyReportData() {"):
                an.index("function anRenderDataMeter() {")]
        self.assertNotIn("taraz", wr)
        self.assertNotIn("rank", wr)
        # م-۸: Telegram — token server-side only, send on click only.
        self.assertIn("telegram_token.txt", srv)
        self.assertIn("def _post_api_telegram_send", srv)
        self.assertIn("def _get_api_telegram_status", srv)
        self.assertIn("function sendWeeklyReportToTelegram() {", app)
        self.assertIn('id="tgSettingsCard"', html)
        self.assertIn('data-i18n="tgSave"', html)
        self.assertIn('t("tgSaved"', app)
        self.assertIn('t("wrTgSetup"', app)
        # The token is never returned: the status handler sends booleans.
        self.assertIn('{"has_token": bool(read_tg_token()),', srv)
        # خ-۶: the Analytics sticky bar.
        self.assertIn('id="anStickyBar"', html)
        self.assertIn("function anWireStickyBar() {", an)
        self.assertIn("function anUpdateStickySection() {", an)
        self.assertIn("anStickySubject", an)
        self.assertIn(".an-sticky-bar {", css)

    # ---------- PR1 stays decision-only ----------
    def test_pr1_not_widened(self):
        # PR1 stays decision-only in this batch: the state merge keys
        # are unchanged, and no seq/ETag design was smuggled in.
        self.assertEqual(set(common._MERGED_STATE_KEYS),
                         {"done", "tests", "edits", "actualMinutes",
                          "tests_total"})
        self.assertNotIn("daysDone", common._MERGED_STATE_KEYS)
        self.assertNotIn("examTargets", common._MERGED_STATE_KEYS)
        self.assertNotIn("classLinks", common._MERGED_STATE_KEYS)
        self.assertNotIn("telegramChatId", common._MERGED_STATE_KEYS)


class TestBatch6_1165(unittest.TestCase):
    """v1.11.65 — Batch 6 «گوگل و عملکرد»: Groups 11+14 of the grouped
    audit.

    (1) L-PERF7: the first-pull merge builds uid_set once instead of
    scanning uid_map.values() per box per event (~0.008s loop, was
    0.258s). (2) L-PERF6 + PR6: a 120 s client timeout on every manual
    sync/push (fetchWithTimeout) and deletion chunks of 25 on the
    server, so a queued pull/push-one slips in between chunks.
    (3) R5: _push_update_one extracts the shared update arm; this also
    fixed a real latent NameError (created_ids / prog_dirty were
    push_to_google locals referenced as globals, so creating a custom
    box's event failed the whole push). (4) R6: three pure helpers
    extracted from merge_calendar_events. (5) ب-۷: the three-state
    contract — spinner + reason + «تلاش دوباره» retry for sync, save,
    backup restore and update. (6) L-PERF3: Gemini key/model cached
    with a 5 s TTL + in-flight dedupe, invalidated on save.
    (7) L-PERF5: the 60 s tick stops while the tab is hidden; a
    next-box reminder is never marked seen in the background.
    (8) L-PERF4: renderAll renders only the active tab. (9) C5/C7:
    calSetMonth and jalaliText removed. (10) C8: unused imports
    removed; TestUnusedImports is strict AST now. (11) R8: the
    swallowing catches in refreshDataFromServer / flushSavesBeacon
    log instead of hiding failures. R7 is DEFERRED (recorded, not
    built). PR2 stays recorded-only. PR1 is NOT fixed here (v1.11.67).
    Live behaviour is covered by verify1165.js (jsdom) and
    verify1165_driver.py; these tests pin the markers, the helpers,
    the version + i18n parity, and the push fixes.
    """

    def tearDown(self):
        server.save_state(dict(common.DEFAULT_STATE))
        with open(os.path.join(TREE, "public", "data.json"),
                  encoding="utf-8") as f:
            server.save_programme(json.load(f))

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _seed_prog(self):
        with open(os.path.join(TREE, "public", "data.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    # ---------- version + i18n ----------
    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.65" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.65.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.65"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_parity_1442_new_keys(self):
        fa, en = self._i18n_keys()
        # v1.11.70 (M3): 1442 keys at 1.11.65; Batch 7 (1.11.66)
        # deliberately removed 7 dead keys and added 4, landing at
        # 1439; Batch 3 of audit #4 (1.11.77, Q-401) deliberately
        # removed 4 unused keys, landing at 1438 — the floor
        # follows the deliberate removal.
        self.assertGreaterEqual(len(fa), 1438)
        self.assertGreaterEqual(len(en), 1438)
        self.assertEqual(fa, en)
        for k in ("retryBtn", "toastNotSavedReason", "syncFailedReason",
                  "syncTimeout", "bkRestoreFailedReason", "refreshFailed"):
            self.assertIn(k, fa)
            self.assertIn(k, en)

    # ---------- markers: client ----------
    def test_markers_client(self):
        app = self._read(os.path.join("public", "app.js"))
        # L-PERF3: Gemini key/model cache + dedupe + invalidation.
        self.assertIn("function getGeminiKeyStatus() {", app)
        self.assertIn("function getGeminiModel() {", app)
        self.assertIn("function invalidateGeminiKeyStatus() {", app)
        self.assertIn("function invalidateGeminiModel() {", app)
        self.assertIn("invalidateGeminiKeyStatus();", app)
        self.assertIn("invalidateGeminiModel();", app)
        # Each endpoint is fetched exactly once in the whole file — inside
        # its getter (the cache + dedupe). Every other call site goes
        # through the getter.
        self.assertEqual(app.count('fetch("/api/gemini-key")'), 1)
        self.assertEqual(app.count('fetch("/api/gemini-model")'), 1)
        # L-PERF5: the minute tick stops while hidden; the reminder is
        # never marked seen in the background.
        self.assertIn("function _minuteTick() {", app)
        self.assertIn("function _startMinuteTick() {", app)
        self.assertIn("function _stopMinuteTick() {", app)
        self.assertIn('"visibilitychange"', app)
        self.assertIn("if (document.hidden) return;", app)
        # L-PERF4: renderAll gates per tab (chrome stays ungated).
        self.assertIn('if (currentTab === "dashboard") renderDashboard();',
                      app)
        self.assertIn('if (currentTab === "today") renderToday();', app)
        self.assertIn('if (currentTab === "program") renderCalendar();',
                      app)
        self.assertIn('if (currentTab === "remaining") renderRemaining();',
                      app)
        self.assertIn(
            'if (currentTab === "assignments") renderAssignments();', app)
        self.assertIn(
            'if (currentTab === "testbook") renderTestbookTab();', app)
        self.assertIn('if (currentTab === "exams") renderExams();', app)
        self.assertNotIn("renderSummary(); renderDashboard(); renderToday();",
                         app)
        # L-PERF6: the timeout helper + its uses on manual sync/push.
        self.assertIn("let SYNC_TIMEOUT_MS = 120000;", app)
        self.assertIn("function fetchWithTimeout(url, opts, ms) {", app)
        self.assertIn("AbortSignal.timeout", app)
        self.assertIn('fetchWithTimeout("/api/calendar/sync"', app)
        self.assertIn('fetchWithTimeout("/api/calendar/push"', app)
        self.assertIn('e.name === "AbortError"', app)
        # ب-۷: spinner class + reason + retry on every async op.
        self.assertIn('btn.classList.add("syncing")', app)
        self.assertIn('btn.classList.remove("syncing")', app)
        self.assertIn('t("syncFailedReason"', app)
        self.assertIn('t("toastNotSavedReason"', app)
        self.assertIn('t("bkRestoreFailedReason"', app)
        self.assertIn('label: t("retryBtn")', app)
        self.assertIn("const doRestore = async () => {", app)
        self.assertIn("const doCloudRestore = async () => {", app)
        self.assertIn("const doUndoRestore = async () => {", app)
        self.assertIn("async function doInstallFile() {", app)
        self.assertIn("async function doInstallUrl() {", app)
        self.assertIn("async function doRollback() {", app)
        # R8: the swallowing catches log now.
        self.assertIn('console.error("refreshDataFromServer failed:", e);',
                      app)
        self.assertIn('showToast(t("refreshFailed")', app)
        self.assertIn('console.error("flushSavesBeacon', app)
        # C5: calSetMonth is gone.
        self.assertNotIn("function calSetMonth(", app)
        self.assertNotIn("calSetMonth(", app)

    def test_markers_styles_and_i18n(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".pill-sync.syncing::before {", css)
        self.assertIn("@keyframes spin {", css)
        i18n = self._read(os.path.join("public", "i18n.js"))
        # C7: jalaliText is gone — the function, the export entry and
        # the comment listing it.
        self.assertNotIn("function jalaliText(", i18n)
        self.assertNotIn("jalaliText,", i18n)
        self.assertNotIn("(jalaliText,", i18n)

    # ---------- markers: server ----------
    def test_markers_server(self):
        srv = self._read("server.py")
        # L-PERF7: the set is built once before the event loop.
        self.assertIn("uid_set = set(uid_map.values())", srv)
        self.assertIn("uid_set.discard(bid)", srv)
        self.assertIn("uid_set.add(m[\"id\"])", srv)
        # R5/R6: the extracted helpers exist.
        self.assertIn("def _push_update_one(", srv)
        self.assertIn("def _find_exact_matches(", srv)
        self.assertIn("def _find_deleted_match(", srv)
        self.assertIn("def _merge_would_orphan(", srv)
        # L-PERF6/PR6: deletions run in chunks of 25.
        self.assertIn("for _ci in range(0, len(_deleted_sorted), 25):", srv)
        # C8: the dead imports are gone (comments may still name the
        # concepts — e.g. AUTO_UPDATE_ACTIVE in a historical comment at
        # server.py:3956 — the strict AST test is what proves the
        # imports themselves are gone).
        self.assertNotIn("import secrets", srv)
        backup = self._read(os.path.join("srv", "backup.py"))
        self.assertNotIn("import time", backup)
        gsync = self._read(os.path.join("srv", "google_sync.py"))
        self.assertNotIn("_with_lock", gsync)
        # R7 deferred: the Handler class is NOT split here.
        self.assertIn("class Handler(", srv)
        self.assertNotIn("R7", srv)

    # ---------- L-PERF7: first pull with 318 seed events ----------
    def test_first_pull_318_events_is_fast(self):
        import time
        prog = self._seed_prog()
        boxes = prog["boxes"]
        self.assertEqual(len(boxes), 318)
        server.save_programme(prog)
        server.save_state(dict(common.DEFAULT_STATE))
        events = [{"uid": "ev-%03d" % i, "title": b["title"],
                   "date": b["date"], "start": b["start"],
                   "end": b["end"]} for i, b in enumerate(boxes)]
        t0 = time.monotonic()
        summary = server.merge_calendar_events(events, set(), "test",
                                               apply=False)
        dt = time.monotonic() - t0
        # Was 0.258–0.307s before the fix; ~0.025s after. The 0.2s bound
        # leaves 8x headroom for a loaded VM — the point is the order
        # of magnitude, not the exact number.
        self.assertLess(dt, 0.2, "first pull took %.3fs" % dt)
        self.assertIsInstance(summary, dict)

    def test_find_exact_matches_uses_uid_set(self):
        boxes = [
            {"id": "b1", "title": "حسابان", "date": "2026-11-27",
             "start": "10:00", "end": "11:30"},
            {"id": "b2", "title": "حسابان", "date": "2026-11-27",
             "start": "10:00", "end": "11:30"},
        ]
        # Neither linked yet: both match.
        self.assertEqual(
            [b["id"] for b in server._find_exact_matches(
                boxes, set(), set(), "2026-11-27", "10:00", "حسابان")],
            ["b1", "b2"])
        # b1 already linked: only b2 is still a candidate.
        self.assertEqual(
            [b["id"] for b in server._find_exact_matches(
                boxes, set(), {"b1"}, "2026-11-27", "10:00", "حسابان")],
            ["b2"])
        # A deleted box is never a candidate.
        self.assertEqual(
            server._find_exact_matches(
                boxes, {"b2"}, {"b1"}, "2026-11-27", "10:00", "حسابان"),
            [])

    def test_find_deleted_match(self):
        boxes = [{"id": "b1", "title": "حسابان", "date": "2026-11-27",
                  "start": "10:00", "end": "11:30"}]
        self.assertIsNone(server._find_deleted_match(
            boxes, set(), "2026-11-27", "10:00", "حسابان"))
        self.assertEqual(server._find_deleted_match(
            boxes, {"b1"}, "2026-11-27", "10:00", "حسابان")["id"], "b1")
        self.assertIsNone(server._find_deleted_match(
            boxes, {"b1"}, "2026-11-27", "11:00", "حسابان"))

    def test_merge_would_orphan(self):
        boxes = [
            {"id": "b1", "date": "2026-11-27"},
            {"id": "b2", "date": "2026-11-27"},
            {"id": "b3", "date": "2026-11-28"},
            {"id": "b4", "date": "2026-12-05"},  # outside the span
        ]
        by_id = {b["id"]: b for b in boxes}
        # b1 mapped and seen; b2 mapped but absent from the feed; b3
        # unmapped in-span; b4 unmapped but out of span.
        ids, mapped = server._merge_would_orphan(
            boxes, by_id, {"u1": "b1", "u2": "b2"}, {"u1"}, set(), set(),
            ("2026-11-27", "2026-11-28"))
        self.assertEqual(ids, {"b2", "b3"})
        self.assertEqual(mapped, 2)
        # An empty span returns nothing.
        self.assertEqual(server._merge_would_orphan(
            boxes, by_id, {"u1": "b1"}, {"u1"}, set(), set(),
            (None, None)), (set(), 0))

    # ---------- R5: _push_update_one ----------
    def _fake_provider(self, update_side=None, create_ret=None):
        class _FakeProvider(object):
            def __init__(self):
                self.updated = []
                self.created = []

            def update_event(self, eid, body):
                self.updated.append((eid, body))
                if isinstance(update_side, Exception):
                    raise update_side

            def create_event(self, body):
                self.created.append(body)
                return create_ret
        return _FakeProvider()

    def test_push_update_one_ok(self):
        provider = self._fake_provider()
        emap = {"b1": "ev1"}
        last_pushed, done_synced = {}, {}
        app_edited = {"b1": True}
        pending = {"b1"}
        errors = []
        n = server._push_update_one(
            provider, "ev1", {"summary": "x"}, "حسابان", emap,
            last_pushed, done_synced, app_edited, pending, errors,
            "b1", "s1", True)
        self.assertEqual(n, 1)
        self.assertEqual(last_pushed, {"b1": "s1"})
        self.assertEqual(done_synced, {"b1": True})
        self.assertEqual(app_edited, {})
        self.assertEqual(pending, set())
        self.assertEqual(errors, [])
        self.assertEqual(provider.updated[0][0], "ev1")

    def test_push_update_one_gone_drops_link(self):
        provider = self._fake_provider(
            update_side=server.GoogleNotFound("gone"))
        emap = {"b1": "ev1"}
        last_pushed, done_synced = {"b1": "old"}, {"b1": True}
        errors = []
        n = server._push_update_one(
            provider, "ev1", {"summary": "x"}, "حسابان", emap,
            last_pushed, done_synced, {}, set(), errors,
            "b1", "s1", False)
        self.assertEqual(n, 0)
        self.assertEqual(emap, {})
        self.assertEqual(last_pushed, {})
        self.assertEqual(done_synced, {})
        self.assertEqual(len(errors), 1)
        self.assertIn("حسابان", errors[0])

    def test_push_update_one_error_keeps_link(self):
        provider = self._fake_provider(update_side=RuntimeError("boom"))
        emap = {"b1": "ev1"}
        errors = []
        n = server._push_update_one(
            provider, "ev1", {"summary": "x"}, "حسابان", emap,
            {}, {}, {}, set(), errors, "b1", "s1", False)
        self.assertEqual(n, 0)
        self.assertEqual(emap, {"b1": "ev1"})
        self.assertEqual(len(errors), 1)
        self.assertIn("boom", errors[0])

    # ---------- R5: the creates NameError fix ----------
    def test_push_creates_updates_creates_custom_box(self):
        # The 1.11.54 extraction left created_ids / prog_dirty referring
        # to push_to_google's locals — creating a custom box's event
        # raised NameError and the whole push failed. The helper now
        # takes created_ids as a parameter and returns prog_dirty.
        class _FakeLinkStore(object):
            def __init__(self):
                self.created = []

            def note_created(self, bid, eid, ical_uid):
                self.created.append((bid, eid, ical_uid))

        provider = self._fake_provider(
            create_ret={"id": "ev9", "iCalUID": "uid9"})
        link_store = _FakeLinkStore()
        eff = {"c1": {"id": "c1", "title": "تست", "date": "2026-11-27",
                      "start": "10:00", "end": "11:30",
                      "subject": "حسابان", "is_custom": True}}
        emap, imap = {}, {}
        last_pushed, done_synced = {}, {}
        app_edited, pending, errors = {}, set(), []
        created_ids = set()
        out = server._push_creates_updates(
            eff, emap, imap, {"done": {}}, provider, link_store,
            last_pushed, app_edited, pending, done_synced, errors,
            lambda e: {"title": e["title"], "date": e["date"],
                       "start": e["start"], "end": e["end"]},
            lambda uid: "ok",
            lambda bid, sig, uid: False,
            created_ids)
        self.assertEqual(out, (1, 0, True))
        self.assertEqual(created_ids, {"ev9"})
        self.assertEqual(link_store.created, [("c1", "ev9", "uid9")])
        self.assertEqual(last_pushed["c1"]["title"], "تست")
        self.assertEqual(errors, [])

    def test_release_packaging_covers_every_server_import(self):
        # v1.11.65 (Batch 6): srv/telegram.py was missing from the
        # release list AND from UPDATE_REQUIRED since 1.11.64 added it
        # — server.py imports it unconditionally and install_update_zip
        # wipes the app folder before extracting, so an in-app update
        # from the release zip would restart into a broken tree. Every
        # srv module server.py imports must be in both lists.
        srv_tree = ast.parse(self._read("server.py"))
        imported = set()
        for node in ast.walk(srv_tree):
            if isinstance(node, ast.ImportFrom) and node.module == "srv":
                for a in node.names:
                    imported.add(a.name)
            elif isinstance(node, ast.ImportFrom) and \
                    (node.module or "").startswith("srv."):
                imported.add(node.module.split(".")[1])
        self.assertIn("telegram", imported)
        rel_tree = ast.parse(self._read(os.path.join(
            "tools", "make_release.py")))
        app_files = set()
        for node in rel_tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name) \
                    and node.targets[0].id == "APP_FILES":
                app_files = {e.value for e in node.value.elts
                             if isinstance(e, ast.Constant)}
        upd_tree = ast.parse(self._read(os.path.join("srv", "update.py")))
        upd_required = set()
        for node in upd_tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name) \
                    and node.targets[0].id == "UPDATE_REQUIRED":
                upd_required = {e.value for e in node.value.elts
                                if isinstance(e, ast.Constant)}
        for mod in sorted(imported):
            self.assertIn("srv/%s.py" % mod, app_files,
                          "srv/%s.py missing from make_release.py APP_FILES"
                          % mod)
            self.assertIn("srv/%s.py" % mod, upd_required,
                          "srv/%s.py missing from srv/update.py "
                          "UPDATE_REQUIRED" % mod)

# ---------- PR1 stays decision-only ----------
    def test_pr1_not_widened(self):
        # PR1 stays decision-only in this batch: the state merge keys
        # are unchanged, and no seq/ETag design was smuggled in.
        self.assertEqual(set(common._MERGED_STATE_KEYS),
                         {"done", "tests", "edits", "actualMinutes",
                          "tests_total"})
        self.assertNotIn("daysDone", common._MERGED_STATE_KEYS)
        self.assertNotIn("examTargets", common._MERGED_STATE_KEYS)
        self.assertNotIn("classLinks", common._MERGED_STATE_KEYS)
        self.assertNotIn("telegramChatId", common._MERGED_STATE_KEYS)

class TestBatch7_1166(unittest.TestCase):
    """v1.11.66 — Batch 7 «رابط کاربری و ناوبری»: Groups 12+13 of the
    grouped audit.

    Group 12: (1) D1 + S1: --warning-soft defined in both themes +
    an undefined-token lint. (2) D2 + C4 + S6: one .crumb-sep
    definition (muted), the split .book-chapter-card merged, the
    .pill-saved/.pill-backup density overrides folded into the base
    rules, and a contradictory-duplicate lint. (3) M-UI3: VERIFIED
    already working — the load-time MutationObserver already routes
    both new modals through the shared focus path (no code change).
    (4) M-UI5 + M1: light --border-strong darkened (#aab4c0) — the
    sidebar was NOT darkened (the probe proves it breaks the muted
    pair); one primary per page (Settings bkNowBtn plain, Analytics
    primary follows the Gemini section, Calendar primary follows the
    connection). (5) L-UI1 + خ-۵: one breadcrumb — hidden on the
    Dashboard and in the Testbook drill-down, editing-box segment.
    (6) Cleanup: L-UI7 loading lines in all 12 tabs, L-UI10 danger
    zone at the end of Settings, L-UI11 edit-modal form-rows,
    L-UI12 padding tokens + lint, C1/C2/C3/C6 dead code, S2 --s9,
    S3 disabled tokens, S4 type scale, S5 single-use tokens
    documented. Group 13: sidebar regrouped (3 groups, tab order
    unchanged), third badge on «تکالیف», theme/language out of
    Settings, «مدیریت کلید» link, tab renamed «برنامه», خ-۴ first
    remaining assignment primary. PR4 CLOSES (exitSim already
    confirms). PR1 is NOT fixed here (v1.11.67).
    Live behaviour is covered by verify1166.js (jsdom) and
    verify1166_driver.py; these tests pin the markers, the tokens,
    the contrast numbers, and the version + i18n parity.
    """

    def tearDown(self):
        server.save_state(dict(common.DEFAULT_STATE))
        with open(os.path.join(TREE, "public", "data.json"),
                  encoding="utf-8") as f:
            server.save_programme(json.load(f))

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _css_nc(self):
        css = self._read(os.path.join("public", "styles.css"))
        return re.sub(r"/\*.*?\*/", "", css, flags=re.S)

    def _css_top(self):
        # Top-level stylesheet: strip @media / @keyframes blocks
        # (brace matching) so only base definitions remain.
        s = self._css_nc()
        out, i, n = [], 0, len(s)
        while i < n:
            if s.startswith("@media", i) or s.startswith("@keyframes", i):
                j = s.index("{", i)
                depth, k = 0, j
                while k < n:
                    if s[k] == "{": depth += 1
                    elif s[k] == "}":
                        depth -= 1
                        if depth == 0: break
                    k += 1
                i = k + 1
            else:
                out.append(s[i]); i += 1
        return "".join(out)

    def _theme_block(self, css, light):
        if light:
            return css.split('html[data-theme="light"] {', 1)[1].split("\n}\n", 1)[0]
        return css.split(":root {", 1)[1].split("\n}\n", 1)[0]

    def _token(self, block, name):
        m = re.search(r"--" + re.escape(name) + r":\s*([^;]+);", block)
        return m.group(1).strip() if m else None

    @staticmethod
    def _lum(hexs):
        h = hexs.lstrip("#")
        r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
        f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = f(r), f(g), f(b)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    @classmethod
    def _ratio(cls, a, b):
        la, lb = cls._lum(a), cls._lum(b)
        lo, hi = min(la, lb), max(la, lb)
        return (hi + 0.05) / (lo + 0.05)

    @staticmethod
    def _blend(fg, bg, alpha):
        f = [int(fg[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(bg[i:i + 2], 16) for i in (1, 3, 5)]
        return "#%02x%02x%02x" % tuple(
            round(f[i] * alpha + b[i] * (1 - alpha)) for i in range(3))

    def _fn_body(self, src, name):
        start = src.index("function %s(" % name)
        nxt = src.index("\nfunction ", start + 1)
        return src[start:nxt]

    # ---------- version + i18n ----------
    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.66" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.66.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.66"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_parity_1439_new_keys(self):
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1438)
        self.assertGreaterEqual(len(en), 1438)
        self.assertEqual(fa, en)
        # v1.11.95 (Audit UI 1204, gap 16): navGroupAnalysisSystem is
        # gone with the nav group labels — the other 1.11.66 keys stay.
        for k in ("asgFirstRemaining",
                  "gmKeyManage", "setDangerTitle"):
            self.assertIn(k, fa)
            self.assertIn(k, en)
        for k in ("navAnalysis", "navGroupSystem", "setTheme",
                  "setThemeDark", "setThemeLight", "setLang",
                  "setResetTitle"):
            self.assertNotIn(k, fa)
            self.assertNotIn(k, en)

    # ---------- D1 + S1: --warning-soft + undefined-token lint ----------
    def test_d1_warning_soft_defined_both_themes(self):
        css = self._read(os.path.join("public", "styles.css"))
        dark = self._theme_block(css, light=False)
        light = self._theme_block(css, light=True)
        self.assertEqual(self._token(dark, "warning-soft"),
                         "rgba(224, 168, 63, .13)")
        self.assertEqual(self._token(light, "warning-soft"),
                         "rgba(146, 64, 14, .08)")
        self.assertIn("background: var(--warning-soft);", css)

    def test_d1_no_undefined_token_references(self):
        css = self._css_nc()
        defined = set(re.findall(r"--([a-z0-9-]+)\s*:", css))
        refs = set(re.findall(r"var\(--([a-z0-9-]+)", css))
        self.assertEqual(refs - defined, set(),
                         "undefined tokens referenced: %s"
                         % sorted(refs - defined))

    # ---------- D2 + C4 + S6: one definition, no contradictions ----------
    def test_d2_single_crumb_sep_and_merged_chapter_card(self):
        css = self._css_top()
        self.assertEqual(len(re.findall(r"^\.crumb-sep \{", css, re.M)), 1)
        self.assertIn(".crumb-sep { color: var(--muted);", css)
        self.assertNotIn("color: var(--border-strong)", css.split(
            ".crumb-sep")[0][-200:] if ".crumb-sep" in css else "")
        self.assertNotIn(".crumb-sep { color: var(--border-strong); }", css)
        self.assertEqual(
            len(re.findall(r"^\.book-chapter-card \{", css, re.M)), 1)
        m = re.search(r"\.book-chapter-card \{([^}]*)\}", css)
        self.assertIn("text-align: start", m.group(1))
        self.assertIn("margin: 6px 0", m.group(1))
        self.assertIn("padding: var(--s2) var(--s3)", m.group(1))

    def test_d2_no_contradictory_duplicate_definitions(self):
        # The D2 bug class: the same selector setting the same
        # property to two different values in two base definitions
        # (the later one wins silently). A grouped rule plus an
        # individual rule with DISJOINT properties (.gm-compare-wrap
        # th, .sess-table th, th, select/textarea) is a legitimate
        # pattern and is allowed — only same-property conflicts fail.
        # v1.11.72 (Batch 5, L28): the same check now also catches a
        # property repeated with different values inside ONE rule
        # (the old code collapsed each rule into a dict first, so the
        # `.link-editor` align-items:center/stretch pair passed).
        self.assertEqual(_find_css_contradictions(self._css_top()), [])

    def test_d2_pill_density_folded(self):
        css = self._css_nc()
        self.assertNotIn(".pill-saved, .pill-backup {", css)
        m = re.search(r"\.pill-saved \{([^}]*)\}", css)
        self.assertIn("padding: 6px 10px", m.group(1))
        m = re.search(r"\.pill-backup \{([^}]*)\}", css)
        self.assertIn("padding: 6px 10px", m.group(1))

    # ---------- M-UI5: border-strong + the borderline pairs ----------
    def test_mui5_border_strong_darkened_sidebar_untouched(self):
        css = self._read(os.path.join("public", "styles.css"))
        light = self._theme_block(css, light=True)
        # v1.11.72 (Batch 5, L29): darkened further, #aab4c0 -> #93a1b1
        # (1.85:1 -> 2.32:1 vs the page, v1.11.93 D4 #a49ebb at 2.45:1);
        # the sidebar stays untouched.
        self.assertEqual(self._token(light, "border-strong"), "#a49ebb")
        self.assertEqual(self._token(light, "sidebar-bg"), "#f1ebff")
        self.assertEqual(self._token(light, "header-bg"), "#f1ebff")

    def test_mui5_borderline_contrast_intact(self):
        css = self._read(os.path.join("public", "styles.css"))
        dark = self._theme_block(css, light=False)
        light = self._theme_block(css, light=True)
        # The three borderline AA pairs must not break.
        self.assertGreaterEqual(
            self._ratio(self._token(light, "muted"),
                        self._token(light, "sidebar-bg")), 4.5)
        soft = self._blend("#5b48b8", self._token(light, "sidebar-bg"), 0.14)
        self.assertGreaterEqual(
            self._ratio(self._token(light, "accent-text"), soft), 4.5)
        self.assertGreaterEqual(
            self._ratio(self._token(dark, "placeholder"),
                        self._token(dark, "surface")), 4.5)
        # The new border is visibly stronger than the old one.
        self.assertGreater(
            self._ratio(self._token(light, "border-strong"),
                        self._token(light, "bg")),
            self._ratio("#c4ccd6", self._token(light, "bg")))
        # The rejected alternative: darkening the sidebar would break
        # the muted pair (4.45:1 < 4.5) — this is why --border-strong
        # was darkened instead.
        self.assertLess(self._ratio(self._token(light, "muted"), "#dde3e8"),
                        4.5)
        # D2: the separator is muted now, not border-strong.
        self.assertGreaterEqual(
            self._ratio(self._token(light, "muted"),
                        self._token(light, "surface")), 4.5)
        self.assertGreaterEqual(
            self._ratio(self._token(dark, "muted"),
                        self._token(dark, "surface")), 4.5)

    # ---------- M-UI3: focus path already covers both modals ----------
    def test_mui3_focus_path_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("const modalObs = new MutationObserver", app)
        self.assertIn('document.querySelectorAll(".modal-back")', app)
        self.assertIn("if (el.classList.contains(\"open\")) modalOpened(el);",
                      app)
        self.assertIn("function modalOpened(back) {", app)
        self.assertIn("function modalClosed() {", app)
        # No explicit modalOpened/modalClosed calls were added to the
        # two modals — the observer covers them (verified live in
        # verify1166.js, section M-UI3).
        for fn in ("openShortcutsModal", "closeShortcutsModal",
                   "openBulkDeleteModal", "closeBulkDeleteModal"):
            body = self._fn_body(app, fn)
            self.assertNotIn("modalOpened(", body)
            self.assertNotIn("modalClosed(", body)
        self.assertIn('classList.add("open")',
                      self._fn_body(app, "openShortcutsModal"))
        self.assertIn('classList.add("open")',
                      self._fn_body(app, "openBulkDeleteModal"))

    # ---------- M1: one primary per page ----------
    def test_m1_settings_primary(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('<button class="btn" id="bkNowBtn"', html)
        self.assertIn('class="btn btn-primary page-primary" id="updCheckBtn"',
                      html)

    def test_m1_analytics_primary(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('class="btn btn-primary page-primary" id="anPrintBtn"',
                      html)
        self.assertIn('<button class="btn btn-primary" id="analyzeBtn"',
                      html)
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn("function anUpdateGeminiPrimary() {", an)
        self.assertIn('gmDet.addEventListener("toggle", anUpdateGeminiPrimary);',
                      an)
        self.assertIn("anUpdateGeminiPrimary();", an)
        self.assertIn('anBtn.classList.toggle("btn-primary", open);', an)
        self.assertIn('prBtn.classList.toggle("btn-primary", !open);', an)

    def test_m1_calendar_primary(self):
        html = self._read(os.path.join("public", "index.html"))
        # v1.11.82 (UI-audit batch 3, C12): step 1 is a primary now,
        # like step 2 — the 1.11.66 toggle still leaves exactly one
        # lime at runtime (see test_ux1_one_primary_per_page).
        self.assertIn('<button class="btn btn-primary page-primary" id="calConnectBtn"', html)
        self.assertIn('class="btn btn-primary page-primary" id="calSyncBtn"',
                      html)
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('ccBtn.classList.toggle("btn-primary", !oAuth.connected);',
                      app)
        self.assertIn('csBtn.classList.toggle("btn-primary", !!oAuth.connected);',
                      app)
        # The disconnect handler re-renders the panel (so the swap
        # follows) and then re-applies the confirmation text.
        dis = app[app.index('document.getElementById("calDisconnectBtn")'):]
        dis = dis[:dis.index("const pushBtn")]
        self.assertIn("await renderCalendarPanel();", dis)
        self.assertIn('st.textContent = t("calOAuthDisconnected");', dis)

    # ---------- L-UI1 + خ-۵: one breadcrumb ----------
    def test_lui1_breadcrumb(self):
        app = self._read(os.path.join("public", "app.js"))
        body = self._fn_body(app, "renderBreadcrumb")
        self.assertIn('bar.hidden = tab === "dashboard" || drillDown;', body)
        self.assertIn('const drillDown = tab === "testbook" && !!(r && r.bookId);',
                      body)
        self.assertIn("if (editingBoxId) {", body)
        self.assertIn('segs.push({ label: b.title || "", route: null });', body)
        self.assertIn("delete back.modal;", body)
        self.assertIn("renderBreadcrumb();",
                      self._fn_body(app, "fillEditBox"))
        self.assertIn("renderBreadcrumb();",
                      self._fn_body(app, "hideEditModalUI"))

    # ---------- L-UI7: loading lines in all 12 tabs ----------
    def test_lui7_loading_lines(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertEqual(html.count("app-loading"), 12)
        for frag in (
            '<div class="cal-grid" id="calGrid"><p class="muted app-loading">',
            '<div id="assignmentsList"><p class="muted app-loading">',
            '<div class="book-cards" id="bookCardsTb"><p class="muted app-loading">',
            '<div id="remainingList"><p class="muted app-loading">',
            '<div class="exams-start" id="examsStart"><p class="muted app-loading">',
            '<div id="calLog"><p class="muted app-loading">',
            '<div id="bkStateVersions" class="bk-versions"><p class="muted app-loading">',
            '<div class="stat-grid" id="anKpis"><p class="muted app-loading">',
            '<div class="cls-cal" id="clsCalTop"><p class="muted app-loading">',
            # v1.11.90: the Reminders tab's root carries the 12th line.
            '<div id="remindersRoot"><p class="muted app-loading">',
        ):
            self.assertIn(frag, html)

    # ---------- L-UI10: danger zone at the end of Settings ----------
    def test_lui10_danger_zone(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('data-i18n="setDangerTitle"', html)
        self.assertNotIn("setResetTitle", html)
        self.assertEqual(html.count('id="resetBtn"'), 1)
        self.assertEqual(html.count('id="bkClearBtn"'), 1)
        danger = html.index("setDangerTitle")
        self.assertGreater(html.index('id="resetBtn"'), danger)
        self.assertGreater(html.index('id="bkClearBtn"'), danger)
        # The zone is at the END of Settings: after the B2 card.
        self.assertGreater(danger, html.index("bkB2Title"))
        # The theme/language cards are gone from Settings.
        self.assertNotIn('id="setThemeDark"', html)
        self.assertNotIn('id="setLangFa"', html)

    # ---------- L-UI11: edit-modal form-rows ----------
    def test_lui11_edit_modal_form_rows(self):
        html = self._read(os.path.join("public", "index.html"))
        modal = html[html.index('id="editModal"'):html.index('id="reconnectModal"')]
        rows = re.findall(r'<div class="form-row">(.*?)</div>', modal, re.S)
        date_row = [r for r in rows if 'id="efDate"' in r]
        self.assertEqual(len(date_row), 1)
        self.assertIn('id="efStart"', date_row[0])
        self.assertIn('id="efEnd"', date_row[0])
        test_row = [r for r in rows if 'id="efTotal"' in r]
        self.assertEqual(len(test_row), 1)
        self.assertIn('id="efCompleted"', test_row[0])
        self.assertIn('id="efCorrect"', test_row[0])

    # ---------- L-UI12: padding tokens + lint ----------
    def test_lui12_padding_tokens(self):
        css = self._css_nc()
        bad = [m.group(0) for m in re.finditer(r"padding[^;{]*;", css)
               if re.search(r"\b(8|12|14|16)px\b", m.group(0))]
        self.assertEqual(bad, [])

    # ---------- C1/C2/C3/C6: dead code gone ----------
    def test_dead_tokens_classes_removed(self):
        css = self._css_nc()
        self.assertNotIn("--s7:", css)
        self.assertNotIn("--info-border:", css)
        self.assertNotIn(".field-error", css)
        self.assertNotIn(".stage-report-overlay", css)
        self.assertNotIn("var(--s7)", css)

    # ---------- S2: --s9 ----------
    def test_s2_s9_page_bottom(self):
        css = self._css_nc()
        self.assertIn("--s9: 48px;", css)
        mains = re.findall(r"main\s*\{[^}]*?padding:\s*([^;]+);", css)
        self.assertEqual(len(mains), 3)
        s9 = [p for p in mains if p.strip().endswith("var(--s9)")]
        self.assertEqual(len(s9), 2, mains)
        # The 1024px breakpoint keeps its own 56px bottom (a different
        # value, not the 48px page bottom) — deliberately literal.
        self.assertIn("var(--s6) var(--s5) 56px", mains)
        self.assertNotIn("48px", " | ".join(mains))

    # ---------- S3: disabled tokens ----------
    def test_s3_disabled_tokens(self):
        css = self._css_nc()
        self.assertNotIn(":disabled { opacity", css)
        self.assertNotIn("opacity: .6", css)
        self.assertNotIn("opacity: .55", css)
        m = re.search(r"\.pill-sync:disabled \{([^}]*)\}", css)
        self.assertIn("color: var(--disabled-text)", m.group(1))
        m = re.search(r"\.cal-add-btn:disabled \{([^}]*)\}", css)
        self.assertIn("color: var(--disabled-text)", m.group(1))

    # ---------- S4: type scale ----------
    def test_s4_type_scale(self):
        css = self._css_nc()
        for tok in ("--fs-compact: 13px;", "--fs-display-lg: 44px;",
                    "--fs-display-md: 32px;", "--fs-display-sm: 26px;",
                    "--lh-relaxed: 1.8;", "--lh-loose: 1.9;"):
            self.assertIn(tok, css)
        self.assertNotIn("font-size: 13px", css)
        self.assertNotIn("font-size: 44px", css)
        self.assertNotIn("font-size: 32px", css)
        self.assertNotIn("font-size: 26px", css)
        self.assertNotIn("line-height: 1.8", css)
        self.assertNotIn("line-height: 1.9", css)
        self.assertEqual(css.count("var(--fs-compact)"), 6)
        self.assertEqual(css.count("var(--fs-display-lg)"), 1)
        self.assertEqual(css.count("var(--fs-display-md)"), 1)
        self.assertEqual(css.count("var(--fs-display-sm)"), 1)
        self.assertEqual(css.count("var(--lh-relaxed)"), 2)
        self.assertEqual(css.count("var(--lh-loose)"), 2)

    # ---------- S5: single-use tokens documented ----------
    def test_s5_single_use_documented(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("v1.11.66 (Batch 7, S5)", css)
        for tok in ("surface-elevated", "surface-hover", "surface-modal",
                    "header-bg", "sidebar-bg", "r-card", "on-orange"):
            self.assertEqual(css.count("var(--%s)" % tok), 1, tok)

    # ---------- Group 13: sidebar, badge, theme/lang, key link, rename ----------
    def test_sidebar_grouping(self):
        html = self._read(os.path.join("public", "index.html"))
        # v1.11.95 (Audit UI 1204, gap 16): Stitch has no nav group
        # labels — none of the group keys may appear in the nav.
        for grp in ("navGroupDaily", "navGroupContent",
                    "navGroupAnalysisSystem"):
            self.assertNotIn('data-i18n="%s"' % grp, html)
        # Assignments sits after remaining, before testbook.
        self.assertGreater(html.index('data-tab="assignments"'),
                           html.index('data-tab="remaining"'))
        self.assertLess(html.index('data-tab="assignments"'),
                        html.index('data-tab="testbook"'))
        # v1.11.94 (Stitch D4): dashboard-first nav order — داشبورد
        # leads the daily group, then today, then the TABS order.
        # (Before 1.11.94 today led; the strict total-order assertion
        # itself is unchanged, only the two swapped literals.)
        tabs = ['data-tab="dashboard"', 'data-tab="today"',
                'data-tab="program"', 'data-tab="classes"',
                'data-tab="remaining"',
                'data-tab="assignments"', 'data-tab="testbook"',
                'data-tab="exams"', 'data-tab="analytics"',
                'data-tab="calendar"', 'data-tab="settings"']
        pos = [html.index(t) for t in tabs]
        self.assertEqual(pos, sorted(pos))
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('const TABS = ["dashboard", "today", "program", "classes", "assignments", "testbook", "remaining", "exams", "reminders", "calendar", "settings", "analytics"];',
                      app)

    def test_asg_badge_and_first_primary(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="navAsgBadge"', html)
        self.assertIn('class="btn btn-primary page-primary" id="asgFirstBtn"',
                      html)
        self.assertIn('<button class="btn" id="asgAddBtn"', html)
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('const ab = document.getElementById("navAsgBadge");', app)
        self.assertIn("assignmentsList().filter(({ box: b }) => !isDone(b)).length",
                      app)
        self.assertIn("function goFirstRemainingAssignment() {", app)
        self.assertIn("row.classList.add(\"next-focus\");", app)
        self.assertIn("setTimeout(() => row.classList.remove(\"next-focus\"), 2500);",
                      app)
        self.assertIn("firstBtn.disabled = !document.querySelector('#assignmentsList .assign-card:not(.done)')",
                      app)

    def test_gemini_key_link(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="gmKeyLinkBtn"', html)
        self.assertIn('id="setGeminiKeyTitle"', html)
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('navigate({ tab: "settings", scroll: { type: "section", id: "setGeminiKeyTitle" } });',
                      app)

    def test_theme_lang_removed_from_settings(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="themeBtn"', html)
        self.assertIn('id="langBtn"', html)
        self.assertNotIn('id="setThemeDark"', html)
        self.assertNotIn('id="setThemeLight"', html)
        self.assertNotIn('id="setLangFa"', html)
        self.assertNotIn('id="setLangEn"', html)
        app = self._read(os.path.join("public", "app.js"))
        # v1.11.83 (C11): the dead wiring is gone — the elements were
        # removed from Settings in 1.11.66 and the null-guarded calls
        # served nothing. Theme/lang live only on the topbar toggle.
        self.assertNotIn('wireOnce(document.getElementById("setThemeDark")', app)
        self.assertNotIn('if (td) td.classList.toggle("btn-primary"', app)
        self.assertIn('document.getElementById("themeBtn").addEventListener("click", () => {', app)

    def test_tab_renamed(self):
        fa, en = self._i18n_keys()
        src = self._read(os.path.join("public", "i18n.js"))
        self.assertIn('tabProgram: "برنامه",', src)
        self.assertIn('tabProgram: "Programme",', src)
        self.assertNotIn("برنامه ماهانه", src)

    # ---------- PR4 closes, PR1 not widened, preservation ----------
    def test_pr4_closes_exit_sim_confirms(self):
        app = self._read(os.path.join("public", "app.js"))
        body = self._fn_body(app, "exitSim")
        self.assertIn('if (!confirm(t("simExitConfirm"))) return;', body)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("--z-toast: 100;", css)
        self.assertIn("--z-focus: 200;", css)

    def test_pr1_not_widened(self):
        # PR1 stays decision-only in this batch: the state merge keys
        # are unchanged, and no seq/ETag design was smuggled in.
        self.assertEqual(set(common._MERGED_STATE_KEYS),
                         {"done", "tests", "edits", "actualMinutes",
                          "tests_total"})
        self.assertNotIn("daysDone", common._MERGED_STATE_KEYS)
        self.assertNotIn("examTargets", common._MERGED_STATE_KEYS)
        self.assertNotIn("classLinks", common._MERGED_STATE_KEYS)
        self.assertNotIn("telegramChatId", common._MERGED_STATE_KEYS)

    def test_preservation_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        an = self._read(os.path.join("public", "analytics.js"))
        html = self._read(os.path.join("public", "index.html"))
        # Batch 1–2: tbSaveQueue, localBoxId, book-level merge,
        # lastSaveOk. (The box-level fill room marker from the 1.11.53
        # 100% useful fill was here until v1.11.78 removed the fill —
        # see TestRealUseful1178.test_11153_fills_removed.)
        self.assertIn("let tbSaveQueue = Promise.resolve();", app)
        self.assertIn("function localBoxId() {", app)
        self.assertIn("function mergeTestbookSeed(tb, seed) {", app)
        # Batch 3–4: sleep log keys, examTargets, classLinks, stage builder.
        self.assertIn("function buildStagePlan(opts) {", app)
        self.assertIn("function examTarget(", app)
        self.assertIn("state.classLinks", app)
        # Batch 5: weekly report, Telegram, meter, paste.
        self.assertIn("function weeklyReportData() {", an)
        self.assertIn("function sendWeeklyReportToTelegram() {", app)
        self.assertIn("function renderTestbookMeter() {", app)
        self.assertIn("function applyBulkPaste(text, inputs) {", app)
        self.assertIn('id="tgSettingsCard"', html)
        # Batch 6: uid_set, timeout, three-state contract, tab gates,
        # release-packaging pins.
        self.assertIn("uid_set = set(uid_map.values())",
                      self._read(os.path.join("server.py")))
        self.assertIn("function fetchWithTimeout(url, opts, ms) {", app)
        self.assertIn('if (currentTab === "dashboard") renderDashboard();', app)
        self.assertIn("test_release_packaging_covers_every_server_import",
                      self._read(os.path.join("tests", "test_server.py")))
        # 12 tabs, bulk delete, G-prefix.
        self.assertIn('const TABS = ["dashboard", "today", "program", "classes", "assignments", "testbook", "remaining", "exams", "reminders", "calendar", "settings", "analytics"];', app)
        self.assertIn("function bulkDeleteMatches(", app)
        self.assertIn("let gNavArmedAt = 0;", app)


class TestPR1_1167(unittest.TestCase):
    """v1.11.67 — PR1 (seq/ETag save sequencing, grouped-audit last item).

    The server assigns a monotonic sequence per save (seq.json); a
    stale full save is rejected (409) with the current state/testbook
    for a client-side rebase + retry; a stale beacon falls back to a
    patch merge; a partial POST is patched (merged keys only) and can
    never whole-replace daysDone or any other non-merged key.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None, headers=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def _reqh(self, base, method, path, obj=None, headers=None):
        """Like _req but also returns the response headers dict."""
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return (r.status, json.loads(r.read().decode("utf-8")),
                        dict(r.headers))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8")), dict(exc.headers)

    def _seed_tb(self):
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    def _full_state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _get_seq(self, base, kind="state"):
        st, _, hdrs = self._reqh(base, "GET",
                                 "/api/state" if kind == "state" else "/api/testbook")
        self.assertEqual(st, 200)
        key = "X-State-Seq" if kind == "state" else "X-Testbook-Seq"
        self.assertIn(key, hdrs)
        return int(hdrs[key])

    # ---------- version + i18n ----------
    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.67" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.67.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.67"))
        self.assertGreaterEqual(v["build_date"], "2026-11-27")

    def test_i18n_parity_1439_unchanged(self):
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1438)
        self.assertGreaterEqual(len(en), 1438)
        self.assertEqual(fa, en)

    # ---------- seq plumbing ----------
    def test_state_post_returns_seq_header_and_bumps_by_one(self):
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            st, _, hdrs = self._reqh(base, "POST", "/api/state",
                                     self._full_state(),
                                     {"X-State-Seq": str(s0),
                                      "X-State-Full": "1"})
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-State-Seq"]), s0 + 1)
            self.assertEqual(self._get_seq(base, "state"), s0 + 1)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_seq_bumps_on_box_create(self):
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            st, payload = self._req(base, "POST", "/api/boxes/create",
                                    {"title": "PR1 probe box",
                                     "subject": "calc",
                                     "date": "2026-11-26",
                                     "start": "09:00", "end": "10:00"})
            self.assertEqual(st, 200)
            self.assertEqual(self._get_seq(base, "state"), s0 + 1)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_seq_ahead_is_adopted(self):
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            st, _, hdrs = self._reqh(base, "POST", "/api/state",
                                     self._full_state(),
                                     {"X-State-Seq": str(s0 + 100),
                                      "X-State-Full": "1"})
            self.assertEqual(st, 200)
            # v1.11.68 (audit #2, L6): adopt sets the counter to
            # exactly the client value, and the save's own bump makes
            # it client+1 — the old +2 jump (adopt to client+1, then
            # the save bumped to client+2) is gone.
            self.assertEqual(int(hdrs["X-State-Seq"]), s0 + 101)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- partial POST can never wipe a non-merged key ----------
    def test_partial_post_never_wipes_daysDone(self):
        httpd, base = self._serve()
        try:
            # Seed the flag + a useful entry with a full save.
            s0 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(
                                  daysDone={"2026-11-26": True},
                                  usefulMinutes={"b001": 111}),
                              {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            # The audit repro: a bare partial POST used to wipe the flag.
            st, payload = self._req(base, "POST", "/api/state",
                                    {"daysDone": {}})
            self.assertEqual(st, 200)
            self.assertEqual(payload, {"ok": True})
            st, state = self._req(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(state["daysDone"], {"2026-11-26": True})
            self.assertEqual(state["usefulMinutes"], {"b001": 111})
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_partial_post_still_applies_merged_keys(self):
        httpd, base = self._serve()
        try:
            st, payload = self._req(base, "POST", "/api/state",
                                    {"done": {"b9": {"d": "2026-11-26"}}})
            self.assertEqual(st, 200)
            self.assertEqual(payload, {"ok": True})
            st, state = self._req(base, "GET", "/api/state")
            self.assertEqual(state["done"]["b9"], {"d": "2026-11-26"})
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_patch_only_unit(self):
        old = {"daysDone": {"2026-11-25": True, "2026-11-26": True},
               "usefulMinutes": {"b1": 600},
               "telegramChatId": "",
               "done": {"b1": {"d": "2026-11-25"}}}
        partial = {"daysDone": {"2026-11-25": True},
                   "usefulMinutes": {},
                   "telegramChatId": "abc!!",
                   "done": {"b2": {"d": "2026-11-26"}}}
        patched = common.merge_state_update_scoped(old, partial,
                                                   patch_only=True)
        self.assertEqual(patched["daysDone"], old["daysDone"])
        self.assertEqual(patched["usefulMinutes"], old["usefulMinutes"])
        # v1.11.67 refinement: a scalar non-merged key DOES apply in
        # patch mode (a scalar has no entries to wipe — this is what
        # the 1.11.64 telegramChatId live tests pin).
        self.assertEqual(patched["telegramChatId"], "abc!!")
        self.assertEqual(patched["done"]["b2"], {"d": "2026-11-26"})
        self.assertEqual(patched["done"]["b1"], {"d": "2026-11-25"})
        full = common.merge_state_update_scoped(old, partial)
        self.assertEqual(full["daysDone"], {"2026-11-25": True})

    def test_full_body_90pct_tolerance(self):
        # v1.11.67: a whole-state save that omits a few server-managed
        # keys (version / programme_start / programme_end — the
        # drivers' GOOD_STATE fixture shape) is still FULL, so its
        # non-merged keys apply. A body missing more is patched.
        from srv import common
        self.assertTrue(server._is_full_state_body(
            {k: v for k, v in common.DEFAULT_STATE.items()
             if k not in ("version", "programme_start", "programme_end")}))
        self.assertFalse(server._is_full_state_body({"daysDone": {}}))
        self.assertFalse(server._is_full_state_body({"done": {}}))
        httpd, base = self._serve()
        try:
            body = {k: v for k, v in common.DEFAULT_STATE.items()
                    if k not in ("version", "programme_start", "programme_end")}
            body["examTargets"] = {"maz-5": {"حسابان": 80}}
            st, resp = self._req(base, "POST", "/api/state", body)
            self.assertEqual(st, 200)
            st, got = self._req(base, "GET", "/api/state")
            self.assertEqual(got.get("examTargets"),
                             {"maz-5": {"حسابان": 80}})
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_partial_scalar_applies_live(self):
        # v1.11.67: a partial POST of a scalar non-merged key applies
        # (and is sanitized) — the 1.11.64 telegramChatId live checks.
        httpd, base = self._serve()
        try:
            st, resp = self._req(base, "POST", "/api/state",
                                 {"telegramChatId": "abc!!"})
            self.assertEqual(st, 200)
            st, got = self._req(base, "GET", "/api/state")
            self.assertEqual(got.get("telegramChatId"), "")
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- stale full save: 409 + rebase + retry ----------
    def test_stale_full_post_409_and_retry_lands(self):
        httpd, base = self._serve()
        try:
            # Both tabs boot on the same state.
            s0 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(
                                  daysDone={"2026-11-25": True}, done={}),
                              {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            s1 = self._get_seq(base, "state")
            # Tab A marks the 26th and ticks b8.
            st, _, hdrs = self._reqh(
                base, "POST", "/api/state",
                self._full_state(daysDone={"2026-11-25": True,
                                          "2026-11-26": True},
                                 done={"b8": {"d": "2026-11-26"}}),
                {"X-State-Seq": str(s1), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            s2 = int(hdrs["X-State-Seq"])
            self.assertEqual(s2, s1 + 1)
            # Tab B (stale seq s1) ticks b9; it never saw the 26th, so
            # its body still has only the 25th in daysDone.
            st, payload = self._req(
                base, "POST", "/api/state",
                self._full_state(daysDone={"2026-11-25": True},
                                 done={"b9": {"d": "2026-11-26"}}),
                {"X-State-Seq": str(s1), "X-State-Full": "1"})
            self.assertEqual(st, 409)
            self.assertEqual(payload["seq"], s2)
            self.assertEqual(payload["state"]["daysDone"],
                             {"2026-11-25": True, "2026-11-26": True})
            self.assertIn("b8", payload["state"]["done"])
            # B rebases (its daysDone was untouched since its last
            # sync, so it takes the server's; its own b9 tick stays)
            # and retries with the fresh seq.
            rebased = dict(payload["state"])
            rebased["done"] = dict(payload["state"]["done"])
            rebased["done"]["b9"] = {"d": "2026-11-26"}
            st, _, hdrs = self._reqh(base, "POST", "/api/state", rebased,
                                     {"X-State-Seq": str(s2),
                                      "X-State-Full": "1"})
            self.assertEqual(st, 200)
            st, state = self._req(base, "GET", "/api/state")
            self.assertEqual(state["daysDone"],
                             {"2026-11-25": True, "2026-11-26": True})
            self.assertIn("b8", state["done"])
            self.assertIn("b9", state["done"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_genuine_daysDone_deletion_applies(self):
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(daysDone={
                                  "2026-11-25": True, "2026-11-26": True}),
                              {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            s1 = self._get_seq(base, "state")
            # A full save with the current seq, 26th deleted: the
            # deletion applies and is NOT resurrected.
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(
                                  daysDone={"2026-11-25": True}),
                              {"X-State-Seq": str(s1), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            st, state = self._req(base, "GET", "/api/state")
            self.assertEqual(state["daysDone"], {"2026-11-25": True})
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_legacy_full_post_still_applies(self):
        httpd, base = self._serve()
        try:
            # No seq, no _full marker: the old roundtrip shape.
            st, payload = self._req(base, "POST", "/api/state",
                                    self._full_state(
                                        daysDone={"2026-11-27": True}))
            self.assertEqual(st, 200)
            self.assertEqual(payload, {"ok": True})
            st, state = self._req(base, "GET", "/api/state")
            self.assertEqual(state["daysDone"], {"2026-11-27": True})
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- beacon ----------
    def test_beacon_stale_patch_merges_ticks(self):
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(
                                  daysDone={"2026-11-26": True},
                                  done={"b1": {"d": "2026-11-26"}}),
                              {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            s1 = self._get_seq(base, "state")
            # Another tab saves (seq moves on).
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(
                                  daysDone={"2026-11-26": True},
                                  done={"b1": {"d": "2026-11-26"},
                                        "b8": {"d": "2026-11-26"}}),
                              {"X-State-Seq": str(s1), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            # A stale beacon from the closing tab: its tick lands, its
            # daysDone ({} — would wipe) does NOT clobber. 200, not 409.
            body = self._full_state(daysDone={},
                                    done={"b2": {"d": "2026-11-26"}})
            body["_seq"] = s1
            body["_full"] = True
            body["_beacon"] = True
            st, payload = self._req(base, "POST", "/api/state", body)
            self.assertEqual(st, 200)
            self.assertEqual(payload, {"ok": True})
            st, state = self._req(base, "GET", "/api/state")
            self.assertEqual(state["daysDone"], {"2026-11-26": True})
            self.assertIn("b1", state["done"])
            self.assertIn("b8", state["done"])
            self.assertIn("b2", state["done"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_beacon_current_seq_applies(self):
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(
                                  daysDone={"2026-11-26": True}),
                              {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            s1 = self._get_seq(base, "state")
            body = self._full_state(daysDone={})
            body["_seq"] = s1
            body["_full"] = True
            body["_beacon"] = True
            st, _ = self._req(base, "POST", "/api/state", body)
            self.assertEqual(st, 200)
            st, state = self._req(base, "GET", "/api/state")
            self.assertEqual(state["daysDone"], {})
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- testbook ----------
    def test_testbook_seq_replace_no_resurrection(self):
        httpd, base = self._serve()
        try:
            tb = self._seed_tb()
            t0 = self._get_seq(base, "testbook")
            st, _, hdrs = self._reqh(base, "POST", "/api/testbook", tb,
                                     {"X-Testbook-Seq": str(t0),
                                      "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            t1 = int(hdrs["X-Testbook-Seq"])
            self.assertEqual(t1, t0 + 1)
            # A seq-matched full save WITHOUT geom: the book is gone
            # (wholesale replace — the 1.11.61 caveat is resolved).
            body = {"books": [b for b in tb["books"] if b["id"] != "geom"],
                    "version": 2}
            st, saved = self._req(base, "POST", "/api/testbook", body,
                                  {"X-Testbook-Seq": str(t1),
                                   "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            # v1.11.71 (audit #2, L13): the 200 body is slim
            # ({"ok": true}) — the stored testbook is read via GET.
            self.assertEqual(saved, {"ok": True})
            st, loaded = self._req(base, "GET", "/api/testbook")
            self.assertNotIn("geom", [b["id"] for b in loaded["books"]])
            self.assertEqual(len(loaded["books"]), len(tb["books"]) - 1)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_testbook_stale_409_and_retry(self):
        httpd, base = self._serve()
        try:
            tb = self._seed_tb()
            t0 = self._get_seq(base, "testbook")
            st, _ = self._req(base, "POST", "/api/testbook", tb,
                              {"X-Testbook-Seq": str(t0),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            t1 = self._get_seq(base, "testbook")
            # A second full save moves the counter on.
            tb2 = json.loads(json.dumps(tb))
            tb2["books"][0]["chapters"][0]["topics"][0]["tests_total"] = 77
            st, _ = self._req(base, "POST", "/api/testbook", tb2,
                              {"X-Testbook-Seq": str(t1),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            t2 = self._get_seq(base, "testbook")
            # A stale full save is rejected with the current testbook.
            st, payload = self._req(base, "POST", "/api/testbook", tb,
                                    {"X-Testbook-Seq": str(t1),
                                     "X-Testbook-Full": "1"})
            self.assertEqual(st, 409)
            self.assertEqual(payload["seq"], t2)
            self.assertEqual(
                payload["testbook"]["books"][0]["chapters"][0]["topics"][0]["tests_total"],
                77)
            # Retry with the fresh seq lands.
            st, _ = self._req(base, "POST", "/api/testbook", tb,
                              {"X-Testbook-Seq": str(t2),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_testbook_legacy_merge_preserved(self):
        httpd, base = self._serve()
        try:
            tb = self._seed_tb()
            st, _ = self._req(base, "POST", "/api/testbook", tb)
            self.assertEqual(st, 200)
            # No seq, no _full: the 1.11.61 book-level merge keeps the
            # book absent from the body.
            body = {"books": [b for b in tb["books"] if b["id"] != "geom"]}
            st, saved = self._req(base, "POST", "/api/testbook", body)
            self.assertEqual(st, 200)
            # v1.11.71 (audit #2, L13): the 200 body is slim
            # ({"ok": true}) — the stored testbook is read via GET.
            self.assertEqual(saved, {"ok": True})
            st, loaded = self._req(base, "GET", "/api/testbook")
            self.assertEqual(st, 200)
            self.assertIn("geom", [b["id"] for b in loaded["books"]])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_testbook_stale_beacon_merges(self):
        httpd, base = self._serve()
        try:
            tb = self._seed_tb()
            t0 = self._get_seq(base, "testbook")
            st, _ = self._req(base, "POST", "/api/testbook", tb,
                              {"X-Testbook-Seq": str(t0),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            t1 = self._get_seq(base, "testbook")
            tb2 = json.loads(json.dumps(tb))
            tb2["books"][0]["chapters"][0]["topics"][0]["tests_total"] = 78
            st, _ = self._req(base, "POST", "/api/testbook", tb2,
                              {"X-Testbook-Seq": str(t1),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            # A stale beacon without geom, with the closing tab's OWN
            # edit (calc-c1-s1 = 55) and a stale copy of the chem book
            # (tests_total 0 — the tab never saw the 78). 200, not 409.
            body = json.loads(json.dumps(tb))
            body["books"] = [b for b in body["books"] if b["id"] != "geom"]
            calc = next(b for b in body["books"] if b["id"] == "calc")
            calc["chapters"][0]["topics"][0]["tests_total"] = 55
            body["_seq"] = t1
            body["_full"] = True
            body["_beacon"] = True
            st, saved = self._req(base, "POST", "/api/testbook", body)
            self.assertEqual(st, 200)
            # v1.11.71 (audit #2, L13): the 200 body is slim
            # ({"ok": true}) — the stored testbook is read via GET.
            self.assertEqual(saved, {"ok": True})
            st, loaded = self._req(base, "GET", "/api/testbook")
            self.assertEqual(st, 200)
            # The book absent from the body is preserved (no wipe).
            self.assertIn("geom", [b["id"] for b in loaded["books"]])
            # The closing tab's own edit lands.
            self.assertEqual(
                next(b for b in loaded["books"] if b["id"] == "calc")
                ["chapters"][0]["topics"][0]["tests_total"], 55)
            # Same-book concurrent edits stay last-writer-wins (the
            # pre-existing BUG-002 rule, documented in the version
            # notes): the stale beacon's older chem book wins by
            # arrival over the newer count. The fetch path resolves
            # this properly (409 + client-side 3-way rebase); only the
            # beacon — which cannot be rebased — keeps the merge.
            # (v1.11.71 L13: read the stored testbook via GET — the
            # 200 body is slim now.)
            self.assertEqual(
                next(b for b in loaded["books"] if b["id"] == "chem")
                ["chapters"][0]["topics"][0]["tests_total"], 0)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- client markers ----------
    def test_client_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        for marker in ("let serverSeq = null;",
                       "let lastSyncedState = null;",
                       "let tbServerSeq = null;",
                       "let lastSyncedTestbook = null;",
                       "function threeWayMergeState(",
                       "function threeWayMergeTestbook(",
                       '"X-State-Seq": serverSeq',
                       '"X-State-Full": "1"',
                       '"X-Testbook-Seq": tbServerSeq',
                       '"X-Testbook-Full": "1"',
                       "res.status === 409",
                       "_seq: serverSeq, _full: true, _beacon: true",
                       "_seq: tbServerSeq, _full: true, _beacon: true"):
            self.assertIn(marker, app)
        # The old per-tab counter is gone.
        self.assertNotIn("let saveSeq = 0;", app)
        self.assertNotIn("++saveSeq", app)


class TestAudit2Batch1_1168(unittest.TestCase):
    """v1.11.68 — Audit #2 Batch 1 «شکاف‌های PR1» (M1 + M2 + L1 + L6 + L20).

    M1: a stale beacon applies ONLY merged keys + activeTimer guards
    (beacon_only) — scalars and nullables no longer overwrite newer
    values. M2: replace-deleted testbook books are tombstoned and
    never resurrected by the merge/beacon/restore paths. L1: the
    testbook 409 reads the seq AFTER building the payload. L6: adopt
    sets exactly the client seq (the save's bump makes it client+1).
    L20: testbook save failures show the ب-۷ toast with a retry.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None, headers=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def _reqh(self, base, method, path, obj=None, headers=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return (r.status, json.loads(r.read().decode("utf-8")),
                        dict(r.headers))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8")), dict(exc.headers)

    def _seed_tb(self):
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    def _full_state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _get_seq(self, base, kind="state"):
        st, _, hdrs = self._reqh(base, "GET",
                                 "/api/state" if kind == "state" else "/api/testbook")
        self.assertEqual(st, 200)
        key = "X-State-Seq" if kind == "state" else "X-Testbook-Seq"
        self.assertIn(key, hdrs)
        return int(hdrs[key])

    def _get_tb(self, base):
        st, tb = self._req(base, "GET", "/api/testbook")
        self.assertEqual(st, 200)
        return tb

    def _restore_seed_tb(self, base):
        s = self._get_seq(base, "testbook")
        st, _ = self._req(base, "POST", "/api/testbook", self._seed_tb(),
                          {"X-Testbook-Seq": str(s), "X-Testbook-Full": "1"})
        self.assertEqual(st, 200)

    # ---------- version + i18n ----------
    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.68" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.68.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.68"))
        self.assertGreaterEqual(v["build_date"], "2026-11-28")

    # ---------- L6: adopt lands on client+1 ----------
    def test_adopt_lands_on_client_plus_one(self):
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            seq_path = os.path.join(os.environ["KONKUR_DATA_DIR"], "seq.json")
            if os.path.isfile(seq_path):
                os.remove(seq_path)
            st, _, hdrs = self._reqh(base, "POST", "/api/state",
                                     self._full_state(),
                                     {"X-State-Seq": str(s0 + 100),
                                      "X-State-Full": "1"})
            self.assertEqual(st, 200)
            # v1.11.68: adopt sets exactly the client value; the
            # save's own bump makes it client+1 (was client+2).
            self.assertEqual(int(hdrs["X-State-Seq"]), s0 + 101)
            self.assertEqual(self._get_seq(base, "state"), s0 + 101)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- M1: beacon_only unit ----------
    def test_beacon_only_unit(self):
        old = {"theme": "dark",
               "assignments": [{"id": "aB"}],
               "sim": {"examId": "maz-5"},
               "lastErrorReview": "2026-11-26",
               "telegramChatId": "",
               "daysDone": {"2026-11-26": True},
               "usefulMinutes": {"b1": 600},
               "actualMinutes": {"b1": 600},
               "done": {"b1": {"d": "2026-11-26"}},
               "activeTimer": None}
        stale_beacon = {"theme": "light",
                        "assignments": None,
                        "sim": None,
                        "lastErrorReview": None,
                        "telegramChatId": "zzz",
                        "daysDone": {"2026-11-27": True},
                        "usefulMinutes": {"b1": 500},
                        "actualMinutes": {"b1": 600},
                        "done": {"b2": {"d": "2026-11-27"}},
                        "activeTimer": None}
        out = common.merge_state_update_scoped(
            old, stale_beacon, patch_only=True, beacon_only=True)
        # Scalars and nullables are ignored: the newer values survive.
        self.assertEqual(out["theme"], "dark")
        self.assertEqual(out["assignments"], [{"id": "aB"}])
        self.assertEqual(out["sim"], {"examId": "maz-5"})
        self.assertEqual(out["lastErrorReview"], "2026-11-26")
        self.assertEqual(out["telegramChatId"], "")
        # Dict/list non-merged keys are ignored too.
        self.assertEqual(out["daysDone"], {"2026-11-26": True})
        self.assertEqual(out["usefulMinutes"], {"b1": 600})
        # Merged keys still land (the beacon's only job).
        self.assertEqual(out["done"]["b2"], {"d": "2026-11-27"})
        self.assertEqual(out["done"]["b1"], {"d": "2026-11-26"})
        # ... while plain patch_only (explicit partial POST) still
        # applies the scalar — the 1.11.64 telegramChatId pin.
        patched = common.merge_state_update_scoped(
            old, stale_beacon, patch_only=True)
        self.assertEqual(patched["theme"], "light")
        self.assertIsNone(patched["assignments"])

    def test_beacon_only_activeTimer_guards(self):
        running = {"boxId": "b1", "startedAt": 1000,
                   "sessionStartedAt": 500, "status": "running",
                   "accumulated": 0}
        old = {"actualMinutes": {"b1": 600}, "activeTimer": running,
               "done": {}}
        # Stale null without banked seconds must not wipe the timer.
        out = common.merge_state_update_scoped(
            old, {"activeTimer": None, "actualMinutes": {"b1": 600}},
            patch_only=True, beacon_only=True)
        self.assertEqual(out["activeTimer"], running)
        # Stale null WITH banked seconds is a real stop: it applies.
        out = common.merge_state_update_scoped(
            old, {"activeTimer": None, "actualMinutes": {"b1": 900}},
            patch_only=True, beacon_only=True)
        self.assertIsNone(out["activeTimer"])
        # A newer timer session replaces the stored one (PR3 guard).
        newer = {"boxId": "b1", "startedAt": 2000,
                 "sessionStartedAt": 1500, "status": "running",
                 "accumulated": 0}
        out = common.merge_state_update_scoped(
            old, {"activeTimer": newer, "actualMinutes": {"b1": 600}},
            patch_only=True, beacon_only=True)
        self.assertEqual(out["activeTimer"], newer)

    # ---------- M1: stale beacon live ----------
    def test_stale_beacon_live_keeps_newer_scalars(self):
        httpd, base = self._serve()
        try:
            # Tab B saves the newer values (full save, current seq).
            s0 = self._get_seq(base, "state")
            st, _, hdrs = self._reqh(
                base, "POST", "/api/state",
                self._full_state(theme="dark",
                                 assignments=[{"id": "aB"}],
                                 sim={"examId": "maz-5",
                                      "endsAt": 1796000000000,
                                      "rows": {"calc": {"correct": 1,
                                                        "wrong": 0,
                                                        "unanswered": 0}}},
                                 lastErrorReview="2026-11-26",
                                 daysDone={"2026-11-26": True},
                                 usefulMinutes={"b001": 600},
                                 actualMinutes={"b001": 600},
                                 done={}),
                {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            s1 = int(hdrs["X-State-Seq"])
            # Tab A (stale seq s0) closes: pagehide beacon with the
            # OLD values — light theme, nulls, a 27th day-flag, and
            # one tick of its own (b002) that must still land.
            body = self._full_state(
                theme="light", assignments=None, sim=None,
                lastErrorReview=None, daysDone={"2026-11-27": True},
                usefulMinutes={"b001": 500}, actualMinutes={"b001": 600},
                done={"b002": {"d": "2026-11-27"}})
            body.update({"_seq": s0, "_full": True, "_beacon": True})
            st, payload = self._req(base, "POST", "/api/state", body)
            self.assertEqual(st, 200)
            self.assertEqual(payload, {"ok": True})
            st, state = self._req(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            # The newer scalars/nullables survive the stale beacon.
            self.assertEqual(state["theme"], "dark")
            self.assertEqual(state["assignments"], [{"id": "aB"}])
            self.assertEqual(state["sim"],
                             {"examId": "maz-5", "endsAt": 1796000000000,
                              "rows": {"calc": {"correct": 1, "wrong": 0,
                                                "unanswered": 0}}})
            self.assertEqual(state["lastErrorReview"], "2026-11-26")
            # The beacon's day-flag/useful changes are dropped.
            self.assertEqual(state["daysDone"], {"2026-11-26": True})
            self.assertEqual(state["usefulMinutes"], {"b001": 600})
            # ... while its tick (a merged key) lands.
            self.assertEqual(state["done"].get("b002"),
                             {"d": "2026-11-27"})
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_current_beacon_applies_authoritatively(self):
        # Guard against over-blocking: a CURRENT beacon is a normal
        # save — its scalars and deletions still apply.
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(theme="dark",
                                               daysDone={"2026-11-26": True}),
                              {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            s1 = self._get_seq(base, "state")
            body = self._full_state(theme="light", daysDone={})
            body.update({"_seq": s1, "_full": True, "_beacon": True})
            st, payload = self._req(base, "POST", "/api/state", body)
            self.assertEqual(st, 200)
            st, state = self._req(base, "GET", "/api/state")
            self.assertEqual(state["theme"], "light")
            self.assertEqual(state["daysDone"], {})
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- M2: testbook tombstone live ----------
    def test_tombstone_blocks_beacon_resurrection(self):
        httpd, base = self._serve()
        try:
            geom = {"id": "geom", "title": "هندسه جامع", "chapters": []}
            calc = {"id": "calc", "title": "حسابان جامع", "chapters": []}
            s0 = self._get_seq(base, "testbook")
            st, _ = self._req(base, "POST", "/api/testbook",
                              {"books": [geom, calc]},
                              {"X-Testbook-Seq": str(s0),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            s1 = self._get_seq(base, "testbook")
            # Tab A deletes geom with a seq-matched replace save.
            st, _ = self._req(base, "POST", "/api/testbook",
                              {"books": [calc]},
                              {"X-Testbook-Seq": str(s1),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            s2 = self._get_seq(base, "testbook")
            tb = self._get_tb(base)
            self.assertEqual([b["id"] for b in tb["books"]], ["calc"])
            tombs = repository.load_testbook_tombstones()
            self.assertIn("geom", tombs)
            # Tab B (stale tb seq s1) closes: its beacon still carries
            # geom. The audit repro: geom came back. Now it must not.
            body = {"books": [geom, calc],
                    "_seq": s1, "_full": True, "_beacon": True}
            st, _ = self._req(base, "POST", "/api/testbook", body)
            self.assertEqual(st, 200)
            tb = self._get_tb(base)
            self.assertEqual([b["id"] for b in tb["books"]], ["calc"])
            # A legacy merge save carrying geom must not revive it
            # either.
            st, _ = self._req(base, "POST", "/api/testbook",
                              {"books": [geom, calc]})
            self.assertEqual(st, 200)
            tb = self._get_tb(base)
            self.assertEqual([b["id"] for b in tb["books"]], ["calc"])
            # A deliberate re-add via replace clears the tombstone.
            s3 = self._get_seq(base, "testbook")
            st, _ = self._req(base, "POST", "/api/testbook",
                              {"books": [calc, geom]},
                              {"X-Testbook-Seq": str(s3),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            tb = self._get_tb(base)
            self.assertEqual([b["id"] for b in tb["books"]],
                             ["calc", "geom"])
            self.assertNotIn("geom",
                             repository.load_testbook_tombstones())
            # Leave a sane testbook for the classes after this one.
            self._restore_seed_tb(base)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- L1: 409 seq is fresh after a corrupt restore ----------
    def test_l1_409_seq_is_fresh_after_corrupt_restore(self):
        httpd, base = self._serve()
        try:
            # A valid testbook save first, so a backup exists to
            # restore from.
            s0 = self._get_seq(base, "testbook")
            st, _ = self._req(base, "POST", "/api/testbook",
                              self._seed_tb(),
                              {"X-Testbook-Seq": str(s0),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            s1 = self._get_seq(base, "testbook")
            # Corrupt the file on disk.
            tb_path = os.path.join(os.environ["KONKUR_DATA_DIR"],
                                   "testbook.json")
            with open(tb_path, "w", encoding="utf-8") as f:
                f.write("{not json at all")
            # A stale full save: the 409 branch restores the file
            # from backup (bumping the counter) and must report the
            # POST-restore seq — not the pre-load one.
            st, payload = self._req(
                base, "POST", "/api/testbook", self._seed_tb(),
                {"X-Testbook-Seq": str(s0), "X-Testbook-Full": "1"})
            self.assertEqual(st, 409)
            st, _, hdrs = self._reqh(base, "GET", "/api/testbook")
            self.assertEqual(st, 200)
            self.assertEqual(payload["seq"], int(hdrs["X-Testbook-Seq"]))
            self.assertEqual(payload["seq"], s1 + 1)
            # The restored testbook is the pre-corruption content.
            self.assertEqual(len(payload["testbook"]["books"]),
                             len(self._seed_tb()["books"]))
            self._restore_seed_tb(base)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- L20: testbook save failure shows the toast + retry ----------
    def test_l20_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        start = app.index("function runSaveTestbook() {")
        self.assertGreaterEqual(start, 0)
        rest = app[start:]
        end = rest.index("\nfunction ", 10)
        body = rest[:end]
        # All three failure paths (non-409, retries exhausted, catch)
        # show the ب-۷ toast with a retry that re-runs the save.
        self.assertEqual(body.count("toastNotSavedReason"), 3)
        self.assertEqual(body.count("fn: () => runSaveTestbook()"), 3)
        self.assertIn("retryBtn", body)


class TestAudit2Batch2_1169(unittest.TestCase):
    """v1.11.69 — Audit #2 Batch 2 «هم‌روندی پوش و pull» (M4 + C4 + L18 + L16).

    M4: PUSH_RUN_LOCK (option (a) — a dedicated plain Lock) serializes
    whole sync runs again; released only around each _push_deletions
    chunk so a queued pull/push-one slips in between chunks (PR6
    behaviour). C4: the stale whole-run-serialization comments now
    name PUSH_RUN_LOCK. L18: the bulk-delete push uses fetchWithTimeout.
    L16: merge_calendar_events uses one (date, start, title) -> box
    index built before the event loop, with identical semantics.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        with open(os.path.join(TREE, "public", "i18n.js"),
                  encoding="utf-8") as f:
            src = f.read()
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def setUp(self):
        self._reset()

    def tearDown(self):
        self._reset()

    def _state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _seed_events(self):
        with open(os.path.join(TREE, "public", "data.json"),
                  encoding="utf-8") as f:
            seed = json.load(f)
        return [{"uid": "evt-" + b["id"], "title": b.get("title") or b["id"],
                 "date": b["date"], "start": b.get("start", "09:00"),
                 "end": b.get("end", "10:00")} for b in seed["boxes"]]

    # ---------- version + i18n ----------
    def test_version_and_notes(self):
        # v1.11.70 (M3, relative pins): the absolute pin
        # (version == "1.11.69" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.69.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch3_1170.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.69"))
        self.assertGreaterEqual(v["build_date"], "2026-11-28")

    def test_i18n_parity_1439_unchanged(self):
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1438)
        self.assertGreaterEqual(len(en), 1438)
        self.assertEqual(fa, en)

    # ---------- M4: whole-run serialization ----------
    def test_push_run_lock_markers(self):
        srv_src = self._read(os.path.join("srv", "common.py"))
        self.assertIn("PUSH_RUN_LOCK = threading.Lock()", srv_src)
        self.assertIn("def _with_push_run_lock(fn):", srv_src)
        src = self._read("server.py")
        self.assertIn("@_with_push_run_lock\n@_with_sync_lock\n"
                      "def box_api_push_one", src)
        self.assertIn("@_with_push_run_lock\n@_with_sync_lock\n"
                      "def run_calendar_sync", src)
        self.assertIn("PUSH_RUN_LOCK.acquire()", src)
        self.assertIn("PUSH_RUN_LOCK.release()", src)

    def test_stale_serialization_comments_corrected(self):
        # C4: none of the stale claims (plus the two phase-B headers
        # that described the old scope) may survive.
        for rel in ("server.py", os.path.join("srv", "common.py")):
            src = self._read(rel)
            for stale in ("SYNC_LOCK still serializes whole sync/push",
                          "serialized under SYNC_LOCK with",
                          "Whole-run serialization (SYNC_LOCK)",
                          "SYNC_LOCK only, NO STATE_LOCK"):
                self.assertNotIn(stale, src, (rel, stale))
        src = self._read("server.py")
        self.assertIn("PUSH_RUN_LOCK, v1.11.69, M4, serializes whole",
                      src)
        self.assertIn("PUSH_RUN_LOCK, v1.11.69", src)

    def _push_fixture(self, with_custom=True, with_deleted=False):
        # One custom box pending a create (+ optionally one deleted
        # programme box whose event must be DELETEed), fake OAuth and
        # a fake google_api that records every call. The fake returns
        # a real event id for creates so the first push records the
        # mapping and a second push must create nothing.
        boxes = [{"id": "b900", "title": "حسابان: جلسه",
                  "date": "2026-11-24", "start": "12:30", "end": "14:00",
                  "subject": "حسابان"}]
        uid_map = {}
        if with_deleted:
            uid_map["ev-900@google.com"] = "b900"
        prog = {"boxes": boxes, "uid_map": uid_map,
                "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        custom = []
        app_edited = {}
        pending = []
        if with_custom:
            custom = [{"id": "custom-m4", "title": "مرور شیمی",
                       "date": "2026-11-26", "start": "10:00",
                       "end": "11:30", "subject": "شیمی",
                       "topic": "مرور", "is_test": False,
                       "tests_total": 0, "note": ""}]
            app_edited = {"custom-m4": 1000.0}
            pending = ["custom-m4"]
        deleted = ["b900"] if with_deleted else []
        server.save_state(self._state(custom_boxes=custom, deleted=deleted))
        server.save_push_state({
            "event_map": {}, "ical_map": {}, "created_event_ids": [],
            "last_pushed": {},
            "app_edited_at": app_edited,
            "pending": pending, "done_synced": {}, "last_push": None})
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"access_token": "x", "refresh_token": "y"})
        calls = []

        def _fake(method, path, body=None):
            calls.append((method, path))
            if method == "POST" and path == "/calendars/primary/events":
                return {"id": "evt-created-1",
                        "iCalUID": "evt-created-1@google.com"}
            return {}

        def _empty_refresh(time_min, time_max, base=None):
            return {}
        return calls, _fake, _empty_refresh

    def test_concurrent_pushes_serialize_and_create_once(self):
        # M4 regression: the audit proved overlap with slow wrappers
        # on _push_creates_updates/_push_done (2.05 s wall, max 2 in
        # phase B). With PUSH_RUN_LOCK the two runs must serialize
        # (wall ~2 s for 2 x 2 slow wrappers) and only ONE Google
        # event may be created for the same box.
        import threading
        import time
        calls, fake, empty_refresh = self._push_fixture()
        real_api = server.google_api
        real_refresh = server.refresh_event_id_map
        real_cu = server._push_creates_updates
        real_done = server._push_done
        state = {"in_phase_b": 0, "max_in_phase_b": 0}
        lock = threading.Lock()

        def _wrap(orig):
            def wrapper(*a, **kw):
                with lock:
                    state["in_phase_b"] += 1
                    state["max_in_phase_b"] = max(
                        state["max_in_phase_b"], state["in_phase_b"])
                time.sleep(0.5)
                try:
                    return orig(*a, **kw)
                finally:
                    with lock:
                        state["in_phase_b"] -= 1
            return wrapper

        server.google_api = fake
        server.refresh_event_id_map = empty_refresh
        server._push_creates_updates = _wrap(real_cu)
        server._push_done = _wrap(real_done)
        results = {}
        try:
            def _run(tag):
                t0 = time.perf_counter()
                results[tag] = server.push_to_google(manual=True)
                results[tag + "_wall"] = time.perf_counter() - t0

            t1 = threading.Thread(target=_run, args=("manual",))
            t2 = threading.Thread(target=_run, args=("auto",))
            t0 = time.perf_counter()
            t1.start()
            t2.start()
            t1.join()
            t2.join()
            wall = time.perf_counter() - t0
        finally:
            server.google_api = real_api
            server.refresh_event_id_map = real_refresh
            server._push_creates_updates = real_cu
            server._push_done = real_done
        self.assertTrue(results["manual"].get("ok"), results["manual"])
        self.assertTrue(results["auto"].get("ok"), results["auto"])
        self.assertEqual(state["max_in_phase_b"], 1, state)
        # Serial: 2 runs x (0.5 + 0.5) s of slow wrappers = 2.0 s;
        # overlapped runs would finish in ~1.0 s.
        self.assertGreaterEqual(wall, 1.6, wall)
        creates = [c for c in calls
                   if c == ("POST", "/calendars/primary/events")]
        self.assertEqual(len(creates), 1, calls)
        # Either thread may win the lock race — exactly one of the
        # two runs creates the event, the other sees the mapping.
        self.assertEqual(sorted([results["manual"]["summary"]["created"],
                                 results["auto"]["summary"]["created"]]),
                         [0, 1], results)

    def test_push_run_lock_released_around_deletion_chunks(self):
        # M4 + PR6: PUSH_RUN_LOCK must be FREE inside a deletion chunk
        # (so a queued pull/push-one slips in between chunks) and HELD
        # during the creates phase; SYNC_LOCK must be HELD inside the
        # chunk (the per-chunk decorator). Sampled live from the fake
        # google_api while the calls run.
        from srv.common import PUSH_RUN_LOCK, SYNC_LOCK
        calls, fake, empty_refresh = self._push_fixture(
            with_custom=True, with_deleted=True)
        seen = {}

        def _probing_fake(method, path, body=None):
            if method == "DELETE":
                seen["delete_push_free"] = PUSH_RUN_LOCK.acquire(
                    blocking=False)
                if seen["delete_push_free"]:
                    PUSH_RUN_LOCK.release()
                seen["delete_sync_held"] = not SYNC_LOCK.acquire(
                    blocking=False)
                if not seen["delete_sync_held"]:
                    SYNC_LOCK.release()
            if method == "POST" and path == "/calendars/primary/events":
                seen["create_push_held"] = not PUSH_RUN_LOCK.acquire(
                    blocking=False)
                if not seen["create_push_held"]:
                    PUSH_RUN_LOCK.release()
                seen["create_sync_free"] = SYNC_LOCK.acquire(
                    blocking=False)
                if seen["create_sync_free"]:
                    SYNC_LOCK.release()
            return fake(method, path, body)

        real_api = server.google_api
        real_refresh = server.refresh_event_id_map
        server.google_api = _probing_fake
        server.refresh_event_id_map = empty_refresh
        try:
            r = server.push_to_google(manual=True)
        finally:
            server.google_api = real_api
            server.refresh_event_id_map = real_refresh
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["summary"]["removed"], 1, r)
        self.assertEqual(r["summary"]["created"], 1, r)
        self.assertTrue(seen.get("delete_push_free"), seen)
        self.assertTrue(seen.get("delete_sync_held"), seen)
        self.assertTrue(seen.get("create_push_held"), seen)
        self.assertTrue(seen.get("create_sync_free"), seen)

    # ---------- L18: bulk-delete push timeout ----------
    def test_bulk_delete_push_uses_fetch_with_timeout(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertEqual(app.count('fetch("/api/calendar/push"'), 0)
        # v1.11.82 (UI-audit batch 3, M11): 4 → 3 — the calendar tab's
        # sync button no longer runs its own pull+push copy; it routes
        # through topbarSync(), so one push call site is gone.
        self.assertEqual(
            app.count('fetchWithTimeout("/api/calendar/push", '
                      '{ method: "POST" })'), 3)

    # ---------- L16: first-pull index ----------
    def test_first_pull_links_all_seed_boxes_via_index(self):
        events = self._seed_events()
        s = server.merge_calendar_events(events, set(), "test-1169",
                                         apply=True)
        self.assertEqual(s.get("added"), 0, s)
        self.assertEqual(s.get("updated"), 0, s)
        prog = server.load_programme()
        self.assertEqual(len(prog.get("uid_map") or {}), 318, s)

    def test_empty_deleted_matches_no_deleted_boxes(self):
        # The deleted-empty skip must not change outcomes: a dry run
        # with deleted=[] and one with a nonexistent deleted id must
        # produce identical summaries.
        events = self._seed_events()
        s1 = server.merge_calendar_events(events, set(), "test-1169",
                                          apply=False)
        server.save_state(self._state(deleted=["b999-nonexistent"]))
        s2 = server.merge_calendar_events(events, set(), "test-1169",
                                          apply=False)
        for k in ("added", "updated", "removed", "unlinked"):
            self.assertEqual(s1.get(k), s2.get(k), (k, s1, s2))

    def test_ambiguous_triple_still_links_nothing(self):
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه",
             "date": "2026-11-24", "start": "12:30", "end": "14:00",
             "subject": "حسابان"},
            {"id": "b901", "title": "حسابان: جلسه",
             "date": "2026-11-24", "start": "12:30", "end": "14:00",
             "subject": "حسابان"},
        ], "uid_map": {}, "tombstone_uids": [], "tombstone_box_ids": [],
            "meta": {}}
        server.save_programme(prog)
        ev = [{"uid": "evt-ambig", "title": "حسابان: جلسه",
               "date": "2026-11-24", "start": "12:30", "end": "14:00"}]
        s = server.merge_calendar_events(ev, set(), "test-1169",
                                         apply=True)
        self.assertEqual(s.get("added"), 0, s)
        prog = server.load_programme()
        self.assertNotIn("evt-ambig", prog.get("uid_map") or {})
        self.assertEqual(len(prog["boxes"]), 2)

    def test_deleted_box_event_tombstones_uid(self):
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه",
             "date": "2026-11-24", "start": "12:30", "end": "14:00",
             "subject": "حسابان"},
        ], "uid_map": {}, "tombstone_uids": [], "tombstone_box_ids": [],
            "meta": {}}
        server.save_programme(prog)
        server.save_state(self._state(deleted=["b900"]))
        ev = [{"uid": "evt-gone", "title": "حسابان: جلسه",
               "date": "2026-11-24", "start": "12:30", "end": "14:00"}]
        s = server.merge_calendar_events(ev, set(), "test-1169",
                                         apply=True)
        self.assertEqual(s.get("added"), 0, s)
        prog = server.load_programme()
        self.assertNotIn("evt-gone", prog.get("uid_map") or {})
        self.assertIn("evt-gone", prog.get("tombstone_uids") or [])


class TestAudit2Batch3_1170(unittest.TestCase):
    """v1.11.70 — Audit #2 Batch 3 «بدهی تست و پاکسازی» (M3 + L26 + L32 + L22).

    M3 (option (a) of the report): the in-repo suite is green again —
    the 41 stale version/i18n pins are now RELATIVE (floors + one
    canonical live pin), and a meta-test pins the policy itself.
    L26: PR1 client-merge edge tests (via node), corrupt seq.json,
    the exact 90% boundary, 409-exhaustion, testbook adopt.
    L32: the scratch dir walks up from TREE (see
    test_reexport_allowlist_stays_real). L22: dead JS removed.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None, headers=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def _reqh(self, base, method, path, obj=None, headers=None):
        """Like _req but also returns the response headers dict."""
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return (r.status, json.loads(r.read().decode("utf-8")),
                        dict(r.headers))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8")), dict(exc.headers)

    def _seed_tb(self):
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    def _full_state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _get_seq(self, base, kind="state"):
        st, _, hdrs = self._reqh(base, "GET",
                                 "/api/state" if kind == "state" else "/api/testbook")
        self.assertEqual(st, 200)
        key = "X-State-Seq" if kind == "state" else "X-Testbook-Seq"
        self.assertIn(key, hdrs)
        return int(hdrs[key])

    # ---------- M3: canonical version + i18n pins ----------
    def test_version_and_notes(self):
        # v1.11.71 (M3, relative pins): the absolute pin
        # (version == "1.11.70" + that version's notes markers)
        # went stale the moment the next version rewrote
        # version.json — notes are rewritten wholesale per
        # version by design. What survives is the floor: the
        # version and build date never go backwards. The
        # batch's notes text is archived in its release zip
        # (studyflow-v1.11.70.zip); its features stay pinned by
        # the behavioural/marker tests in this class. The
        # live notes pin for the CURRENT version is
        # TestAudit2Batch4_1171.test_version_and_notes.
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.70"))
        self.assertGreaterEqual(v["build_date"], "2026-11-28")
        httpd, base = self._serve()
        try:
            st, live = self._req(base, "GET", "/api/version")
            self.assertEqual(st, 200)
            self.assertEqual(live["version"], v["version"])
            self.assertEqual(live["build_date"], v["build_date"])
        finally:
            httpd.shutdown()
            httpd.server_close()
        fa, en = self._i18n_keys()
        # Live notes pin: names the CURRENT version's markers
        # (updated on every bump; the previous batch's own markers
        # live on in that batch class's behavioural tests).
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    def test_i18n_parity_and_floor(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1438)
        self.assertGreaterEqual(len(en), 1438)

    def test_no_absolute_pins_remain(self):
        # v1.11.70 (M3): the policy itself is pinned — an absolute
        # version pin or an exact i18n-count pin must never creep back
        # in. The patterns are built by concatenation so this test's
        # own source never contains them literally.
        with open(os.path.join(TREE, "tests", "test_server.py"),
                  encoding="utf-8") as f:
            src = f.read()
        pat_v = "assertEqual(v[\"ver" + "sion\"],"
        hits_v = [ln for ln in src.split("\n") if pat_v in ln]
        # the ONLY legitimate hit is the updater fixture: a zip that
        # declares 1.11.20 must validate as 1.11.20.
        self.assertEqual(len(hits_v), 1, hits_v)
        self.assertIn("\"1.11.20\"", hits_v[0])
        pat_fa = "assertEqual(len(fa)" + ","
        pat_en = "assertEqual(len(en)" + ","
        self.assertNotIn(pat_fa, src)
        self.assertNotIn(pat_en, src)

    # ---------- L22: dead functions are gone ----------
    def test_l22_dead_functions_removed(self):
        app = self._read(os.path.join("public", "app.js"))
        an = self._read(os.path.join("public", "analytics.js"))
        for fn in ("function topicSolved(", "function topicCorrect(",
                   "function topicWrong(", "function distributeCapped(",
                   "function renderNext7Into(", "function next7Html(",
                   "function buildDeyPlan("):
            self.assertNotIn(fn, app)
        self.assertNotIn("function programmeElapsedPct(", an)

    # ---------- L26: PR1 client-merge edges (Node) ----------
    def test_pr1_client_merge_edges(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = os.path.join(TREE, "tests", "pr1_merge_checks.js")
        proc = subprocess.run([node, script], capture_output=True,
                              text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("FAILS: 0", proc.stdout)

    # ---------- L26: corrupt seq.json ----------
    def test_corrupt_seq_json_returns_zeros(self):
        import tempfile
        from unittest import mock
        cases = ("{garbage,,,", "[1, 2, 3]",
                 '{"state": "x", "testbook": null}')
        for garbage in cases:
            with tempfile.NamedTemporaryFile(
                    "w", suffix=".json", delete=False,
                    encoding="utf-8") as f:
                f.write(garbage)
                path = f.name
            try:
                with mock.patch.object(repository, "SEQ_FILE", path):
                    self.assertEqual(repository.load_seq(),
                                     {"state": 0, "testbook": 0})
                    self.assertEqual(repository.read_seq("state"), 0)
                    self.assertEqual(repository.read_seq("testbook"), 0)
            finally:
                os.unlink(path)

    def test_corrupt_seq_json_adopt_client_plus_one(self):
        # v1.11.70 (L26): a corrupt seq.json behaves like a lost one —
        # the counters restart at 0 and a client-ahead full save is
        # adopted, landing at client+1 (the v1.11.68 L6 fix).
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            seq_path = os.path.join(os.environ["KONKUR_DATA_DIR"],
                                    "seq.json")
            with open(seq_path, "w", encoding="utf-8") as f:
                f.write("{not json,,,")
            self.assertEqual(self._get_seq(base, "state"), 0)
            st, _, hdrs = self._reqh(base, "POST", "/api/state",
                                     self._full_state(),
                                     {"X-State-Seq": str(s0 + 50),
                                      "X-State-Full": "1"})
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-State-Seq"]), s0 + 51)
            self.assertEqual(self._get_seq(base, "state"), s0 + 51)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- L26: testbook adopt lands on client+1 ----------
    def test_testbook_adopt_client_plus_one(self):
        httpd, base = self._serve()
        try:
            t0 = self._get_seq(base, "testbook")
            seq_path = os.path.join(os.environ["KONKUR_DATA_DIR"],
                                    "seq.json")
            if os.path.isfile(seq_path):
                os.remove(seq_path)
            st, _, hdrs = self._reqh(base, "POST", "/api/testbook",
                                     self._seed_tb(),
                                     {"X-Testbook-Seq": str(t0 + 100),
                                      "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-Testbook-Seq"]), t0 + 101)
            self.assertEqual(self._get_seq(base, "testbook"), t0 + 101)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- L26: exact 90% boundary (L2) ----------
    def test_ninety_percent_boundary_43_full_42_partial(self):
        # DEFAULT_STATE has 47 keys (v1.11.90 adds
        # reminders): full iff present * 10 >= 423,
        # i.e. 43 keys. A 43-key body without a marker is FULL (the
        # present daysDone:{} applies); a 42-key body is PARTIAL (the
        # dict non-merged key is ignored, the flag survives).
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(daysDone={"2026-11-26": True}),
                              {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            st, cur = self._req(base, "GET", "/api/state")
            self.assertEqual(cur["daysDone"], {"2026-11-26": True})
            # 43 keys: full.
            body43 = self._full_state(daysDone={})
            for k in ("version", "programme_start", "programme_end",
                      "sim"):
                body43.pop(k, None)
            self.assertEqual(
                len(set(body43) & set(common.DEFAULT_STATE)), 43)
            s1 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state", body43,
                              {"X-State-Seq": str(s1)})
            self.assertEqual(st, 200)
            st, cur = self._req(base, "GET", "/api/state")
            self.assertEqual(cur["daysDone"], {})
            # Re-seed the flag, then a 42-key body: partial.
            s2 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(daysDone={"2026-11-26": True}),
                              {"X-State-Seq": str(s2), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            body42 = self._full_state(daysDone={})
            for k in ("version", "programme_start", "programme_end",
                      "sim", "exams"):
                body42.pop(k, None)
            self.assertEqual(
                len(set(body42) & set(common.DEFAULT_STATE)), 42)
            s3 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state", body42,
                              {"X-State-Seq": str(s3)})
            self.assertEqual(st, 200)
            st, cur = self._req(base, "GET", "/api/state")
            self.assertEqual(cur["daysDone"], {"2026-11-26": True})
            # Leave the shared test state clean.
            s4 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(daysDone={}),
                              {"X-State-Seq": str(s4), "X-State-Full": "1"})
            self.assertEqual(st, 200)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- L26: 409-exhaustion (server side) ----------
    def test_409_exhaustion_three_in_a_row(self):
        # Three consecutive stale full saves each 409 with the same
        # server seq and leave the state untouched; the next
        # current-seq save lands. (The client-side toast + retry for
        # the exhaustion is pinned in verify1170.js, jsdom.)
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(daysDone={"2026-11-26": True}),
                              {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            s1 = self._get_seq(base, "state")
            stale = self._full_state(daysDone={})
            for _ in range(3):
                st, payload, _ = self._reqh(
                    base, "POST", "/api/state", stale,
                    {"X-State-Seq": str(s1 - 1), "X-State-Full": "1"})
                self.assertEqual(st, 409)
                self.assertEqual(payload["seq"], s1)
                self.assertEqual(payload["state"]["daysDone"],
                                 {"2026-11-26": True})
            st, cur = self._req(base, "GET", "/api/state")
            self.assertEqual(cur["daysDone"], {"2026-11-26": True})
            self.assertEqual(self._get_seq(base, "state"), s1)
            st, _, hdrs = self._reqh(base, "POST", "/api/state", stale,
                                     {"X-State-Seq": str(s1),
                                      "X-State-Full": "1"})
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-State-Seq"]), s1 + 1)
        finally:
            httpd.shutdown()
            httpd.server_close()


class TestAudit2Batch4_1171(unittest.TestCase):
    """v1.11.71 — Audit #2 Batch 4 «بهینه‌سازی ذخیره و API»
    (L13 + L14 + L8/L9 + L10 + L15).

    L13: POST /api/testbook returns {"ok": true} on 200 (L-PERF8 for
    testbook); the full testbook comes back only on 409. L14: a
    server-side no-op short-circuit — a POST whose merged state is
    byte-identical to the stored state skips the write + bump_seq.
    L8: a second custom-box delete is 200 again (idempotent). L9:
    box_api_delete purges the box's state rows server-side (direct
    stored-state write — the UI path's merged-key resurrection
    limitation stood until v1.11.75, audit #4 D-403, which routes the
    dashboard delete through this endpoint and purges deleted-box
    rows after the state merge). L10: unknown dropped keys are
    returned as "warnings" (additive, still 200). L15: lastSaveOk
    starts false — "no save ever attempted" never reads as success.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None, headers=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def _reqh(self, base, method, path, obj=None, headers=None):
        """Like _req but also returns the response headers dict."""
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return (r.status, json.loads(r.read().decode("utf-8")),
                        dict(r.headers))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8")), dict(exc.headers)

    def _seed_tb(self):
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    def _full_state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _get_seq(self, base, kind="state"):
        st, _, hdrs = self._reqh(base, "GET",
                                 "/api/state" if kind == "state" else "/api/testbook")
        self.assertEqual(st, 200)
        key = "X-State-Seq" if kind == "state" else "X-Testbook-Seq"
        self.assertIn(key, hdrs)
        return int(hdrs[key])

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        # The notes markers below are THIS batch's markers; the next
        # batch updates them as part of its version step — that is the
        # one sanctioned per-batch update (see TestAudit2Batch3_1170).
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.74"))
        self.assertGreaterEqual(v["build_date"], "2026-11-28")
        httpd, base = self._serve()
        try:
            st, live = self._req(base, "GET", "/api/version")
            self.assertEqual(st, 200)
            self.assertEqual(live["version"], v["version"])
            self.assertEqual(live["build_date"], v["build_date"])
        finally:
            httpd.shutdown()
            httpd.server_close()
        fa, en = self._i18n_keys()
        # Live notes pin: names the CURRENT version's markers
        # (updated on every bump; the previous batch's own markers
        # live on in that batch class's behavioural tests).
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    def test_i18n_parity_and_floor(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1438)
        self.assertGreaterEqual(len(en), 1438)

    # ---------- L13: slim testbook response ----------
    def test_l13_testbook_post_returns_ok_only(self):
        httpd, base = self._serve()
        try:
            tb = self._seed_tb()
            # Settle: POST the seed once, so the stored testbook is
            # exactly what the next POSTs carry. (v1.11.73, P-102: an
            # identical POST is now a no-op skip, so the first POST
            # may or may not bump — a later test pins the skip.)
            t0 = self._get_seq(base, "testbook")
            st, _, hdrs = self._reqh(
                base, "POST", "/api/testbook", tb,
                {"X-Testbook-Seq": str(t0), "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            s1 = int(hdrs["X-Testbook-Seq"])
            self.assertIn(s1, (t0, t0 + 1))
            # A REAL change bumps exactly once, and the 200 is slim.
            tb2 = json.loads(json.dumps(tb))
            tb2["books"][0]["chapters"][0]["topics"][0]["done"] = 5
            st, payload, hdrs = self._reqh(
                base, "POST", "/api/testbook", tb2,
                {"X-Testbook-Seq": str(s1), "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            # Same L-PERF8 shape as /api/state since 1.11.61: only
            # {"ok": true} on 200, the seq in the header.
            self.assertEqual(payload, {"ok": True})
            self.assertEqual(int(hdrs["X-Testbook-Seq"]), s1 + 1)
            # The save itself still landed — read it back via GET.
            st, loaded = self._req(base, "GET", "/api/testbook")
            self.assertEqual(st, 200)
            self.assertEqual([b["id"] for b in loaded["books"]],
                             [b["id"] for b in tb2["books"]])
            # The 409 branch STILL returns the full testbook.
            st, payload = self._req(
                base, "POST", "/api/testbook", tb2,
                {"X-Testbook-Seq": str(s1), "X-Testbook-Full": "1"})
            self.assertEqual(st, 409)
            self.assertEqual(payload["seq"], s1 + 1)
            self.assertIn("testbook", payload)
            self.assertEqual([b["id"] for b in payload["testbook"]["books"]],
                             [b["id"] for b in tb2["books"]])
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- L14: server-side no-op short-circuit ----------
    def test_l14_noop_state_post_does_not_bump(self):
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            body = self._full_state(daysDone={"2026-11-26": True})
            st, _, hdrs = self._reqh(
                base, "POST", "/api/state", body,
                {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            s1 = int(hdrs["X-State-Seq"])
            self.assertEqual(s1, s0 + 1)
            # The identical body again: byte-identical merged state —
            # no write, no bump.
            st, _, hdrs = self._reqh(
                base, "POST", "/api/state", body,
                {"X-State-Seq": str(s1), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-State-Seq"]), s1)
            self.assertEqual(self._get_seq(base, "state"), s1)
            # A no-op STALE beacon must not bump either (the pagehide
            # path POSTs the whole state even when unchanged).
            beacon = self._full_state(daysDone={"2026-11-26": True})
            beacon.update({"_seq": s1 - 1, "_full": True, "_beacon": True})
            st, _, hdrs = self._reqh(base, "POST", "/api/state", beacon)
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-State-Seq"]), s1)
            self.assertEqual(self._get_seq(base, "state"), s1)
            # A real change still bumps exactly once.
            body2 = self._full_state(daysDone={"2026-11-26": True,
                                               "2026-11-27": True})
            st, _, hdrs = self._reqh(
                base, "POST", "/api/state", body2,
                {"X-State-Seq": str(s1), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-State-Seq"]), s1 + 1)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- L8: second custom-box delete is 200 ----------
    def test_l8_second_custom_delete_is_200(self):
        st = dict(common.DEFAULT_STATE)
        st["custom_boxes"] = [
            {"id": "custom-1", "title": "t1", "date": "2026-11-27",
             "start": "09:00", "end": "10:30"},
        ]
        server.save_state(st)
        status, _payload = server.box_api_delete({"id": "custom-1"})
        self.assertEqual(status, 200)
        # The L-DATA1 fix removed the custom_boxes row, so the second
        # delete used to fall to 404 — the tombstone check now runs
        # first (idempotent delete).
        status, payload = server.box_api_delete({"id": "custom-1"})
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"ok": True, "id": "custom-1"})
        # A never-existing id still 404s.
        status, _payload = server.box_api_delete({"id": "custom-nope"})
        self.assertEqual(status, 404)

    # ---------- L9: api delete purges the box's state rows ----------
    def test_l9_api_delete_purges_state_rows(self):
        bid = "custom-9"
        st = self._full_state(
            custom_boxes=[{"id": bid, "title": "t9", "date": "2026-11-27",
                           "start": "09:00", "end": "10:30"}],
            done={bid: {"d": "2026-11-27"}},
            tests={bid: {"completed": 5, "correct": 4}},
            edits={bid: {"title": "t9-edited"}},
            actualMinutes={bid: 60},
            tests_total={bid: 30},
            usefulMinutes={bid: 55},
            timerSessions=[{"boxId": bid, "seconds": 120}],
            testLog=[{"box": bid, "q": 1}],
            assignments=[{"id": "asg-" + bid, "boxId": bid, "type": "test"}],
            topicLinks={bid: "disc-c1-s1"},
            boxBookLinks={bid: ["disc"]},
            usefulPrompt={"boxId": bid, "text": "x"})
        server.save_state(st)
        status, _payload = server.box_api_delete({"id": bid})
        self.assertEqual(status, 200)
        loaded = server.load_state()
        self.assertEqual([b["id"] for b in loaded["custom_boxes"]], [])
        self.assertIn(bid, loaded["deleted"])
        for k in ("done", "tests", "edits", "actualMinutes",
                  "tests_total", "usefulMinutes", "topicLinks",
                  "boxBookLinks"):
            self.assertNotIn(bid, loaded.get(k) or {}, k)
        self.assertEqual(loaded.get("timerSessions") or [], [])
        self.assertEqual(loaded.get("testLog") or [], [])
        self.assertEqual(loaded.get("assignments") or [], [])
        self.assertIsNone(loaded.get("usefulPrompt"))

    # ---------- L10: unknown dropped keys come back as warnings ----------
    def test_l10_unknown_keys_returned_as_warnings(self):
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            body = self._full_state(daysDone={"2026-11-26": True})
            body["box_id"] = 123
            body["delete"] = {}
            st, payload, hdrs = self._reqh(
                base, "POST", "/api/state", body,
                {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            # Still {"ok": true} — warnings are additive, NOT 400s.
            self.assertEqual(payload.get("ok"), True)
            self.assertEqual(set(payload.get("warnings") or []),
                             {"box_id", "delete"})
            self.assertEqual(int(hdrs["X-State-Seq"]), s0 + 1)
            # The valid part of the save still landed.
            st, state = self._req(base, "GET", "/api/state")
            self.assertEqual(state["daysDone"], {"2026-11-26": True})
            # No unknown keys: no warnings key at all.
            body2 = self._full_state(daysDone={"2026-11-26": True,
                                               "2026-11-27": True})
            st, payload = self._req(
                base, "POST", "/api/state", body2,
                {"X-State-Seq": str(s0 + 1), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            self.assertEqual(payload, {"ok": True})
            # A wrong-typed KNOWN key still 400s.
            st, payload = self._req(base, "POST", "/api/state",
                                    {"done": "nope"})
            self.assertEqual(st, 400)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- L15: lastSaveOk starts false ----------
    def test_l15_last_save_ok_initial_false(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("let lastSaveOk = false;", app)
        self.assertIn("return lastSaveOk;", app)
        # The queued task still sets it on every path (incl. the
        # byte-identical skip, which counts as success).
        self.assertIn("lastSaveOk = true;", app)
        self.assertIn("lastSaveOk = false;", app)
class TestAudit2Batch5_1172(unittest.TestCase):
    """v1.11.72 — Audit #2 Batch 5 «UI/UX و محصول» (the LAST batch).

    L30: the assignments debounced search handler also re-renders
    the filter bar, so «پاک کردن فیلتر» appears after a search-only
    filter (focus + caret restored). L31: the data-completeness meter
    counts only STORED test totals as entered; title-inferred totals
    are shown apart («+۱۵ از روی عنوان»). C7: collapsed exam-budget
    chapter summaries carry the topic count. R2: the «next box»
    highlight persists across re-renders until the next tick / tab
    change. L17: checkSleepReminder has the hidden-tab guard.
    L28: the contradiction lint catches within-rule duplicates.
    L29: light --border-strong darkened further, #aab4c0 -> #93a1b1
    (1.85:1 -> 2.32:1 vs the page, v1.11.93 D4 #a49ebb at 2.45:1);
    the sidebar background is NOT
    darkened (Batch 7 proved that breaks the muted pair at 4.45:1).
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None, headers=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def _css_nc(self):
        css = self._read(os.path.join("public", "styles.css"))
        return re.sub(r"/\*.*?\*/", "", css, flags=re.S)

    def _css_top(self):
        # Top-level stylesheet: strip @media / @keyframes blocks
        # (brace matching) so only base definitions remain.
        s = self._css_nc()
        out, i, n = [], 0, len(s)
        while i < n:
            if s.startswith("@media", i) or s.startswith("@keyframes", i):
                j = s.index("{", i)
                depth, k = 0, j
                while k < n:
                    if s[k] == "{":
                        depth += 1
                    elif s[k] == "}":
                        depth -= 1
                        if depth == 0:
                            break
                    k += 1
                i = k + 1
            else:
                out.append(s[i])
                i += 1
        return "".join(out)

    def _theme_block(self, css, light):
        if light:
            return css.split('html[data-theme="light"] {', 1)[1].split("\n}\n", 1)[0]
        return css.split(":root {", 1)[1].split("\n}\n", 1)[0]

    def _token(self, block, name):
        m = re.search(r"--" + re.escape(name) + r":\s*([^;]+);", block)
        return m.group(1).strip() if m else None

    @staticmethod
    def _lum(hexs):
        h = hexs.lstrip("#")
        r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
        f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = f(r), f(g), f(b)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    @classmethod
    def _ratio(cls, a, b):
        la, lb = cls._lum(a), cls._lum(b)
        lo, hi = min(la, lb), max(la, lb)
        return (hi + 0.05) / (lo + 0.05)

    def _fn_body(self, src, name):
        start = src.index("function %s(" % name)
        nxt = src.index("\nfunction ", start + 1)
        return src[start:nxt]

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        # The notes markers below are THIS batch's markers; the next
        # batch updates them as part of its version step — that is the
        # one sanctioned per-batch update (see TestAudit2Batch3_1170).
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.74"))
        self.assertGreaterEqual(v["build_date"], "2026-11-28")
        httpd, base = self._serve()
        try:
            st, live = self._req(base, "GET", "/api/version")
            self.assertEqual(st, 200)
            self.assertEqual(live["version"], v["version"])
            self.assertEqual(live["build_date"], v["build_date"])
        finally:
            httpd.shutdown()
            httpd.server_close()
        fa, en = self._i18n_keys()
        # Live notes pin: names the CURRENT version's markers
        # (updated on every bump; the previous batch's own markers
        # live on in that batch class's behavioural tests).
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    def test_i18n_parity_and_floor(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1438)
        self.assertGreaterEqual(len(en), 1438)

    # ---------- L30: clear-filter button after a search-only filter ----------
    def test_l30_search_handler_rerenders_filter_bar(self):
        app = self._read(os.path.join("public", "app.js"))
        body = self._fn_body(app, "renderAsgFilterBar")
        # The debounced search handler re-renders the bar alongside
        # the list, so #asgFilterClear appears after a search-only
        # filter (the 250 ms debounce stays).
        self.assertIn("renderAsgList();", body)
        self.assertIn("renderAsgFilterBar();", body)
        self.assertIn("}, 250);", body)
        # Re-rendering replaces the input element, so focus + caret
        # are restored when the user was still typing in it.
        self.assertIn('const hadFocus = document.activeElement === sq;',
                      body)
        self.assertIn("sq2.setSelectionRange(sq2.value.length, sq2.value.length);",
                      body)

    # ---------- L31: meter counts stored totals only ----------
    def test_l31_meter_counts_stored_totals_only(self):
        app = self._read(os.path.join("public", "app.js"))
        an = self._read(os.path.join("public", "analytics.js"))
        # allBoxes() carries the stored total alongside the
        # effective (possibly inferred) one, both branches.
        self.assertIn("tests_total_stored", app)
        self.assertIn("? state.tests_total[b.id] : (b.tests_total || 0)",
                      app)
        self.assertIn("? state.tests_total[cb.id] : (cb.tests_total || 0)",
                      app)
        # testDataCompleteness counts stored-only as entered and
        # reports the inferred ones apart.
        self.assertIn("(b.tests_total_stored || 0) > 0", app)
        self.assertIn("boxesInferred", app)
        self.assertIn('t("tbDataMeterInferred"', app)
        self.assertIn('t("tbDataMeterInferred"', an)
        # The inferred totals still feed every display that shows a
        # box's total — only the meter's «entered» definition changed.
        self.assertIn("inferTestsTotalFromTitle(b.title)", app)
        # The two new keys exist in both languages.
        fa, en = self._i18n_keys()
        self.assertIn("tbDataMeterInferred", fa)
        self.assertIn("tbDataMeterInferred", en)
        self.assertIn("exTopics", fa)
        self.assertIn("exTopics", en)

    # ---------- C7: topic count on collapsed budget rows ----------
    def test_c7_budget_summary_carries_topic_count(self):
        app = self._read(os.path.join("public", "app.js"))
        body = self._fn_body(app, "budgetHtml")
        self.assertIn('t("exTopics", { n: FA((ch.topics || []).length) })',
                      body)
        self.assertIn("· ' +", body)

    # ---------- R2: next-box highlight persists ----------
    def test_r2_next_focus_persists_across_rerenders(self):
        app = self._read(os.path.join("public", "app.js"))
        # The tick handler sets a persistent pointer with a
        # once-per-tick scroll flag.
        self.assertIn(
            'PENDING_NEXT_FOCUS = { afterId: b.id, scrolled: false };',
            app)
        # renderToday no longer consumes the pointer at the end of
        # the first render — the consume line is gone.
        self.assertNotIn(
            "const pending = PENDING_NEXT_FOCUS;\n    PENDING_NEXT_FOCUS = null;",
            app)
        # The scroll fires only once per tick.
        self.assertIn("if (!pending.scrolled) {", app)
        self.assertIn("pending.scrolled = true;", app)
        # A tab change drops the pointer (applyRoute is the choke
        # point for navigate + Back/hashchange).
        self.assertIn(
            "if (r.tab && currentRoute && r.tab !== currentRoute.tab) "
            "PENDING_NEXT_FOCUS = null;",
            app)
        # The highlight itself is still applied on every render.
        self.assertIn('card.classList.add("next-focus");', app)

    # ---------- L17: hidden-tab guard for the sleep reminder ----------
    def test_l17_sleep_reminder_hidden_tab_guard(self):
        app = self._read(os.path.join("public", "app.js"))
        body = self._fn_body(app, "checkSleepReminder")
        # The same first line L-PERF5 added to checkNextBoxReminder.
        self.assertIn("if (document.hidden) return;", body)
        # The one-shot flag is still set exactly once per night, and
        # the 30 s interval is unchanged.
        self.assertIn("rem[TODAY] = true;", body)
        self.assertIn("setInterval(checkSleepReminder, 30000);", app)

    # ---------- L28: contradiction lint catches within-rule duplicates ----------
    def test_l28_lint_catches_within_rule_duplicates(self):
        # A property repeated with DIFFERENT values in one rule is a
        # contradiction; the same value twice is not.
        self.assertEqual(
            _find_css_contradictions(".x { color: red; color: blue; }"),
            [".x: color (red vs blue, same rule)"])
        self.assertEqual(
            _find_css_contradictions(".x { color: red; color: red; }"),
            [])
        self.assertEqual(
            _find_css_contradictions(".x { color: red; } .x { color: blue; }"),
            [".x: color (red vs blue)"])
        # The real stylesheet: the dead `align-items: center` is gone
        # from .link-editor and the lint is green on the whole sheet.
        css = self._read(os.path.join("public", "styles.css"))
        m = re.search(r"\.link-editor \{([^}]*)\}", css)
        self.assertIsNotNone(m)
        self.assertNotIn("align-items: center", m.group(1))
        self.assertIn("align-items: stretch", m.group(1))
        self.assertEqual(_find_css_contradictions(self._css_top()), [])

    # ---------- L29: sidebar edge separation, AA-safe ----------
    def test_l29_border_strong_darkened_sidebar_untouched(self):
        css = self._read(os.path.join("public", "styles.css"))
        light = self._theme_block(css, light=True)
        # Darkened further, #aab4c0 -> #93a1b1 (v1.11.93 D4: #a49ebb);
        # the sidebar (and the muted-on-sidebar pair) is untouched.
        self.assertEqual(self._token(light, "border-strong"), "#a49ebb")
        self.assertEqual(self._token(light, "sidebar-bg"), "#f1ebff")
        self.assertGreaterEqual(
            self._ratio(self._token(light, "muted"),
                        self._token(light, "sidebar-bg")), 4.5)
        # The edge is visibly stronger than before (1.85:1 -> 2.32:1
        # vs the page).
        self.assertGreaterEqual(
            self._ratio(self._token(light, "border-strong"),
                        self._token(light, "bg")), 2.3)
        self.assertGreater(
            self._ratio(self._token(light, "border-strong"),
                        self._token(light, "bg")),
            self._ratio("#aab4c0", self._token(light, "bg")))
        # --border-strong is used nowhere as a text colour (checked
        # on the comment-stripped sheet, so the comment at line ~2401
        # cannot trip it; the negative lookbehind keeps border-color
        # and scrollbar-color — both legitimate — out of the match).
        nc = self._css_nc()
        self.assertIsNone(
            re.search(r"(?<![\w-])color:\s*var\(--border-strong\)", nc))

class TestAudit3Batch1_1173(unittest.TestCase):
    """v1.11.73 — Audit #3 Batch 1 (P-102 + P-101 + L21 + L23 + L11 + L12).

    P-102: testbook no-op short-circuit (mirror of L14 for state) —
    a POST whose merged testbook is byte-identical to the stored one
    skips the write + bump_seq (save_testbook_if_changed); the adopt
    exception still writes + bumps (adopt -> client+1), a no-op stale
    beacon does not bump, and the 409 branch still returns the full
    testbook. P-101: the L14 x L-PERF1 interaction is documented in
    save_state_if_changed (the skip removes the seq-bump side effect
    the repro relied on; the repair path is the queue retry, not 409)
    and the repro harness unticks with `= false` (the real toggle);
    a full POST that only OMITS a ticked done entry can never clear
    it (merged-key dict.update), while an explicit `false` does.
    L21: error toast + retry for the three user-initiated actions
    (reset, backup-now, clear-calendar). L23: load_seq preserves a
    corrupt seq.json via _preserve_corrupt, and save_state bumps the
    counter BEFORE the state write (crash between the two atomic
    writes leaves the counter ahead = the safe direction). L11:
    backup restore preserves the corrupt current file via
    _preserve_corrupt, so two restores in the same second keep TWO
    copies. L12: minutesBetween validates HH:MM first and returns 0
    for an invalid side.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None, headers=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def _reqh(self, base, method, path, obj=None, headers=None):
        """Like _req but also returns the response headers dict."""
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return (r.status, json.loads(r.read().decode("utf-8")),
                        dict(r.headers))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8")), dict(exc.headers)

    def _full_state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _get_seq(self, base, kind="state"):
        st, _, hdrs = self._reqh(base, "GET",
                                 "/api/state" if kind == "state" else "/api/testbook")
        self.assertEqual(st, 200)
        key = "X-State-Seq" if kind == "state" else "X-Testbook-Seq"
        self.assertIn(key, hdrs)
        return int(hdrs[key])

    def _tb_post(self, base, tb, seq, full=True):
        return self._reqh(base, "POST", "/api/testbook", tb,
                          {"X-Testbook-Seq": str(seq),
                           "X-Testbook-Full": "1" if full else "0"})

    def _seed_tb(self):
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.74"))
        self.assertGreaterEqual(v["build_date"], "2026-11-28")
        httpd, base = self._serve()
        try:
            st, live = self._req(base, "GET", "/api/version")
            self.assertEqual(st, 200)
            self.assertEqual(live["version"], v["version"])
            self.assertEqual(live["build_date"], v["build_date"])
        finally:
            httpd.shutdown()
            httpd.server_close()
        fa, en = self._i18n_keys()
        # Live notes pin: names the CURRENT version's markers
        # (updated on every bump; the previous batch's own markers
        # live on in that batch class's behavioural tests).
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    def test_i18n_parity_and_floor(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1438)
        self.assertGreaterEqual(len(en), 1438)

    # ---------- P-102: testbook no-op short-circuit ----------
    def test_p102_testbook_noop_does_not_bump(self):
        httpd, base = self._serve()
        try:
            # The seed is the stable base: the stored testbook on a
            # fresh data dir is seeded from public/testbook.json (a
            # different, emptier shape), and earlier tests may have
            # stored anything — so GET-then-POST would not be a
            # well-defined no-op. Posting the seed first settles the
            # stored testbook to exactly the seed.
            tb = self._seed_tb()
            s0 = self._get_seq(base, "testbook")
            st, _, hdrs = self._tb_post(base, tb, s0)
            self.assertEqual(st, 200)
            s1 = int(hdrs["X-Testbook-Seq"])
            self.assertIn(s1, (s0, s0 + 1))
            # Three successive identical POSTs with the current seq:
            # byte-identical merged testbook -> no write, no bump.
            for _ in range(3):
                st, payload, hdrs = self._tb_post(base, tb, s1)
                self.assertEqual(st, 200)
                self.assertEqual(payload, {"ok": True})
                self.assertEqual(int(hdrs["X-Testbook-Seq"]), s1)
            self.assertEqual(self._get_seq(base, "testbook"), s1)
            # A real change still bumps exactly once.
            tb2 = json.loads(json.dumps(tb))
            tb2["books"][0]["chapters"][0]["topics"][0]["done"] = 5
            st, _, hdrs = self._tb_post(base, tb2, s1)
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-Testbook-Seq"]), s1 + 1)
            s2 = s1 + 1
            # An adopted no-op save still writes + bumps (L6 contract:
            # adopt -> client+1, even when the body changed nothing).
            st, _, hdrs = self._tb_post(base, tb2, s2 + 5)
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-Testbook-Seq"]), s2 + 6)
            s3 = s2 + 6
            # A no-op STALE beacon must not bump either.
            beacon = json.loads(json.dumps(tb2))
            beacon.update({"_seq": s3 - 1, "_full": True, "_beacon": True})
            st, _, hdrs = self._reqh(base, "POST", "/api/testbook", beacon)
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-Testbook-Seq"]), s3)
            self.assertEqual(self._get_seq(base, "testbook"), s3)
            # The 409 branch still returns the full testbook.
            st, payload = self._req(
                base, "POST", "/api/testbook", tb2,
                {"X-Testbook-Seq": str(s3 - 1), "X-Testbook-Full": "1"})
            self.assertEqual(st, 409)
            self.assertEqual(payload["seq"], s3)
            self.assertIn("testbook", payload)
            self.assertEqual([b["id"] for b in payload["testbook"]["books"]],
                             [b["id"] for b in tb2["books"]])
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- P-101: doc note + untick semantics ----------
    def test_p101_doc_note_and_untick_semantics(self):
        repo = self._read(os.path.join("srv", "repository.py"))
        fn = repo[repo.index("def save_state_if_changed"):]
        fn = fn[:fn.index("\n\n\ndef ")]
        # The no-op skip's side effect is documented, and the
        # beacon-only revert (audit option (c)) is recorded as declined.
        self.assertIn("P-101", fn)
        self.assertIn("L-PERF1", fn)
        self.assertIn("DECLINED", fn)
        self.assertIn("option (c)", fn)
        httpd, base = self._serve()
        try:
            server.save_state(self._full_state(
                done={"b025": {"d": "2026-11-27"}}))
            s0 = self._get_seq(base, "state")
            # A full POST that only OMITS the ticked done entry can
            # never clear it (merged keys update, never delete) — and
            # because the merged state is byte-identical, the L14 skip
            # leaves the seq untouched too.
            body = self._full_state(done={})
            st, _, hdrs = self._reqh(
                base, "POST", "/api/state", body,
                {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-State-Seq"]), s0)
            st, loaded = self._req(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(loaded["done"]["b025"], {"d": "2026-11-27"})
            # The real toggle — an explicit `false` — DOES clear it
            # and bumps exactly once.
            body2 = self._full_state(done={"b025": False})
            st, _, hdrs = self._reqh(
                base, "POST", "/api/state", body2,
                {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-State-Seq"]), s0 + 1)
            st, loaded = self._req(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertIs(loaded["done"]["b025"], False)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- L21: error toast + retry, three actions ----------
    def test_l21_error_toast_and_retry_three_actions(self):
        app = self._read(os.path.join("public", "app.js"))
        # (1) reset — runResetAll: failed/!ok POST shows the error
        # toast with a retry action and does NOT reload.
        reset = app[app.index("async function runResetAll()"):]
        reset = reset[:reset.index('document.getElementById("resetBtn")')]
        self.assertEqual(reset.count("toastNotSavedReason"), 2)
        self.assertIn('fn: () => runResetAll()', reset)
        self.assertIn("if (!res.ok) {", reset)
        self.assertGreater(reset.index("location.reload()"),
                           reset.index("if (!res.ok) {"))
        # (2) backup-now — runBackupNow: same toast + retry; the
        # success toast only fires inside `if (res.ok)`.
        bk = app[app.index("async function runBackupNow()"):]
        bk = bk[:bk.index('document.getElementById("bkNowBtn").addEventListener')]
        self.assertEqual(bk.count("toastNotSavedReason"), 2)
        self.assertIn('fn: () => runBackupNow()', bk)
        self.assertIn('showToast(t("bkNowDone"))', bk)
        self.assertGreater(bk.index('showToast(t("bkNowDone"))'),
                           bk.index("if (res.ok) {"))
        # (3) clear-calendar — failed/!ok POST shows the calError toast
        # with a retry that re-clicks (re-confirming); the status
        # invalidation + panel re-render run only after a successful
        # clear.
        cal = app[app.index('document.getElementById("calClearBtn")'):]
        cal = cal[:cal.index("// --- OAuth + push wiring")]
        self.assertEqual(cal.count('t("calError")'), 2)
        self.assertIn("fn: () => clearBtn.click()", cal)
        self.assertIn("if (!res.ok) {", cal)
        self.assertGreater(cal.index("invalidateCalStatus();"),
                           cal.index("if (!res.ok) {"))
        # Scope pin: only these three sites changed — the empty-catch
        # count went 19 -> 16.
        self.assertEqual(len(re.findall(r"catch \(e\) \{\}", app)), 16)

    # ---------- L12: HH:MM validation in minutesBetween ----------
    def test_l12_minutes_between_validates_hhmm(self):
        app = self._read(os.path.join("public", "app.js"))
        fn = app[app.index("function minutesBetween(start, end) {"):]
        fn = fn[:fn.index("\n}\n") + 3]
        # Both sides validated as HH:MM first; an invalid side is 0.
        self.assertIn(r"/^(\d{1,2}):(\d{2})$/.exec(s)", fn)
        self.assertIn("if (!validHHMM(start) || !validHHMM(end)) return 0;",
                      fn)
        self.assertIn("+m[1] <= 23 && +m[2] <= 59", fn)
        # The overnight wrap for VALID pairs is untouched.
        self.assertIn('if (mins < 0) mins += 24 * 60;', fn)
        # The v1.11.60 comment claiming garbage could only yield 0 is
        # corrected (the function now documents the old inflation).
        self.assertIn("The v1.11.60 comment was", fn)
        self.assertIn("was 660", fn)

    # ---------- L23: corrupt seq.json is preserved ----------
    def test_l23_corrupt_seq_json_preserved(self):
        data_dir = os.path.dirname(repository.SEQ_FILE)
        before = set(glob.glob(os.path.join(data_dir,
                                            "seq.json.corrupt-*")))
        httpd, base = self._serve()
        try:
            with open(repository.SEQ_FILE, "w", encoding="utf-8") as f:
                f.write("garbage{{{")
            # The next read preserves the corrupt bytes, then restarts
            # both counters at 0.
            st, _, hdrs = self._reqh(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-State-Seq"]), 0)
            after = set(glob.glob(os.path.join(data_dir,
                                               "seq.json.corrupt-*")))
            new = after - before
            self.assertEqual(len(new), 1)
            with open(new.pop(), encoding="utf-8") as f:
                self.assertEqual(f.read(), "garbage{{{")
            # The rewritten zeros file is valid, so a second load does
            # not re-preserve the same bytes.
            st, _, hdrs = self._reqh(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-State-Seq"]), 0)
            self.assertEqual(
                set(glob.glob(os.path.join(data_dir,
                                           "seq.json.corrupt-*"))), after)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- L23: seq bumped BEFORE the state write (proof) ----------
    def test_l23_seq_bumped_before_state_write(self):
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            prev = repository.load_state()
            # Simulate a crash between the two atomic writes: the bump
            # lands, the state write raises.
            orig = repository.atomic_write_json

            def boom(path, data, *a, **k):
                if (os.path.abspath(str(path)) ==
                        os.path.abspath(repository.STATE_FILE)):
                    raise RuntimeError("simulated crash between bump "
                                       "and write")
                return orig(path, data, *a, **k)

            repository.atomic_write_json = boom
            try:
                with self.assertRaises(RuntimeError):
                    repository.save_state(self._full_state(
                        daysDone={"2026-12-25": True}))
            finally:
                repository.atomic_write_json = orig
            # The counter advanced by exactly 1; the stored state is
            # unchanged (the counter is ahead = the safe direction).
            self.assertEqual(repository.read_seq("state"), s0 + 1)
            self.assertEqual(repository.load_state(), prev)
            # A client holding the old seq 409s and rebases onto the
            # identical state; the new seq is accepted.
            body = self._full_state(daysDone={"2026-12-25": True})
            st, _ = self._req(
                base, "POST", "/api/state", body,
                {"X-State-Seq": str(s0), "X-State-Full": "1"})
            self.assertEqual(st, 409)
            st, _, hdrs = self._reqh(
                base, "POST", "/api/state", body,
                {"X-State-Seq": str(s0 + 1), "X-State-Full": "1"})
            self.assertEqual(st, 200)
            self.assertEqual(int(hdrs["X-State-Seq"]), s0 + 2)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- L11: restore preserves the corrupt current file ----------
    def test_l11_two_restores_preserve_both_corrupt_copies(self):
        data_dir = os.path.dirname(repository.STATE_FILE)
        before = set(glob.glob(os.path.join(data_dir,
                                            "state.json.corrupt-*")))
        httpd, base = self._serve()
        try:
            # A fresh backup version to restore from.
            known = {v["file"]
                     for v in server.list_local_versions("state")}
            server.save_state(self._full_state(
                daysDone={"2026-11-26": True}))
            fresh = ({v["file"]
                      for v in server.list_local_versions("state")} - known)
            self.assertEqual(len(fresh), 1)
            fname = fresh.pop()
            # First corrupt current file, then restore: the corrupt
            # bytes must be preserved.
            with open(repository.STATE_FILE, "w", encoding="utf-8") as f:
                f.write("{corrupt-again-1!!")
            st, _ = self._req(base, "POST", "/api/backup/restore",
                              {"kind": "state", "file": fname})
            self.assertEqual(st, 200)
            kept = set(glob.glob(os.path.join(
                data_dir, "state.json.corrupt-*"))) - before
            self.assertEqual(len(kept), 1)
            # Corrupt again with DIFFERENT content and restore again,
            # in the same second — the first preserved copy must NOT
            # be overwritten (the old inline second-precision copy
            # lost it).
            with open(repository.STATE_FILE, "w", encoding="utf-8") as f:
                f.write("{corrupt-again-2!!")
            st, _ = self._req(base, "POST", "/api/backup/restore",
                              {"kind": "state", "file": fname})
            self.assertEqual(st, 200)
            kept = set(glob.glob(os.path.join(
                data_dir, "state.json.corrupt-*"))) - before
            self.assertEqual(len(kept), 2)
            contents = set()
            for p in kept:
                with open(p, encoding="utf-8") as f:
                    contents.add(f.read())
            self.assertEqual(contents,
                             {"{corrupt-again-1!!", "{corrupt-again-2!!"})
        finally:
            httpd.shutdown()
            httpd.server_close()


class TestAudit3Batch2_1174(unittest.TestCase):
    """v1.11.74 — Audit #3 Batch 2, the LAST batch (L25, L19, L24, L2,
    P-103, P-104, P-105, U-301, U-302, U-303, P-1172-01, P-1172-02,
    P-1172-03, Q-211, C1, C2, C5, C6, U-304).

    L25: make_release.py fails on a stray srv/*.py file (the 1.11.64
    srv/telegram.py class) and passes without one. L19: chunked
    request bodies decode (a chunked POST without Content-Length
    200s; an over-limit chunked body 413s). L24: the testbook restore
    runs BEFORE STATE_LOCK (a slow restore does not block a concurrent
    state save) and a stale save after corruption still 409s with the
    CURRENT seq. L2: a near-complete marker-less body is patched and
    says so ("patched": true + the kept keys); a 43-key body is a
    full save and clears. P-104: derive_subject_topic outputs are
    unchanged by the pattern compilation (incl. the preserved 0x08
    byte in the class pattern — the «کلاس» branch never fires, by
    design of this batch). P-105: ?ids=1 returns id-only boxes.
    P-1172-03: a missing shipped seed answers an empty programme,
    not a 500 with an errno/path. C2: GET /api/* 404s are JSON, other
    404s stay HTML. The JS items (P-103, U-301/302/303, P-1172-01/02)
    are pinned here by source shape and verified live in
    verify1174.js; U-304 is measurement-only (quiet-machine renderAll
    median 959–1028ms, max 1355ms — not reproduced, closed as
    contention). Q-211: the 6-line-block duplication count.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _serve(self):
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None, headers=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def _reqh(self, base, method, path, obj=None, headers=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return (r.status, json.loads(r.read().decode("utf-8")),
                        dict(r.headers))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8")), dict(exc.headers)

    def _req_raw(self, base, method, path):
        req = urllib.request.Request(base + path, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def _full_state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _get_seq(self, base, kind="state"):
        st, _, hdrs = self._reqh(base, "GET",
                                 "/api/state" if kind == "state" else "/api/testbook")
        self.assertEqual(st, 200)
        key = "X-State-Seq" if kind == "state" else "X-Testbook-Seq"
        self.assertIn(key, hdrs)
        return int(hdrs[key])

    def _seed_tb(self):
        with open(os.path.join(TREE, "public", "testbook-seed.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        # The notes markers below are THIS batch's markers; the next
        # batch updates them as part of its version step — that is the
        # one sanctioned per-batch update (see TestAudit2Batch3_1170).
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.74"))
        self.assertGreaterEqual(v["build_date"], "2026-11-28")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1438)
        # Live notes pin: names the CURRENT version's markers
        # (updated on every bump; the previous batch's own markers
        # live on in that batch class's behavioural tests).
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    # ---------- L25: stray srv/ guard in make_release.py ----------
    def test_l25_stray_srv_module_fails_release(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "make_release_1174",
            os.path.join(TREE, "tools", "make_release.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tmp = tempfile.mkdtemp(prefix="sf-l25-")
        try:
            copy = os.path.join(tmp, "tree")
            shutil.copytree(TREE, copy,
                            ignore=shutil.ignore_patterns("__pycache__"))
            out = os.path.join(tmp, "releases")
            # Clean tree builds fine.
            mod.build(copy, out)
            # A fresh srv/ module not in APP_FILES must fail loudly.
            stray = os.path.join(copy, "srv", "_throwaway_1174.py")
            with open(stray, "w", encoding="utf-8") as f:
                f.write("# throwaway — L25 probe\n")
            with self.assertRaises(SystemExit) as cm:
                mod.build(copy, out)
            self.assertIn("_throwaway_1174.py", str(cm.exception))
            # Removing it passes again.
            os.remove(stray)
            mod.build(copy, out)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ---------- L19: chunked bodies ----------
    def test_l19_chunked_post_without_content_length(self):
        httpd, base = self._serve()
        try:
            port = int(base.rsplit(":", 1)[1])
            body = json.dumps({"done": {}}, ensure_ascii=False).encode()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            conn.putrequest("POST", "/api/state")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Transfer-Encoding", "chunked")
            conn.endheaders()
            conn.send(b"%X\r\n" % len(body) + body + b"\r\n0\r\n\r\n")
            resp = conn.getresponse()
            payload = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertTrue(payload.get("ok"))
            # Chunked invalid JSON still 400s (not a hang, not a 200).
            bad = b"not json{"
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            conn.putrequest("POST", "/api/state")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Transfer-Encoding", "chunked")
            conn.endheaders()
            conn.send(b"%X\r\n" % len(bad) + bad + b"\r\n0\r\n\r\n")
            resp = conn.getresponse()
            payload = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 400)
            self.assertIn("error", payload)
            # A normal Content-Length POST still works.
            st, _ = self._req(base, "POST", "/api/state", {"done": {}})
            self.assertEqual(st, 200)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_l19_chunked_body_over_limit_413(self):
        # Unit-level: _read_chunked_body enforces the 10MB cap while
        # accumulating (a live 10MB+ POST would race the socket close).
        big = 10 * 1024 * 1024 + 1
        raw = ("%X\r\n" % big).encode() + b"x" * big + b"\r\n0\r\n\r\n"
        fake = object.__new__(server.Handler)
        fake.rfile = io.BytesIO(raw)
        with self.assertRaises(server._BadJsonBody) as cm:
            server.Handler._read_chunked_body(fake)
        self.assertEqual(cm.exception.status, 413)
        # And a well-formed chunked body decodes.
        raw2 = b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
        fake.rfile = io.BytesIO(raw2)
        self.assertEqual(server.Handler._read_chunked_body(fake),
                         b"hello world")
        # _parse_json_body: dict ok, non-dict and garbage 400.
        self.assertEqual(server.Handler._parse_json_body(
            object.__new__(server.Handler), b'{"a": 1}'), {"a": 1})
        for raw3 in (b"[1, 2]", b"{bad"):
            with self.assertRaises(server._BadJsonBody) as cm:
                server.Handler._parse_json_body(
                    object.__new__(server.Handler), raw3)
            self.assertEqual(cm.exception.status, 400)

    # ---------- L24: testbook restore outside the lock ----------
    def _valid_tb_save(self, base):
        # Mark the current testbook with a changed count in an
        # EXISTING book (never a new book id: the M-DATA2 merge
        # tests assert the disk testbook has exactly the seed's
        # books, and a new id would survive every merge after us).
        seq = self._get_seq(base, "testbook")
        tb = self._seed_tb()
        calc = next(b for b in tb["books"] if b["id"] == "calc")
        calc["chapters"][0]["topics"][0]["tests_total"] = 1174
        st, body, hdrs = self._reqh(base, "POST", "/api/testbook", tb,
                                    {"X-Testbook-Seq": str(seq),
                                     "X-Testbook-Full": "1"})
        self.assertEqual(st, 200, body)
        return self._get_seq(base, "testbook")

    def test_l24_corrupt_testbook_stale_save_409_current_seq(self):
        httpd, base = self._serve()
        try:
            seq1 = self._valid_tb_save(base)
            # Corrupt the stored testbook, then POST a stale full save
            # with NO prior GET: the restore runs (before the lock)
            # and bumps the counter, so the 409 must carry the
            # CURRENT seq (seq1 + 1), not the pre-corruption one.
            with open(repository.TESTBOOK_FILE, "w",
                      encoding="utf-8") as f:
                f.write("{corrupt-1174!!")
            tb = self._seed_tb()
            st, body, hdrs = self._reqh(
                base, "POST", "/api/testbook", tb,
                {"X-Testbook-Seq": str(seq1 - 1), "X-Testbook-Full": "1"})
            self.assertEqual(st, 409, body)
            self.assertEqual(body.get("seq"), seq1 + 1)
            self.assertIn("testbook", body)
            # The 409 payload is the CURRENT testbook (restored from
            # the backup), not the stale body: it carries the 1174
            # count the valid save wrote.
            calc = next(b for b in
                        (body["testbook"] or {}).get("books", [])
                        if b.get("id") == "calc")
            self.assertEqual(
                calc["chapters"][0]["topics"][0]["tests_total"], 1174)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_l24_slow_restore_does_not_block_state_save(self):
        httpd, base = self._serve()
        try:
            seq1 = self._valid_tb_save(base)
            state_seq = self._get_seq(base, "state")
            with open(repository.TESTBOOK_FILE, "w",
                      encoding="utf-8") as f:
                f.write("{corrupt-1174-slow!!")
            orig_load = server.load_testbook

            def slow_load():
                time.sleep(1.0)
                return orig_load()

            server.load_testbook = slow_load
            tb_result = {}

            def stale_tb_post():
                t0 = time.monotonic()
                st, body, _ = self._reqh(
                    base, "POST", "/api/testbook", self._seed_tb(),
                    {"X-Testbook-Seq": str(seq1 - 1),
                     "X-Testbook-Full": "1"})
                tb_result["status"] = st
                tb_result["done_at"] = time.monotonic()
                tb_result["elapsed"] = time.monotonic() - t0

            th = threading.Thread(target=stale_tb_post, daemon=True)
            th.start()
            # Let the testbook POST enter its (slow) restore, then
            # save state: it must NOT wait for the restore.
            time.sleep(0.15)
            t0 = time.monotonic()
            st, _ = self._req(
                base, "POST", "/api/state",
                self._full_state(daysDone={"2026-11-28": True}),
                {"X-State-Seq": str(state_seq), "X-State-Full": "1"})
            state_elapsed = time.monotonic() - t0
            self.assertEqual(st, 200)
            self.assertLess(state_elapsed, 0.8,
                            "state save blocked %.2fs by the restore"
                            % state_elapsed)
            th.join(timeout=10)
            self.assertFalse(th.is_alive(), "testbook POST never finished")
            self.assertEqual(tb_result.get("status"), 409)
            self.assertGreater(tb_result.get("elapsed", 0), 0.9)
        finally:
            server.load_testbook = orig_load
            httpd.shutdown()
            httpd.server_close()

    # ---------- L2: patch signal for near-complete bodies ----------
    def test_l2_near_complete_body_reports_patched(self):
        httpd, base = self._serve()
        try:
            seq = self._get_seq(base, "state")
            st, _ = self._req(base, "POST", "/api/state",
                              self._full_state(daysDone={"2026-11-28": True}),
                              {"X-State-Seq": str(seq),
                               "X-State-Full": "1"})
            self.assertEqual(st, 200)
            seq = self._get_seq(base, "state")
            # 42 keys, marker-less, carrying a deletion (daysDone gone
            # from the body): still a patch, and the response says so.
            # (v1.11.90: DEFAULT_STATE grew to 47 keys, so the
            # near-complete body is 42 keys, still below the 43-key
            # full threshold and above the 38-key patch floor.)
            body41 = self._full_state(daysDone={"2026-11-28": True})
            omitted = ["daysDone", "examTargets", "classLinks",
                       "telegramChatId", "usefulPrompt"]
            for k in omitted:
                body41.pop(k, None)
            self.assertEqual(len(body41), 42)
            st, resp, _ = self._reqh(base, "POST", "/api/state", body41,
                                     {"X-State-Seq": str(seq)})
            self.assertEqual(st, 200, resp)
            self.assertTrue(resp.get("patched"))
            self.assertEqual(sorted(resp.get("patched_kept") or []),
                             sorted(omitted))
            # The flag stayed (patch never applies deletions).
            st, cur = self._req(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(cur.get("daysDone"), {"2026-11-28": True})
            # 43 keys with the same content: a FULL save — the flag
            # clears and there is no "patched" key.
            seq = self._get_seq(base, "state")
            body42 = self._full_state(daysDone={})
            for k in ["examTargets", "classLinks", "telegramChatId",
                      "usefulPrompt"]:
                body42.pop(k, None)
            self.assertEqual(len(body42), 43)
            st, resp, _ = self._reqh(base, "POST", "/api/state", body42,
                                     {"X-State-Seq": str(seq)})
            self.assertEqual(st, 200, resp)
            self.assertNotIn("patched", resp)
            st, cur = self._req(base, "GET", "/api/state")
            self.assertEqual(cur.get("daysDone"), {})
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- P-104: compiled patterns, identical derivation ----------
    def test_p104_derive_subject_topic_unchanged(self):
        derive = google_sync.derive_subject_topic
        cases = {
            "کلاس زنده حسابان — جلسه ۱":
                ("حسابان", "کلاس زنده حسابان — جلسه ۱"),
            "کلاس حسابان — تست فصل ۱":
                ("حسابان", "کلاس حسابان — تست فصل ۱"),
            "کلاس آفلاین هندسه دوازدهم — جلسه ۳":
                ("هندسه", "کلاس آفلاین هندسه دوازدهم — جلسه ۳"),
            "کلاس هندسه (مفید: ۲:۳۰)": ("هندسه", "کلاس هندسه"),
            "حسابان: تابع": ("حسابان", "تابع"),
            "حسابان — تست فصل ۱": ("حسابان", "تست فصل ۱"),
            "تست آزمون ۷: حسابان فصل ۱": ("حسابان", "حسابان فصل ۱"),
            "هندسه دوازدهم (آزمون) — تست ۱": ("هندسه", "تست ۱"),
            "شیمی دوازدهم — تست اسید و باز": ("شیمی", "تست اسید و باز"),
        }
        for title, want in cases.items():
            self.assertEqual(derive(title), want, title)
        # The patterns really are compiled once (module level), and
        # the class pattern keeps the shipped trailing byte (0x08),
        # not a word boundary — the «کلاس» branch never fires.
        self.assertIsNotNone(google_sync._TEST_EXAM_RE)
        pat = google_sync._class_subject_re().pattern
        self.assertIn("\\x08", pat)
        self.assertNotIn("\\b", pat)

    def test_p104_first_pull_still_fast(self):
        import time
        with open(os.path.join(TREE, "public", "data.json"),
                  encoding="utf-8") as f:
            prog = json.load(f)
        boxes = prog["boxes"]
        self.assertEqual(len(boxes), 318)
        events = [{"uid": "ev-%03d" % i, "title": b["title"],
                   "date": b["date"], "start": b["start"],
                   "end": b["end"]} for i, b in enumerate(boxes)]
        t0 = time.monotonic()
        summary = server.merge_calendar_events(events, set(), "test",
                                               apply=False)
        dt = time.monotonic() - t0
        self.assertLess(dt, 0.2, "first pull took %.3fs" % dt)
        self.assertEqual(summary.get("box_count"), 318)
        self.assertEqual(summary.get("unlinked"), 0)

    # ---------- P-105: ids-only unlinked payload ----------
    def test_p105_unlinked_ids_only(self):
        pl = server.unlinked_calendar_payload()
        self.assertEqual(len(pl["unlinked_boxes"]), 318)
        self.assertIn("title", pl["unlinked_boxes"][0])
        ids = server.unlinked_calendar_payload(ids_only=True)
        self.assertEqual(len(ids["unlinked_boxes"]), 318)
        for entry in ids["unlinked_boxes"]:
            self.assertEqual(set(entry.keys()), {"id"}, entry)
        self.assertEqual(ids["unlinked_events"],
                         pl["unlinked_events"])
        self.assertEqual(ids["tombstones"], pl["tombstones"])
        # Live: the ?ids=1 response is a fraction of the full one.
        httpd, base = self._serve()
        try:
            req = urllib.request.Request(base + "/api/calendar/unlinked")
            with urllib.request.urlopen(req, timeout=20) as r:
                full_raw = r.read()
            req = urllib.request.Request(
                base + "/api/calendar/unlinked?ids=1")
            with urllib.request.urlopen(req, timeout=20) as r:
                ids_raw = r.read()
            self.assertLess(len(ids_raw), len(full_raw) // 5)
            self.assertEqual(
                len(json.loads(ids_raw)["unlinked_boxes"]), 318)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- P-1172-03: clean error for a missing seed ----------
    def test_p1172_03_missing_seed_is_empty_programme(self):
        httpd, base = self._serve()
        try:
            empty = tempfile.mkdtemp(prefix="sf-noseed-")
            orig_base = server.BASE
            try:
                server.BASE = empty
                st, body = self._req(base, "GET", "/data.json")
                self.assertEqual(st, 200, body)
                self.assertEqual(body, {"meta": {}, "boxes": []})
            finally:
                server.BASE = orig_base
            # The normal path still serves the seed.
            st, body = self._req(base, "GET", "/data.json")
            self.assertEqual(st, 200)
            self.assertEqual(len(body.get("boxes") or []), 318)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- C2: GET /api/* 404s are JSON ----------
    def test_c2_get_unknown_api_route_404_json(self):
        httpd, base = self._serve()
        try:
            st, hdrs, raw = self._req_raw(base, "GET", "/api/nonexistent")
            self.assertEqual(st, 404)
            self.assertIn("application/json", hdrs.get("Content-Type", ""))
            self.assertEqual(json.loads(raw.decode("utf-8")),
                             {"error": "not found"})
            # POST already was JSON; a missing static file stays HTML.
            st, _ = self._req(base, "POST", "/api/nonexistent", {})
            self.assertEqual(st, 404)
            st, hdrs, raw = self._req_raw(base, "GET", "/nope-1174.txt")
            self.assertEqual(st, 404)
            self.assertIn("text/html", hdrs.get("Content-Type", ""))
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- JS items: source-shape pins (live in verify1174.js) ----------
    def test_js_pins_p103_u301_u302_u303_p1172_01_p1172_02_p105(self):
        app = self._read(os.path.join("public", "app.js"))
        # P-103: the render cache carries hardest + daySummaries, and
        # dayIssues takes the precomputed hardest subject.
        self.assertIn("hardest: undefined, daySummaries: new Map()", app)
        self.assertIn(
            "function dayIssues(iso, extraBox, excludeId, hard)", app)
        self.assertIn("dayIssues(d, undefined, undefined, hard)", app)
        # U-301: only FOUR next-focus removals remain — all deliberate
        # brief highlights (the Assignments primary's, jumpToBox's in
        # v1.11.76 (PR-402), jumpToPastCard's in v1.11.84 (M06), and
        # jumpToErrorNotebook's in v1.11.85 (L14)).
        # The renderToday fade is gone: the highlight there persists
        # until the next tick / tab change.
        self.assertEqual(app.count('classList.remove("next-focus")'), 4)
        self.assertIn(
            'setTimeout(() => row.classList.remove("next-focus"), 2500)',
            app)
        self.assertIn(
            'setTimeout(() => el.classList.remove("next-focus"), 2500)',
            app)
        # U-302: the assignments zero-result branch renders the shared
        # empty state with the clear-filter action.
        self.assertIn('title: t("noAssignments")', app)
        self.assertIn("wireEmptyState(wrap,", app)
        # U-303: the error-notebook add button is page-primary only in
        # the list view (openBookId unset).
        self.assertIn('(openBookId ? "" : " page-primary")', app)
        # P-1172-01: the exam-night reminder has its own 60 s interval
        # and the hidden-tab guard.
        self.assertIn("setInterval(checkExamNightReminder, 60000)", app)
        fn = app[app.index("function checkExamNightReminder()"):]
        fn = fn[:fn.index("setInterval(checkExamNightReminder")]
        self.assertIn("if (document.hidden) return;", fn)
        # P-1172-02: the spacing window runs to the programme end.
        self.assertIn("const spTo = progEnd;", app)
        # P-105 (client): refreshUnlinked fetches the ids mode.
        self.assertIn('fetch("/api/calendar/unlinked?ids=1")', app)

    # ---------- C1 / C5 / C6: dead CSS + comments ----------
    def test_css_pins_c1_c5_c6(self):
        css = self._read(os.path.join("public", "styles.css"))
        # C1: the dead .day-card / .day-head rules are gone (the live
        # .rl-day-head / .exam-day-card / .start-day-card classes are
        # different names and stay).
        self.assertNotIn(".day-card", css)
        self.assertNotIn(".day-head", css)
        self.assertIn(".day-tick", css)
        # C5: only the muted pair breaks (4.45:1); accent-text on
        # accent-soft at 4.57:1 PASSES AA.
        self.assertIn("4.57:1 PASSES AA", css)
        # C6: the raw accent on white is ~2.5:1 at both comment spots.
        self.assertEqual(css.count("~2.5:1"), 2)
        self.assertNotIn("on white is 2.3:1", css)

    # ---------- Q-211: duplication count ----------
    def test_q211_duplication_count(self):
        groups = self._dup_groups()
        self.assertLessEqual(len(groups), 12,
                             "duplication groups grew: %d" % len(groups))

    def _dup_groups(self):
        import collections
        blocks = collections.defaultdict(list)
        files = ["server.py"] + sorted(
            "srv/" + f for f in os.listdir(os.path.join(TREE, "srv"))
            if f.endswith(".py"))
        files += sorted(
            "public/" + f
            for f in os.listdir(os.path.join(TREE, "public"))
            if f.endswith(".js"))
        for rel in files:
            with open(os.path.join(TREE, rel), encoding="utf-8") as f:
                lines = [re.sub(r"\s+", " ", ln).strip()
                         for ln in f.read().splitlines()]
            for i in range(len(lines) - 5):
                blk = tuple(lines[i:i + 6])
                if all(blk):
                    blocks[blk].append((rel, i + 1))
        return {k: v for k, v in blocks.items() if len(v) > 1}


class TestAudit4Batch1_1175(unittest.TestCase):
    """v1.11.75 — Audit #4 Batch 1 «یکپارچگی حذف و بکاپ»
    (D-401, D-402, D-403, F-101).

    D-401: load_testbook_tombstones mirrors load_seq — a corrupt file
    is preserved (.corrupt-*) and rewritten as a valid empty file, so
    the M2 guarantee can no longer break silently. (The tombstones
    lost to the corruption itself cannot be recovered from garbage
    bytes — only by re-deleting the book, which records them again;
    the fix guarantees the loss is VISIBLE and the file is repaired,
    and the guarantee holds for every tombstone recorded after the
    repair.) D-402: list_local_versions verifies each listed file
    still exists at list time and prunes stale entries from the
    persisted meta; the restore path's fail-closed 400 is intact.
    D-403: _post_api_state purges the rows of every box in
    state.deleted after the merge (dashboard + bulk delete paths),
    and deleteBoxById routes through POST /api/boxes/delete — the
    five merged keys are no longer resurrected by a full save. The
    merge itself is unchanged (no present-keys-replace). F-101:
    applyBoxDeletion records custom-* ids in state.deleted too, so
    the push deletion phase deletes their Google events; the
    client-side change is pinned here by source shape and verified
    live in verify1175.js.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _serve(self):
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None, headers=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def _reqh(self, base, method, path, obj=None, headers=None):
        data = (json.dumps(obj, ensure_ascii=False).encode()
                if obj is not None else None)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return (r.status, json.loads(r.read().decode("utf-8")),
                        dict(r.headers))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8")), dict(exc.headers)

    def _full_state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _get_seq(self, base, kind="state"):
        st, _, hdrs = self._reqh(base, "GET",
                                 "/api/state" if kind == "state" else "/api/testbook")
        self.assertEqual(st, 200)
        return int(hdrs["X-State-Seq" if kind == "state" else "X-Testbook-Seq"])

    def _row_kinds(self, st, bid):
        """The 12 per-box row kinds (v1.11.71 L9), as a {kind: present}
        map — present means a row for `bid` survives in the state."""
        out = {}
        for k in ("done", "tests", "edits", "actualMinutes",
                  "tests_total", "usefulMinutes", "topicLinks",
                  "boxBookLinks"):
            out[k] = bid in (st.get(k) or {})
        out["timerSessions"] = any(
            isinstance(s, dict) and s.get("boxId") == bid
            for s in (st.get("timerSessions") or []))
        out["testLog"] = any(
            isinstance(x, dict) and x.get("box") == bid
            for x in (st.get("testLog") or []))
        out["assignments"] = any(
            isinstance(x, dict) and x.get("boxId") == bid
            for x in (st.get("assignments") or []))
        out["usefulPrompt"] = (
            isinstance(st.get("usefulPrompt"), dict)
            and st["usefulPrompt"].get("boxId") == bid)
        return out

    def _seed_rows(self, bid):
        return dict(
            done={bid: {"d": "2026-11-27"}},
            tests={bid: {"completed": 5, "correct": 4}},
            edits={bid: {"title": "t-edited"}},
            actualMinutes={bid: 60},
            tests_total={bid: 30},
            usefulMinutes={bid: 55},
            timerSessions=[{"boxId": bid, "seconds": 120}],
            testLog=[{"box": bid, "q": 1}],
            assignments=[{"id": "asg-" + bid, "boxId": bid,
                          "type": "test"}],
            topicLinks={bid: "disc-c1-s1"},
            boxBookLinks={bid: ["disc"]},
            usefulPrompt={"boxId": bid, "text": "x"})

    # ---------- version / notes ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.75"))
        self.assertGreaterEqual(v["build_date"], "2026-11-29")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1438)
        # Live notes pin: names the CURRENT version's markers
        # (updated on every bump; the previous batch's own markers
        # live on in that batch class's behavioural tests).
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    # ---------- D-401: corrupt tombstones are preserved + repaired ----------
    def test_d401_corrupt_tombstones_preserved_and_repaired(self):
        tomb_path = common.TESTBOOK_TOMBSTONES_FILE
        data_dir = os.path.dirname(tomb_path)
        before = set(glob.glob(tomb_path + ".corrupt-*"))
        try:
            with open(tomb_path, "w", encoding="utf-8") as f:
                f.write("GARBAGE-TOMB-{{{")
            # First load: empty set, exactly one preserved copy, and
            # the file rewritten as a valid empty tombstone file.
            self.assertEqual(repository.load_testbook_tombstones(), set())
            after = set(glob.glob(tomb_path + ".corrupt-*")) - before
            self.assertEqual(len(after), 1)
            with open(sorted(after)[0], encoding="utf-8") as f:
                self.assertEqual(f.read(), "GARBAGE-TOMB-{{{")
            with open(tomb_path, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"books": []})
            # Second load: no second copy (the repair sticks).
            self.assertEqual(repository.load_testbook_tombstones(), set())
            self.assertEqual(
                set(glob.glob(tomb_path + ".corrupt-*")) - before, after)
        finally:
            # Leave a valid empty file for the rest of the suite.
            with open(tomb_path, "w", encoding="utf-8") as f:
                json.dump({"books": []}, f)

    def test_d401_malformed_shapes_preserved_and_repaired(self):
        tomb_path = common.TESTBOOK_TOMBSTONES_FILE
        before = set(glob.glob(tomb_path + ".corrupt-*"))
        try:
            for bad in ('{"books": "geom"}', "[1, 2]",
                        '{"books": {"geom": true}}'):
                with open(tomb_path, "w", encoding="utf-8") as f:
                    f.write(bad)
                self.assertEqual(repository.load_testbook_tombstones(),
                                 set(), bad)
                with open(tomb_path, encoding="utf-8") as f:
                    self.assertEqual(json.load(f), {"books": []}, bad)
            self.assertEqual(
                len(set(glob.glob(tomb_path + ".corrupt-*")) - before), 3)
        finally:
            with open(tomb_path, "w", encoding="utf-8") as f:
                json.dump({"books": []}, f)

    def test_d401_audit_repro_m2_holds_again_after_repair(self):
        # The audit's live repro, then the repair: seed 5 books, a
        # replace save without `geom` records the tombstone, the file
        # is corrupted, a legacy merge carrying `geom` runs — the
        # corrupt bytes are preserved (visible loss, not silent), and
        # after re-deleting `geom` the M2 guarantee holds again.
        httpd, base = self._serve()
        try:
            books = [{"id": b, "title": b, "chapters": []}
                     for b in ("chem", "calc", "phys", "disc", "geom")]
            s0 = self._get_seq(base, "testbook")
            st, _ = self._req(base, "POST", "/api/testbook",
                              {"books": books},
                              {"X-Testbook-Seq": str(s0),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            s1 = self._get_seq(base, "testbook")
            st, _ = self._req(base, "POST", "/api/testbook",
                              {"books": books[:4]},
                              {"X-Testbook-Seq": str(s1),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            with open(common.TESTBOOK_TOMBSTONES_FILE,
                      encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"books": ["geom"]})
            tomb_path = common.TESTBOOK_TOMBSTONES_FILE
            before = set(glob.glob(tomb_path + ".corrupt-*"))
            with open(tomb_path, "w", encoding="utf-8") as f:
                f.write("GARBAGE-TOMB-{{{")
            # Legacy merge carrying `geom` with the current seq.
            s2 = self._get_seq(base, "testbook")
            st, _ = self._req(base, "POST", "/api/testbook",
                              {"books": books},
                              {"X-Testbook-Seq": str(s2)})
            self.assertEqual(st, 200)
            # The corruption is preserved (exactly one new copy) and
            # the file is repaired — the loss is visible, not silent.
            after = set(glob.glob(tomb_path + ".corrupt-*")) - before
            self.assertEqual(len(after), 1)
            with open(tomb_path, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"books": []})
            # The tombstone for `geom` is lost with the corruption
            # (unrecoverable from garbage bytes — documented); the
            # merge therefore brings `geom` back this once.
            st, tb = self._req(base, "GET", "/api/testbook")
            self.assertEqual(st, 200)
            self.assertIn("geom", [b.get("id") for b in tb["books"]])
            # Re-delete `geom` via replace: the tombstone is recorded
            # again and the merge no longer resurrects it.
            s3 = self._get_seq(base, "testbook")
            st, _ = self._req(base, "POST", "/api/testbook",
                              {"books": books[:4]},
                              {"X-Testbook-Seq": str(s3),
                               "X-Testbook-Full": "1"})
            self.assertEqual(st, 200)
            s4 = self._get_seq(base, "testbook")
            st, _ = self._req(base, "POST", "/api/testbook",
                              {"books": books},
                              {"X-Testbook-Seq": str(s4)})
            self.assertEqual(st, 200)
            st, tb = self._req(base, "GET", "/api/testbook")
            self.assertNotIn("geom", [b.get("id") for b in tb["books"]])
        finally:
            httpd.shutdown()
            httpd.server_close()
            with open(common.TESTBOOK_TOMBSTONES_FILE, "w",
                      encoding="utf-8") as f:
                json.dump({"books": []}, f)

    # ---------- D-402: phantom backup versions are not listed ----------
    def test_d402_phantom_version_not_listed_and_meta_pruned(self):
        from srv import backup as backup_mod
        # A state file must exist first (in isolation this class runs
        # before any other test has saved state).
        server.save_state(self._full_state())
        entry = backup_mod.create_backup("state", force=True)
        self.assertIsNotNone(entry)
        path = os.path.join(common.BACKUP_DIR, entry["file"])
        self.assertTrue(os.path.exists(path))
        self.assertIn(entry["file"],
                      [v["file"] for v in backup_mod.list_local_versions("state")])
        os.remove(path)  # out-of-band loss, as in the audit repro
        listed = backup_mod.list_local_versions("state")
        self.assertNotIn(entry["file"], [v["file"] for v in listed])
        # The stale entry is pruned from the persisted meta too.
        meta = backup_mod.load_backup_meta()
        self.assertNotIn(entry["file"],
                         [v["file"] for v in meta.get("versions", [])])
        # A healthy version still restores 200 (fail-closed 400 only
        # for genuinely unverifiable entries). The state is changed
        # first so the new backup's filename (second-precision ts +
        # sha prefix) cannot collide with the deleted one's.
        server.save_state(self._full_state(daysDone={"2026-11-28": True}))
        entry2 = backup_mod.create_backup("state", force=True)
        self.assertIsNotNone(entry2)
        httpd, base = self._serve()
        try:
            st, payload = self._req(base, "POST", "/api/backup/restore",
                                    {"kind": "state",
                                     "file": entry2["file"]})
            self.assertEqual(st, 200)
            # And the deleted version is no longer listed at all, so
            # its restore is a 404 (not the old fail-closed 400 for a
            # listed-but-unverifiable entry).
            st, payload = self._req(base, "POST", "/api/backup/restore",
                                    {"kind": "state",
                                     "file": entry["file"]})
            self.assertEqual(st, 404)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- D-403: full save no longer resurrects deleted rows ----------
    def test_d403_full_save_purges_deleted_box_rows(self):
        # The audit's live repro, via the dashboard path: all 12 row
        # kinds seeded for b030, then a full save carrying
        # deleted=[b030] (what applyBoxDeletion + saveState send).
        bid = "b030"
        st = self._full_state(**self._seed_rows(bid))
        server.save_state(st)
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            body = self._full_state(deleted=[bid])
            st, _, hdrs = self._reqh(base, "POST", "/api/state", body,
                                     {"X-State-Seq": str(s0),
                                      "X-State-Full": "1"})
            self.assertEqual(st, 200)
            st, cur = self._req(base, "GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertIn(bid, cur.get("deleted") or [])
            present = [k for k, v in self._row_kinds(cur, bid).items() if v]
            self.assertEqual(present, [], "resurrected rows: %s" % present)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_d403_pre_fix_resurrection_self_heals(self):
        # Rows resurrected before this fix (deleted box + rows both
        # stored) are purged by the next state POST — even when the
        # incoming body itself still carries the rows (a stale tab's
        # body), which isolates the purge for all 12 kinds: without
        # it the merge would keep every one of them.
        bid = "b031"
        st = self._full_state(deleted=[bid], **self._seed_rows(bid))
        server.save_state(st)
        loaded = server.load_state()
        self.assertIn(bid, loaded.get("deleted") or [])
        self.assertIn(bid, loaded.get("done") or {})
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            body = self._full_state(deleted=[bid],
                                    daysDone={"2026-11-27": True},
                                    **self._seed_rows(bid))
            st, _, hdrs = self._reqh(base, "POST", "/api/state", body,
                                     {"X-State-Seq": str(s0),
                                      "X-State-Full": "1"})
            self.assertEqual(st, 200)
            st, cur = self._req(base, "GET", "/api/state")
            present = [k for k, v in self._row_kinds(cur, bid).items() if v]
            self.assertEqual(present, [], "resurrected rows: %s" % present)
            self.assertIn(bid, cur.get("deleted") or [])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_d403_live_box_rows_untouched(self):
        # The purge is scoped to deleted ids only: a live box's rows
        # survive the same full save. (The body carries the rows, as
        # a normal save does — a body that omitted the list kinds
        # would wipe them by full-save replace semantics, which is
        # the designed behaviour for those keys, not the purge.)
        bid = "b032"
        st = self._full_state(**self._seed_rows(bid))
        server.save_state(st)
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            body = self._full_state(daysDone={"2026-11-27": True},
                                    **self._seed_rows(bid))
            st, _, hdrs = self._reqh(base, "POST", "/api/state", body,
                                     {"X-State-Seq": str(s0),
                                      "X-State-Full": "1"})
            self.assertEqual(st, 200)
            st, cur = self._req(base, "GET", "/api/state")
            present = [k for k, v in self._row_kinds(cur, bid).items() if v]
            self.assertEqual(len(present), 12, "purged live rows: %s" % present)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- F-101: custom delete records state.deleted ----------
    def test_f101_custom_delete_records_deleted_and_rows_stay_purged(self):
        # Server contract: a custom box deleted through the API lands
        # in state.deleted (the push deletion phase reads only that
        # list), and a follow-up full save — the client's saveState
        # after deleteBoxById — neither un-deletes it nor resurrects
        # its rows.
        bid = "custom-new1"
        st = self._full_state(
            custom_boxes=[{"id": bid, "title": "t1",
                           "date": "2026-11-27", "start": "09:00",
                           "end": "10:30"}],
            **self._seed_rows(bid))
        server.save_state(st)
        status, _payload = server.box_api_delete({"id": bid})
        self.assertEqual(status, 200)
        loaded = server.load_state()
        self.assertIn(bid, loaded.get("deleted") or [])
        self.assertEqual(loaded.get("custom_boxes") or [], [])
        httpd, base = self._serve()
        try:
            s0 = self._get_seq(base, "state")
            body = self._full_state(deleted=[bid])
            st, _, hdrs = self._reqh(base, "POST", "/api/state", body,
                                     {"X-State-Seq": str(s0),
                                      "X-State-Full": "1"})
            self.assertEqual(st, 200)
            st, cur = self._req(base, "GET", "/api/state")
            self.assertIn(bid, cur.get("deleted") or [])
            present = [k for k, v in self._row_kinds(cur, bid).items() if v]
            self.assertEqual(present, [], "resurrected rows: %s" % present)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_f101_client_delete_records_custom_ids(self):
        # Client shape: applyBoxDeletion records custom-* ids in
        # state.deleted (was: only programme boxes), and
        # deleteBoxById routes through POST /api/boxes/delete. The
        # live jsdom proof is in verify1175.js.
        src = self._read(os.path.join("public", "app.js"))
        m = re.search(r"function applyBoxDeletion\(b\) \{(.*?)\n\}\n",
                      src, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        self.assertIn('state.custom_boxes', body)
        self.assertIn('state.deleted', body)
        self.assertNotIn("else if", body)
        m2 = re.search(r"async function deleteBoxById\(b\) \{(.*?)\n\}\n",
                       src, re.S)
        self.assertIsNotNone(m2)
        self.assertIn("/api/boxes/delete", m2.group(1))
        # The stale comment claiming the UI path resurrects is gone.
        self.assertNotIn("«بی‌اثر — باکس حذف شده است»", src)
        self.assertNotIn("بی‌اثر — باکس حذف شده است", src)


class TestAudit4Batch2_1176(unittest.TestCase):
    """v1.11.76 — Audit #4 Batch 2 «UI»
    (U-403, U-404, PR-401, PR-402, PR-403).

    U-403: the tick handler restores keyboard focus after the
    re-render — to the next undone box's checkbox (the one
    .next-focus moved to), or back to the ticked box's own checkbox.
    U-404: the four remaining bare-muted zero-states (exams banner,
    error notebook due-none + all-empty, Gemini history, reconnect
    picker) render the shared .empty-state component. PR-401: the
    exam-night reminder fires immediately at boot when already
    >= 22:00 on an exam night, and its toast is sticky until
    dismissed (one-shot flag + hidden-tab guard unchanged). PR-402:
    the data meter gains a «first box without a count» jump
    (firstMissingBox + jumpToBox). PR-403: the weekly-report Telegram
    failure toast carries a «go to Settings» action. The live jsdom
    proofs are in verify1176.js.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.76"))
        self.assertGreaterEqual(v["build_date"], "2026-11-29")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1438)
        # Live notes pin: names the CURRENT version's markers
        # (updated on every bump; the previous batch's own markers
        # live on in that batch class's behavioural tests).
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    # ---------- U-403: tick restores focus ----------
    def test_u403_tick_handler_restores_focus(self):
        src = self._read(os.path.join("public", "app.js"))
        # Shared helper: next undone box's checkbox, else the ticked
        # box's own checkbox, scoped to the current tab's list.
        m = re.search(r"function refocusAfterTick\(b, movedNext\) \{(.*?)\n\}\n",
                      src, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        self.assertIn('.next-focus input[type="checkbox"]', body)
        self.assertIn("[data-box-id=\"' + b.id + '\"] input[type=\"checkbox\"]", body)
        self.assertIn('"#todayBoxes"', body)
        self.assertIn('"#calDayBoxes"', body)
        self.assertIn("target.focus()", body)
        # Main card handler (the PENDING_NEXT_FOCUS site) captures
        # focus before the re-render and restores it after.
        i = src.index("PENDING_NEXT_FOCUS = { afterId: b.id, scrolled: false };")
        window = src[max(0, i - 1200):i + 800]
        self.assertIn("hadFocus", window)
        self.assertIn("document.activeElement === e.target", window)
        self.assertIn("refocusAfterTick(b, movedNext)", window)
        # Collapsed (done) card handler restores focus too — unticking
        # a done box re-renders the list as well.
        j = src.index("PART_EXPANDED.delete(b.id);")
        window2 = src[max(0, j - 800):j + 800]
        self.assertIn("hadFocus", window2)
        self.assertIn("refocusAfterTick(b, false)", window2)

    # ---------- U-404: four zero-states use the shared component ----------
    def test_u404_exams_banner_empty_state(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn('banner.innerHTML = emptyStateHtml({ title: t("exNoUpcoming") });', src)
        self.assertNotIn("'<p class=\"muted\">' + t(\"exNoUpcoming\") + '</p>'", src)

    def test_u404_error_notebook_empty_states(self):
        src = self._read(os.path.join("public", "app.js"))
        m = re.search(r"function renderErrorNotebook\(\) \{(.*?)\n\}\n",
                      src, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        self.assertIn('emptyState({ title: t("errNbDueNone") })', body)
        self.assertIn('emptyState(esOpts)', body)
        self.assertIn('title: t("errNbEmpty")', body)
        self.assertIn('actionLabel = t("errNbAdd")', body)
        # The old bare-muted paragraphs in these two branches are gone.
        self.assertNotIn('p.textContent = t("errNbDueNone");', body)
        self.assertNotIn('p.textContent = t("errNbEmpty");', body)

    def test_u404_gemini_history_empty_state(self):
        src = self._read(os.path.join("public", "app.js"))
        m = re.search(r"function renderGeminiHistory\(\) \{(.*?)\n\}\n",
                      src, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        self.assertIn('emptyState({ title: t("gmHistoryEmpty"), actionLabel: t("analyzeBtn")', body)
        self.assertIn('document.getElementById("geminiQuestion")', body)
        self.assertNotIn('p.textContent = t("gmHistoryEmpty");', body)

    def test_u404_reconnect_picker_empty_state(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn('emptyStateHtml({ title: t("reconnectEmpty") })', src)
        self.assertNotIn("'<p class=\"muted\">' + esc(t(\"reconnectEmpty\")) + '</p>'", src)

    # ---------- PR-401: exam-night reminder fires at boot + sticky ----------
    def test_pr401_boot_call_and_sticky_toast(self):
        src = self._read(os.path.join("public", "app.js"))
        # showToast gains a sticky option: no auto-dismiss timeout.
        m = re.search(r"function showToast\(msg, opts\) \{(.*?)\n\}\n",
                      src, re.S)
        self.assertIsNotNone(m)
        self.assertIn("if (!o.sticky) setTimeout(close, o.ms || 2000);", m.group(1))
        # The exam-night toast is sticky with a dismiss action.
        self.assertIn('{ sticky: true, action: { label: t("closeBtn"), fn: () => {} } }', src)
        self.assertNotIn('}), { ms: 6000 });', src)
        # loadAll runs the check once at boot, after routing.
        m2 = re.search(r"async function loadAll\(\) \{(.*?)\n\}\n", src, re.S)
        self.assertIsNotNone(m2)
        tail = m2.group(1)[-400:]
        self.assertIn("initRouting();", tail)
        self.assertIn("checkExamNightReminder();", tail)
        self.assertLess(tail.index("initRouting();"),
                        tail.index("checkExamNightReminder();"))
        # The guards are unchanged: hidden tab + one-shot flag + 22:00.
        m3 = re.search(r"function checkExamNightReminder\(\) \{(.*?)\n\}\n",
                       src, re.S)
        self.assertIsNotNone(m3)
        self.assertIn("if (document.hidden) return;", m3.group(1))
        self.assertIn("pack.nightReminderShown === TODAY", m3.group(1))
        self.assertIn("if (p.hh < 22) return;", m3.group(1))

    # ---------- PR-402: meter box jump ----------
    def test_pr402_first_missing_box_and_jump(self):
        src = self._read(os.path.join("public", "app.js"))
        m = re.search(r"function testDataCompleteness\(\) \{(.*?)\n\}\n",
                      src, re.S)
        self.assertIsNotNone(m)
        self.assertIn("firstMissingBox", m.group(1))
        self.assertIn("testBoxes.find(b => (b.tests_total || 0) <= 0)", m.group(1))
        # The meter renders a second jump button and wires it.
        self.assertIn('id="tbFirstMissingBoxBtn"', src)
        self.assertIn('jumpToBox(m.firstMissingBox.id)', src)
        # jumpToBox navigates to the box's day, scrolls, highlights
        # briefly and opens the details row.
        m2 = re.search(r"function jumpToBox\(boxId\) \{(.*?)\n\}\n",
                       src, re.S)
        self.assertIsNotNone(m2)
        body = m2.group(1)
        self.assertIn('navigate({ tab: goToday ? "today" : "program"', body)
        self.assertIn("BOX_DETAILS_OPEN.add(b.id)", body)
        self.assertIn('el.classList.add("next-focus")', body)
        # The new key exists in both languages.
        fa, en = self._i18n_keys()
        self.assertIn("tbFirstMissingBox", fa)
        self.assertIn("tbFirstMissingBox", en)

    # ---------- PR-403: Telegram failure toast has a Settings action ----------
    def test_pr403_telegram_toast_settings_action(self):
        src = self._read(os.path.join("public", "app.js"))
        m = re.search(r"function goTelegramSettings\(\) \{(.*?)\n\}\n",
                      src, re.S)
        self.assertIsNotNone(m)
        self.assertIn('navigate({ tab: "settings" });', m.group(1))
        self.assertIn('document.getElementById("tgSettingsCard")', m.group(1))
        m2 = re.search(r"async function sendWeeklyReportToTelegram\(\) \{(.*?)\n\}\n",
                       src, re.S)
        self.assertIsNotNone(m2)
        body = m2.group(1)
        self.assertIn('action: { label: t("scGoSettings"), fn: goTelegramSettings }', body)
        self.assertIn('ms: 8000', body)
        # The immediate navigation to the token/chat card is kept.
        self.assertIn("goTelegramSettings();", body)

class TestAudit4Batch3_1177(unittest.TestCase):
    """v1.11.77 — Audit #4 Batch 3 «قرارداد خطا و تمیزی کد»
    (Q-401, Q-402, U-401, U-402, P-401, F-102), the LAST batch.

    Q-401: 4 unused i18n keys deleted from fa + en (tabGemini,
    wrOpenReport, rlSpacingOk, bulkUndoFail); parity 1438/1438. The
    two old existence pins that named them (NEW_KEYS_1152, the 1.11.63
    new-keys list) drop them, and every i18n floor > 1438 drops to
    1438 (M3: the floor follows the deliberate removal).
    Q-402: new do_DELETE — unknown /api/* → 404 JSON, known paths →
    405 JSON; non-/api/* keeps the default 501 HTML.
    U-401: dark :root divider comment corrected to 2.5:1 vs the
    sidebar / 2.6:1 vs the page (recomputed with WCAG 2.1).
    U-402: disabled pair recorded as 3.44:1 light / 3.26:1 dark on
    --disabled-bg, surfaces named explicitly.
    P-401: L-PERF5 harness pin corrected — it asserts the MINUTE
    TICK is cleared on hide (tracking _minuteTickId), not "all 60s
    intervals"; the exam-night interval is intentionally left running
    on hide (its callback is hidden-guarded). The live jsdom proof
    is in verify1177.js.
    F-102: the dead exam-status line moved BEFORE ex.result = ...
    at both save sites (examCard + finishSim), so the stored
    ex.status is now "analyzed" once a result exists. Live proof in
    verify1177.js.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req_raw(self, base, method, path):
        req = urllib.request.Request(base + path, data=None,
                                     method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.headers.get_content_type(), \
                    r.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get_content_type(), \
                exc.read().decode("utf-8")

    @staticmethod
    def _lum(hexs):
        h = hexs.lstrip("#")
        r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
        f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = f(r), f(g), f(b)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    @classmethod
    def _ratio(cls, a, b):
        la, lb = cls._lum(a), cls._lum(b)
        lo, hi = min(la, lb), max(la, lb)
        return (hi + 0.05) / (lo + 0.05)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.77"))
        self.assertGreaterEqual(v["build_date"], "2026-11-29")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # Canonical live pin (M3 floor, not an exact count — the
        # meta-test forbids absolute i18n pins): Q-401 deleted 4
        # keys (1442 -> 1438); v1.11.78 is a net-zero key change
        # (tmActualVs deleted, tmResetDuration added), so the floor
        # stays 1438 and the exact count rides in the notes as the
        # literal "1438/1438" marker below.
        self.assertGreaterEqual(len(fa), 1438)
        self.assertGreaterEqual(len(en), 1438)
        # Live notes pin: names the CURRENT version's markers
        # (updated on every bump; the previous batch's own markers
        # live on in that batch class's behavioural tests).
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    # ---------- Q-401: 4 unused i18n keys deleted ----------
    def test_q401_keys_deleted(self):
        fa, en = self._i18n_keys()
        for k in ("tabGemini", "wrOpenReport", "rlSpacingOk",
                  "bulkUndoFail"):
            self.assertNotIn(k, fa)
            self.assertNotIn(k, en)
        # The 1.11.76 key survives the deletion untouched.
        self.assertIn("tbFirstMissingBox", fa)
        self.assertIn("tbFirstMissingBox", en)

    # ---------- Q-402: DELETE on /api/* answers JSON ----------
    def test_q402_do_delete_marker(self):
        src = self._read("server.py")
        m = re.search(r"    def do_DELETE\(self\):\n(.*?)\n    def _post_api_state",
                      src, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        self.assertIn('if path in GET_ROUTES or path in POST_ROUTES:',
                      body)
        self.assertIn('self._send_json(405, {"error": "method not allowed"})',
                      body)
        self.assertIn('self._send_json(404, {"error": "not found"})',
                      body)
        # Non-/api/* keeps the default 501 HTML via send_error.
        self.assertIn('self.send_error(501, "Unsupported method (\'DELETE\')")',
                      body)
        # The C2 send_error override stays 404-only (not widened).
        self.assertIn('if code == 404 and urllib.parse.urlparse(self.path).path.startswith("/api/"):',
                      src)

    def test_q402_do_delete_live(self):
        httpd, base = self._serve()
        try:
            # Unknown /api/* path -> 404 JSON.
            st, ct, body = self._req_raw(base, "DELETE",
                                         "/api/nonexistent")
            self.assertEqual(st, 404)
            self.assertEqual(ct, "application/json")
            self.assertEqual(json.loads(body), {"error": "not found"})
            # Known GET route -> 405 JSON (DELETE is not supported).
            st, ct, body = self._req_raw(base, "DELETE", "/api/state")
            self.assertEqual(st, 405)
            self.assertEqual(ct, "application/json")
            self.assertEqual(json.loads(body),
                             {"error": "method not allowed"})
            # Known POST route -> 405 JSON as well.
            st, ct, body = self._req_raw(base, "DELETE",
                                         "/api/boxes/delete")
            self.assertEqual(st, 405)
            self.assertEqual(ct, "application/json")
            self.assertEqual(json.loads(body),
                             {"error": "method not allowed"})
            # Non-/api/* path -> the default 501 HTML page, untouched.
            st, ct, body = self._req_raw(base, "DELETE", "/nonexistent")
            self.assertEqual(st, 501)
            self.assertEqual(ct, "text/html")
            self.assertIn("501", body)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---------- U-401 / U-402: contrast comments corrected ----------
    def test_u401_divider_comment(self):
        css = self._read(os.path.join("public", "styles.css"))
        # Recomputed independently (WCAG 2.1) from the token values.
        self.assertAlmostEqual(
            self._ratio("#5b5478", "#1c1a29"), 2.43, places=2)
        self.assertAlmostEqual(
            self._ratio("#5b5478", "#141120"), 2.64, places=2)
        self.assertAlmostEqual(
            self._ratio("#5b5478", "#201e2d"), 2.32, places=2)
        self.assertIn(
            "dividers (2.4:1 vs the sidebar, 2.6:1 vs the page)", css)
        self.assertNotIn("(2.3:1)", css)

    def test_u402_disabled_pair(self):
        css = self._read(os.path.join("public", "styles.css"))
        # Recomputed independently (WCAG 2.1) from the token values.
        self.assertAlmostEqual(
            self._ratio("#75828f", "#ece5fb"), 3.21, places=2)
        self.assertAlmostEqual(
            self._ratio("#6f7a90", "#2b2838"), 3.32, places=2)
        # The old mismatched pairs (light-on-white 3.93, dark-on-card
        # 3.78) are NOT what the comments record any more.
        self.assertAlmostEqual(
            self._ratio("#75828f", "#ffffff"), 3.93, places=2)
        self.assertAlmostEqual(
            self._ratio("#6f7a90", "#201e2d"), 3.78, places=2)
        # Light comment names the rendered surface explicitly.
        self.assertIn("disabled-text #75828f 3.21:1", css)
        self.assertIn("on --disabled-bg #ece5fb", css)
        # Dark comment records the dark figure on the same surface.
        self.assertIn("disabled-text #6f7a90 3.32:1 on --disabled-bg",
                      css)

    # ---------- P-401: L-PERF5 pin asserts the minute tick ----------
    def test_p401_minute_tick_pin(self):
        src = self._read(os.path.join("public", "app.js"))
        # The minute tick id is tracked: declared, set on start,
        # cleared + nulled on stop.
        self.assertIn("let _minuteTickId = null;", src)
        self.assertIn(
            "function _startMinuteTick() { if (_minuteTickId == null) "
            "_minuteTickId = setInterval(_minuteTick, 60000); }", src)
        self.assertIn(
            "function _stopMinuteTick() { if (_minuteTickId != null) "
            "{ clearInterval(_minuteTickId); _minuteTickId = null; } }",
            src)
        # The visibilitychange handler stops ONLY the minute tick.
        m = re.search(
            r"document\.addEventListener\(\"visibilitychange\", \(\) => \{(.*?)\n\}\);",
            src, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        self.assertIn("if (document.hidden) _stopMinuteTick();", body)
        self.assertIn("_startMinuteTick();", body)
        self.assertNotIn("checkExamNightReminder", body)
        # The exam-night callback is hidden-guarded instead (its
        # interval is intentionally left running on hide).
        m2 = re.search(
            r"function checkExamNightReminder\(\) \{(.*?)\n\}\n", src, re.S)
        self.assertIsNotNone(m2)
        ebody = m2.group(1)
        self.assertLess(ebody.index("if (document.hidden) return;"),
                        ebody.index("saveState();"))
        self.assertIn("setInterval(checkExamNightReminder, 60000)", src)

    # ---------- F-102: status set BEFORE the result ----------
    def test_f102_status_before_result(self):
        # v1.11.81 (Audit UI Batch 2, L19): saving a result now stores
        # "analyzed" UNCONDITIONALLY — the old `upcoming` guard left
        # the stored status "held" when the result was recorded the
        # day after the exam. Display is unchanged (deriveExamStatus
        # already returns "analyzed" for any stored result).
        src = self._read(os.path.join("public", "app.js"))
        for fname in ("examCard", "finishSim"):
            m = re.search(r"function %s\(.*?\) \{(.*?)\n\}\n" % fname,
                          src, re.S)
            self.assertIsNotNone(m, fname)
            body = m.group(1)
            status = 'ex.status = "analyzed";'
            self.assertIn(status, body)
            self.assertIn("ex.result = {", body)
            # The assignment precedes the result, and is unconditional.
            self.assertLess(body.index(status),
                            body.index("ex.result = {"))
            self.assertEqual(body.count(status), 1)
            self.assertNotIn('if (examStatusOf(ex) === "upcoming") ex.status = "analyzed";', body)


class TestRealUseful1178(unittest.TestCase):
    """v1.11.78 — Real/Useful Time redesign (user request 29 Nov 12:50;
    scope decided by the user 29 Nov 16:58: scope (b) — Analytics
    aggregates count ONLY boxes with evidence of work).

    The effective value (stored ?? box duration) shows everywhere;
    aggregates count only evidence boxes. A stored 0 is a deliberate
    value, never deleted, never reverted to the duration. Useful >
    real is warn-only, never clamped, end to end. The 1.11.53
    auto-fills (timer-stop 100% useful, tick-done useful) are REMOVED.
    Behavioural proof of the aggregates (scope (a) vs (b) numbers on
    seed + a synthetic live-like dataset) lives in verify1178.js;
    this class pins the server side and the source-level contracts
    the harness exercises.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _js_func(self, src, fname):
        m = re.search(r"function %s\(.*?\) \{(.*?)\n\}\n" % re.escape(fname),
                      src, re.S)
        self.assertIsNotNone(m, fname)
        return m.group(1)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*)\",?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.78"))
        self.assertGreaterEqual(v["build_date"], "2026-11-29")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # Net zero key change (tmActualVs deleted, tmResetDuration
        # added) — the floor stays 1438.
        self.assertGreaterEqual(len(fa), 1438)
        self.assertGreaterEqual(len(en), 1438)
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    # ---------- stored 0 survives the server clamp ----------
    def test_stored_zero_survives_server_clamp(self):
        # The discriminating case: useful 0 with real 1800 — the old
        # code deleted any non-positive useful entry on every save.
        data = {"actualMinutes": {"b1": 1800, "b2": 1800},
                "usefulMinutes": {"b1": 0, "b2": 3600,
                                  "b3": -5, "b4": "60", "b5": True},
                "timerSessions": [
                    {"boxId": "b1", "seconds": 100, "useful": 200},
                    {"boxId": "b1", "seconds": 100, "useful": 0},
                    {"boxId": "b1", "seconds": 100, "useful": "x"}]}
        common.clamp_useful_minutes(data)
        self.assertIn("b1", data["usefulMinutes"])
        self.assertEqual(data["usefulMinutes"]["b1"], 0)
        # Useful > real is warn-only: 3600 stays 3600, NOT clamped
        # to the stored real 1800.
        self.assertEqual(data["usefulMinutes"]["b2"], 3600)
        # Invalid entries are still dropped.
        for bad in ("b3", "b4", "b5"):
            self.assertNotIn(bad, data["usefulMinutes"])
        # The per-session clamp is KEPT (session useful is derived,
        # never entered): 200 -> 100, 0 stays 0, "x" -> null.
        sess = data["timerSessions"]
        self.assertEqual(sess[0]["useful"], 100)
        self.assertEqual(sess[1]["useful"], 0)
        self.assertIsNone(sess[2]["useful"])

    # ---------- stored 0 survives merge_state (sanitize + clamp) ----------
    def test_stored_zero_survives_merge_state(self):
        merged = common.merge_state({
            "actualMinutes": {"b1": 0},
            "usefulMinutes": {"b1": 0, "b2": 3600}})
        self.assertIn("b1", merged["actualMinutes"])
        self.assertEqual(merged["actualMinutes"]["b1"], 0)
        self.assertIn("b1", merged["usefulMinutes"])
        self.assertEqual(merged["usefulMinutes"]["b1"], 0)
        self.assertEqual(merged["usefulMinutes"]["b2"], 3600)

    # ---------- stored 0 survives the PR1 scoped merge ----------
    def test_stored_zero_survives_scoped_merge(self):
        old = dict(common.DEFAULT_STATE)
        old["actualMinutes"] = {"b1": 2700}
        old["usefulMinutes"] = {"b1": 1800}
        # actualMinutes is per-box merged (presence-based): a 0 wins
        # over 2700, it is not read as "absent".
        merged = common.merge_state_update_scoped(
            old, {"actualMinutes": {"b1": 0}})
        self.assertIn("b1", merged["actualMinutes"])
        self.assertEqual(merged["actualMinutes"]["b1"], 0)
        # usefulMinutes is whole-replace: a body carrying 0 replaces
        # the old 1800 with 0 (and a reset — an omitted entry — stays
        # omitted, never resurrected).
        merged = common.merge_state_update_scoped(
            old, {"usefulMinutes": {"b1": 0}})
        self.assertEqual(merged["usefulMinutes"], {"b1": 0})
        merged = common.merge_state_update_scoped(old, {"usefulMinutes": {}})
        self.assertEqual(merged["usefulMinutes"], {})

    # ---------- the three stored-0 blockers are fixed (JS source) ----------
    def test_set_useful_minutes_stores_zero_warn_only(self):
        src = self._read(os.path.join("public", "app.js"))
        body = self._js_func(src, "setUsefulMinutes")
        self.assertIn("state.usefulMinutes[boxId] = secs;", body)
        self.assertNotIn("delete state.usefulMinutes", body)
        self.assertNotIn("Math.min(secs", body)
        self.assertIn("return { over: secs > effReal, value: secs };", body)

    def test_clamp_useful_state_is_sanitize_only(self):
        src = self._read(os.path.join("public", "app.js"))
        body = self._js_func(src, "clampUsefulState")
        self.assertNotIn("timerTotalSeconds", body)
        self.assertNotIn("cap", body)
        # Only invalid entries are dropped — a stored 0 passes the
        # `!(um[bid] >= 0)` test (0 >= 0) and stays.
        self.assertIn('if (typeof um[bid] !== "number" '
                      '|| !(um[bid] >= 0)) delete um[bid];', body)

    # ---------- the 1.11.53 auto-fills are removed ----------
    def test_11153_fills_removed(self):
        src = self._read(os.path.join("public", "app.js"))
        # Ticking a box writes nothing to useful any more.
        self.assertNotIn("timerAddUsefulSecs",
                         self._js_func(src, "setDone"))
        # A timer stop banks real only — the 100% useful fill is gone.
        stop = self._js_func(src, "timerStopCurrent")
        self.assertNotIn("timerAddUsefulSecs", stop)
        self.assertIn("state.actualMinutes[at.boxId] = "
                      "(state.actualMinutes[at.boxId] || 0) + secs;",
                      stop)
        # The BUG-038 back-fill (useful recorded while running lands
        # on the new session) is kept.
        self.assertIn("sess.useful = Math.min(sess.seconds || 0, undist);",
                      stop)

    # ---------- effective-value helpers (JS source) ----------
    def test_effective_helpers_presence_with_in(self):
        src = self._read(os.path.join("public", "app.js"))
        eff_real = self._js_func(src, "effRealSeconds")
        self.assertIn("if (b.id in am)", eff_real)
        self.assertIn("minutesBetween(b.start", eff_real)
        eff_useful = self._js_func(src, "effUsefulSeconds")
        self.assertIn("if (b.id in um)", eff_useful)
        ev = self._js_func(src, "hasEvidence")
        self.assertIn("if (isDone(b)) return true;", ev)
        self.assertIn("if (b.id in (state.actualMinutes || {})) return true;",
                      ev)
        self.assertIn("if (b.id in (state.usefulMinutes || {})) return true;",
                      ev)
        self.assertIn("state.timerSessions", ev)
        # actualVsHtml shows the effective values, never "—".
        vs = self._js_func(src, "actualVsHtml")
        self.assertIn("effRealSeconds(b)", vs)
        self.assertIn("effUsefulSeconds(b)", vs)
        self.assertNotIn('"—"', vs)
        # dayActualUseful / subjectStats / closeDaySummary gate on
        # evidence and read effective values.
        self.assertIn("effRealSeconds(b) - t.sec",
                      self._js_func(src, "dayActualUseful"))
        self.assertIn("boxes.filter(hasEvidence)",
                      self._js_func(src, "subjectStats"))
        self.assertIn("if (!hasEvidence(b)) return;",
                      self._js_func(src, "closeDaySummary"))

    # ---------- SET Add flow (JS source) ----------
    def test_set_add_flow(self):
        src = self._read(os.path.join("public", "app.js"))
        manual = self._js_func(src, "timerAddManual")
        # SET: replaces the stored total; no early return on 0.
        self.assertIn("state.actualMinutes[boxId] = mins * 60;", manual)
        self.assertNotIn("if (!mins) return;", manual)
        self.assertNotIn("(state.actualMinutes[boxId] || 0) + mins",
                         manual)
        useful = self._js_func(src, "timerAddUseful")
        self.assertIn("setUsefulMinutes(boxId, mins * 60)", useful)
        self.assertNotIn("before + mins", useful)
        self.assertNotIn("if (!mins) return false;", useful)
        # v1.11.82 (UI-audit batch 3, M01): toast, not native alert.
        self.assertIn('if (res.over) showToast(t("tmUsefulOverReal"), { ms: 8000 });', useful)
        # The card row is visible on done boxes and shows the
        # effective values as placeholders.
        self.assertIn("'<div class=\"tm-manual-row\">' +", src)
        self.assertNotIn("tm-manual-row' + (doneTests", src)
        self.assertIn("placeholder=\"' + Math.round(effRealSeconds(b) / 60)"
                      " + '\"", src)
        self.assertIn("placeholder=\"' + Math.round(effUsefulSeconds(b) / 60)"
                      " + '\"", src)

    # ---------- modal: effective pre-fill + reset buttons ----------
    def test_modal_reset_buttons(self):
        html = self._read(os.path.join("public", "index.html"))
        for bid in ("efResetActual", "efResetUseful"):
            self.assertIn('id="%s"' % bid, html)
            self.assertIn('data-i18n="tmResetDuration"', html)
        src = self._read(os.path.join("public", "app.js"))
        fill = self._js_func(src, "fillEditBox")
        self.assertIn("Math.round(effRealSeconds(b) / 60)", fill)
        self.assertIn("Math.round(effUsefulSeconds(b) / 60)", fill)
        self.assertIn("delete (state.actualMinutes || {})[b.id];", fill)
        self.assertIn("delete (state.usefulMinutes || {})[b.id];", fill)
        # efSave compares against the EFFECTIVE value (not stored), so
        # saving an unchanged value does not materialize the duration.
        self.assertIn("effRealSeconds(effBox)", src)
        self.assertIn("effUsefulSeconds(effBox)", src)
        # v1.11.82 (UI-audit batch 3, M01): the warning is a toast now,
        # not a blocking native alert (warn-only meaning unchanged).
        self.assertIn('if (res.over) showToast(t("tmUsefulOverReal"), { ms: 8000 });', src)

    # ---------- i18n: labels, warn-only text, dead key gone ----------
    def test_i18n_labels(self):
        fa, en = self._i18n_keys()
        self.assertNotIn("tmActualVs", fa)
        self.assertNotIn("tmActualVs", en)
        self.assertIn("tmResetDuration", fa)
        self.assertIn("tmResetDuration", en)
        self.assertEqual(self._i18n_val("fa", "tmAddBtn"), "ثبت مقدار")
        self.assertEqual(self._i18n_val("en", "tmAddBtn"), "Set value")
        self.assertEqual(self._i18n_val("fa", "tmAddUsefulBtn"),
                         "ثبت مقدار مفید")
        self.assertEqual(self._i18n_val("en", "tmAddUsefulBtn"),
                         "Set useful value")
        self.assertIn("همان‌طور که وارد شده‌اند",
                      self._i18n_val("fa", "tmUsefulOverReal"))
        self.assertIn("recorded as entered",
                      self._i18n_val("en", "tmUsefulOverReal"))

    # ---------- Analytics: scope (b) funnel + stored-only sites ----------
    def test_analytics_scope_b(self):
        src = self._read(os.path.join("public", "analytics.js"))
        self.assertIn("return effRealSeconds(b) / 60;",
                      self._js_func(src, "anActualMinutes"))
        self.assertIn("return effUsefulSeconds(b) / 60;",
                      self._js_func(src, "anUsefulMinutes"))
        # Aggregates gate on evidence.
        self.assertIn("if (anHasEvidence(b)) {",
                      self._js_func(src, "anAgg"))
        self.assertIn("if (anHasEvidence(b)) {",
                      self._js_func(src, "anAggregateSeries"))
        self.assertIn("if (!anHasEvidence(b)) return;",
                      self._js_func(src, "anDayActualUseful"))
        # Idle days and the deviation insight read STORED time.
        self.assertGreaterEqual(src.count("anStoredActualMinutes(b)"), 3)
        self.assertIn("anStoredActualMinutes",
                      self._js_func(src, "anRenderQuality"))
        # The stored-only readers exist and stay null-aware.
        stored = self._js_func(src, "anStoredUsefulMinutes")
        self.assertIn("if (!(sec > 0)) return null;", stored)

    # ---------- _box_has_user_data: a stored 0 IS user data ----------
    def test_box_has_user_data_zero(self):
        src = self._read("server.py")
        self.assertIn("if bid in (state.get(\"actualMinutes\") or {}):",
                      src)
        self.assertIn("if bid in (state.get(\"usefulMinutes\") or {}):",
                      src)
        self.assertNotIn("(state.get(\"actualMinutes\") or {}).get(bid)",
                         src)
        self.assertNotIn("(state.get(\"usefulMinutes\") or {}).get(bid)",
                         src)
        self.assertTrue(server._box_has_user_data(
            {"actualMinutes": {"b1": 0}}, "b1"))
        self.assertTrue(server._box_has_user_data(
            {"usefulMinutes": {"b1": 0}}, "b1"))
        self.assertFalse(server._box_has_user_data({}, "b1"))

    # ---------- scope (b) on seed: no evidence anywhere ----------
    def test_seed_carries_no_evidence(self):
        # A fresh state (the seed the app boots from) has no ticks,
        # no stored minutes and no timer sessions — so scope (b)
        # aggregates are 0 / «ثبت نشده» / null, exactly as today.
        # The live numbers are proven in verify1178.js (jsdom).
        self.assertEqual(common.DEFAULT_STATE["actualMinutes"], {})
        self.assertEqual(common.DEFAULT_STATE["usefulMinutes"], {})
        self.assertEqual(common.DEFAULT_STATE["done"], {})
        self.assertEqual(common.DEFAULT_STATE["timerSessions"], [])


class TestUIAuditBatch1_1179(unittest.TestCase):
    """v1.11.79 — Audit UI Batch 1 «داشبورد و آزمون بعدی» (audit 30 Nov
    2026; all 8 batches approved by the user 30 Nov 23:53).

    H01: the «آزمون بعدی» KPI uses examDisplayName (all 35 exams have
    name: null, so up.name was always "—"). H02: no «غیرممکن» verdict
    on exam day (unknown + the KPI line suppressed). H03: .now-next
    sticks below the topbar. M03: useful > real is flagged on the hero
    line. M04: the collapsed done card shows the effective real/useful
    line. L06: the duplicated day total leaves the summary card.
    C01: the programme-end forecast hides on a tiny pace sample.
    L01: «بستن روز» moves into the tab header. Live behaviour is
    proven in verify1179.js; this class pins the source contracts.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*)\",?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    def _js_func(self, src, fname):
        m = re.search(r"function %s\(.*?\) \{(.*?)\n\}\n" % re.escape(fname),
                      src, re.S)
        self.assertIsNotNone(m, fname)
        return m.group(1)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.79"))
        self.assertGreaterEqual(v["build_date"], "2026-11-30")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # Net zero key change (sumTotal removed, dashUsefulOverReal
        # added) — the floor stays 1438.
        self.assertGreaterEqual(len(fa), 1438)
        self.assertGreaterEqual(len(en), 1438)
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    # ---------- H01: KPI uses examDisplayName ----------
    def test_h01_kpi_uses_display_name(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn('value: up ? examDisplayName(up) : "—"', src)
        self.assertNotIn('up.name || "—"', src)

    # ---------- H02: no «impossible» verdict on exam day ----------
    def test_h02_no_impossible_on_exam_day(self):
        src = self._read(os.path.join("public", "app.js"))
        fc = self._js_func(src, "examForecast")
        self.assertIn('else if (daysLeft <= 0) verdict = "unknown";', fc)
        self.assertNotIn('verdict = "impossible"', fc.split(
            "daysLeft <= 0")[1].split("\n")[0])
        # The KPI line is suppressed entirely on exam day.
        vd = self._js_func(src, "nextExamVerdictText")
        self.assertIn("if (f.daysLeft === 0) return null;", vd)

    # ---------- H03: .now-next sticks below the topbar ----------
    def test_h03_now_next_top(self):
        css = self._read(os.path.join("public", "styles.css"))
        m = re.search(r"\.now-next \{[^}]*\}", css)
        self.assertIsNotNone(m, ".now-next rule")
        rule = m.group(0)
        self.assertIn("top: var(--topbar-h)", rule)
        self.assertNotIn("top: 0", rule)
        # The sibling bars still do it the same way.
        for sel in (".mini-hero", ".an-sticky-bar"):
            m2 = re.search(re.escape(sel) + r" \{[^}]*\}", css)
            self.assertIsNotNone(m2, sel)
            self.assertIn("top: var(--topbar-h)", m2.group(0))

    # ---------- M03: useful > real is flagged on the hero line ----------
    def test_m03_useful_over_real_flag(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn('t("dashUsefulOverReal")', src)
        self.assertIn("todayUsefulSecs > todayActualSecs", src)
        fa, en = self._i18n_keys()
        self.assertIn("dashUsefulOverReal", fa)
        self.assertIn("dashUsefulOverReal", en)
        self.assertEqual(self._i18n_val("fa", "dashUsefulOverReal"),
                         "مفید بیشتر از واقعی")
        self.assertEqual(self._i18n_val("en", "dashUsefulOverReal"),
                         "Useful exceeds real")

    # ---------- M04: collapsed done card shows the tm-vs line ----------
    def test_m04_collapsed_card_shows_tm_vs(self):
        src = self._read(os.path.join("public", "app.js"))
        body = self._js_func(src, "partCardCollapsed")
        self.assertIn("actualVsHtml(b)", body)

    # ---------- L06: the duplicated day total leaves the card ----------
    def test_l06_day_total_removed(self):
        src = self._read(os.path.join("public", "app.js"))
        body = src[src.index("function daySumCardHtml("):
                   src.index("function renderDaySummary() {")]
        self.assertNotIn('row("sumTotal"', body)
        # The buckets + per-subject rows stay.
        self.assertIn('row("sumClass"', body)
        self.assertIn('row("sumGeneral"', body)
        self.assertIn('row("sumTest"', body)
        self.assertIn('row("sumStudy"', body)
        self.assertIn("day-subj-rows", body)
        # The key is dead now — gone from both languages.
        fa, en = self._i18n_keys()
        self.assertNotIn("sumTotal", fa)
        self.assertNotIn("sumTotal", en)

    # ---------- C01: forecast hides on a tiny pace sample ----------
    def test_c01_forecast_active_days_gate(self):
        src = self._read(os.path.join("public", "app.js"))
        body = self._js_func(src, "forecastEndDate")
        self.assertIn("activeDays < 7", body)
        self.assertIn("addDays(TODAY, -13)", body)
        self.assertIn("activeDays }", body)

    # ---------- L01: «بستن روز» lives in the tab header ----------
    def test_l01_close_day_in_header(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('id="closeDayBtn" data-i18n="closeDayBtn"', html)
        # Header order: focus button, then close-day, both before the
        # scrollable box list.
        self.assertLess(html.index('id="dashFocusBtn"'),
                        html.index('id="closeDayBtn"'))
        self.assertLess(html.index('id="closeDayBtn"'),
                        html.index('id="todayBoxes"'))
        src = self._read(os.path.join("public", "app.js"))
        body = src[src.index("function renderToday("):
                   src.index("function renderTodaySessions(")]
        self.assertIn('document.getElementById("closeDayBtn")', body)
        self.assertIn("cdBtn.onclick = () => openCloseDay(TODAY);", body)
        self.assertIn("cdBtnEmpty.hidden = true;", body)
        # No button is built inside the scroll list anymore.
        self.assertNotIn("close-day-wrap", body)
        self.assertNotIn("el.appendChild(cdWrap)", body)


class TestClassStatusTab_1180(unittest.TestCase):
    """v1.11.80 — Class Status tab «وضعیت کلاسی» (design doc
    ~/workspace/.scratch/class-status-tab-design.md; all 8 design
    answers + the 5-step build order approved by the user 1 Dec 00:14).

    Step 1 (this class, first pass): the data model — the tab is a
    VIEW over programme boxes (no second class list, no stored
    status); classKind(b) classifies from the title; classKindOverride
    is additive only (missing key = infer, no backfill). Steps 2-5
    (status inference + progress, UI, wiring, regression) add their
    own tests below as they land. Live behaviour is proven in
    verify1180.js; this class pins the source contracts.
    v1.11.88: the table UI is replaced by the calendar-first redesign
    (two monthly calendars, shared month, move arrows) — the data
    model, status inference and progress pins above are unchanged;
    the i18n/wiring tests below are rewritten for the calendars and a
    table-removal guard replaces the old timer-scoping test. The
    calendar-specific contracts live in TestClassCalendar_1188.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _js_func(self, src, fname):
        m = re.search(r"function %s\(.*?\) \{(.*?)\n\}\n" % re.escape(fname),
                      src, re.S)
        self.assertIsNotNone(m, fname)
        return m.group(1)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*)\",?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.80"))
        self.assertGreaterEqual(v["build_date"], "2026-12-01")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # 46 new keys (tabClasses, cls*, scGoClasses) at 1.11.80 — the
        # floor is now 1485 (1.11.88 dropped the count 1511 -> 1485:
        # 36 dead table keys removed, 10 new clsCal keys).
        self.assertGreaterEqual(len(fa), 1485)
        self.assertGreaterEqual(len(en), 1485)
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    # ---------- Step 1: seed partition (38/26/17/31/7/199 = 318) ----------
    def test_class_kind_counts_on_seed(self):
        # Python replication of the doc's partition (§2.2): the JS
        # classKind rule is deliberately wider on homework (any
        # homework title without live/offline is excluded, whether or
        # not it says «کلاس») — on seed data both rules give the same
        # 31 exclusions and the same 88 rows, because the 18
        # homework titles without «کلاس» carry no watch/live/offline
        # words either. The wider rule is pinned live in verify1180
        # on a synthetic box.
        with open(os.path.join(TREE, "public", "data.json"),
                  encoding="utf-8") as f:
            boxes = json.load(f)["boxes"]
        self.assertEqual(len(boxes), 318)

        def cat(t):
            t = t or ""
            live = "زنده" in t
            off = "آفلاین" in t
            hw = "تکلیف" in t or "تکالیف" in t
            cls = "کلاس" in t
            watch = bool(re.search(r"بازپخش|تماشا|دیدن", t))
            if hw and cls and not live and not off:
                return "hw"
            if live:
                return "live"
            if off:
                return "offline"
            if watch:
                return "watch"
            if cls:
                return "plain"
            return "not"

        counts = {}
        for b in boxes:
            c = cat(b.get("title"))
            counts[c] = counts.get(c, 0) + 1
        self.assertEqual(counts.get("live"), 38)
        self.assertEqual(counts.get("offline"), 26)
        self.assertEqual(counts.get("watch"), 17)
        self.assertEqual(counts.get("plain"), 7)
        self.assertEqual(counts.get("hw"), 31)
        self.assertEqual(counts.get("not"), 199)
        rows = (counts.get("live", 0) + counts.get("offline", 0) +
                counts.get("watch", 0) + counts.get("plain", 0))
        self.assertEqual(rows, 88)

    # ---------- Step 1: classKindOverride schema + no backfill ----------
    def test_override_schema(self):
        self.assertEqual(common.DEFAULT_STATE.get("classKindOverride"),
                         {})
        self.assertIs(common.STATE_KEY_TYPES.get("classKindOverride"),
                      dict)
        # The override is NON-MERGED, like classLinks — the frontend
        # always POSTs full state, so a whole-replace is safe.
        self.assertNotIn("classKindOverride",
                         common._MERGED_STATE_KEYS)
        # Top-level sanitize keeps a valid dict, drops a wrong type.
        self.assertEqual(
            common.sanitize_state(
                {"classKindOverride": {"b1": "offline"}})["classKindOverride"],
            {"b1": "offline"})
        self.assertNotIn(
            "classKindOverride",
            common.sanitize_state({"classKindOverride": "live"}))
        # Nested sanitize drops bad values, keeps good ones.
        data = {"classKindOverride": {"b1": "live", "b2": "bogus",
                                      "b3": 5, "b4": "offline"}}
        common.sanitize_nested_state(data)
        self.assertEqual(data["classKindOverride"],
                         {"b1": "live", "b4": "offline"})
        # Old state without the key merges onto the default ({}):
        # no backfill, no crash, the tab still infers from titles.
        merged = common.merge_state({"done": {}, "version": 1})
        self.assertEqual(merged["classKindOverride"], {})
        merged2 = common.merge_state(
            {"classKindOverride": {"b9": "offline"}})
        self.assertEqual(merged2["classKindOverride"],
                         {"b9": "offline"})

    # ---------- Step 1: classKind / classRows / classSessionLabel ----------
    def test_class_kind_source_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        for fn in ("function classKind(b) {", "function classRows() {",
                   "function classSessionLabel(b) {"):
            self.assertIn(fn, src)
        body = self._js_func(src, "classKind")
        # Override wins; missing key = infer.
        self.assertIn("state.classKindOverride", body)
        self.assertIn('if (ov === "live" || ov === "offline") return ov;',
                      body)
        # v1.11.83: a stored "normal" no longer vetoes a title that
        # still carries a class marker — the title rule decides (the
        # old veto blanked the whole tab on a real laptop: 0 rows
        # vs 88 on a fresh boot).
        self.assertNotIn('if (boxStoredType(b) === "normal") return null;',
                         body)
        self.assertIn("v1.11.83", body)
        # Homework-of-class is excluded, live wins over offline,
        # watch is offline, plain-«کلاس» defaults to live.
        self.assertIn("if (hasHw && !hasLive && !hasOff) return null;",
                      body)
        self.assertIn('if (hasLive) return "live";', body)
        self.assertIn('if (hasOff) return "offline";', body)
        self.assertIn('if (hasWatch) return "offline";', body)
        self.assertIn('if (hasCls) return "live";', body)
        # The tab's rows come from allBoxes(), never from raw DATA.
        rows = self._js_func(src, "classRows")
        self.assertIn("allBoxes()", rows)
        self.assertIn("classKind(b) !== null", rows)
        # Session label strips the bookkeeping suffixes.
        lab = self._js_func(src, "classSessionLabel")
        self.assertIn("مفید:", lab)
        self.assertIn("b.topic", lab)
        # No stored status field anywhere: status is inferred, never
        # written to state (the user's hard rule for this tab).
        self.assertNotIn("state.classStatus", src)
        self.assertNotIn("classStatus", common.STATE_KEY_TYPES)
        self.assertNotIn("classProgress", common.STATE_KEY_TYPES)

    # ---------- Step 2: status inference + progress (source pins) ----------
    def test_class_status_source_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        for fn in ("function classStatus(b) {",
                   "function studyStatus(b) {",
                   "function classProgress(b) {"):
            self.assertIn(fn, src)
        # Priority order: done -> running timer -> overdue -> evidence.
        body = self._js_func(src, "classStatus")
        self.assertLess(body.index("isDone(b)"),
                        body.index("activeTimer"))
        self.assertLess(body.index("activeTimer"),
                        body.index("boxStudyDay(b)"))
        self.assertLess(body.index("boxStudyDay(b)"),
                        body.index("hasEvidence(b)"))
        # Overdue uses the Past tab's exact definition (study day <
        # TODAY + not backlogHidden); done is already excluded above.
        self.assertIn("backlogHidden", body)
        self.assertIn('return "overdue";', body)
        self.assertIn('return "partial";', body)
        self.assertIn('return "scheduled";', body)
        # Study status: same evidence, no scheduling dimension.
        sb = self._js_func(src, "studyStatus")
        self.assertIn('return "done";', sb)
        self.assertIn('return "in-progress";', sb)
        self.assertIn('return "not-started";', sb)
        self.assertNotIn("TODAY", sb)
        # Progress is evidence-only: stored real + live timer over
        # duration; null with no evidence; NEVER the 1.11.78
        # effective value (an untouched box would read 100%).
        pb = self._js_func(src, "classProgress")
        self.assertIn("actualMinutes", pb)
        self.assertIn("timerLiveSecondsForBox", pb)
        self.assertIn("timerSessions", pb)
        self.assertIn("return null;", pb)
        self.assertIn("Math.min(100,", pb)
        self.assertNotIn("effRealSeconds", pb)
        self.assertNotIn("effUsefulSeconds", pb)

    # ---------- Step 3: 20 i18n keys (10 surviving from 1.11.80 + 10
    # new clsCal), fa == en. v1.11.88 REMOVED the 36 table/filter/
    # stats keys (clsGuide, clsFilter*, clsRange*, clsCol*, clsAddLink,
    # clsWatchBtn, clsTimerStop, clsStat*, clsEmpty*, clsStudy*) — the
    # table is gone by design, so those keys must stay gone.
    def test_i18n_new_keys_and_parity(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
    # ---------- Step 3: 19 i18n keys (10 surviving from 1.11.80 + 9
    # new clsCal), fa == en. v1.11.88 REMOVED the 36 table/filter/
    # stats keys (clsGuide, clsFilter*, clsRange*, clsCol*, clsAddLink,
    # clsWatchBtn, clsTimerStop, clsStat*, clsEmpty*, clsStudy*) — the
    # table is gone by design, so those keys must stay gone.
    # v1.11.89 REMOVED clsCalMore too (the "+N بیشتر" button + day
    # popover are gone — the cell scrolls instead); sideCollapse /
    # sideExpand are pinned in TestClassCalendarUX_1189.
    def test_i18n_new_keys_and_parity(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1485)
        new_keys = (
            "tabClasses", "clsNote", "clsKindLive", "clsKindOffline",
            "clsStatusDone", "clsStatusInProgress", "clsStatusOverdue",
            "clsStatusPartial", "clsStatusScheduled", "scGoClasses",
            "clsCalProgTitle", "clsCalDoneTitle", "clsCalCount",
            "clsMovedLabel", "clsGhostMoved",
            "clsCalFromBadge", "clsCalToBadge", "clsCalEmptyProg",
            "clsCalEmptyDone")
        self.assertEqual(len(new_keys), 19)
        for k in new_keys:
            self.assertIn(k, fa, k)
            self.assertIn(k, en, k)
        for k in ("clsGuide", "clsFilterKind", "clsFilterStatus",
                  "clsFilterRange", "clsRangeAll", "clsRangeWeek",
                  "clsRangeMonth", "clsRangeCustom", "clsRangeFrom",
                  "clsRangeTo", "clsFilterSearchPh", "clsColSubject",
                  "clsColSession", "clsColKind", "clsColDate",
                  "clsColTime", "clsColDuration", "clsColStatus",
                  "clsColJoin", "clsColStudy", "clsColProgress",
                  "clsColNote", "clsAddLink", "clsWatchBtn",
                  "clsTimerStop", "clsStatTotal", "clsStatLive",
                  "clsStatOffline", "clsStatDone", "clsStatRemaining",
                  "clsStatOverdue", "clsEmptyFiltered", "clsEmptyNone",
                  "clsStudyDone", "clsStudyInProgress",
                  "clsStudyNotStarted"):
            self.assertNotIn(k, fa, k)
            self.assertNotIn(k, en, k)
        self.assertEqual(self._i18n_val("fa", "tabClasses"),
                         "وضعیت کلاسی")
        self.assertEqual(self._i18n_val("en", "tabClasses"),
                         "Class Status")
        self.assertEqual(self._i18n_val("fa", "clsStatusPartial"),
                         "ناقص")
        self.assertEqual(self._i18n_val("en", "clsStatusPartial"),
                         "Incomplete")
        self.assertEqual(self._i18n_val("fa", "clsCalProgTitle"),
                         "برنامه کلاس‌ها")
        self.assertEqual(self._i18n_val("en", "clsCalDoneTitle"),
                         "Classes done")
        self.assertEqual(self._i18n_val("fa", "clsMovedLabel"),
                         "انتقال از {from} → {to}")
        self.assertEqual(self._i18n_val("en", "clsMovedLabel"),
                         "Moved from {from} to {to}")
        self.assertEqual(self._i18n_val("fa", "scGoClasses"),
                         "رفتن به «وضعیت کلاسی»")
        self.assertEqual(self._i18n_val("en", "scGoClasses"),
                         "Go to Class Status")
        # G-prefix hint now lists C (after P).
        self.assertIn("/ P / C /",
                      self._i18n_val("fa", "scGoHint"))
        self.assertIn("/ P / C /",
                      self._i18n_val("en", "scGoHint"))

    # ---------- Steps 3-4: tab wiring ----------
    def test_tab_wiring_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        css = self._read(os.path.join("public", "styles.css"))
        # TABS: "classes" right after "program" (sidebar order).
        m = re.search(r"const TABS = \[(.*?)\];", src)
        self.assertIsNotNone(m)
        tabs = [x.strip().strip('"') for x in m.group(1).split(",")]
        self.assertEqual(tabs.index("classes"),
                         tabs.index("program") + 1)
        self.assertIn("classes", tabs)
        # Sidebar button after the program button, same group.
        self.assertLess(html.index('data-tab="program"'),
                        html.index('data-tab="classes"'))
        self.assertLess(html.index('data-tab="classes"'),
                        html.index('data-tab="remaining"'))
        self.assertIn('data-i18n="tabClasses"', html)
        # Section + its containers: two calendars (the day popover
        # is gone since v1.11.89 — the cell scrolls instead).
        # The table, filter bar and stats cards are gone (v1.11.88).
        self.assertIn('<section id="tab-classes" hidden>', html)
        for cid in ("clsCalTop", "clsCalBottom"):
            self.assertIn('id="%s"' % cid, html)
        self.assertNotIn('id="clsDayPop"', html)
        for cid in ("clsStats", "clsFilterBar", "clsTableWrap"):
            self.assertNotIn('id="%s"' % cid, html)
        # No page-primary in this tab (documented exception, like the
        # Dashboard) — the section carries no primary button.
        sec = html[html.index('<section id="tab-classes"'):
                   html.index('</section>', html.index(
                       '<section id="tab-classes"'))]
        self.assertNotIn("page-primary", sec)
        # Routing: #/classes is a known tab; breadcrumb label key.
        self.assertIn('classes: "tabClasses"', src)
        self.assertIn('if (currentTab === "classes") renderClasses();',
                      src)
        # G-prefix: c is free and now jumps to the tab.
        self.assertIn('c: { tab: "classes" }', src)
        self.assertIn('["G then C", t("scGoClasses")]', src)
        # Calendar renderers exist; the shared month is one state
        # (clsCalViewMonth) changed by both headers together.
        for fn in ("renderClasses", "renderClsCalendar",
                   "clsCalendarData", "clsMonthCells", "clsEventCardHtml",
                   "clsDayCellHtml", "layoutClsArrows",
                   "clsSeedDate", "clsDoneDay", "clsMoveInfo",
                   "clsCalViewMonth", "clsCalShiftMonth", "clsCalGoToday",
                   "clsCalIsCurrentMonth", "clsShortJalali",
                   "clsStatusText"):
            self.assertIn("function %s(" % fn, src)
        # The day popover is gone since v1.11.89 (in-cell scroll).
        for fn in ("openClsDayPop", "closeClsDayPop",
                   "wireClsDayPopOnce"):
            self.assertNotIn("function %s(" % fn, src)
        # renderClasses renders both calendars from the shared month
        # and (re)lays out the arrows; no table anywhere.
        rc = self._js_func(src, "renderClasses")
        self.assertIn("renderClsCalendar", rc)
        self.assertIn("clsCalViewMonth()", rc)
        self.assertIn("layoutClsArrows", rc)
        self.assertIn("requestAnimationFrame", rc)
        # The calendar data carries the move list (seed day -> done
        # day) for the arrow layer.
        cd = self._js_func(src, "clsCalendarData")
        self.assertIn("clsMoveInfo", cd)
        self.assertIn("arrows", cd)
        # The calendar header has both titles, nav and a today button.
        cal = self._js_func(src, "renderClsCalendar")
        self.assertIn('t(kind === "prog" ? "clsCalProgTitle" : "clsCalDoneTitle")', cal)
        self.assertIn("data-cls-nav", cal)
        self.assertIn("clsCalGoToday", cal)
        # Seed date: the server exposes it; the client reads it (or
        # falls back to the seed lookup only on the data.json path).
        sd = self._js_func(src, "clsSeedDate")
        self.assertIn("seed_date", sd)
        self.assertIn("DATA_FROM_SERVER", sd)
        mi = self._js_func(src, "clsMoveInfo")
        self.assertIn("clsDoneDay", mi)
        self.assertIn("clsSeedDate", mi)
        self.assertIn("moved", mi)
        srv = self._read("server.py")
        self.assertIn('"seed_date": pb.get("date")', srv)
        self.assertIn('"seed_date": None', srv)
        # Click a class (cell card or popover row) -> existing modal.
        self.assertIn("openEditBox(b)", src)
        # CSS: the calendar system; fixed cell height token; the old
        # table selectors are gone. (.cls-day-pop is gone since
        # v1.11.89 — the cell scrolls instead.)
        for sel in (".cls-cal-grid", ".cls-day", ".cls-ev",
                    ".cls-arrows", "--cls-day-h"):
            self.assertIn(sel, css)
        for sel in (".cls-table-wrap", ".cls-table thead th",
                    ".cls-st-done", ".cls-st-overdue", ".cls-st-partial",
                    ".cls-st-in-progress", ".cls-st-scheduled",
                    ".cls-stats", ".cls-guide"):
            self.assertNotIn(sel, css)

    # ---------- v1.11.88: the table is gone by design — guard that
    # no table/filter/stats code survives anywhere (a stale reference
    # would silently render nothing, as the empty tab did in 1.11.85).
    # The header comment in app.js still names renderClassesTable
    # once (historical note), so the function declarations are pinned
    # by their "function X(" form.
    def test_table_removed_guard(self):
        src = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        css = self._read(os.path.join("public", "styles.css"))
        for fn in ("renderClassesTable", "renderClassesFilterBar",
                   "renderClassesStats", "clsRangeBounds", "clsRangeRows",
                   "clsFilteredRows", "clsStatusPill", "clsStudyPill",
                   "clsStatusKey", "clsSortTh", "clsFilter", "clsSort"):
            self.assertNotIn("function %s(" % fn, src)
        for name in ("clsFilter", "clsSort", "clsRangeBounds",
                     "clsRangeRows", "clsFilteredRows", "clsStatusPill",
                     "clsStudyPill", "clsStatusKey", "CLS_STATUS_RANK"):
            self.assertNotIn(name, src)
        self.assertNotIn("timerPausedHere", src)
        for cid in ("clsStats", "clsFilterBar", "clsTableWrap"):
            self.assertNotIn('id="%s"' % cid, html)
        for sel in (".cls-table-wrap", ".cls-table", ".cls-stats",
                    ".cls-guide", ".cls-session-cell", ".cls-note-cell"):
            self.assertNotIn(sel, css)


class TestClassCalendar_1188(unittest.TestCase):
    """v1.11.88 — Class tab calendar-first redesign (user spec 1 Dec
    20:44: two monthly calendars sharing one month, upper = current
    programme, lower = actually done, SVG move arrows from the seed
    date to the actual done day; the table, filter row and stats cards
    are removed). Built in one stage per the user's 1 Dec 00:26
    instruction. Live behaviour is proven in verify1188.js; this
    class pins the source contracts.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _js_func(self, src, fname):
        m = re.search(r"function %s\(.*?\) \{(.*?)\n\}\n" % re.escape(fname),
                      src, re.S)
        self.assertIsNotNone(m, fname)
        return m.group(1)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*?)\",?(?:\s*//.*)?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    # ---------- canonical version + i18n pins (relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.88"))
        self.assertGreaterEqual(v["build_date"], "2026-12-01")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # 1511 -> 1485 (36 dead table keys removed, 10 new clsCal keys).
        self.assertGreaterEqual(len(fa), 1485)
        self.assertGreaterEqual(len(en), 1485)
        for marker in ("تقویم کلاسی", "clsCal", "1526/1526",
                       "seed_date"):
            self.assertIn(marker, v["notes"])

    # ---------- seed date: server exposes it, client reads it ----------
    def test_seed_date_in_server_dicts(self):
        srv = self._read("server.py")
        self.assertIn("def _programme_box_dict", srv)
        self.assertIn("def _custom_box_dict", srv)
        self.assertIn('"seed_date": pb.get("date")', srv)
        self.assertIn('"seed_date": None', srv)
        # No new stored field, no migration: seed_date is a derived
        # read-only payload field, never written to state.json.
        self.assertNotIn('"seed_date"', self._read("srv/common.py"))
        self.assertNotIn("seed_date", common.STATE_KEY_TYPES)

    # ---------- move rule: seed != done -> arrow; same day -> none;
    # no evidence -> none; never guess ----------
    def test_move_rule_source_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        mi = self._js_func(src, "clsMoveInfo")
        self.assertIn("clsDoneDay(b)", mi)
        self.assertIn("clsSeedDate(b)", mi)
        self.assertIn("doneDay !== seedDay", mi)
        self.assertIn("moved:", mi)
        # Done-day evidence: tick date first, timer sessions second,
        # null when neither exists (never fabricated).
        dd = self._js_func(src, "clsDoneDay")
        self.assertIn("doneDate(b)", dd)
        self.assertIn("clsSessionDay(b)", dd)
        self.assertIn("return null;", dd)
        # doneDate itself: legacy true has NO date (null), false /
        # absent are null; only a {d: "YYYY-MM-DD"} tick has a date.
        dn = self._js_func(src, "doneDate")
        self.assertIn("state.done", dn)
        self.assertIn('typeof v.d === "string"', dn)
        self.assertIn("return null;", dn)
        # Session day maps through the 03:30 study-day boundary and
        # only counts timer sessions (no other source invents a day).
        sd = self._js_func(src, "clsSessionDay")
        self.assertIn("studyDayOf", sd)
        self.assertIn("timerSessions", sd)
        self.assertIn('"timer"', sd)

    # ---------- shared month: one state, both headers write it ----------
    def test_shared_month_source_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        self.assertIn("let clsCalMonth", src)
        vm = self._js_func(src, "clsCalViewMonth")
        self.assertIn("clsCalMonth = { jy:", vm)
        self.assertIn("return clsCalMonth;", vm)
        sm = self._js_func(src, "clsCalShiftMonth")
        self.assertIn("clsCalMonth", sm)
        self.assertIn("renderClasses()", sm)
        gt = self._js_func(src, "clsCalGoToday")
        self.assertIn("TODAY", gt)
        # renderClasses renders BOTH calendars from the same month,
        # in one pass — never one on the old month.
        rc = self._js_func(src, "renderClasses")
        self.assertEqual(rc.count("renderClsCalendar"), 2)
        self.assertIn('renderClsCalendar(top, "prog", CLS_CAL_DATA)', rc)
        self.assertIn('renderClsCalendar(bottom, "done", CLS_CAL_DATA)', rc)

    # ---------- arrows: real SVG overlay, data attributes, badges ----------
    def test_arrow_rendering_source_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        la = self._js_func(src, "layoutClsArrows")
        self.assertIn("createElementNS", la)
        self.assertIn("cls-arrow", la)
        self.assertIn("data-from", la)
        self.assertIn("data-to", la)
        self.assertIn("marker-end", la)
        self.assertIn("clsMovedLabel", la)
        # The calendar data carries ghosts (origin day) + the arrow
        # list; the event card renders the ghost + cross-month badges.
        cd = self._js_func(src, "clsCalendarData")
        self.assertIn("ghostsByDay", cd)
        self.assertIn("arrows", cd)
        rc = self._js_func(src, "renderClsCalendar")
        self.assertIn("_clsGhost", rc)
        ec = self._js_func(src, "clsEventCardHtml")
        self.assertIn("cls-ev-ghost", ec)
        self.assertIn("clsGhostMoved", ec)
        self.assertIn("cls-ev-done", ec)
        dc = self._js_func(src, "clsDayCellHtml")
        self.assertIn("clsCalFromBadge", dc)
        self.assertIn("clsCalToBadge", dc)
        # The arrow layer re-lays out on window resize (only while
        # the tab is visible) and on every month change.
        self.assertIn('addEventListener("resize"', src)
        self.assertIn("layoutClsArrows", src)

    # ---------- layout: fixed cells, 7 equal columns, in-cell scroll ----------
    def test_layout_source_markers(self):
        src = self._read(os.path.join("public", "app.js"))
        css = self._read(os.path.join("public", "styles.css"))
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn("--cls-day-h: 160px", css)
        self.assertIn("height: var(--cls-day-h)", css)
        self.assertIn("grid-template-columns: repeat(7, 1fr)", css)
        # v1.11.89: the "+N بیشتر" button + day popover are GONE — the
        # cell scrolls instead (positive scroll contracts live in
        # TestClassCalendarUX_1189). Nothing of the popover may
        # survive in code, markup or CSS.
        for dead in ("CLS_CAL_MAX_PER_CELL", "clsCalMore",
                     "openClsDayPop", "closeClsDayPop",
                     "wireClsDayPopOnce", "clsDayPop", "cls-more-btn",
                     "data-cls-more"):
            self.assertNotIn(dead, src)
        self.assertNotIn("clsDayPop", html)
        self.assertNotIn(".cls-more-btn", css)
        self.assertNotIn(".cls-day-pop", css)
        self.assertNotIn("clsCalMore", self._read(os.path.join(
            "public", "i18n.js")))
        # No new stored field, no stored status, tab count now 12
        # (v1.11.90 adds the Reminders tab);
        # switchTab still iterates the canonical TABS list (1.11.86).
        self.assertNotIn("state.classStatus", src)
        m = re.search(r"const TABS = \[(.*?)\];", src)
        self.assertIsNotNone(m)
        tabs = [x.strip().strip('"') for x in m.group(1).split(",")]
        self.assertEqual(len(tabs), 12)
        self.assertIn("TABS.forEach", src)


class TestClassCalendarUX_1189(unittest.TestCase):
    """v1.11.89 — Class tab UI/UX patch (user spec 1 Dec 22:11, five
    items, UI/UX ONLY: in-cell scroll replacing the "+N بیشتر"
    button + day popover; move arrows with a dedicated high-contrast
    token; collapsible sidebar; compact class-tab header; no data
    model, state.json, boxIsClass, state.done, timer sessions,
    classKindOverride or move-detection change). Built in one stage
    per the user's 1 Dec 00:26 instruction. Live behaviour is proven
    in verify1189.js; this class pins the source contracts.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _js_func(self, src, fname):
        m = re.search(r"function %s\(.*?\) \{(.*?)\n\}\n" % re.escape(fname),
                      src, re.S)
        self.assertIsNotNone(m, fname)
        return m.group(1)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*?)\",?(?:\s*//.*)?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    @staticmethod
    def _lum(hexs):
        h = hexs.lstrip("#")
        c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        f = lambda v: v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        r, g, b = (f(v) for v in c)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    @classmethod
    def _ratio(cls, a, b):
        la, lb = cls._lum(a), cls._lum(b)
        lo, hi = min(la, lb), max(la, lb)
        return (hi + 0.05) / (lo + 0.05)

    # ---------- canonical version + i18n pins (relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.89"))
        self.assertGreaterEqual(v["build_date"], "2026-12-01")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # 1486 + 23 new rem keys (tabReminders + 22 rem*) = 1509.
        self.assertGreaterEqual(len(fa), 1509)
        self.assertGreaterEqual(len(en), 1509)
        for marker in ("تقویم کلاسی", "clsCal", "1526/1526",
                       "cls-arrow", "side-collapsed"):
            self.assertIn(marker, v["notes"])

    # ---------- i18n: sidebar keys in, "+N بیشتر" key out ----------
    def test_i18n_sidebar_keys(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        for k in ("sideCollapse", "sideExpand"):
            self.assertIn(k, fa, k)
            self.assertIn(k, en, k)
        self.assertEqual(self._i18n_val("fa", "sideCollapse"),
                         "جمع کردن منو")
        self.assertEqual(self._i18n_val("en", "sideCollapse"),
                         "Collapse menu")
        self.assertEqual(self._i18n_val("fa", "sideExpand"),
                         "باز کردن منو")
        self.assertEqual(self._i18n_val("en", "sideExpand"),
                         "Expand menu")
        # The "+N بیشتر" key died with its button (1.11.89).
        self.assertNotIn("clsCalMore", fa)
        self.assertNotIn("clsCalMore", en)

    # ---------- item 1: in-cell scroll, fixed cell, no popover ----------
    def test_cell_scroll_contract(self):
        src = self._read(os.path.join("public", "app.js"))
        css = self._read(os.path.join("public", "styles.css"))
        # The cell keeps its fixed 160px height; the header row is
        # outside the scroll container (day number first, events
        # after — the header never scrolls away).
        self.assertIn("--cls-day-h: 160px", css)
        self.assertIn("height: var(--cls-day-h)", css)
        cell = self._js_func(src, "clsDayCellHtml")
        self.assertLess(cell.index("cls-day-num"),
                        cell.index("cls-day-events"))
        # ALL events render (no slice, no cap constant) — the scroll
        # container, not a button, handles a busy day.
        self.assertIn("events.forEach", cell)
        self.assertNotIn("slice(0", cell)
        self.assertNotIn("CLS_CAL_MAX_PER_CELL", src)
        # The events list is an independent vertical scroll container.
        self.assertIn("overflow-y: auto;", css)
        self.assertIn("overscroll-behavior: contain;", css)
        self.assertIn("scrollbar-width: thin;", css)
        self.assertIn(".cls-day-events::-webkit-scrollbar", css)
        # The "+N بیشتر" button + day popover are gone everywhere.
        for dead in ("cls-more-btn", "data-cls-more", "clsDayPop",
                     "openClsDayPop", "closeClsDayPop",
                     "wireClsDayPopOnce"):
            self.assertNotIn(dead, src)
            self.assertNotIn(dead, css)

    # ---------- item 2: dedicated arrow token, measured contrast ----------
    def test_arrow_token_and_contrast(self):
        css = self._read(os.path.join("public", "styles.css"))
        # One dedicated token per theme; violet is used nowhere else
        # in the palette, so an arrow can never read as a border, a
        # card or the Iris accent.
        self.assertIn("--cls-arrow: #a78bfa;", css)
        self.assertIn("--cls-arrow: #6d28d9;", css)
        # Recomputed WCAG 2.1 ratios (same helper as the Batch 7
        # test): all comfortably above AA 4.5:1, on the cell surface
        # AND on the page, in both themes.
        self.assertAlmostEqual(self._ratio("#a78bfa", "#201e2d"),
                               6.01, delta=0.05)
        self.assertAlmostEqual(self._ratio("#a78bfa", "#141120"),
                               6.82, delta=0.05)
        self.assertAlmostEqual(self._ratio("#6d28d9", "#ffffff"),
                               7.10, delta=0.05)
        self.assertAlmostEqual(self._ratio("#6d28d9", "#fdf8ff"),
                               6.78, delta=0.05)
        for r in (self._ratio("#a78bfa", "#201e2d"),
                  self._ratio("#a78bfa", "#262338"),
                  self._ratio("#6d28d9", "#ffffff")):
            self.assertGreaterEqual(r, 4.5)
        # The arrow token is NOT the accent in either theme.
        self.assertNotIn("--cls-arrow: #5b48b8;", css)
        self.assertNotIn("--cls-arrow: #432d9f;", css)

    # ---------- item 2: stroke, origin dot, fixed arrowhead, layer ----------
    def test_arrow_rendering_contract(self):
        src = self._read(os.path.join("public", "app.js"))
        css = self._read(os.path.join("public", "styles.css"))
        # 3px stroke, round cap, paths take pointer-events: stroke
        # (hover shows the <title> label); the SVG layer sits ABOVE
        # the cards — it is positioned and painted after the grids in
        # the DOM, so it needs no z-index at all (U12 pins the
        # literal z-index scale to exactly ["2"], the day-tick's
        # local 2, so no literal may be added here) — and never
        # clips (overflow visible).
        self.assertIn("stroke-width: 3;", css)
        self.assertIn("stroke-linecap: round;", css)
        self.assertIn("pointer-events: stroke;", css)
        self.assertIn("overflow: visible;", css)
        ar = css[css.index(".cls-arrows {"):css.index("}", css.index(".cls-arrows {"))]
        self.assertIn("position: absolute;", ar)
        self.assertNotIn("z-index", ar)
        # Fixed-size arrowhead (userSpaceOnUse — it cannot scale with
        # the stroke or be clipped by it).
        self.assertIn('markerUnits="userSpaceOnUse"', src)
        self.assertIn('markerWidth="12"', src)
        self.assertIn('markerHeight="10"', src)
        # Origin dot: a real circle at the path start. The re-layout
        # removes the old dots together with the old paths, or they
        # would accumulate on every resize/month change/toggle.
        la = self._js_func(src, "layoutClsArrows")
        self.assertIn("createElementNS", la)
        self.assertIn("cls-arrow-dot", la)
        self.assertIn('"circle"', la)
        self.assertIn('svg.querySelectorAll("path.cls-arrow, circle.cls-arrow-dot").forEach(p => p.remove());',
                      la)
        # Moved tag + cross-month badges share the arrow colour.
        self.assertIn("color: var(--cls-arrow);", css)
        self.assertIn("border-inline-start-color: var(--cls-arrow);",
                      css)
        # The move-detection logic itself is untouched (1.11.88 rule).
        mi = self._js_func(src, "clsMoveInfo")
        self.assertIn("clsDoneDay(b)", mi)
        self.assertIn("clsSeedDate(b)", mi)
        self.assertIn("doneDay !== seedDay", mi)

    # ---------- item 3: collapsible sidebar ----------
    def test_sidebar_collapse_contract(self):
        src = self._read(os.path.join("public", "app.js"))
        css = self._read(os.path.join("public", "styles.css"))
        html = self._read(os.path.join("public", "index.html"))
        # Toggle button in the brand row (desktop only).
        self.assertIn('id="sideCollapseBtn"', html)
        self.assertIn("side-collapse-btn", html)
        self.assertIn(".side-collapse-btn {", css)
        # Collapsed = 56px icon strip; the shell margin follows, so
        # the content really takes the freed width. Scoped to desktop
        # (the mobile drawer owns the sidebar below 901px).
        self.assertIn("body.side-collapsed .sidebar { width: 56px; }",
                      css)
        self.assertIn("body.side-collapsed .shell { margin-inline-start: 56px; }",
                      css)
        self.assertIn("@media (min-width: 901px)", css)
        self.assertIn("@media (max-width: 900px) { .side-collapse-btn { display: none; }",
                      css)
        # Labels, badges and footer hide in the strip.
        self.assertIn("body.side-collapsed .nav-item span { display: none; }",
                      css)
        # The class tab is uncapped, so the freed width reaches the
        # calendars (switchTab carries the active tab on the body).
        self.assertIn("body.tab-classes main { max-width: none; }", css)
        self.assertIn('document.body.classList.toggle("tab-classes", name === "classes");',
                      src)
        # Persistence mirrors the M02 dashboard pattern (localStorage,
        # per-device display pref — never state.json).
        self.assertIn('SIDE_COLLAPSED_KEY = "konkur-side-collapsed"',
                      src)
        self.assertIn("localStorage.getItem(SIDE_COLLAPSED_KEY)", src)
        self.assertIn("localStorage.setItem(SIDE_COLLAPSED_KEY", src)
        self.assertIn("function applySidebarCollapsed()", src)
        self.assertIn("function toggleSidebarCollapsed()", src)
        self.assertIn("function wireSidebarCollapse()", src)
        self.assertIn("wireSidebarCollapse();", src)
        # Toggling re-lays-out the arrows (the resize listener cannot
        # fire — the window size does not change).
        tg = self._js_func(src, "toggleSidebarCollapsed")
        self.assertIn("layoutClsArrows", tg)
        self.assertIn("requestAnimationFrame", tg)
        # The preference is display-only: it never enters the state
        # schema or the server payload.
        common = self._read("srv/common.py")
        self.assertNotIn("side-collapsed", common)
        self.assertNotIn("konkur-side-collapsed", common)

    # ---------- item 4: compact class-tab header ----------
    def test_compact_class_header(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".cls-cals { display: flex; flex-direction: column; gap: var(--s4);",
                      css)
        self.assertIn(".cls-cal { border: 1px solid var(--border); border-radius: var(--r-md); background: var(--surface); padding: var(--s2); }",
                      css)
        self.assertIn(".cls-cal-title { font-size: var(--fs-h2); margin: 0 0 var(--s1); }",
                      css)
        self.assertIn(".cls-cal-head { display: flex; align-items: center; gap: var(--s2); margin-bottom: var(--s1); }",
                      css)
        self.assertIn("#tab-classes .page-head { margin-bottom: var(--s2); }",
                      css)
        # Cells keep their fixed height; nothing removed returns.
        self.assertIn("--cls-day-h: 160px", css)
        self.assertNotIn("clsTableWrap", css)
        self.assertNotIn("clsFilterBar", css)


class TestUIAuditBatch2_1181(unittest.TestCase):
    """v1.11.81 — Audit UI Batch 2 «صداقت آنالیتیکس» (11 items: H04,
    M08, M09, M10, M17, L19, L20, L21, L22, L23, L24; audit
    ~/workspace/your_files/studyflow-audit-ui-2026-11-30/report.md).
    Built in one stage per the user's 1 Dec 00:26 instruction.
    Live behaviour is proven in verify1181.js; this class pins the
    source contracts.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _js_func(self, src, fname):
        m = re.search(r"function %s\(.*?\) \{(.*?)\n\}\n" % re.escape(fname),
                      src, re.S)
        self.assertIsNotNone(m, fname)
        return m.group(1)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*?)\",?(?:\s*//.*)?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.81"))
        self.assertGreaterEqual(v["build_date"], "2026-12-01")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # 3 new keys (spNoTimer, anKpiRealSub, anHeatLegend) at 1.11.81
        # — the floor is now 1485 (1.11.88 count drop, see above).
        self.assertGreaterEqual(len(fa), 1485)
        self.assertGreaterEqual(len(en), 1485)
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    def test_i18n_new_keys_and_parity(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1485)
        for k in ("spNoTimer", "anKpiRealSub", "anHeatLegend"):
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertEqual(self._i18n_val("fa", "spNoTimer"),
                         "هنوز تست با تایمر ثبت نشده")
        self.assertEqual(self._i18n_val("en", "spNoTimer"),
                         "No timed tests recorded yet")
        self.assertEqual(self._i18n_val("fa", "anKpiRealSub"),
                         "{d} از {p} باکس")
        self.assertEqual(self._i18n_val("en", "anKpiRealSub"),
                         "{d} of {p} boxes")
        self.assertEqual(self._i18n_val("fa", "anHeatLegend"),
                         "راهنمای شدت")
        self.assertEqual(self._i18n_val("en", "anHeatLegend"),
                         "Intensity guide")

    # ---------- H04: both cards respect the shared filters ----------
    def test_h04_cards_wired_to_shared_filters(self):
        app = self._read(os.path.join("public", "app.js"))
        an = self._read(os.path.join("public", "analytics.js"))
        # Week card: filtered twin + optional ids param; no-arg path
        # (null) keeps the old numbers byte-identical.
        self.assertIn("function dayActualUseful(iso, ids) {", app)
        self.assertIn("if (ids && !ids.has(s.boxId)) return;", app)
        self.assertIn("if (ids && !ids.has(b.id)) return;", app)
        self.assertIn("function realSecsInWeekFiltered(satIso, ids)", app)
        self.assertIn("function renderWeekVsCard(sharedIds)", app)
        self.assertIn("realSecsInWeekFiltered(thisSat, sharedIds)", app)
        self.assertIn("realSecsInWeekFiltered(lastSat, sharedIds)", app)
        # Bests: filtered list in, chapter gated by book/chapter/
        # subject (bookForSubject) / exam (anExamTopicIds).
        self.assertIn("function personalBests(sharedList)", app)
        self.assertIn("function renderPersonalBests(sharedList)", app)
        self.assertIn("const list = sharedList || allBoxes();", app)
        self.assertIn("bookForSubject(AN.subject)", app)
        self.assertIn("anExamTopicIds(ex)", app)
        # Call sites pass the shared-filtered set (null = no filter).
        self.assertIn("renderWeekVsCard(sharedActive ? new Set(sharedList.map(b => b.id)) : null);", an)
        self.assertIn("renderPersonalBests(sharedActive ? sharedList : null);", an)
        self.assertIn("const sharedList = anApplySharedFilters(allBoxes());", an)
        # The old unfiltered calls are gone.
        self.assertNotIn("renderWeekVsCard();", app + an)
        self.assertNotIn("renderPersonalBests();", app + an)
        self.assertNotIn("personalBests();", app)

    # ---------- M08: CSV exports empty for no-evidence boxes ----------
    def test_m08_csv_no_evidence_empty(self):
        an = self._read(os.path.join("public", "analytics.js"))
        csv = self._js_func(an, "anCsvText")
        self.assertIn("anHasEvidence(b)", csv)
        self.assertIn('const actualOut = ev ? Math.round(anActualMinutes(b) * 10) / 10 : "";', csv)
        self.assertIn('const usefulOut = ev ? (u == null ? "" : Math.round(u * 10) / 10) : "";', csv)
        # A done box is evidence, so it still exports its duration:
        # the gate is anHasEvidence, not the done flag alone.
        self.assertIn("actualOut, usefulOut", csv)

    # ---------- M09: one "—" rule for unrecorded real time ----------
    def test_m09_uniform_dash(self):
        an = self._read(os.path.join("public", "analytics.js"))
        guarded = 'agg.actualMinutes > 0 ? fmtDuration(agg.actualMinutes) : "—"'
        # Top KPI, Pvu summary, week stats grid, subject-compare card,
        # weekly-report row — the three audit sites + two more found
        # in the whole-project check.
        self.assertEqual(an.count(guarded), 5)
        # The only remaining bare fmtDuration(agg.actualMinutes) is
        # the efficiency insight, gated on >= 60 recorded minutes.
        self.assertEqual(an.count("fmtDuration(agg.actualMinutes)"), 6)
        ins = an[an.index("function anRenderQuality"):]
        ins = ins[:ins.index("\nfunction ", 1)]
        self.assertEqual(ins.count("fmtDuration(agg.actualMinutes)"), 1)
        self.assertIn("agg.actualMinutes >= 60", ins)

    # ---------- M10: month and week clear each other ----------
    def test_m10_month_week_mutually_exclusive(self):
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn('if (key === "month" && AN.month !== "all") AN.week = "all";', an)
        self.assertIn('if (key === "week" && AN.week !== "all") AN.month = "all";', an)

    # ---------- M17: Persian-digit times in archive + heat-day rows --
    def test_m17_fmt_time_fa(self):
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertEqual(an.count("esc(fmtTimeFa(b.start))"), 2)

    # ---------- L19: result save stores "analyzed" unconditionally ---
    def test_l19_analyzed_unconditional(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertEqual(app.count('ex.status = "analyzed";'), 2)
        self.assertNotIn('if (examStatusOf(ex) === "upcoming") ex.status = "analyzed";', app)

    # ---------- L20: no 0% best day, no all-zero top-3 line ----------
    def test_l20_zero_week_honest(self):
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn("const bestShown = (best && best.done > 0) ? best : null;", an)
        self.assertIn("bestShown ? gregToJalali(bestShown.date).text", an)
        self.assertIn("if (topSubj.length && bySubj[topSubj[0]].actual > 0)", an)

    # ---------- L21: speed empty text names the real cause ------------
    def test_l21_speed_empty_text(self):
        an = self._read(os.path.join("public", "analytics.js"))
        spd = self._js_func(an, "anSpeedCardHtml")
        self.assertIn('t("spNoTimer")', spd)
        self.assertNotIn("tmUsefulNotRecorded", spd)

    # ---------- L22: numeric heatmap legend ---------------------------
    def test_l22_heatmap_legend(self):
        an = self._read(os.path.join("public", "analytics.js"))
        html = self._read(os.path.join("public", "index.html"))
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn('id="anHeatLegend"', html)
        self.assertIn("function anHeatLegendHtml()", an)
        self.assertIn('document.getElementById("anHeatLegend")', an)
        self.assertIn('anHeatLegendHtml()', an)
        # Thresholds of both modes (done: 1/2-3/4-5/6+; minutes:
        # 1-30/31-90/91-180/181+).
        leg = self._js_func(an, "anHeatLegendHtml")
        self.assertIn('FA(6) + "+"', leg)
        self.assertIn('FA(181) + "+"', leg)
        self.assertIn('t("boxesWord")', leg)
        self.assertIn('t("simMin")', leg)
        self.assertIn(".an-heat-legend", css)
        self.assertIn(".an-heat-leg", css)

    # ---------- L23: KPI subtitle is the denominator ------------------
    def test_l23_kpi_subtitle_denominator(self):
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn('t("anKpiRealSub", { d: FA(agg.done), p: FA(agg.planned) })', an)
        self.assertNotIn("FA_PCT(agg.real), anRangeLabel())", an)

    # ---------- L24: all-zero subject table collapses -----------------
    def test_l24_subjects_all_zero_collapses(self):
        an = self._read(os.path.join("public", "analytics.js"))
        self.assertIn("const subjAllZero = subjRows.length > 0 && Object.keys(bySubj).every(s => bySubj[s].done === 0);", an)
        self.assertIn("anCard(t(\"anChSubjects\"), subjAllZero ? emptyStateHtml({ title: t(\"anEmptyTrend\") }) : anHBar(subjRows))", an)
        # The compare TABLE (anRenderSubjCompare, #anSubjCmpCard) is the
        # card the audit calls "a full table of zeros" — it needs the
        # same collapse as the charts bar card (found by verify1181).
        body = self._js_func(an, "anRenderSubjCompare")
        self.assertIn("Object.keys(bySubj).every(s => bySubj[s].done === 0)", body)
        self.assertIn("t(\"anEmptyTrend\")", body)


class TestUIAuditBatch3_1182(unittest.TestCase):
    """v1.11.82 — Audit UI Batch 3 «فرم‌ها و دیالوگ‌ها» (8 items: M14,
    M15, M01, M11, L02, L26, L29, C12; audit
    ~/workspace/your_files/studyflow-audit-ui-2026-11-30/report.md).
    Built in one stage per the user's 1 Dec 00:26 instruction.
    Live behaviour is proven in verify1182.js; this class pins the
    source contracts.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _js_func(self, src, fname):
        m = re.search(r"function %s\(.*?\) \{(.*?)\n\}\n" % re.escape(fname),
                      src, re.S)
        self.assertIsNotNone(m, fname)
        return m.group(1)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*?)\",?(?:\s*//.*)?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.82"))
        self.assertGreaterEqual(v["build_date"], "2026-12-01")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # 3 new keys (cfTitle, cfConfirm, edEmptyField) minus the dead
        # gmModelSave — the floor is now 1485 (was 1489 at 1.11.82;
        # 1.11.88 count drop, see above).
        self.assertGreaterEqual(len(fa), 1485)
        self.assertGreaterEqual(len(en), 1485)
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    def test_i18n_new_keys_and_parity(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1485)
        for k in ("cfTitle", "cfConfirm", "edEmptyField"):
            self.assertIn(k, fa)
            self.assertIn(k, en)
        # L29: the dead button's key is gone from both languages.
        self.assertNotIn("gmModelSave", fa)
        self.assertNotIn("gmModelSave", en)
        self.assertEqual(self._i18n_val("fa", "cfTitle"), "تأیید")
        self.assertEqual(self._i18n_val("en", "cfTitle"), "Confirm")
        self.assertEqual(self._i18n_val("fa", "cfConfirm"), "تأیید می‌کنم")
        self.assertEqual(self._i18n_val("en", "cfConfirm"), "Confirm")
        self.assertEqual(self._i18n_val("fa", "edEmptyField"),
                         "«{f}» نمی‌تواند خالی باشد")
        self.assertEqual(self._i18n_val("en", "edEmptyField"),
                         "“{f}” cannot be empty")

    # ---------- M14: Enter saves modal forms ----------
    def test_m14_enter_saves(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function wireEnterToSave(container, save) {", app)
        self.assertIn('if (e.key !== "Enter" || e.repeat) return;', app)
        self.assertIn('if (!el || el.tagName !== "INPUT") return;', app)
        self.assertIn('wireEnterToSave(document.getElementById("editModal"), () => document.getElementById("efSave").click());', app)
        self.assertIn('wireEnterToSave(document.querySelector(".assign-form"), () => document.getElementById("asgAddBtn").click());', app)
        self.assertIn('wireEnterToSave(document.getElementById("examModal"), () => document.getElementById("xfSave").click());', app)
        # The palette + global-search Enter behaviour is untouched.
        self.assertIn("closeCmdk(); globalSearchJump(r);", app)
        self.assertIn("GS_PANEL._results", app)

    # ---------- M15: empty field refuses with an inline error ----------
    def test_m15_empty_field_inline_error(self):
        app = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn('const emptyField = !title ? "efTitle" : !subject ? "efSubject"', app)
        self.assertIn("if (emptyField) { showEditFieldError(emptyField); return; }", app)
        self.assertIn("function showEditFieldError(fieldId) {", app)
        self.assertIn("function clearEditFieldError() {", app)
        self.assertIn('errEl.textContent = t("edEmptyField", { f: t(EDIT_FIELD_LABELS[fieldId] || "fTitle") });', app)
        # The silent fallbacks are gone from the save path.
        self.assertNotIn('document.getElementById("efTitle").value.trim() || b.title', app)
        self.assertNotIn('document.getElementById("efSubject").value.trim() || b.subject', app)
        self.assertNotIn('dateRaw === "" ? b.date : parseJalaliInput(dateRaw)', app)
        self.assertNotIn('startRaw === "" ? b.start : parseTime24(startRaw)', app)
        self.assertNotIn('endRaw === "" ? b.end : parseTime24(endRaw)', app)
        self.assertIn('<div id="efError" class="ef-error" role="alert" hidden></div>', html)
        self.assertIn(".ef-error {", css)
        self.assertIn("input.input-err, input.input-err:focus {", css)

    # ---------- M01: useful>real is a toast, not a blocking alert ----------
    def test_m01_useful_over_real_toast(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertEqual(app.count('alert(t("tmUsefulOverReal"))'), 0)
        self.assertEqual(app.count('showToast(t("tmUsefulOverReal"), { ms: 8000 })'), 2)
        # 30 alerts at 1.11.81 minus the 2 M01 sites minus the L29
        # button's gmModelInvalid alert (the button is gone).
        self.assertEqual(app.count("alert("), 27)

    # ---------- M11: calendar sync button via topbarSync ----------
    def test_m11_cal_sync_button_via_topbar(self):
        app = self._read(os.path.join("public", "app.js"))
        css = self._read(os.path.join("public", "styles.css"))
        sync = self._js_func(app, "topbarSync")
        self.assertIn('const calBtn = document.getElementById("calSyncBtn");', sync)
        self.assertIn('const calSt = document.getElementById("calStatus");', sync)
        self.assertIn('if (calBtn) { calBtn.disabled = true; calBtn.classList.add("syncing"); calBtn.textContent = t("calSyncing"); }', sync)
        self.assertIn('if (calSt) calSt.textContent = t("calSyncing");', sync)
        # The result is re-applied AFTER the trailing renders.
        self.assertIn('if (calSt) calSt.textContent = pullTxt + " · " + pushTxt;', sync)
        self.assertIn('if (calSt) calSt.textContent = "⚠ " + shortErr(j.error || t("calError"));', sync)
        self.assertIn('if (calSt) calSt.textContent = "⚠ " + reason;', sync)
        self.assertIn('if (calBtn) { calBtn.disabled = false; calBtn.classList.remove("syncing"); calBtn.textContent = t("calSyncNowBtn"); }', sync)
        self.assertIn('syncBtn.addEventListener("click", () => topbarSync());', app)
        # The old second copy of the pull+push is gone.
        self.assertNotIn("let txt = calSummaryText(j.summary);", app)
        self.assertIn(".btn.syncing::before {", css)

    # ---------- L02: empty Add click stores nothing ----------
    def test_l02_empty_add_click_noop(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("const primeEmptyInput = (sel) => {", app)
        self.assertIn('if (!inp || inp.value.trim() === "") { primeEmptyInput(".tm-mins"); return; }', app)
        self.assertIn('if (!inp || inp.value.trim() === "") { primeEmptyInput(".tm-useful-mins"); return; }', app)
        self.assertNotIn("timerAddManual(b.id, inp ? inp.value : 0);", app)
        self.assertNotIn("timerAddUseful(b.id, inp ? inp.value : 0);", app)

    # ---------- L26: in-app confirm modal for destructive actions ----------
    def test_l26_in_app_confirm_modal(self):
        app = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn("function confirmModal(msg, opts) {", app)
        self.assertIn("function cancelConfirmModal() {", app)
        self.assertEqual(app.count("await confirmModal("), 21)
        # The migrated sites keep their wording and cancel path.
        # v1.11.90 adds the 21st site: the Reminders delete.
        for key in ("delBoxConfirm", "stDeleteConfirm", "delAsgConfirm",
                    "exDeleteExamConfirm", "exDeleteResultConfirm",
                    "exBudgetDelConfirm", "confirmReset", "bkRestoreConfirm",
                    "bkB2ClearConfirm", "calClearConfirm",
                    "calOAuthDisconnectConfirm", "gmHistoryClearConfirm",
                    "errNbDeleteConfirm", "reconnectClearTombstonesConfirm",
                    "exSubDelConfirm", "remDeleteConfirm"):
            self.assertIn('confirmModal(t("' + key + '"', app)
        # Only the non-destructive confirms still use native confirm().
        for key in ("edOvernightConfirm", "tmStaleTimerAsk", "swapConfirm",
                    "sugApplyAllConfirm", "simExitConfirm", "simOverwriteConfirm",
                    "navDiscardDraft", "updRollbackConfirm", "updInstallAutoConfirm"):
            self.assertIn('confirm(t("' + key + '"', app)
        self.assertIn('else if (id === "confirmModal") cancelConfirmModal(); // v1.11.82 (L26)', app)
        self.assertIn("if (cancelConfirmModal()) return;", app)
        self.assertIn('<div class="modal-back" id="confirmModal">', html)
        self.assertIn('id="confirmModalMsg"', html)
        self.assertIn('id="confirmModalOk"', html)
        self.assertIn('id="confirmModalCancel"', html)

    # ---------- L29: Gemini save button gone, auto-save stays ----------
    def test_l29_gemini_save_button_gone(self):
        app = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        self.assertNotIn("geminiModelSaveBtn", app)
        self.assertNotIn("geminiModelSaveBtn", html)
        # Auto-save on change is intact.
        self.assertIn('document.getElementById("geminiModelSelect").addEventListener("change", async () => {', app)
        self.assertIn("if (await saveGeminiModel(model)) refreshGeminiModel();", app)

    # ---------- C12: calendar step-1 button is a primary ----------
    def test_c12_calendar_step1_primary(self):
        html = self._read(os.path.join("public", "index.html"))
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('<button class="btn btn-primary page-primary" id="calConnectBtn"', html)
        # The 1.11.66 connection-state toggle still swaps the primary.
        self.assertIn('ccBtn.classList.toggle("btn-primary", !oAuth.connected);', app)
        self.assertIn('csBtn.classList.toggle("btn-primary", !!oAuth.connected);', app)

    # ---------- Older batches intact ----------
    def test_older_batches_intact(self):
        app = self._read(os.path.join("public", "app.js"))
        # 1.11.80 class tab: 88-row view, inferred status, evidence-only
        # progress, override map with no backfill.
        self.assertIn("function classRows() {", app)
        self.assertIn("classKindOverride", app)
        # 1.11.81 Analytics honesty: filtered week-vs / bests.
        self.assertIn("function renderWeekVsCard(sharedIds) {", app)
        self.assertIn("function dayActualUseful(iso, ids) {", app)
        self.assertIn("function personalBests(sharedList) {", app)


class TestUIAuditBatch4_1183(unittest.TestCase):
    """v1.11.83 — Audit UI Batch 4 «جست‌وجو و ناوبری» (7 items: M12,
    M13, M16, L25, L28, C11, L27; audit
    ~/workspace/your_files/studyflow-audit-ui-2026-11-30/report.md).
    Built in one stage per the user's 1 Dec 00:26 instruction.
    Live behaviour is proven in verify1183.js; this class pins the
    source contracts. L27 and L28 are record-only (assessed
    intentional / by design) — no code change, only notes markers.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*?)\",?(?:\s*//.*)?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.83"))
        self.assertGreaterEqual(v["build_date"], "2026-12-01")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # 1 new key (gsMoreResults) at 1.11.83 (floor was 1490) — the
        # floor is now 1485 (1.11.88 count drop, see above);
        # appLocal changed to a {port} template, no key added or
        # removed.
        self.assertGreaterEqual(len(fa), 1485)
        self.assertGreaterEqual(len(en), 1485)
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])
        # The 1.11.83 batch's L27/L28 record-only assessments were
        # recorded in the 1.11.83 notes, archived in the 1.11.83
        # release zip; the current notes name this batch's items.
        # Their behaviour is still pinned by test_l27/test_l28 above.

    def test_i18n_new_key_and_port_template(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1485)
        self.assertIn("gsMoreResults", fa)
        self.assertIn("gsMoreResults", en)
        self.assertEqual(self._i18n_val("fa", "gsMoreResults"),
                         "نمایش {shown} از {total} نتیجه")
        self.assertEqual(self._i18n_val("en", "gsMoreResults"),
                         "Showing {shown} of {total} results")
        # v1.11.95 (Audit UI 1204, gap 16): the sidebar footer is gone
        # (Stitch has none), so the appLocal key is gone too — no
        # footer span, no port line, no key in either language.
        self.assertNotIn("appLocal", fa)
        self.assertNotIn("appLocal", en)

    # ---------- M12: no dropdown over the palette ----------
    def test_m12_no_dropdown_over_palette(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function showGsPanel(results, total) {", app)
        self.assertIn('if (CMDK_OPEN) { hideGsPanel(); return; }', app)
        self.assertIn('panel.setAttribute("role", "listbox");', app)
        # Opening the palette hides any open dropdown.
        self.assertIn("hideGsPanel();\n  CMDK_OPENER = document.activeElement;", app)
        # The dropdown's keys are dead while the palette is open.
        self.assertIn('if (CMDK_OPEN) return;\n    if (e.key === "Escape") { hideGsPanel(); input.blur(); }', app)
        # The palette itself is untouched: focus still opens it, its
        # Enter/↑/↓ handlers still drive CMDK_ITEMS.
        self.assertIn('gs.addEventListener("focus", () => openCmdk(gs.value));', app)
        self.assertIn('else if (e.key === "Enter") { e.preventDefault(); const r = CMDK_ITEMS[CMDK_SEL]; if (r) { closeCmdk(); globalSearchJump(r); } }', app)
        # The z-indexes are unchanged by design (suppression, not a
        # z-index fight) — the dropdown still paints over page content.
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".gs-results {\n  position: fixed; z-index: var(--z-toast);", css)
        self.assertIn(".cmdk-overlay { position: fixed; inset: 0; z-index: var(--z-palette);", css)

    # ---------- M13: bare .edit-btn is a ghost button ----------
    def test_m13_edit_btn_ghost(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".edit-btn {\n  background: none; border: 1px solid var(--border); color: var(--muted);", css)
        self.assertIn(".edit-btn:hover { color: var(--text); border-color: var(--accent-text); }", css)
        # The scoped rules survive (same values, higher specificity).
        self.assertIn(".bt-edit .edit-btn {", css)
        self.assertIn(".part-actions button {", css)
        self.assertIn(".part-actions button:disabled, .jump-btn:disabled, .edit-btn:disabled {", css)

    # ---------- M16: Jalali subtitles in search rows ----------
    def test_m16_jalali_search_subtitles(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('sub: gregToJalali(boxStudyDay(b) || b.date).text + " · " + subjName(b.subject), box: b', app)
        self.assertIn('sub: gregToJalali(boxStudyDay(b) || b.date).text + " · " + subjName(b.subject), asg: a, boxId: b.id', app)
        # No raw ISO date left in a search-row subtitle.
        self.assertNotIn('sub: (boxStudyDay(b) || b.date) + " · " + subjName(b.subject)', app)
        # examDateText is untouched (live jalaliParts computation).
        self.assertIn("function examDateText(ex) {", app)
        self.assertIn("const p = jalaliParts(ex.date);", app)
        # The error-notebook rows already used the same delegate.
        self.assertIn("sub: subjName(e.subject) + \" · \" + gregToJalali(e.d).text, errId: e.id", app)

    # ---------- L25: capped-results footer ----------
    def test_l25_capped_results_footer(self):
        app = self._read(os.path.join("public", "app.js"))
        css = self._read(os.path.join("public", "styles.css"))
        # The grouped search carries the uncapped total.
        self.assertIn("const total = boxes.length + exams.length + topics.length + asgs.length + errnbs.length;", app)
        self.assertIn("asgs: asgs.slice(0, 5), errnbs: errnbs.slice(0, 5), total };", app)
        # The palette footer (count line, not a button).
        self.assertIn("const flat = cmdkFlat();", app)
        self.assertIn('f.className = "cmdk-more";', app)
        self.assertIn('f.textContent = t("gsMoreResults", { shown: FA(items.length), total: FA(total) });', app)
        # The dropdown footer, with the total passed at the call site.
        self.assertIn('showGsPanel(globalSearchResults(q), globalSearchGrouped(q).total);', app)
        self.assertIn('f.className = "gs-more";', app)
        self.assertIn('f.textContent = t("gsMoreResults", { shown: FA(results.length), total: FA(total) });', app)
        # No «show all» button anywhere (no full results page exists).
        self.assertNotIn("cmdkMore", app)
        self.assertNotIn("gsMoreBtn", app)
        self.assertIn(".cmdk-more {", css)
        self.assertIn(".gs-more {", css)

    # ---------- L28: by design, no code change ----------
    def test_l28_by_design_no_loading_theatre(self):
        app = self._read(os.path.join("public", "app.js"))
        # No artificial delay was added to navigation/rendering.
        self.assertNotIn("setTimeout(() => navigate", app)
        # The assessment itself ("synchronous from cached local
        # state") was recorded in the 1.11.83 notes, archived in the
        # 1.11.83 release zip — notes are rewritten wholesale per
        # version, so this test pins the behaviour, not the text.

    # ---------- C11: dead wiring gone, footer port live ----------
    def test_c11_dead_wiring_gone(self):
        app = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        # No reference to the removed Settings buttons remains.
        self.assertNotIn("setThemeDark", app)
        self.assertNotIn("setThemeLight", app)
        self.assertNotIn("setLangFa", app)
        self.assertNotIn("setLangEn", app)
        # The topbar toggle still works through setThemeMode.
        self.assertIn("function setThemeMode(mode) {", app)
        self.assertIn('document.getElementById("themeBtn").addEventListener("click", () => {', app)
        self.assertIn('document.getElementById("langBtn").addEventListener("click", toggleLang);', app)
        # v1.11.95 (Audit UI 1204, gap 16): the sidebar footer is gone
        # (Stitch has none), so the C11 port wiring and the footer
        # span are gone too — no appLocal anywhere.
        self.assertNotIn('t("appLocal"', app)
        self.assertNotIn("localhost:8765", app)
        self.assertNotIn('data-i18n="appLocal"', html)

    # ---------- L27: intentional, no code change ----------
    def test_l27_dashboard_crumb_still_hidden_by_design(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('bar.hidden = tab === "dashboard" || drillDown', app)
        # The "intentional" assessment was recorded in the 1.11.83
        # notes, archived in the 1.11.83 release zip — notes are
        # rewritten wholesale per version, so this test pins the
        # behaviour, not the text.

    # ---------- Older batches intact ----------
    def test_older_batches_intact(self):
        app = self._read(os.path.join("public", "app.js"))
        # 1.11.82 forms/dialogs: Enter-to-save, inline error, toast
        # for useful>real, topbarSync routing, confirm modal.
        self.assertIn("function wireEnterToSave(container, save) {", app)
        self.assertIn("function showEditFieldError(fieldId) {", app)
        self.assertIn('showToast(t("tmUsefulOverReal"), { ms: 8000 })', app)
        self.assertIn("function confirmModal(msg, opts) {", app)
        self.assertIn("const primeEmptyInput = (sel) => {", app)
        # 1.11.81 Analytics honesty: filtered week-vs / bests.
        self.assertIn("function renderWeekVsCard(sharedIds) {", app)
        self.assertIn("function dayActualUseful(iso, ids) {", app)
        # 1.11.80 class tab: 88-row view, inferred status.
        self.assertIn("function classRows() {", app)
        self.assertIn("classKindOverride", app)

    # ---------- Class Status tab empty on the real laptop (v1.11.83,
    # folded into this batch) — the exact cause, traced Load ->
    # Transform -> Filter -> Render and reproduced in jsdom with the
    # real 318-box seed. Live row counts are proven in verify1183.js;
    # this pins the source contracts. ----------
    def test_class_tab_empty_tab_fix(self):
        app = self._read(os.path.join("public", "app.js"))
        # (a) Transform: the stored-"normal" veto is gone — a title
        # that still says «کلاس» is a class even with a stale
        # "normal" overlay (probe C: 0 rows before, 88 after).
        self.assertNotIn('if (boxStoredType(b) === "normal") return null;', app)
        self.assertIn('if ((b.title || "").indexOf("کلاس") >= 0) return true;', app)
        # The marker rules that decide the kind are untouched.
        self.assertIn('if (hasLive) return "live";', app)
        self.assertIn('if (hasOff) return "offline";', app)
        self.assertIn('if (hasCls) return "live";', app)
        self.assertIn('if (boxStoredType(b) === "class") return "live";', app)
        # (b) Month bounds: v1.11.88 replaces the range filter with
        # the calendars, whose first/last day comes from the Jalali
        # helpers — no clsRangeBounds, no state.programme_start/end
        # fallback to get wrong (probe F's failure mode is gone with
        # the filter itself).
        self.assertNotIn("clsRangeBounds", app)
        self.assertNotIn("return { from: state.programme_start, to: state.programme_end };", app)
        self.assertIn("gregorianFromJalali(jy, jm, 1)", app)
        self.assertIn("jalaliMonthLength(jy, jm)", app)
        # (c) Never blank: the calendars always render both months —
        # an empty month shows its empty text, never a blank tab (the
        # old console warning lived in the deleted table).
        self.assertNotIn("classifier/state mismatch, see classKind/boxStoredType", app)
        self.assertIn('t(kind === "prog" ? "clsCalEmptyProg" : "clsCalEmptyDone")', app)
        self.assertIn('renderClsCalendar(top, "prog", CLS_CAL_DATA)', app)
        self.assertIn('renderClsCalendar(bottom, "done", CLS_CAL_DATA)', app)
        # The fix is still named in the current notes (the 1.11.83
        # "Class Status tab empty" narrative now lives in the 1.11.83
        # release zip; the 1.11.88 notes carry the intact-fix line,
        # noting the range-filter half is superseded by the calendars).
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertIn("the 1.11.83 fix", v["notes"])
        self.assertIn("title rule wins over stored 'normal'", v["notes"])

    def test_class_tab_box_type_server(self):
        # Server _box_type mirrors boxIsClass: the title rule wins
        # over a stored "normal" (v1.11.83). A stored "class" still
        # marks a title without «کلاس»; without a marker the stored
        # value is respected. The tab's richer classifier (classKind)
        # still catches offline/watch titles without «کلاس».
        self.assertEqual(server._box_type("normal", "کلاس شیمی"), "class")
        self.assertEqual(server._box_type("normal", "تست حسابان"), "normal")
        self.assertEqual(server._box_type("class", "تست حسابان"), "class")
        self.assertEqual(server._box_type(None, "کلاس شیمی"), "class")
        self.assertEqual(server._box_type(None, "تست حسابان"), "normal")
        self.assertEqual(server._box_type("normal", "فیزیک آفلاین پایه"), "normal")

class TestUIAuditBatch5_1184(unittest.TestCase):
    """v1.11.84 — Audit UI Batch 5 «برنامه و گذشته» (13 items: M05,
    M06, L07, L08, L09, L10, L11, L12, P01, C06, C07, C08, C09; audit
    ~/workspace/your_files/studyflow-audit-ui-2026-11-30/report.md).
    Built in one stage per the user's 1 Dec 00:26 instruction.
    Live behaviour is proven in verify1184.js; this class pins the
    source contracts.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*?)\",?(?:\s*//.*)?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.84"))
        self.assertGreaterEqual(v["build_date"], "2026-12-01")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # 7 new keys minus 2 dead ones (sugMove, dayComplete) — the
        # floor is now 1485 (was 1495 at 1.11.84; 1.11.88 count drop).
        self.assertGreaterEqual(len(fa), 1485)
        self.assertGreaterEqual(len(en), 1485)
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    def test_i18n_new_keys_and_dead_keys(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1485)
        for k in ("sugMoveTo", "dayCompleteAction", "rlGenMinutes",
                  "pastSortLabel", "pastSortNew", "pastSortOld",
                  "pastSortBig"):
            self.assertIn(k, fa)
            self.assertIn(k, en)
        # Dead keys removed with their surfaces (1.11.82 precedent).
        self.assertNotIn("sugMove", fa)
        self.assertNotIn("sugMove", en)
        self.assertNotIn("dayComplete", fa)
        self.assertNotIn("dayComplete", en)
        self.assertEqual(self._i18n_val("fa", "sugMoveTo"),
                         "انتقال به {d}")
        self.assertEqual(self._i18n_val("en", "sugMoveTo"),
                         "Move to {d}")
        self.assertEqual(self._i18n_val("fa", "dayCompleteAction"),
                         "تکمیل روز")
        self.assertEqual(self._i18n_val("en", "dayCompleteAction"),
                         "Complete day")
        self.assertEqual(self._i18n_val("fa", "rlGenMinutes"),
                         "{n} دقیقه عمومی")
        self.assertEqual(self._i18n_val("fa", "rlSpacingNone"),
                         "{s}: در ادامهٔ برنامه جلسه‌ای ندارد")
        self.assertEqual(self._i18n_val("en", "rlSpacingNone"),
                         "{s}: no session in the rest of the programme")
        self.assertIn("بکاپ گرفته می‌شود",
                      self._i18n_val("fa", "bdNote"))
        self.assertIn("backup is taken before deleting",
                      self._i18n_val("en", "bdNote"))

    # ---------- M05 + L08 + C09: month cells ----------
    def test_month_cell_hours_today_marker_no_marker_on_disabled(self):
        app = self._read(os.path.join("public", "app.js"))
        # M05: hours under the count, same helper as the week strip.
        self.assertIn("const mins = boxes.reduce((s, b) => s + minutesBetween(b.start || \"00:00\", b.end || \"00:00\"), 0);", app)
        self.assertIn("'<div class=\"h\">' + fmtDurShort(mins) + '</div>'", app)
        # L08: the «امروز» tag on today's cell.
        self.assertIn("' <span class=\"today-tag\">' + esc(t(\"calToday\")) + '</span>'", app)
        # C09: sel/today are gated on in-range cells.
        self.assertIn("const isSel = inRange && iso === selectedDay;", app)
        self.assertIn("const isToday = inRange && iso === TODAY;", app)
        self.assertNotIn('cell.className = "cal-cell" + (iso === selectedDay ? " sel" : "") + (iso === TODAY ? " today" : "")', app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".cal-cell .today-tag {", css)
        self.assertIn("box-shadow: inset 0 3px 0 var(--accent-text);", css)
        self.assertIn(".cal-cell .h {", css)

    # ---------- M06: suggestion row jumps to its card ----------
    def test_m06_suggestion_row_jump(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function jumpToPastCard(boxId) {", app)
        self.assertIn("document.querySelector('#pastUndoneList [data-box-id=\"' + boxId + '\"]')", app)
        self.assertIn('const det = el.closest("details.past-day");', app)
        self.assertIn("el.classList.add(\"next-focus\");", app)
        self.assertIn("jumpToPastCard(s.box.id);", app)
        self.assertIn('if (e.target.closest("button")) return;', app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".sug-row { cursor: pointer; }", css)

    # ---------- L09: button names the destination date ----------
    def test_l09_button_names_destination(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('btn.textContent = t("sugMoveTo", { d: gregToJalali(s.gap.studyDay).text });', app)
        self.assertNotIn('btn.textContent = t("sugMove");', app)

    # ---------- L10: sort control ----------
    def test_l10_past_sort_control(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('sortSel.id = "pastSort";', app)
        self.assertIn('sortSel.setAttribute("aria-label", t("pastSortLabel"));', app)
        self.assertIn('sortSel.addEventListener("change", renderGroups);', app)
        self.assertIn('if (sortMode === "old") days.sort();', app)
        self.assertIn('else if (sortMode === "big") days.sort((a, b) => byDay[b].length - byDay[a].length || b.localeCompare(a));', app)
        self.assertIn('else days.sort().reverse();', app)

    # ---------- L11: day-tick action label ----------
    def test_l11_day_tick_action_label(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('wrap.textContent = done ? t("dayCompleteDone") : t("dayCompleteAction");', app)

    # ---------- L12: no-general rows show minutes ----------
    def test_l12_no_general_minutes(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("const gm = daySummary(d).gen;", app)
        self.assertIn('t("rlGenMinutes", { n: FA(gm) })', app)

    # ---------- P01: study-day cutoff + seed count stays 137 ----------
    def test_p01_study_day_cutoff(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("const sd = boxStudyDay(b) || b.date;", app)
        self.assertIn("if (sd < cutoffIso) matched.push(b);", app)
        self.assertNotIn("if (b.date < cutoffIso) matched.push(b);", app)
        # Seed count under the NEW rule: undone boxes whose study day
        # is before the 30 Aban cutoff (2026-11-21). A box starting
        # before 03:30 belongs to the previous study day. The seed
        # file carries no done state (state.done lives in state.json),
        # so every seed box counts as undone here, like a fresh boot.
        import datetime
        with open(os.path.join(TREE, "public", "data.json"),
                  encoding="utf-8") as f:
            seed = json.load(f)
        boxes = seed["boxes"] if isinstance(seed, dict) else seed

        def study_day(b):
            d = datetime.date.fromisoformat(b["date"])
            start = b.get("start") or "00:00"
            h, m = int(start[:2]), int(start[3:5])
            if h * 60 + m < 210:
                d -= datetime.timedelta(days=1)
            return d.isoformat()

        matched = [b for b in boxes if b.get("date")
                   and study_day(b) < "2026-11-21"]
        self.assertEqual(len(matched), 137)
        # Edge case: a box dated ON the cutoff day but starting at
        # 00:30 has study day 2026-11-20 and must now match.
        edge = {"date": "2026-11-21", "start": "00:30"}
        self.assertEqual(study_day(edge), "2026-11-20")
        self.assertLess(study_day(edge), "2026-11-21")

    # ---------- C07: spacing number is the between count ----------
    def test_c07_spacing_between_count(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('if (between > 1) out.push({ subject: s, kind: "gap", from: a, to: b, days: between, span: diff });', app)
        self.assertNotIn("days: diff });", app)

    # ---------- C08: Dey wizard uses the Dey warning ----------
    def test_c08_dey_wizard_warning(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('schoolWarningKey: "deyMissingSchool" });', app)
        # No Dey exam data invented: the wizard still builds from
        # exams.json, and the key is only a warning string.
        self.assertIn('const schoolKey = opts.schoolWarningKey || "stageNoSchool";', app)

    # ---------- L07: add row above the day's boxes ----------
    def test_l07_add_row_above_day_boxes(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertLess(html.index('class="form-row add-box-row"'),
                        html.index('id="calDayBoxes"'))
        self.assertLess(html.index('id="addBoxWarn"'),
                        html.index('id="calDayBoxes"'))

class TestUIAuditBatch6_1185(unittest.TestCase):
    """v1.11.85 — Audit UI Batch 6 «تکالیف و کتاب تست» (7 items: M07,
    L14, L15, L16, L17, L18, C10; audit
    ~/workspace/your_files/studyflow-audit-ui-2026-11-30/report.md).
    Built in one stage per the user's 1 Dec 00:26 instruction.
    Live behaviour is proven in verify1185.js; this class pins the
    source contracts. L18 was ruled by the user 1 Dec 03:38 («فیلد
    یادداشت انصاری رو پنهان کن») — the generic note field DOES count
    as a breach for Ansari sections.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*?)\",?(?:\s*//.*)?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.85"))
        self.assertGreaterEqual(v["build_date"], "2026-12-01")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # 3 new keys (bkEnterCounts, bkNoTotal, errNbDueBadge) — the
        # floor is now 1485 (was 1498 at 1.11.85; 1.11.88 count drop).
        self.assertGreaterEqual(len(fa), 1485)
        self.assertGreaterEqual(len(en), 1485)
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    def test_i18n_new_keys(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        self.assertGreaterEqual(len(fa), 1485)
        for k in ("bkEnterCounts", "bkNoTotal", "errNbDueBadge"):
            self.assertIn(k, fa)
            self.assertIn(k, en)
        self.assertEqual(self._i18n_val("fa", "bkEnterCounts"),
                         "ورود تعداد")
        self.assertEqual(self._i18n_val("en", "bkEnterCounts"),
                         "Enter counts")
        self.assertEqual(self._i18n_val("fa", "bkNoTotal"),
                         "تعداد وارد نشده — برای ورود فصل را باز کن")
        self.assertEqual(self._i18n_val("en", "bkNoTotal"),
                         "No counts entered yet — open the chapter to enter them")
        self.assertEqual(self._i18n_val("fa", "errNbDueBadge"),
                         "موعد")
        self.assertEqual(self._i18n_val("en", "errNbDueBadge"),
                         "Due")

    # ---------- M07: no-total cards show the path, no total invented ----------
    def test_m07_no_total_path(self):
        app = self._read(os.path.join("public", "app.js"))
        # KNOWN_BOOK_TOTALS is untouched: calc 3489 / chem 3000 only.
        self.assertIn("const KNOWN_BOOK_TOTALS = { calc: 3489, chem: 3000 };", app)
        self.assertNotIn("phys:", app.split("KNOWN_BOOK_TOTALS")[1].split(";")[0])
        self.assertNotIn("geom:", app.split("KNOWN_BOOK_TOTALS")[1].split(";")[0])
        # Chapter card: hint line when the chapter has no total at
        # all (legacy excluded — it has no bulk entry to jump to).
        self.assertIn("function firstMissingTopicInBook(book) {", app)
        self.assertIn("(ch !== \"legacy\" && !st.total ? '<div class=\"book-enter-hint\">' + esc(t(\"bkNoTotal\")) + '</div>' : '')", app)
        # Overall card: wrapper + «ورود تعداد» jump to the book's
        # first section without a count, only when there is no total.
        self.assertIn("wrap.className = \"book-card-wrap\";", app)
        self.assertIn("jb.className = \"btn bk-enter-counts\";", app)
        self.assertIn("jb.textContent = t(\"bkEnterCounts\");", app)
        self.assertIn("jb.addEventListener(\"click\", () => jumpToTopic(firstMissing.id));", app)
        self.assertIn("if (!tot) {", app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".book-card-wrap { display: flex; flex-direction: column; gap: var(--s2); }", css)
        self.assertIn(".book-enter-hint { color: var(--muted); font-size: var(--fs-small); }", css)
        self.assertIn(".bk-enter-counts { align-self: flex-start; }", css)

    # ---------- L14: Past-tab link to the error notebook ----------
    def test_l14_past_link_to_error_notebook(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function jumpToErrorNotebook() {", app)
        # The bookId MUST be cleared explicitly: routeForTab carries
        # openBookId forward, so a bare navigate would stay inside
        # the drill-down and #errNbBlock would never render.
        self.assertIn("navigate({ tab: \"testbook\", bookId: null });", app)
        self.assertNotIn("function jumpToErrorNotebook() {\n  navigate({ tab: \"testbook\" });", app)
        self.assertIn("const nb = document.getElementById(\"errNbBlock\");", app)
        self.assertIn("nb.classList.add(\"next-focus\");", app)
        # The link lives in the Past tab (renderRemaining), above the
        # undone list; it reuses the notebook's own title.
        self.assertIn("nbLink.id = \"pastErrNbLink\";", app)
        self.assertIn("nbLink.className = \"jump-btn past-errnb-link\";", app)
        self.assertIn("nbLink.textContent = t(\"errNbTitle\") + \" ›\";", app)
        self.assertIn("nbLink.addEventListener(\"click\", jumpToErrorNotebook);", app)
        # The TABS list is now exactly the 12 names (v1.11.90 added
        # "reminders" as the 12th; v1.11.80 added "classes" as the 11th).
        self.assertIn("const TABS = [\"dashboard\", \"today\", \"program\", \"classes\", \"assignments\", \"testbook\", \"remaining\", \"exams\", \"reminders\", \"calendar\", \"settings\", \"analytics\"];", app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".errnb-block.next-focus { outline: 2px solid var(--accent-text); outline-offset: 2px; }", css)

    # ---------- L15: compact assignment test row ----------
    def test_l15_compact_assignment_test_row(self):
        app = self._read(os.path.join("public", "app.js"))
        # The assignment card's row (not the box card's) is compact.
        self.assertIn("'<div class=\"tests-row tests-row-compact\">' +", app)
        # The inputs, labels and save wiring are unchanged.
        self.assertIn("row.querySelector(\".a-completed\").addEventListener(\"change\", (e) => setBoxTests(b.id, \"completed\", e.target.value));", app)
        self.assertIn("row.querySelector(\".a-correct\").addEventListener(\"change\", (e) => setBoxTests(b.id, \"correct\", e.target.value));", app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".tests-row-compact { gap: 6px; }", css)
        self.assertIn(".tests-row-compact label { flex: 0 1 150px; min-width: 0; }", css)
        # The plain .tests-row (box cards, wide-screen tier) is intact.
        self.assertIn(".tests-row { display: flex; gap: 10px; align-items: center; }", css)

    # ---------- L16: form opens on a subject with a book ----------
    def test_l16_default_subject_has_book(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("const firstWithBook = subjects.find(s => bookForSubject(s));", app)
        self.assertIn("if (firstWithBook) subjSel.value = firstWithBook;", app)
        # bookForSubject is NOT widened here: the same 3-book map as
        # the H04 known limit (شیمی/حسابان/فیزیک only).
        self.assertIn("return { \"شیمی\": \"chem\", \"حسابان\": \"calc\", \"فیزیک\": \"phys\" }[subject] || null;", app)

    # ---------- L17: due entry renders once with actions ----------
    def test_l17_due_entry_once_with_actions(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function errNbRow(e, opts) {", app)
        self.assertIn("if (opts && opts.readOnly) {", app)
        self.assertIn("badge.className = \"err-due-badge\";", app)
        self.assertIn("badge.textContent = t(\"errNbDueBadge\");", app)
        # The read-only log row gets a distinct id (no duplicate id).
        self.assertIn("row.id = \"err-row-\" + e.id + ((opts && opts.readOnly) ? \"-log\" : \"\");", app)
        # The log marks due entries read-only; the queue keeps actions.
        self.assertIn("const dueIds = new Set(due.map(x => x.id));", app)
        self.assertIn("all.forEach(e => wrap.appendChild(errNbRow(e, dueIds.has(e.id) ? { readOnly: true } : null)));", app)
        self.assertIn("due.forEach(e => wrap.appendChild(errNbRow(e)));", app)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".err-due-badge { color: var(--accent-text); font-size: var(--fs-caption); font-weight: 700; margin-inline-start: 6px; }", css)

    # ---------- L18: no note input for Ansari sections ----------
    def test_l18_no_note_input_for_ansari(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function isAnsariTopic(tp) {", app)
        self.assertIn("found.chapter.id === \"disc-c9\"", app)
        # The input is not rendered for Ansari sections at all.
        self.assertIn("(isAnsariTopic(tp) ? '' : '<label class=\"bt-note-lbl\">' + t(\"noteLabel\") + ' <input type=\"text\" class=\"bt-note\"", app)
        # The wiring is guarded so an Ansari row never throws.
        self.assertIn("const noteEl = row.querySelector(\".bt-note\");", app)
        self.assertIn("if (noteEl) noteEl.addEventListener(\"change\", (e) => {", app)
        # Stored note data is untouched: no deletion or purge of tp.note.
        self.assertNotIn("delete tp.note", app)
        self.assertIn("tp.note = e.target.value; saveTestbook();", app)
        # Non-Ansari topics keep the input: the conditional is the
        # only bt-note-lbl site in bookTopicRow (the .bt-note-lbl
        # rule in styles.css is a different file).
        self.assertEqual(app.count("bt-note-lbl"), 1)

    # ---------- C10: L3 page-primary ----------
    def test_c10_l3_page_primary(self):
        app = self._read(os.path.join("public", "app.js"))
        # L3 gets «افزودن مبحث» as its one page-primary (same prompt
        # + push as the L2 button, which stays a plain btn because
        # L2's primary is «+ افزودن فصل جدید»).
        self.assertIn("addBtn.className = \"btn btn-primary page-primary\";", app)
        self.assertIn("addBtn.textContent = t(\"addTopicBtn\");", app)
        # Legacy section view keeps no primary (no chapter to add to).
        self.assertIn("if (ch && ch !== \"legacy\") {", app)
        # The L2 add-topic button is unchanged (plain btn).
        self.assertIn("addBtn.className = \"btn\";\n    addBtn.textContent = t(\"addTopicBtn\");", app)
        # One shared helper (Q-211): the L2 and L3 handlers used to
        # be identical 6-line blocks (14 duplication groups, cap 12).
        self.assertIn("function addTopicToChapter(ch) {", app)
        self.assertEqual(app.count("addEventListener(\"click\", () => addTopicToChapter(ch));"), 2)


class TestUIAuditBatch7_1186(unittest.TestCase):
    """v1.11.86 — Audit UI Batch 7 «دسترسی‌پذیری» (16 items: L13,
    L30, L31, L32, L33, L34, L35, L36, L37, L38, L39, L40, C13, C14,
    P02, P03; audit
    ~/workspace/your_files/studyflow-audit-ui-2026-11-30/report.md).
    Built in one stage per the user's 1 Dec 00:26 instruction.
    Live behaviour is proven in verify1186.js; this class pins the
    source contracts. EXTRA (not an audit item): the class-tab third
    defect — switchTab()'s hardcoded 10-name list never included
    "classes", so #tab-classes stayed hidden forever.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*?)\",?(?:\s*//.*)?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    @staticmethod
    def _lum(hexs):
        h = hexs.lstrip("#")
        r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))

        def f(c):
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = f(r), f(g), f(b)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    @classmethod
    def _ratio(cls, a, b):
        la, lb = cls._lum(a), cls._lum(b)
        return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)

    # ---------- canonical version + i18n pins (relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.86"))
        self.assertGreaterEqual(v["build_date"], "2026-12-01")
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1485)
        self.assertGreaterEqual(len(en), 1485)
        self.assertEqual(fa, en)
        # v1.11.87: the live notes pin (see the other classes) —
        # batch 7's own markers live on in its behavioural tests below.
        for marker in ("تقویم کلاسی", "clsCal",
                          "1526/1526"):
            self.assertIn(marker, v["notes"])

    # ---------- L13: bare empty states -> shared component ----------
    def test_l13_empty_states_migrated(self):
        app = self._read(os.path.join("public", "app.js"))
        an = self._read(os.path.join("public", "analytics.js"))
        # Programme empty day: shared state + next step, old bare line gone.
        self.assertIn('emptyState({ title: t("noBoxDay"), actionLabel: t("esAddBoxDay"), onAction:', app)
        self.assertIn('document.getElementById("newBoxTitle")', app)
        self.assertNotIn("'<p class=\"muted\">' + t(\"noBoxDay\")", app)
        # Rules with no violations: title-only.
        self.assertIn('emptyStateHtml({ title: t("rlNoViolations") })', app)
        # Gemini week card: action is the Gemini jump, missing key is the hint.
        self.assertIn('emptyStateHtml({ title: t("gmWeekEmpty"), hint: hasKey === false ? t("gmWeekNoKey") : undefined, actionLabel: t("gmWeekGoGemini") })', app)
        # The populated card keeps its "open Gemini" button (8925).
        self.assertIn('class="btn gm-week-open"', app)
        # Backup version lists: both get the backup action; cloud list title-only.
        self.assertEqual(app.count('emptyStateHtml({ title: t("bkNoBackup"), actionLabel: t("bkNowBtn") })'), 2)
        self.assertIn('emptyStateHtml({ title: cloud.configured ? t("bkCloudNever") : t("bkCloudNotConfigured") })', app)
        # Calendar sync log: sync is the next step.
        self.assertIn('emptyStateHtml({ title: t("calLogEmpty"), actionLabel: t("calSyncBtnTop") })', app)
        # No-result search, palette + dropdown.
        self.assertEqual(app.count('emptyStateHtml({ title: t("gsNoResults") })'), 2)
        self.assertNotIn('d.className = "cmdk-empty";', app)
        self.assertNotIn("'<div class=\"gs-empty\">'", app)
        # Exam details: no result (opens the form), no subtopic, no subject, empty Dey preview.
        self.assertIn('emptyStateHtml({ title: t("exNoResult"), actionLabel: t("exEditResult") })', app)
        self.assertIn('card.querySelector(".exam-result-wrap .es-action")', app)
        self.assertIn('emptyStateHtml({ title: t("exSubNone") })', app)
        self.assertIn('emptyStateHtml({ title: t("stageNoSubjects") })', app)
        self.assertIn('emptyStateHtml({ title: t("deyEmptyPlan") })', app)
        # Bulk-delete with no matches: the count line is a <div> now.
        self.assertIn('const countLine = document.createElement("div");', app)
        self.assertIn('emptyStateHtml({ title: t("bdEmpty") })', app)
        # Analytics: helpers + call sites.
        self.assertEqual(an.count('return emptyStateHtml({ title: t("anNoData") });'), 8)
        self.assertIn('emptyStateHtml({ title: t("anEmptyTrend") })', an)
        self.assertIn('emptyStateHtml({ title: t("wrEmpty") })', an)
        self.assertIn('emptyStateHtml({ title: t("anHeatEmpty") })', an)
        self.assertIn('emptyStateHtml({ title: t("anSmartEmpty") })', an)
        self.assertIn('emptyStateHtml({ title: t("anArchEmpty") })', an)
        self.assertIn('emptyStateHtml({ title: t("anQNotEnough") })', an)
        self.assertIn('emptyStateHtml({ title: t("lagNone") })', an)
        # New keys exist in both languages.
        fa, en = self._i18n_keys()
        self.assertIn("esAddBoxDay", fa & en)

    # ---------- L30/L31: separator ratios documented, colours kept ----------
    def test_l30_l31_ratios_documented(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("--border-strong: #5b5478;", css)
        self.assertIn("--border-strong: #a49ebb;", css)
        self.assertIn("--sidebar-bg: #f1ebff;", css)
        self.assertIn("--bg: #fdf8ff;", css)
        # Re-measured WCAG 2.1 ratios (audit values, ±0.02 tolerance).
        self.assertAlmostEqual(self._ratio("#5b5478", "#1c1a29"), 2.43, delta=0.02)
        self.assertAlmostEqual(self._ratio("#5b5478", "#141120"), 2.64, delta=0.02)
        self.assertAlmostEqual(self._ratio("#a49ebb", "#fdf8ff"), 2.45, delta=0.02)
        self.assertAlmostEqual(self._ratio("#a49ebb", "#f1ebff"), 2.21, delta=0.02)
        self.assertAlmostEqual(self._ratio("#f1ebff", "#fdf8ff"), 1.11, delta=0.02)
        # All below the 3:1 non-text threshold — accepted by design.
        for r in (self._ratio("#5b5478", "#1c1a29"), self._ratio("#5b5478", "#141120"),
                  self._ratio("#a49ebb", "#fdf8ff"), self._ratio("#a49ebb", "#f1ebff")):
            self.assertLess(r, 3.0)

    # ---------- L32: input focus ring ----------
    def test_l32_input_focus_visible(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("--focus-ring-soft: rgba(201, 190, 255, .45);", css)
        self.assertIn("--focus-ring-soft: rgba(67, 45, 159, .45);", css)
        self.assertIn("box-shadow: 0 0 0 3px var(--focus-ring-soft);", css)
        # The :focus-visible rule comes AFTER the :focus rule (same
        # specificity, so it wins on keyboard focus) and restores the
        # 2px outline.
        i_focus = css.index("input:focus, select:focus, textarea:focus {")
        i_vis = css.index("input:focus-visible, select:focus-visible, textarea:focus-visible {")
        self.assertGreater(i_vis, i_focus)
        self.assertIn("outline: 2px solid var(--focus-ring);", css[i_vis:i_vis + 200])
        # The error border rule still beats both on border colour.
        self.assertIn("input.input-err, input.input-err:focus { border-color: var(--danger);", css)

    # ---------- L33: icon-only ✕ buttons get aria-labels ----------
    def test_l33_icon_only_aria_labels(self):
        app = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('data-i18n-aria="tmStop"', html)
        self.assertIn('data-i18n-aria="stDeleteTitle" aria-label="\' + esc(t("stDeleteTitle")) + \'', app)
        self.assertIn('data-i18n-aria="alDelSubtopic" aria-label="\' + esc(t("alDelSubtopic")) + \'', app)
        self.assertEqual(app.count('data-i18n-aria="exLinkRemoveOne"'), 3)
        self.assertEqual(app.count('data-i18n-aria="stDeleteTitle"'), 2)
        fa, en = self._i18n_keys()
        self.assertIn("alDelSubtopic", fa & en)
        self.assertEqual(self._i18n_val("fa", "alDelSubtopic"), "حذف زیرمبحث")
        self.assertEqual(self._i18n_val("en", "alDelSubtopic"), "Delete subtopic")

    # ---------- L34: chart SVGs named, category SVGs hidden ----------
    def test_l34_chart_svg_names(self):
        an = self._read(os.path.join("public", "analytics.js"))
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function anSvgOpen(w, h, label) {", an)
        self.assertIn("aria-label=\"' + esc(label) + '\"><title>' + esc(label) + '</title>'", an)
        self.assertIn("function anChartGrid(W, H, padL, padB, padT, max, rows, suffix, label) {", an)
        self.assertIn('anSvgOpen(W, H, label)', an)
        self.assertIn('t("anChDaily")', an)
        self.assertIn('t("anPvuTitle")', an)
        self.assertIn('t("anChReal")', an)
        self.assertIn('series[0] ? series[0].label : undefined', an)
        # All three category icons are aria-hidden (decorative).
        icons = app[app.index("const EXAM_CAT_ICONS = {"):app.index("};", app.index("const EXAM_CAT_ICONS = {")) + 2]
        self.assertEqual(icons.count('aria-hidden="true"'), 3)
        self.assertIn("const EXAM_CAT_ICONS = {", app)

    # ---------- L35: skip link ----------
    def test_l35_skip_link(self):
        html = self._read(os.path.join("public", "index.html"))
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn('<a class="skip-link" href="#main" data-i18n="skipLink">', html)
        self.assertIn('<main id="main">', html)
        self.assertIn(".skip-link {", css)
        self.assertIn(".skip-link:focus { top: 8px; }", css)
        fa, en = self._i18n_keys()
        self.assertIn("skipLink", fa & en)

    # ---------- L36: empty states announced ----------
    def test_l36_empty_state_role_status(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("return '<div class=\"empty-state\" role=\"status\">", app)

    # ---------- L37: charts show empty text, not bare axes ----------
    def test_l37_charts_empty_text(self):
        an = self._read(os.path.join("public", "analytics.js"))
        # A line series with no points at all returns the shared text.
        self.assertIn("if (!series.length || !series.some(sr => (sr.values || []).length)) return emptyStateHtml({ title: t(\"anNoData\") });", an)
        # Weekly / realisation / subject cards use the component now.
        self.assertEqual(an.count("? emptyStateHtml({ title: t(\"anEmptyTrend\") })"), 3)
        self.assertIn('subjAllZero ? emptyStateHtml({ title: t("anEmptyTrend") }) : anHBar(subjRows))', an)
        # The bare <p class="muted"> anNoData returns are gone from the
        # chart helpers (the note/hint lines are not empty states).
        self.assertNotIn("return '<p class=\"muted\">' + t(\"anNoData\") + '</p>';", an)

    # ---------- L38: Jalali digits — design decision, no change ----------
    def test_l38_jalali_digits_documented(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("// The form inputs show Jalali dates (\"1405/09/04\", Latin digits, LTR)", app)
        self.assertIn("Persian digits are accepted on input too.", app)
        v = json.load(open(os.path.join(TREE, "version.json"), encoding="utf-8"))
        self.assertIn("L38", v["notes"])

    # ---------- L39: menu button height ----------
    def test_l39_menu_button_height(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".part-actions .menu-btn { padding: 6px 10px; }", css)

    # ---------- L40: row ✕ hit areas ----------
    def test_l40_row_close_hit_areas(self):
        css = self._read(os.path.join("public", "styles.css"))
        # v1.11.87 (Batch 8, L41): font-size is var(--fs-lg) now (18px) — the 24x24 minima are the pinned intent.
        self.assertIn(".subj-card .rm { background: none; border: 0; color: var(--muted); font-size: var(--fs-lg); cursor: pointer; min-width: 24px; min-height: 24px; }", css)
        # v1.11.87 (Batch 8, L41): font-size is var(--fs-body) now (14px).
        self.assertIn(".sub-del { background: none; border: 0; color: var(--muted); cursor: pointer; font-size: var(--fs-body); padding: 2px 6px; flex: none; min-width: 24px; min-height: 24px; }", css)
        self.assertIn("min-width: 24px; min-height: 24px; }", css)
        self.assertIn(".timer-chip-stop { padding: 0 6px; min-height: 24px; }", css)
        # v1.11.87 (Batch 8, L41): font-size is var(--fs-small) now (12px).
        self.assertIn(".bl-chip-x { background: none; border: none; color: var(--muted); cursor: pointer; font-size: var(--fs-small); padding: 0 2px; margin-inline-start: var(--s1); min-width: 24px; min-height: 24px; }", css)

    # ---------- C13: stale contrast comment fixed ----------
    def test_c13_contrast_comment_fixed(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("4.57:1 is the\n     value on the REJECTED #dde3e8 sidebar", css)
        self.assertIn("on the SHIPPED #e6eaee sidebar the same pair\n     is 4.86:1", css)
        # The old sentence survives only as a quoted historical record
        # (v1.11.74 C5: "the old comment overstated the break"), with
        # the C13 correction directly after it.
        self.assertIn("v1.11.74 (audit #3, C5): the old comment overstated the break", css)

    # ---------- C14: «برگزار شده» ----------
    def test_c14_held_spacing(self):
        self.assertEqual(self._i18n_val("fa", "exStatusHeld"), "برگزار شده")
        self.assertEqual(self._i18n_val("en", "exStatusHeld"), "Held")

    # ---------- P02: heatmap pairs stay >= 4.5:1 ----------
    def test_p02_heatmap_pairs_regression(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("--heat-lv2: #403678;", css)
        self.assertIn("--heat-lv3: #6f5cc4;", css)
        self.assertIn("--heat-lv3-text: #ffffff;", css)
        self.assertGreaterEqual(self._ratio("#e6dff5", "#403678"), 4.5)
        self.assertGreaterEqual(self._ratio("#ffffff", "#6f5cc4"), 4.5)
        self.assertAlmostEqual(self._ratio("#e6dff5", "#403678"), 8.05, delta=0.02)
        self.assertAlmostEqual(self._ratio("#ffffff", "#6f5cc4"), 5.24, delta=0.02)

    # ---------- P03: refocus fallback is visibility-scoped ----------
    def test_p03_refocus_visibility(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function isVisibleEl(el) {", app)
        self.assertIn("if (n.hidden) return false;", app)
        self.assertIn("target = cands.find(isVisibleEl) || null;", app)
        self.assertNotIn("document.querySelector((scope ? scope + \" \" : \"\")", app)

    # ---------- EXTRA: switchTab un-hides the class tab ----------
    def test_extra_switchtab_uses_tabs(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn('const TABS = ["dashboard", "today", "program", "classes", "assignments", "testbook", "remaining", "exams", "reminders", "calendar", "settings", "analytics"];', app)
        self.assertIn("TABS.forEach(n => {", app)
        self.assertNotIn('["dashboard", "today", "program", "assignments", "testbook", "remaining", "exams", "reminders", "calendar", "settings", "analytics"].forEach(n => {', app)

    # ---------- Controls: batch-6 + guardrails intact ----------
    def test_controls_guards_intact(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("KNOWN_BOOK_TOTALS = { calc: 3489, chem: 3000 }", app)
        self.assertIn('const TABS = ["dashboard", "today", "program", "classes", "assignments", "testbook", "remaining", "exams", "reminders", "calendar", "settings", "analytics"];', app)
        # L18 (user ruling 1 Dec 03:38): .bt-note stays hidden for Ansari.
        self.assertIn("(isAnsariTopic(tp) ? '' : '<label class=\"bt-note-lbl\">' + t(\"noteLabel\") + ' <input type=\"text\" class=\"bt-note\"", app)
        # L14: Past-tab error-notebook link still there.
        self.assertIn("pastErrNbLink", app)
        # L15: compact assignment test row still there.
        self.assertIn("tests-row-compact", app)


class TestUIAuditBatch8_1187(unittest.TestCase):
    """v1.11.87 — Audit UI Batch 8 «توکن‌ها و پرداخت نهایی» (10 items:
    L41, L42, C02, C03, C04, C05, L03, L04, L05, M02; audit
    ~/workspace/your_files/studyflow-audit-ui-2026-11-30/report.md).
    The LAST batch of the UI/design audit — all 80 findings built.
    Built in one stage per the user's 1 Dec 00:26 instruction.
    Live behaviour is proven in verify1187.js; this class pins the
    source contracts.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*?)\",?(?:\s*//.*)?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    @staticmethod
    def _lum(hexs):
        h = hexs.lstrip("#")
        r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))

        def f(c):
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = f(r), f(g), f(b)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    @classmethod
    def _ratio(cls, a, b):
        la, lb = cls._lum(a), cls._lum(b)
        return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)

    # ---------- canonical version + i18n pins (relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.87"))
        self.assertGreaterEqual(v["build_date"], "2026-12-01")
        fa, en = self._i18n_keys()
        self.assertGreaterEqual(len(fa), 1485)
        self.assertGreaterEqual(len(en), 1485)
        self.assertEqual(fa, en)
        self.assertIn("Audit UI Batch 8", v["notes"])
        self.assertIn("LAST batch", v["notes"])
        self.assertIn("M02", v["notes"])
        self.assertIn("one-viewport goal decision", v["notes"])

    # ---------- L41: type scale complete, zero literal font-size ----------
    def test_l41_type_scale_complete(self):
        css = self._read(os.path.join("public", "styles.css"))
        # New tokens exist with the right values.
        self.assertIn("--fs-md: 16px;", css)
        self.assertIn("--fs-lg: 18px;", css)
        self.assertIn("--fs-xl: 20px;", css)
        self.assertIn("--fs-stat: 24px;", css)
        self.assertIn("--fs-stat-sm: 19px;", css)
        # Zero literal font-size px declarations remain.
        self.assertEqual(len(re.findall(r"font-size:\s*\d+px", css)), 0)
        # Spot checks: each old literal now reads its token.
        self.assertIn(".brand-title { font-size: var(--fs-h3);", css)
        self.assertIn(".page-title { font-size: var(--fs-xl);", css)
        self.assertIn(".dash-kpi .dk-value { font-size: var(--fs-display);", css)
        self.assertIn(".stat-card .sc-value { font-size: var(--fs-stat);", css)
        self.assertIn(".book-card .book-pct { font-size: var(--fs-stat);", css)
        self.assertIn(".stat3 .v { font-size: var(--fs-stat-sm); }", css)
        # Token-equal line-heights use tokens; one-off values stay literal.
        self.assertIn("line-height: var(--lh-tight)", css)
        self.assertIn("line-height: var(--lh);", css)
        self.assertIn("line-height: 1;", css)
        # Resolved values are pixel-identical to the genuine 1.11.86
        # snapshot (tests/fixtures/styles-1.11.86.css, restored 3 Dec
        # 2026 from the published studyflow-v1.11.86.zip, sha256
        # 5f52279a…; the earlier /tmp/styles-1186-orig.css was
        # byte-identical to the 1.11.93 backup, not the 1.11.86
        # original — see the v1.11.94 build log): every
        # font-size/line-height declaration resolves the same.
        # The comparison is intersection-only (273 shared pairs, 0
        # mismatches; pairs added after 1.11.86 are covered by the
        # zero-literal rule above).
        toks = dict(re.findall(r"(--[\w-]+):\s*([^;]+);", css))
        def resolve(old_css):
            css2 = re.sub(r"/\*.*?\*/", "", old_css, flags=re.S)
            out = {}
            for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css2):
                sel = m.group(1).strip()
                if sel.startswith("@"):
                    continue
                for decl in m.group(2).split(";"):
                    if ":" not in decl:
                        continue
                    k, v = decl.split(":", 1)
                    k, v = k.strip(), v.strip()
                    if k in ("font-size", "line-height"):
                        if v.startswith("var(--"):
                            v = toks.get(v[4:-1], v)
                        out.setdefault((sel, k), set()).add(v)
            return out
        old = resolve(self._read(os.path.join(
            "tests", "fixtures", "styles-1.11.86.css")))
        new = resolve(css)
        self.assertEqual({k: v for k, v in old.items() if k in new},
                         {k: v for k, v in new.items() if k in old})

    # ---------- L42: same-breakpoint @media blocks merged ----------
    def test_l42_media_blocks_merged(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertEqual(css.count("@media (max-width: 640px)"), 1)
        self.assertEqual(css.count("@media (max-width: 860px)"), 1)
        self.assertEqual(css.count("@media (max-width: 1024px)"), 1)
        self.assertEqual(css.count("@media print {"), 2)
        # All inner rules survived the merge (order preserved).
        self.assertIn(".day-summary { grid-template-columns: 1fr; }", css)
        self.assertIn(".an-hbar-name { flex-basis: 90px; }", css)
        self.assertIn(".an-grid2 { grid-template-columns: 1fr; }", css)
        self.assertIn(".bk-grid { grid-template-columns: 1fr; }", css)
        self.assertIn("main { padding: var(--s6) var(--s5) 56px; }", css)
        # No contradiction in the top-level stylesheet (media stripped,
        # same helper the D2 test uses).
        self.assertEqual(_find_css_contradictions(self._css_top()), [])

    def _css_nc(self):
        css = self._read(os.path.join("public", "styles.css"))
        return re.sub(r"/\*.*?\*/", "", css, flags=re.S)

    def _css_top(self):
        # Top-level stylesheet: strip comments AND @media / @keyframes
        # blocks (same as the D2 helper) so only base definitions remain.
        css = self._css_nc()
        out, i, n = [], 0, len(css)
        while i < n:
            if css.startswith("@media", i) or css.startswith("@keyframes", i):
                j = css.find("{", i)
                depth = 1
                k = j + 1
                while depth > 0:
                    if css[k] == "{":
                        depth += 1
                    elif css[k] == "}":
                        depth -= 1
                    k += 1
                i = k
            else:
                out.append(css[i])
                i += 1
        return "".join(out)

    # ---------- C02: placeholder comment 5.5:1 dark ----------
    def test_c02_placeholder_comment(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("(5.5:1 dark / 4.85:1 light on the input background;", css)
        self.assertNotIn("5.3:1 dark", css)

    # ---------- C03: nav-active comment on the soft sidebar ----------
    def test_c03_nav_active_comment(self):
        css = self._read(os.path.join("public", "styles.css"))
        # v1.11.93 (D4): the active tab is a filled Iris pill — white
        # ink on the Iris fill, 6.85:1 in both themes.
        self.assertIn("white ink on\n   the Iris fill (6.85:1 in both themes)", css)
        self.assertNotIn("(5.6:1 dark / 4.9:1 light", css)
        self.assertNotIn("(6.5:1 on\n   the soft background)", css)

    # ---------- C04: stray spacing literals are tokens; rest documented ----------
    def test_c04_spacing_literals(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".step-wrap { display: inline-flex; align-items: center; gap: var(--s1); }", css)
        self.assertIn(".sr-target { display: inline-flex; align-items: center; gap: var(--s1);", css)
        self.assertIn("gap: var(--s2); margin-bottom: 10px;", css)
        self.assertIn("48px/32px here are deliberate layout values, NOT --s9", css)
        self.assertIn("56px bottom padding here is deliberate", css)

    # ---------- C05: stray radius literals are tokens ----------
    def test_c05_radius_literals(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("border-radius: var(--r-pill);", css)
        self.assertIn(".cov-cell { border-radius: var(--r-sm);", css)
        self.assertIn("border-radius: var(--r-sm); }", css)
        self.assertNotIn("border-radius: 999px;", css)
        # The class-tab calendar card (v1.11.88, after the table was
        # removed) carries the same 12px radius, so it is --r-md too —
        # zero literal 8px radii left.
        self.assertIn(".cls-cal { border: 1px solid var(--border); border-radius: var(--r-md); background: var(--surface); padding: var(--s2); }", css)
        self.assertEqual(css.count("border-radius: 8px;"), 0)

    # ---------- L03: empty SR-due block is one line ----------
    def test_l03_sr_due_empty_single_line(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("if (!due.length && !dueErr.length) {", app)
        self.assertIn("// v1.11.87 (Audit UI Batch 8, L03)", app)
        # The old h3-then-muted-line empty branch is gone.
        self.assertNotIn("if (!due.length) {\n    const p = document.createElement(\"p\");", app)

    # ---------- L04: rules value is just the count ----------
    def test_l04_rules_value_count_only(self):
        self.assertEqual(self._i18n_val("fa", "rlNoGeneralCount"), "{n} روز")
        self.assertEqual(self._i18n_val("en", "rlNoGeneralCount"), "{n} days")

    # ---------- L05: light --border darkened, dark untouched ----------
    def test_l05_light_border_darkened(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("--border: #c9c4d5;", css)
        self.assertNotIn("--border: #dde2e8;", css)
        self.assertIn("--border: #3a3454;", css)
        self.assertGreaterEqual(self._ratio("#c9c4d5", "#fdf8ff"), 1.5)
        self.assertGreaterEqual(self._ratio("#c9c4d5", "#ffffff"), 1.7)
        # Text contrast is unchanged: --border is never a text colour
        # (a bare "color: var(--border)" substring also matches
        # "border-color:" — match a real color: property only).
        self.assertIsNone(re.search(r"(?<![\w-])color:\s*var\(--border\)", css))

    # ---------- M02: dashboard sections collapsible ----------
    def test_m02_dashboard_sections_collapsible(self):
        app = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("const DASH_SECTIONS = [", app)
        self.assertIn('{ id: "dashRules", label: "rlTitle" },', app)
        self.assertIn('{ id: "dashExams", label: "dashExamsTitle", titleId: "dashExamsTitle" },', app)
        self.assertIn('{ id: "dashNext3", label: "dashNext3", titleId: "dashNext3Title" },', app)
        self.assertIn('const DASH_COLLAPSED_KEY = "konkur-dash-collapsed";', app)
        self.assertIn("function dashCollapsedSet() {", app)
        self.assertIn("function applyDashSectionToggles() {", app)
        self.assertIn('el.classList.toggle("dash-collapsed", isCollapsed);', app)
        self.assertIn("applyDashSectionToggles();", app)
        self.assertIn('id="dashNext3Title"', html)
        self.assertIn(".dash-sec-toggle {", css)
        self.assertIn("#tab-dashboard .dash-collapsed { display: none !important; }", css)
        # The collapse is a CLASS, never the hidden attribute on the
        # section — each section's own hidden logic still owns it.
        self.assertNotIn('el.hidden = isCollapsed', app)
        fa, en = self._i18n_keys()
        for k in ("dashSecKpis", "dashSecExamWeek", "dashSecYesterday",
                  "dashSecToday", "dashSecStartDay", "dashSecWeekly",
                  "dashSecConn", "dashSecFatigue", "dashSecGemini",
                  "dashSecExamNight"):
            self.assertIn(k, fa)
            self.assertIn(k, en)

    # ---------- Controls: batch-7 + guardrails intact ----------
    def test_controls_guards_intact(self):
        app = self._read(os.path.join("public", "app.js"))
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("KNOWN_BOOK_TOTALS = { calc: 3489, chem: 3000 }", app)
        self.assertIn('const TABS = ["dashboard", "today", "program", "classes", "assignments", "testbook", "remaining", "exams", "reminders", "calendar", "settings", "analytics"];', app)
        self.assertIn("TABS.forEach(n => {", app)
        # L18 (user ruling 1 Dec 03:38): .bt-note stays hidden for Ansari.
        self.assertIn("(isAnsariTopic(tp) ? '' : '<label class=\"bt-note-lbl\">' + t(\"noteLabel\") + ' <input type=\"text\" class=\"bt-note\"", app)
        # L14: Past-tab error-notebook link still there.
        self.assertIn("pastErrNbLink", app)
        # L15: compact assignment test row still there.
        self.assertIn("tests-row-compact", app)
        # L32 (1.11.86): input focus ring + 45% soft ring intact.
        self.assertIn("--focus-ring-soft", css)
        # L33 (1.11.86): aria-labels on the five ✕ buttons intact.
        self.assertIn("data-i18n-aria", app)
        # L36 (1.11.86): .empty-state role="status" intact.
        self.assertIn('role="status"', app)
        # L13 (1.11.86): empty-day action intact.
        self.assertIn('emptyState({ title: t("noBoxDay"), actionLabel: t("esAddBoxDay"), onAction:', app)


class TestReminders_1190(unittest.TestCase):
    """v1.11.90 — NEW «یادآوری» (Reminders) tab (user spec 3 Dec 00:11).

    Three big subject cards (ادبیات، عربی، شیمی); clicking a card opens
    that subject's panel with its reminder items (title, short
    description, optional date, done/not-done). Add/edit/delete/
    mark-done. Data is a new clean top-level state key
    state.reminders[subjectId] = [{id, title, desc, date, done}] —
    no parallel store, no second system; old state data untouched.
    """

    REM_KEYS = ("tabReminders", "remNote", "remLit", "remArb", "remChem",
                "remCount", "remAllDone", "remEmpty", "remAdd", "remAddTitle",
                "remEditTitle", "remEdit", "remDelete", "remTitlePh",
                "remDescPh", "remDateLabel", "remSave", "remCancel",
                "remDeleteConfirm", "remBack", "remNoDate",
                "remTitleRequired", "remDoneToggle")
    REM_SUBJECTS = ("lit", "arb", "chem")

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*)\",?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.90"))
        self.assertGreaterEqual(v["build_date"], "2026-12-03")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # 1486 + 23 new rem keys (tabReminders + 22 rem*) = 1509.
        self.assertGreaterEqual(len(fa), 1509)
        self.assertGreaterEqual(len(en), 1509)
        for marker in ("یادآوری", "reminders", "1526/1526",
                       "state.reminders", "REMINDER_SUBJECTS"):
            self.assertIn(marker, v["notes"])

    def test_i18n_reminder_keys_and_values(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        for k in self.REM_KEYS:
            self.assertIn(k, fa, k)
            self.assertIn(k, en, k)
        self.assertEqual(self._i18n_val("fa", "tabReminders"), "یادآوری")
        self.assertEqual(self._i18n_val("en", "tabReminders"), "Reminders")
        self.assertEqual(self._i18n_val("fa", "remLit"), "ادبیات")
        self.assertEqual(self._i18n_val("fa", "remArb"), "عربی")
        self.assertEqual(self._i18n_val("fa", "remChem"), "شیمی")
        self.assertEqual(self._i18n_val("fa", "remAllDone"), "✓ همه مرور شدند")
        self.assertEqual(self._i18n_val("en", "remAllDone"), "✓ All reviewed")
        self.assertEqual(self._i18n_val("fa", "remCount"), "{n} یادآوری")
        self.assertEqual(self._i18n_val("en", "remCount"), "{n} reminders")

    # ---------- state: new key, old data untouched ----------
    def test_state_schema_and_defaults(self):
        self.assertIn("reminders", common.STATE_KEY_TYPES)
        self.assertIs(common.STATE_KEY_TYPES["reminders"], dict)
        self.assertIn("reminders", common.DEFAULT_STATE)
        self.assertEqual(common.DEFAULT_STATE["reminders"], {})
        # NOT a merged key — the PR1 caveat is documented, not merged:
        # a patch/beacon partial POST must never clobber it.
        self.assertNotIn("reminders", common._MERGED_STATE_KEYS)

    def test_reminders_round_trip_old_keys_untouched(self):
        data = dict(common.DEFAULT_STATE)
        data["done"] = {"b001": {"d": "2026-12-01"}}
        # tests entries are {boxId: {completed, correct}} dicts —
        # a plain number is dropped by _sanitize_tests_entries.
        data["tests"] = {"b001": {"completed": 12, "correct": 8}}
        data["examResults"] = {"maz-4": {"taraz": 7411}}
        data["reminders"] = {
            "lit": [{"id": "rem-x1", "title": "آرایه‌های ادبی",
                     "desc": "تشبیه و استعاره", "date": "2026-12-05",
                     "done": False}],
            "arb": [],
            "chem": [{"id": "rem-x2", "title": "جدول تناوبی",
                      "desc": "", "date": None, "done": True}],
        }
        server.save_state(data)
        loaded = server.load_state()
        self.assertEqual(loaded["reminders"], data["reminders"])
        # The pre-existing keys are byte-identical after the write.
        self.assertEqual(loaded["done"], {"b001": {"d": "2026-12-01"}})
        self.assertEqual(loaded["tests"],
                         {"b001": {"completed": 12, "correct": 8}})
        self.assertEqual(loaded["examResults"], {"maz-4": {"taraz": 7411}})

    def test_reminders_old_state_gains_key_on_load(self):
        # An old state file WITHOUT the key gains reminders: {} from
        # DEFAULT_STATE on load — nothing existing is re-shaped.
        data = dict(common.DEFAULT_STATE)
        del data["reminders"]
        data["done"] = {"b007": {"d": "2026-11-24"}}
        server.save_state(data)
        loaded = server.load_state()
        self.assertEqual(loaded["reminders"], {})
        self.assertEqual(loaded["done"], {"b007": {"d": "2026-11-24"}})

    def test_reminders_partial_post_cannot_clobber(self):
        old = dict(common.DEFAULT_STATE)
        old["reminders"] = {"lit": [{"id": "rem-k", "title": "t",
                                     "desc": "", "date": None,
                                     "done": False}]}
        old["done"] = {"b001": {"d": "2026-12-01"}}
        # A patch-only partial body WITHOUT reminders keeps them.
        merged = common.merge_state_update_scoped(
            old, {"done": {"b002": {"d": "2026-12-02"}}}, patch_only=True)
        self.assertEqual(merged["reminders"], old["reminders"])
        # A beacon-only partial body also ignores the key entirely.
        merged = common.merge_state_update_scoped(
            old, {"reminders": {}, "done": {"b003": {"d": "2026-12-03"}}},
            beacon_only=True)
        self.assertEqual(merged["reminders"], old["reminders"])
        # A full body WITH reminders applies them (genuine edit).
        merged = common.merge_state_update_scoped(
            old, {"reminders": {"lit": []}, "done": {}}, patch_only=False)
        self.assertEqual(merged["reminders"], {"lit": []})

    # ---------- tab wiring: follows the existing architecture ----------
    def test_tab_wiring(self):
        js = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        m = re.search(r"const TABS = \[([^\]]+)\];", js)
        self.assertIsNotNone(m)
        tabs = re.findall(r'"(\w+)"', m.group(1))
        self.assertEqual(len(tabs), 12)
        self.assertIn("reminders", tabs)
        self.assertIn('data-tab="reminders"', html)
        self.assertIn('data-i18n="tabReminders"', html)
        self.assertIn('<section id="tab-reminders" hidden>', html)
        self.assertIn('if (currentTab === "reminders") renderReminders();', js)
        self.assertIn("function renderReminders() {", js)
        # The class tab's switchTab fix is intact: the canonical TABS
        # list (not a hardcoded list) drives the un-hide.
        self.assertIn("TABS.forEach(n => {", js)

    def test_subject_list_exactly_three(self):
        js = self._read(os.path.join("public", "app.js"))
        m = re.search(r"const REMINDER_SUBJECTS = \[(.*?)\];", js, re.S)
        self.assertIsNotNone(m)
        ids = re.findall(r'id: "(\w+)"', m.group(1))
        self.assertEqual(ids, ["lit", "arb", "chem"])
        # The cards render by looping the list — no hardcoded triple.
        self.assertIn("REMINDER_SUBJECTS.map(s =>", js)
        self.assertIn("REMINDER_SUBJECTS.forEach(s =>", js)
        # No fourth subject anywhere in the reminders code.
        self.assertNotIn('"bio"', js)
        html = self._read(os.path.join("public", "index.html"))
        self.assertEqual(html.count('data-tab="reminders"'), 1)

    # ---------- client markers: CRUD + done + persistence path ----------
    def test_client_markers(self):
        js = self._read(os.path.join("public", "app.js"))
        for marker in ("function remindersState() {",
                       "function remList(subjId) {",
                       "function newRemId() {",
                       "function renderReminders() {",
                       "function wireRemindersOnce() {",
                       "async function remDelete(id, subjId) {",
                       "data-rem-open", "data-rem-back", "data-rem-add",
                       "data-rem-edit", "data-rem-del", "data-rem-done",
                       "data-rem-form", "data-rem-cancel",
                       "emptyStateHtml({ title: t(\"remEmpty\")",
                       "if (!await confirmModal(t(\"remDeleteConfirm\"))) return;",
                       "gregToJalali(r.date).text",
                       "t(\"remCount\", { n: FA(remaining) })",
                       "t(\"remAllDone\")"):
            self.assertIn(marker, js, marker)
        # Every mutation saves through the normal full-state path
        # (toggle, submit, delete — three save+render pairs).
        self.assertEqual(len(re.findall(
            r"saveState\(\);\n +renderReminders\(\);", js)), 3)

    # ---------- CSS: shared tokens, 3-column cards, responsive ----------
    def test_css_markers(self):
        css = self._read(os.path.join("public", "styles.css"))
        for marker in (".rem-cards { display: grid; grid-template-columns: repeat(3, 1fr);",
                       ".rem-card {", ".rem-card-title {",
                       ".rem-row {", ".rem-form {",
                       ".rem-done {", ".rem-all-done {",
                       "@media (max-width: 900px) { .rem-cards { grid-template-columns: 1fr; } }"):
            self.assertIn(marker, css, marker)
        # The reminders block uses tokens only — no literal font sizes.
        start = css.index("/* ---------- Reminders tab (v1.11.90) ---------- */")
        block = css[start:]
        self.assertNotRegex(block, r"font-size: \d+px")


class TestChemContent_1191(unittest.TestCase):
    """v1.11.91 — Chemistry content inside the Reminders tab (user spec
    3 Dec 00:12). Three categories inside the Chemistry panel only:
    periodic table (118 elements, real 18-column grid, search + select),
    monoatomic ions (35 Tier A, one row per charge), polyatomic ions
    (23 Tier A with tips). Scope: official Konkur 1406 (Sanjesh منابع
    20 Mehr 1405); the 1406 deletions list is not published yet, so the
    1405 list is unconfirmed and NOT seeded — Tier A only, exactly as
    listed in ~/workspace/.scratch/konkur1406-chem-scope.md. Reference
    data ships in public/chem-data.js and is NEVER written to
    state.json; state.reminders is untouched.
    """

    CHEM_KEYS = ("chemCatPeriodic", "chemCatMono", "chemCatPoly",
                 "chemSearchPh", "chemSelHint", "chemGroup", "chemPeriod",
                 "chemBlock", "chemLanthanides", "chemActinides",
                 "chemIonName",
                 "chemIonSym", "chemCharge", "chemElement", "chemFormula",
                 "chemScopeNote",
                 "chemNoResults")
    # Tier B / excluded items — asserted ABSENT from the seeded data.
    # (N3- is NOT in this list: the monoatomic nitride ion N3- IS Tier
    # A; only the polyatomic azide N3- is excluded, and it is caught by
    # the "آزید" string check below.)
    EXCLUDED_STRINGS = ("Pb4+", "Mn3+", "Co3+", "Au3+", "Au+",
                        "Hg2 2+", "SCN-", "BrO3-", "BrO4-", "IO3-",
                        "S2O3", "MnO4 2-", "Se2-", "C4-", "آزید")

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _chem_arrays(self):
        src = self._read(os.path.join("public", "chem-data.js"))
        out = {}
        for var in ("CHEM_ELEMENTS", "CHEM_MONO_IONS", "CHEM_POLY_IONS"):
            m = re.search(r"const %s = (\[.*?\]);" % var, src, re.S)
            self.assertIsNotNone(m, var)
            out[var] = json.loads(m.group(1))
        return out

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def _i18n_val(self, lang, key):
        src = self._read(os.path.join("public", "i18n.js"))
        seg = src[src.index("  %s: {" % lang):]
        m = re.search(r"^    %s: \"(.*)\",?$" % re.escape(key), seg, re.M)
        self.assertIsNotNone(m, "%s.%s" % (lang, key))
        return m.group(1)

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.91"))
        self.assertGreaterEqual(v["build_date"], "2026-12-03")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # 1530 - 6 removed dead chem* keys + 2 new f-block keys = 1526.
        self.assertGreaterEqual(len(fa), 1526)
        self.assertGreaterEqual(len(en), 1526)
        for marker in ("جدول تناوبی", "chem-data.js", "1526/1526",
                       "Tier A", "93–118", "state.reminders",
                       "CHEM_CATS", "118 elements", "35 monoatomic",
                       "23 polyatomic"):
            self.assertIn(marker, v["notes"])

    def test_i18n_chem_keys_and_values(self):
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        for k in self.CHEM_KEYS:
            self.assertIn(k, fa, k)
            self.assertIn(k, en, k)
        self.assertEqual(self._i18n_val("fa", "chemCatPeriodic"),
                         "جدول تناوبی")
        self.assertEqual(self._i18n_val("fa", "chemCatMono"),
                         "یون‌های تک‌اتمی")
        self.assertEqual(self._i18n_val("fa", "chemCatPoly"),
                         "یون‌های چنداتمی")
        self.assertEqual(self._i18n_val("en", "chemCatPeriodic"),
                         "Periodic table")

    # ---------- the seeded data: exact Tier A counts + shape ----------
    def test_chem_data_counts(self):
        d = self._chem_arrays()
        els, mono, poly = (d["CHEM_ELEMENTS"], d["CHEM_MONO_IONS"],
                           d["CHEM_POLY_IONS"])
        self.assertEqual(len(els), 118)
        self.assertEqual(sorted(e["z"] for e in els), list(range(1, 119)))
        self.assertEqual(len({e["sym"] for e in els}), 118)
        blocks = {}
        for e in els:
            blocks[e["b"]] = blocks.get(e["b"], 0) + 1
        self.assertEqual(blocks, {"s": 14, "p": 36, "d": 38, "f": 30})
        self.assertEqual(len(mono), 35)
        self.assertEqual(sum(1 for m in mono if m["chg"] > 0), 26)
        self.assertEqual(sum(1 for m in mono if m["chg"] < 0), 9)
        self.assertEqual(len(poly), 23)

    def test_chem_data_spot_checks(self):
        d = self._chem_arrays()
        els = {e["z"]: e for e in d["CHEM_ELEMENTS"]}
        self.assertEqual(els[1], {"z": 1, "sym": "H", "fa": "هیدروژن",
                                  "en": "Hydrogen", "g": 1, "p": 1,
                                  "b": "s"})
        self.assertEqual(els[2]["g"], 18)
        self.assertEqual(els[26], {"z": 26, "sym": "Fe", "fa": "آهن",
                                   "en": "Iron", "g": 8, "p": 4,
                                   "b": "d"})
        self.assertEqual(els[118], {"z": 118, "sym": "Og",
                                    "fa": "اوگانسون", "en": "Oganesson",
                                    "g": 18, "p": 7, "b": "p"})
        # La/Ac are group 3 in the main grid; the rest of the f-block
        # has no group ("—" -> null).
        self.assertEqual(els[57]["g"], 3)
        self.assertEqual(els[89]["g"], 3)
        self.assertIsNone(els[58]["g"])
        self.assertIsNone(els[103]["g"])
        for e in els.values():
            self.assertTrue(e["fa"] and e["en"] and e["sym"])
            self.assertTrue(e["g"] is None or 1 <= e["g"] <= 18)
            self.assertTrue(1 <= e["p"] <= 7)
            self.assertIn(e["b"], "spdf")
        mono = {(m["sym"]): m for m in d["CHEM_MONO_IONS"]}
        # Multi-charge ions are separate rows per charge.
        self.assertEqual(mono["Fe2+"]["chg"], 2)
        self.assertEqual(mono["Fe3+"]["chg"], 3)
        self.assertEqual(mono["Cu+"]["chg"], 1)
        self.assertEqual(mono["Cu2+"]["chg"], 2)
        self.assertEqual(mono["Sn4+"]["chg"], 4)
        self.assertEqual(mono["Al3+"]["chg"], 3)
        self.assertEqual(mono["N3-"]["chg"], -3)
        self.assertEqual(mono["N3-"]["el"], "نیتروژن")
        self.assertEqual(mono["O2-"]["chg"], -2)
        for m in d["CHEM_MONO_IONS"]:
            self.assertTrue(m["name"] and m["sym"] and m["el"])
            self.assertIsInstance(m["chg"], int)
            self.assertNotEqual(m["chg"], 0)
        poly = {p["formula"]: p for p in d["CHEM_POLY_IONS"]}
        self.assertEqual(poly["NH4+"]["chg"], 1)
        self.assertEqual(poly["MnO4-"]["chg"], -1)
        self.assertEqual(poly["Cr2O7 2-"]["chg"], -2)
        self.assertEqual(poly["PO4 3-"]["chg"], -3)
        self.assertEqual(poly["ClO4-"]["chg"], -1)
        self.assertEqual(poly["HSO4-"]["chg"], -1)
        self.assertEqual(poly["H2PO4-"]["chg"], -1)
        for p in d["CHEM_POLY_IONS"]:
            self.assertTrue(p["name"] and p["formula"] and p["fa"])
            self.assertTrue(p["tip"], p["formula"])
            self.assertIsInstance(p["chg"], int)

    def test_excluded_items_absent(self):
        src = self._read(os.path.join("public", "chem-data.js"))
        for s in self.EXCLUDED_STRINGS:
            self.assertNotIn(s, src, s)
        # No electron-configuration field anywhere in the DATA objects.
        d = self._chem_arrays()
        for e in d["CHEM_ELEMENTS"]:
            self.assertEqual(set(e), {"z", "sym", "fa", "en", "g", "p",
                                      "b"})
        for m in d["CHEM_MONO_IONS"]:
            self.assertEqual(set(m), {"name", "sym", "chg", "el"})
        for p in d["CHEM_POLY_IONS"]:
            self.assertEqual(set(p), {"name", "formula", "chg", "fa",
                                      "tip"})

    # ---------- wiring: static data file, no state.json involvement ----------
    def test_wiring(self):
        js = self._read(os.path.join("public", "app.js"))
        html = self._read(os.path.join("public", "index.html"))
        rel_tree = ast.parse(self._read(os.path.join(
            "tools", "make_release.py")))
        app_files = set()
        for node in rel_tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name) \
                    and node.targets[0].id == "APP_FILES":
                app_files = {e.value for e in node.value.elts
                             if isinstance(e, ast.Constant)}
        self.assertIn("public/chem-data.js", app_files)
        # Loaded before app.js, so the data exists at boot.
        self.assertLess(html.index('<script src="chem-data.js">'),
                        html.index('<script src="app.js">'))
        m = re.search(r"const CHEM_CATS = \[(.*?)\];", js, re.S)
        self.assertIsNotNone(m)
        ids = re.findall(r'id: "(\w+)"', m.group(1))
        self.assertEqual(ids, ["periodic", "mono", "poly"])
        for marker in ("function chemElements() {",
                       "function chemMono() {",
                       "function chemPoly() {",
                       "function ptPos(el) {",
                       "function chemSectionsHtml() {",
                       "function chemSectionHtml(cat) {",
                       "function chemResultsHtml(cat) {",
                       "function chemRefreshDetail() {",
                       "chemResults-periodic", "data-chem-el",
                       "data-chem-search",
                       'typeof CHEM_ELEMENTS !== "undefined"',
                       "chemSectionsHtml()"):
            self.assertIn(marker, js, marker)
        # The chemistry code never saves state and never touches
        # state.reminders — it only reads the static reference data.
        # (Slice from the first code line: the header comment above
        # names state.reminders.chem in prose, which is documentation,
        # not a data write.)
        start = js.index("const CHEM_CATS = [")
        block = js[start:js.index("function renderRemaining() {", start)]
        self.assertNotIn("saveState(", block)
        self.assertNotIn("state.reminders", block)
        # The reference data is not a server concern: no Python file
        # mentions it.
        for rel in ("server.py", "srv/common.py", "srv/repository.py"):
            self.assertNotIn("CHEM_", self._read(rel), rel)

    def test_css_markers(self):
        css = self._read(os.path.join("public", "styles.css"))
        for marker in (".chem-section {",
                       ".pt-scroll {",
                       ".pt-grid { display: grid; grid-template-columns: repeat(18, 1fr);",
                       ".pt-cell {", ".pt-name {", ".pt-marker {",
                       ".pt-f-metal {", ".pt-f-metalloid {",
                       ".pt-f-nonmetal {", ".pt-detail-card {",
                       ".chem-table-wrap {", ".chem-val {",
                       ".chem-row-mono { grid-template-columns: 2fr 1fr 0.6fr;",
                       ".chem-row-poly { grid-template-columns: 1.4fr 1.2fr 0.6fr;",
                       ".chem-table {", "--pt-metal:", "--pt-metalloid:",
                       "--pt-nonmetal:"):
            self.assertIn(marker, css, marker)
        # The chemistry block uses tokens only — no literal font sizes.
        start = css.index("/* ---------- Chemistry content (v1.11.91, grid fix v1.11.92) ---------- */")
        block = css[start:]
        self.assertNotRegex(block, r"font-size: \d+px")

    def test_reminders_intact(self):
        js = self._read(os.path.join("public", "app.js"))
        m = re.search(r"const REMINDER_SUBJECTS = \[(.*?)\];", js, re.S)
        self.assertIsNotNone(m)
        ids = re.findall(r'id: "(\w+)"', m.group(1))
        self.assertEqual(ids, ["lit", "arb", "chem"])
        self.assertIn("function renderReminders() {", js)
        m = re.search(r"const TABS = \[([^\]]+)\];", js)
        self.assertIsNotNone(m)
        tabs = re.findall(r'"(\w+)"', m.group(1))
        self.assertEqual(len(tabs), 12)
        self.assertIn("reminders", tabs)


class TestChemGrid_1192(unittest.TestCase):
    """v1.11.92 — Chemistry section UI fix (user spec 3 Dec 01:59).
    ROOT CAUSE of the 1.11.91 bug: the element cells carried inline
    grid-row/grid-column, but they were rendered inside the plain
    #chemResults block — the .pt-grid class (display:grid, 18
    columns) was defined in styles.css and NEVER applied to any
    container, so the inline placement was inert and the browser laid
    the elements out as a sequential list. The fix renders the cells
    inside the real .pt-grid container. The category cards +
    click-to-open navigation are gone: the three sections render
    STACKED in the Chemistry panel (periodic table, monoatomic ions,
    polyatomic ions), each ion table has exactly three columns, and
    the f-block sits below the main grid with marker cells + row
    labels. Data and scope are unchanged (118/35/23 Tier A); the
    reminders logic and storage are untouched.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _chem_arrays(self):
        src = self._read(os.path.join("public", "chem-data.js"))
        out = {}
        for var in ("CHEM_ELEMENTS", "CHEM_MONO_IONS", "CHEM_POLY_IONS"):
            m = re.search(r"const %s = (\[.*?\]);" % var, src, re.S)
            self.assertIsNotNone(m, var)
            out[var] = json.loads(m.group(1))
        return out

    # ---------- canonical version + i18n pins (M3, relative) ----------
    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.92"))
        self.assertGreaterEqual(v["build_date"], "2026-12-03")
        for marker in ("ROOT CAUSE", ".pt-grid", "18 columns",
                       "1526/1526", "لانتانیدها", "اکتینیدها",
                       "۵۷–۷۱", "۸۹–۱۰۳", "stacked",
                       "نام عنصر | نماد یون | بار",
                       "نام یون | فرمول | بار"):
            self.assertIn(marker, v["notes"])

    # ---------- the root cause is gone: the grid class is applied ----------
    def test_grid_container_applied(self):
        js = self._read(os.path.join("public", "app.js"))
        # The periodic section renders the .pt-grid container and the
        # cells inside it — the 1.11.91 code had no such container.
        self.assertIn('<div class="pt-scroll"><div class="pt-grid" '
                      'id="chemResults-periodic">', js)
        self.assertIn('class="pt-grid"', js)
        self.assertNotIn('id="chemResults"', js)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".pt-grid { display: grid; "
                      "grid-template-columns: repeat(18, 1fr);", css)
        self.assertIn(".pt-scroll { overflow-x: auto; }", css)
        self.assertIn("min-width: 900px;", css)

    # ---------- placement: every element at its real group/period ----------
    def test_grid_placement_from_data(self):
        js = self._read(os.path.join("public", "app.js"))
        d = self._chem_arrays()
        els = {e["z"]: e for e in d["CHEM_ELEMENTS"]}
        # ptPos: the whole f-block goes to rows 9/10, 15 cells each
        # starting at column 4 (La 57 -> (9,4), Lu 71 -> (9,18),
        # Ac 89 -> (10,4), Lr 103 -> (10,18)); everything else sits
        # at (period, group) from the data.
        m = re.search(r"function ptPos\(el\) \{(.*?)\n\}", js, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        self.assertIn('if (el.b === "f") {', body)
        self.assertIn("c: 4 + (el.z - (el.p === 6 ? 57 : 89))", body)
        self.assertNotIn('el.z !== 57', body)
        # The render emits inline grid-row/grid-column per cell.
        self.assertIn("style=\"grid-row:' + pos.r + ';grid-column:' "
                      "+ pos.c + '\"", js)
        # Spot-check the data behind the placement: H (1,1), He (1,18),
        # Og (7,18); the f-block has no group in the main grid except
        # La/Ac, which are markers there, not element cells.
        self.assertEqual((els[1]["p"], els[1]["g"]), (1, 1))
        self.assertEqual((els[2]["p"], els[2]["g"]), (1, 18))
        self.assertEqual((els[118]["p"], els[118]["g"]), (7, 18))
        self.assertEqual(els[57]["g"], 3)
        self.assertEqual(els[89]["g"], 3)

    def test_fblock_markers_and_labels(self):
        js = self._read(os.path.join("public", "app.js"))
        # Marker cells in the main grid at the La/Ac positions, in the
        # metal family colour (lanthanides/actinides are metals), plus
        # the row labels on the f-rows.
        self.assertIn('class="pt-flabel pt-marker pt-f-metal" '
                      'style="grid-row:6;grid-column:3">۵۷–۷۱</div>', js)
        self.assertIn('class="pt-flabel pt-marker pt-f-metal" '
                      'style="grid-row:7;grid-column:3">۸۹–۱۰۳</div>', js)
        self.assertIn('class="pt-flabel pt-rowlabel" '
                      'style="grid-row:9;grid-column:3">\' + '
                      'esc(t("chemLanthanides")) + \'</div>', js)
        self.assertIn('class="pt-flabel pt-rowlabel" '
                      'style="grid-row:10;grid-column:3">\' + '
                      'esc(t("chemActinides")) + \'</div>', js)
        # The old 1.11.91 labels (rows 9/10, column 3, plain) are gone.
        self.assertNotIn('style="grid-row:9;grid-column:3">57–71</div>',
                         js)
        # La/Ac are element cells in the f-rows, not in the main grid:
        # ptPos returns a row-9/10 position for EVERY f-block element.
        self.assertNotIn('el.z !== 57 && el.z !== 89', js)

    def test_cells_carry_name(self):
        js = self._read(os.path.join("public", "app.js"))
        # Each element cell shows atomic number + symbol + Persian name.
        self.assertIn('<span class="pt-z">', js)
        self.assertIn('<span class="pt-sym" dir="ltr">', js)
        self.assertIn('<span class="pt-name">', js)
        self.assertIn("esc(el.fa) + '</span></button>'", js)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".pt-name {", css)
        self.assertIn("text-overflow: ellipsis;", css)

    # ---------- the two ion tables: exactly three columns each ----------
    def test_mono_table_three_columns(self):
        js = self._read(os.path.join("public", "app.js"))
        m = re.search(r"function chemMonoTableHtml\(list\) \{(.*?)\n\}",
                      js, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        # Columns: نام عنصر | نماد یون | بار — nothing else.
        self.assertIn('t("chemElement")', body)
        self.assertIn('t("chemIonSym")', body)
        self.assertIn('t("chemCharge")', body)
        self.assertNotIn('t("chemIonName")', body)
        self.assertNotIn('chemCations', body)
        self.assertNotIn('chemAnions', body)
        # One table for all 35 rows (no cation/anion split).
        self.assertNotIn("chem-subhead", js)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".chem-row-mono { grid-template-columns: "
                      "2fr 1fr 0.6fr; }", css)

    def test_poly_table_three_columns(self):
        js = self._read(os.path.join("public", "app.js"))
        m = re.search(r"function chemPolyTableHtml\(list\) \{(.*?)\n\}",
                      js, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        # Columns: نام یون | فرمول | بار — nothing else.
        self.assertIn('t("chemIonName")', body)
        self.assertIn('t("chemFormula")', body)
        self.assertIn('t("chemCharge")', body)
        self.assertNotIn('t("chemFaName")', body)
        self.assertNotIn('t("chemTip")', body)
        # Formula and charge are prominent (.chem-val).
        self.assertIn('class="chem-val"', body)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".chem-row-poly { grid-template-columns: "
                      "1.4fr 1.2fr 0.6fr; }", css)
        self.assertIn(".chem-val {", css)

    # ---------- stacked order, no category navigation ----------
    def test_stacked_sections_in_order(self):
        js = self._read(os.path.join("public", "app.js"))
        # The three sections render stacked, in order, above the
        # reminders list; the category cards and the back button are gone.
        self.assertIn("function chemSectionsHtml() {", js)
        self.assertIn("function chemSectionHtml(cat) {", js)
        self.assertIn("CHEM_CATS.map(c => chemSectionHtml(c.id))", js)
        self.assertIn("chemSectionsHtml()", js)
        self.assertNotIn("chemCatCardsHtml", js)
        self.assertNotIn("chemCatViewHtml", js)
        self.assertNotIn("remChemCat", js)
        self.assertNotIn("data-rem-chem-cat", js)
        self.assertNotIn("data-rem-chem-back", js)
        self.assertNotIn(".rem-chem-cats", js)
        # Section order is the CHEM_CATS order: periodic, mono, poly.
        m = re.search(r"const CHEM_CATS = \[(.*?)\];", js, re.S)
        self.assertIsNotNone(m)
        ids = re.findall(r'id: "(\w+)"', m.group(1))
        self.assertEqual(ids, ["periodic", "mono", "poly"])
        # Each section has its own search + results container.
        self.assertIn('id="chemResults-\' + cat + \'"', js)
        self.assertIn('data-chem-search="\' + cat + \'"', js)

    def test_narrow_width_scroll_wrappers(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn(".pt-scroll { overflow-x: auto; }", css)
        self.assertIn(".chem-table-wrap { overflow-x: auto; }", css)
        self.assertIn(".chem-table {", css)
        self.assertIn("min-width: 540px;", css)

    # ---------- reminders module untouched ----------
    def test_reminders_intact(self):
        js = self._read(os.path.join("public", "app.js"))
        m = re.search(r"const REMINDER_SUBJECTS = \[(.*?)\];", js, re.S)
        self.assertIsNotNone(m)
        ids = re.findall(r'id: "(\w+)"', m.group(1))
        self.assertEqual(ids, ["lit", "arb", "chem"])
        self.assertIn("function renderReminders() {", js)
        self.assertIn("function remDelete(id, subjId) {", js)
        # The chemistry block still never saves state and never
        # touches state.reminders.
        start = js.index("const CHEM_CATS = [")
        block = js[start:js.index("function renderRemaining() {", start)]
        self.assertNotIn("saveState(", block)
        self.assertNotIn("state.reminders", block)


class TestDashboardRedesign_1194(unittest.TestCase):
    """v1.11.94 — dashboard-first redesign (Stitch D4, canonical layout).

    Shell + dashboard only: 240px flat sidebar (dashboard-first nav,
    tint-10% active row, Material Symbols), 56px topbar (title + live
    now/next pill + rounded-full pills, overflow menu), fluid 12-col
    dashboard grid 8+4 (KPI hero + queue | timer / next-exam /
    classes+reminders rail). The other 11 tabs' content is untouched.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_version_and_notes(self):
        with open(os.path.join(TREE, "version.json"),
                  encoding="utf-8") as f:
            v = json.load(f)
        self.assertTrue(_version_at_least(v["version"], "1.11.95"))
        self.assertGreaterEqual(v["build_date"], "2026-12-04")
        fa, en = self._i18n_keys()
        self.assertEqual(fa, en)
        # 1688 + 18 net (21 new keys − 4 dead navGroup×3/appLocal) = 1706;
        # P0 desktop lifecycle (5 Dec 2026) adds 1 key (updFrozenDesktop
        # fa+en) = 1707. The assertions below are floors (>=), so the
        # count grows without breaking; the exact 1707/1707 parity is
        # pinned in verify1195.js §2 and the driver.
        self.assertGreaterEqual(len(fa), 1706)
        self.assertGreaterEqual(len(en), 1706)
        for marker in ("1.11.95", "1.11.94", "dashboard-first", "canonical",
                       "Audit UI Batch 8", "LAST batch", "M02",
                       "one-viewport goal decision"):
            self.assertIn(marker, v["notes"])

    def test_shell_tokens(self):
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("--sidebar-w: 240px;", css)
        self.assertIn("--topbar-h: 56px;", css)
        # Flat container-lowest chrome (no gradient) + the new surface.
        self.assertIn("--surface-lowest: #0f0c1b;", css)
        self.assertIn("--surface-lowest: #ffffff;", css)
        self.assertIn("background: var(--surface-lowest);", css)
        # Type scale untouched (L41 pin).
        self.assertIn("--fs-md: 16px;", css)
        self.assertEqual(len(re.findall(r"font-size:\s*\d+px", css)), 0)

    def test_material_symbols_offline(self):
        css = self._read(os.path.join("public", "styles.css"))
        html = self._read(os.path.join("public", "index.html"))
        self.assertIn('font-family: "Material Symbols Rounded";', css)
        self.assertIn('url("fonts/MaterialSymbolsRounded.woff2")', css)
        self.assertNotIn("fonts.googleapis.com", css)
        self.assertNotIn("fonts.googleapis.com", html)
        for lig in ("space_dashboard", "today", "view_week", "school",
                    "history_toggle_off", "assignment", "menu_book",
                    "quiz", "bookmarks", "monitoring", "calendar_month",
                    "settings", "auto_stories", "dock_to_right",
                    "more_vert"):
            self.assertIn(lig, html)
        self.assertTrue(os.path.exists(os.path.join(
            TREE, "public", "fonts", "MaterialSymbolsRounded.woff2")))

    def test_sidebar_dashboard_first_tint_active(self):
        css = self._read(os.path.join("public", "styles.css"))
        html = self._read(os.path.join("public", "index.html"))
        # Dashboard leads the nav; group labels are gone (v1.11.95,
        # Audit UI 1204 gap 16 — Stitch has none).
        self.assertLess(html.index('data-tab="dashboard"'),
                        html.index('data-tab="today"'))
        for grp in ("navGroupDaily", "navGroupContent",
                    "navGroupAnalysisSystem"):
            self.assertNotIn('data-i18n="%s"' % grp, html)
        # Tint-10% active row, primary text — no filled pill, no bar.
        m = re.search(r"\.nav-item\.active \{([^}]*)\}", css)
        self.assertIsNotNone(m)
        self.assertIn("background: var(--nav-active-soft);", m.group(1))
        self.assertIn("color: var(--accent-text);", m.group(1))
        self.assertNotIn("background: var(--accent);", m.group(1))
        self.assertNotIn("border-inline-start", m.group(1))
        # Collapse button keeps its id; the icon is a ligature now.
        self.assertIn('id="sideCollapseBtn"', html)
        self.assertIn("dock_to_right", html)

    def test_topbar_title_pill_menu(self):
        html = self._read(os.path.join("public", "index.html"))
        app = self._read(os.path.join("public", "app.js"))
        for node in ('id="topbarTitle"', 'id="topNowNext"',
                     'id="topMoreBtn"', 'id="topMoreMenu"',
                     'id="globalSearch"', 'id="calSyncPill"',
                     'id="savedPill"', 'id="backupPill"',
                     'id="statsBtn"', 'id="shortcutsBtn"',
                     'id="themeBtn"', 'id="langBtn"',
                     'id="summaryLine"', 'id="timerChip"'):
            self.assertIn(node, html)
        # The relocated controls live inside the overflow menu now.
        menu = html[html.index('id="topMoreMenu"'):]
        for node in ('id="savedPill"', 'id="backupPill"',
                     'id="statsBtn"', 'id="shortcutsBtn"'):
            self.assertIn(node, menu)
        self.assertIn("function updateTopbarTitle(", app)
        self.assertIn("function updateTopNowNext(", app)
        self.assertIn("function wireTopMore() {", app)

    def test_dashboard_grid_and_rail(self):
        css = self._read(os.path.join("public", "styles.css"))
        html = self._read(os.path.join("public", "index.html"))
        app = self._read(os.path.join("public", "app.js"))
        for node in ('id="dashKpis"', 'id="dashQueue"',
                     'id="dashTimerCard"', 'id="dashNextExam"',
                     'id="dashClassesRem"', 'id="dashTodayLine"',
                     'id="dashStartDay"', 'id="dashWeeklyReport"',
                     'id="dashConnHealth"', 'id="dashRules"',
                     'id="dashGemini"', 'id="dashExams"',
                     'id="dashNext3"'):
            self.assertIn(node, html)
        self.assertIn(".dash-grid {", css)
        self.assertIn("grid-template-columns: repeat(12, minmax(0, 1fr));", css)
        self.assertIn(".dash-main { grid-column: span 8;", css)
        self.assertIn(".dash-rail { grid-column: span 4;", css)
        self.assertIn("body.tab-dashboard [id=\"main\"] { max-width: none;", css)
        for fn in ("function renderDashKpis(", "function renderDashQueue(",
                   "function renderDashTimerCard(",
                   "function renderDashNextExamCard(",
                   "function renderDashClassesRem(",
                   "function dashWeekBarsHtml("):
            self.assertIn(fn, app)
        # The old 4-equal-KPI row and the filled-pill verdict KPI are
        # gone from the renderer; the verdict lives in the rail card.
        self.assertNotIn('value: FA(doneToday.length) + " / " + FA(todayList.length),\n        sub: fmtDurationFa', app)
        self.assertIn("nextExamVerdictText(ex)", app)
        # Dashboard sections below the grid are all still present.
        for sec in ("dashExamWeek", "dashYesterday", "dashFatigue",
                    "dashExamNight"):
            self.assertIn('id="%s"' % sec, html)

    def test_new_i18n_keys(self):
        fa, en = self._i18n_keys()
        for k in ("topMoreLabel", "dqHeroTitle", "dqHeroCap",
                  "dqHeroUseful", "dqHeroOfTotal", "dqTestTitle",
                  "dqTestCount", "dqClassTime", "dqRhythmTitle",
                  "dqRhythmDone", "dqQueueTitle", "dqQueueAll",
                  "dqQueueEmpty", "dqRunning", "dqQueued", "dqDone",
                  "dqBookTests", "dqTimerTitle", "dqTimerNoTimer",
                  "dqTimerRecord", "dqTimerPause", "dqTimerResume",
                  "dqExamTitle", "dqExamNext", "dqExamBudget",
                  "dqExamNone", "dqClassesTitle", "dqClassesNone",
                  "dqRemTitle", "dqErrNb", "dqRemCount"):
            self.assertIn(k, fa)
            self.assertIn(k, en)

    def test_data_files_untouched(self):
        import hashlib
        expect = {
            "data.json": "fe48ce53f7afabd4fb6c932aae8c6f0bdbd8219ccf5392e8f76edcfa058e683a",
            "public/testbook-seed.json": "bcf9a26e82a9900ce8e729f2f9f7dc87eada5996fcb67fe36ba9732d1c2f92c8",
            "public/testbook.json": "bcf9a26e82a9900ce8e729f2f9f7dc87eada5996fcb67fe36ba9732d1c2f92c8",
            "server.py": "29363212469081da795857f518a8396915aced47fa76226eee912d1c1f6aa896",  # 1.11.103 (10 Dec 2026): startup-architecture fix — listener first (_serve_thread) + exclusive bind (_StudyFlowHTTPServer, _classify_pre_bind_probe) + dead-token early return in push_to_google; data files unchanged
        }
        for rel, h in expect.items():
            got = hashlib.sha256(open(os.path.join(TREE, rel), "rb").read()).hexdigest()
            self.assertEqual(got, h, rel)


class TestRollout1194(unittest.TestCase):
    """v1.11.94 — full rollout of the remaining 11 tabs (Stitch D4).

    Today, Program, Classes, Backlog, Assignments, Test Books, Exams,
    Reminders, Analytics, Calendar, Settings — each in the dashboard's
    visual language (12-col grid, sf-* components, both themes), with
    all behaviour preserved. Also pins the font flash fix and the
    L41 fixture resolution.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def _i18n_keys(self):
        src = self._read(os.path.join("public", "i18n.js"))
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        return get(fa), get(en)

    def test_rollout_containers(self):
        html = self._read(os.path.join("public", "index.html"))
        for node in ("id=\"todayStats\"", "id=\"todayChips\"",
                     "id=\"todayTimerCard\"", "id=\"todayQuickCard\"",
                     "id=\"todayReviewCard\"",
                     "id=\"progViewWeek\"", "id=\"progViewMonth\"",
                     "id=\"progRangeTxt\"", "id=\"progWeekView\"",
                     "id=\"progWeekGrid\"", "id=\"progWeekLabel\"",
                     "id=\"asgFeatured\"", "id=\"asgErrRail\"",
                     "id=\"remToolbar\"", "id=\"remWeekRail\"",
                     "id=\"examHero\"", "id=\"examChips\"",
                     "id=\"examTableCard\"", "id=\"examTableWrap\"",
                     "id=\"calSyncStrip\"", "id=\"calMonthTitle\"",
                     "id=\"calMonthPrev\"", "id=\"calMonthNext\"",
                     "id=\"calMonthToday\"", "id=\"calMonthGrid\"",
                     "id=\"setSyncCard\"", "id=\"setSyncPill\"",
                     "id=\"setSyncAccount\"", "id=\"setSyncOpenBtn\"",
                     "id=\"anSummary\"", "id=\"tbRail\""):
            self.assertIn(node, html, node)

    def test_rollout_css(self):
        css = self._read(os.path.join("public", "styles.css"))
        for sel in (".sf-grid {", ".sf-main {", ".sf-rail {",
                    ".sf-chip {", ".sf-table {", ".sf-pill {",
                    ".wk-grid {", ".wk-box {", ".tb-ws {",
                    ".tb-rail-row {", ".ex-hero {", ".cm-grid {",
                    ".an-sum-grid {", ".an-sum-main {",
                    ".past-day-jump {", ".asg-featured {",
                    ".asg-parts {", ".tb-selbar {",
                    ".book-section-row.bsr-selected {",
                    ".bsr-model {", ".chem-ion-2col {",
                    ".pt-legend {", ".cal-sync-strip {",
                    ".set-pair {", ".rem-week-card {",
                    ".ms-loading .ms {", ".progress > span {",
                    ".an-bar-c {"):
            self.assertIn(sel, css, sel)
        # No literal font-size anywhere (L41 pin).
        self.assertEqual(len(re.findall(r"font-size:\s*\d+px", css)), 0)

    def test_rollout_js_functions(self):
        app = self._read(os.path.join("public", "app.js"))
        for fn in ("function renderToday1194(", "function renderTodayStats(",
                   "function renderTodayChips(", "function renderTodayRail(",
                   "function renderTodayQuick(", "function renderTodayReview(",
                   "function boxBookLineHtml(", "function renderProgToolbar(",
                   "function renderProgWeek(", "function wireProgViewOnce(",
                   "function renderClsStats(", "function renderRemToolbar(",
                   "function renderRemRail(", "function renderAsgFeatured(",
                   "function renderAsgErrRail(", "function renderTbRail(",
                   "function tbToggleSelect(", "function tbPrefillAssignment(",
                   "function subjectForBook(", "function renderExamHero(",
                   "function renderExamChips(", "function renderExamTable(",
                   "function renderCalMonthView(", "function renderCalSyncStrip(",
                   "function wireCalMonthOnce(", "function renderSetSyncCard(",
                   "function wireSetSyncOnce("):
            self.assertIn(fn, app, fn)
        an = self._read(os.path.join("public", "analytics.js"))
        for fn in ("function anRenderSummary(", "function anGroupedBars3("):
            self.assertIn(fn, an, fn)

    def test_rollout_hooks(self):
        app = self._read(os.path.join("public", "app.js"))
        an = self._read(os.path.join("public", "analytics.js"))
        for call in ("wireProgViewOnce();", "renderProgToolbar();",
                     "renderProgWeek();", "renderClsStats();",
                     "renderRemToolbar();", "renderRemRail();",
                     "renderAsgFeatured();", "renderAsgErrRail();",
                     "renderTbRail();", "renderExamHero();",
                     "renderExamChips();", "renderExamTable();",
                     "renderCalMonthView();", "renderCalSyncStrip();",
                     "renderSetSyncCard();"):
            self.assertIn(call, app, call)
        self.assertIn("anRenderSummary(list, agg);", an)

    def test_rollout_i18n_keys(self):
        fa, en = self._i18n_keys()
        for k in ("tdStatCap", "tdStatCapSub", "tdStatUseful", "tdStatEff",
                  "tdStatBoxes", "tdStatBoxesSub", "tdStatOverdue",
                  "tdStatOverdueSub", "tdChipAll", "tdChipRunning",
                  "tdChipRemaining", "tdChipDone", "tdColTitle", "tdColTime",
                  "tdColReal", "tdColUseful", "tdColStatus", "tdQuickTitle",
                  "tdQuickReal", "tdQuickUseful", "tdQuickSave", "tdQuickBox",
                  "tdQuickNoBox", "tdQuickNote", "tdReviewTitle",
                  "tdReviewErrNb", "tdReviewDue", "tdReviewNextClass",
                  "tdReviewNone", "tdBookFrom",
                  "progViewWeek", "progViewMonth", "progWizardBtn",
                  "progRange", "progLegendStudy", "progLegendClass",
                  "progLegendTest", "progLegendReview", "progWeekCap",
                  "progExamDay",
                  "clsStTotal", "clsStLive", "clsStOffline", "clsStWatch",
                  "clsStReview", "clsStTotalSub", "clsStReviewSub",
                  "remToolbarBulk", "remToolbarNote", "remJumpDay",
                  "remWeekTitle", "remWeekView", "remWeekDone", "remWeekUseful",
                  "asgFeaturedDue", "asgFeaturedNew", "asgErrTitle",
                  "asgErrReviewed", "asgErrNone", "asgErrOpen",
                  "tbSelMode", "tbSelExit", "tbSelCount", "tbSelCreate",
                  "tbSelClear", "tbSelHint", "tbChapterTotalBtn",
                  "tbModelLabel", "tbModelNone", "tbModelEdu", "tbModelTimed",
                  "tbModelMixed", "tbModelReview", "tbTaskFromSection",
                  "exHeroBudget", "exHeroViewBudget", "exChipAll",
                  "exChipUpcoming", "exChipHeld", "exTblTitle", "exTblDate",
                  "exTblSubjects", "exTblReady", "exTblStatus",
                  "exStatusNear", "exStatusPlanned", "exStatusDone", "exScore",
                  "remRemaining", "remDoneCount", "remOpenChem",
                  "chemLegendS", "chemLegendP", "chemLegendD", "chemLegendF",
                  "chemLegendMetal", "chemLegendMetalloid",
                  "chemLegendNonmetal",
                  "calStripIcs", "calStripOAuth", "calStripLast", "calStripNever",
                  "setSyncTitle", "setSyncOpen", "setSyncIcs", "setSyncLast",
                  "anSumTotal", "anSumTotalSub", "anSumUseful",
                  "anSumUsefulSub", "anSumTests", "anSumTestsCount",
                  "anSumTestsSub", "anSumCompletion", "anSumCompletionSub",
                  "anSumWeekTitle", "anSumInsights", "anSumInsightsAll",
                  "anSumDist", "anSumStatus", "anSumStatusLine",
                  "anSumRange7", "anSumRange30", "anSumSessions",
                  "anSumUsefulLbl", "anSumTestLbl", "anSumClassLbl"):
            self.assertIn(k, fa, k)
            self.assertIn(k, en, k)
        # No exact-count pin (test_no_absolute_pins_remain policy):
        # the floor matches test_version_and_notes (1688 = 1564 + 124).
        self.assertGreaterEqual(len(fa), 1688)
        self.assertEqual(fa, en)

    def test_rollout_ms_loading(self):
        html = self._read(os.path.join("public", "index.html"))
        app = self._read(os.path.join("public", "app.js"))
        css = self._read(os.path.join("public", "styles.css"))
        # Inline script adds the class before first paint; app.js
        # removes it on fonts.ready + a 2.5 s fallback.
        self.assertIn('document.documentElement.classList.add("ms-loading");', html)
        self.assertIn('document.fonts.ready.then(() => document.documentElement.classList.remove("ms-loading"))', app)
        self.assertIn('setTimeout(() => document.documentElement.classList.remove("ms-loading"), 2500);', app)
        self.assertIn("font-display: block;", css)
        self.assertIn(".ms-loading .ms { visibility: hidden; }", css)

    def test_rollout_data_files_untouched(self):
        import hashlib
        expect = {
            "data.json": "fe48ce53f7afabd4fb6c932aae8c6f0bdbd8219ccf5392e8f76edcfa058e683a",
            "public/data.json": "fe48ce53f7afabd4fb6c932aae8c6f0bdbd8219ccf5392e8f76edcfa058e683a",
            "public/testbook-seed.json": "bcf9a26e82a9900ce8e729f2f9f7dc87eada5996fcb67fe36ba9732d1c2f92c8",
            "public/testbook.json": "bcf9a26e82a9900ce8e729f2f9f7dc87eada5996fcb67fe36ba9732d1c2f92c8",
            "exams.json": "4c9161071ef4b8cd30839782c18249abda9a5ade39c5ccb4e206b231eb54fb46",
            "server.py": "29363212469081da795857f518a8396915aced47fa76226eee912d1c1f6aa896",  # 1.11.103 (10 Dec 2026): startup-architecture fix — listener first (_serve_thread) + exclusive bind (_StudyFlowHTTPServer, _classify_pre_bind_probe) + dead-token early return in push_to_google; data files unchanged
        }
        for rel, h in expect.items():
            got = hashlib.sha256(open(os.path.join(TREE, rel), "rb").read()).hexdigest()
            self.assertEqual(got, h, rel)
        # All 5 test books still present (Stitch shows 3 — the app keeps 5).
        import json
        with open(os.path.join(TREE, "public", "testbook.json"),
                  encoding="utf-8") as f:
            tb = json.load(f)
        self.assertEqual({b["id"] for b in tb["books"]},
                         {"calc", "chem", "phys", "disc", "geom"})

    def test_rollout_l41_fixture(self):
        # Genuine 1.11.86 styles.css, restored from the published
        # 1.11.86 release zip into a durable repo location (not /tmp).
        import hashlib
        p = os.path.join(TREE, "tests", "fixtures", "styles-1.11.86.css")
        self.assertTrue(os.path.exists(p))
        got = hashlib.sha256(open(p, "rb").read()).hexdigest()
        self.assertEqual(got, "5f52279a1f94bfe051dc2e4252f4ed85a8eb4257b0c4067cd20075b8d171b7fd")
        css = self._read(os.path.join("public", "styles.css"))
        self.assertIn("--fs-md: 16px;", css)


class TestTodayTable_1195(unittest.TestCase):
    """v1.11.95 — Audit UI 1204 gaps 1-3 (critical): the real Today
    table, chapter name + test-readiness badge on box cards, and real
    exam readiness percentages.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def test_today_table_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        # The real table, built in renderToday.
        self.assertIn("function todayTableRow(b, idx) {", app)
        self.assertIn('table.className = "td-table";', app)
        self.assertIn("todayTableRow(b, i)", app)
        # The card loop is gone from Today (partCard still serves the
        # Program day list — its other call site stays).
        self.assertNotIn("el.appendChild(partCard(b, i));", app)
        # Status + recorded-time helpers.
        self.assertIn("function todayBoxStatus(b) {", app)
        self.assertIn("function todayRecordedTimesHtml(b) {", app)
        self.assertIn("function isBoxOverdueToday(b) {", app)
        # The shared card builders (the table reuses them).
        self.assertIn("function partCardTopHtml(b, idx) {", app)
        self.assertIn("function partCardCompactHtml(b) {", app)
        self.assertIn("function partCardDetailsHtml(b, idx) {", app)

    def test_today_table_head_removed(self):
        html = self._read(os.path.join("public", "index.html"))
        self.assertNotIn("td-table-head", html)
        css = self._read(os.path.join("public", "styles.css"))
        self.assertNotIn("td-table-head", css)

    def test_today_table_css(self):
        css = self._read(os.path.join("public", "styles.css"))
        for sel in (".td-table {", ".td-row > td {",
                    ".td-details-row.hidden {", ".td-c-timer {",
                    ".td-ready {", ".td-row.next-focus {"):
            self.assertIn(sel, css, sel)

    def test_readiness_badge_markers(self):
        app = self._read(os.path.join("public", "app.js"))
        self.assertIn("function testReadinessState(b) {", app)
        self.assertIn("function testReadinessBadgeHtml(b) {", app)
        self.assertIn('esc(t("tdReadyLabel"))', app)
        src = self._read(os.path.join("public", "i18n.js"))
        for key in ("tdReadyLabel", "tdReadyReady", "tdReadyPartial",
                    "tdReadyNot", "tdColRealUseful", "tdColTimer",
                    "tdStatusActive", "tdStatusOverdue", "tdStatusQueued",
                    "tdStatusDone", "tdEffWord", "tdTypeTest",
                    "tdTypeHomework", "tdTypeStudy", "tdTypeReview"):
            self.assertIn(key + ":", src, key)

    def test_exam_readiness_equal_share(self):
        app = self._read(os.path.join("public", "app.js"))
        # 5th param + box-tick fallback for nolink topics.
        self.assertIn("function budgetTopicProgress(subject, topicName, subtopics, links, ex) {", app)
        self.assertIn("function examWindowBoxState(ex, subject) {", app)
        self.assertIn("function examSubjectMatches(budgetSubject, boxSubject) {", app)
        self.assertIn('bs.split(" و ")[0].trim() === xs', app)
        # Equal-weight share when no question count exists; null only
        # for a budget-less exam (the early `if (!topics.length)
        # return null;` above the return).
        self.assertIn("pct: anyWeight ? Math.round(doneW / totalW * 100) : Math.round(done / counted * 100),", app)


class TestPhase3_1205(unittest.TestCase):
    """Phase 3 (5 Dec 2026) — P2/P3 fixes from the two 1205 audits
    (app + desktop). All server tests run against a port-0 server on
    throwaway data (KONKUR_DATA_DIR set at module import); the fake
    app tree used for DSK-08 lives in a temp dir and update_mod.BASE
    is restored in `finally`."""

    def _serve(self):
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, "http://127.0.0.1:%d" % port

    def _req(self, base, method, path, obj=None, raw=None, headers=None):
        if raw is not None:
            data = raw
        elif obj is not None:
            data = json.dumps(obj, ensure_ascii=False).encode()
        else:
            data = None
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8")
            try:
                return exc.code, json.loads(body)
            except Exception:
                return exc.code, {"_raw": body}

    def _make_zip(self, names, version="1.11.96"):
        bio = io.BytesIO()
        with zipfile.ZipFile(bio, "w") as zf:
            for n in names:
                body = ('{"version": "%s", "build_date": "2026-12-05"}'
                        % version if n == "version.json" else "x")
                zf.writestr(n, body)
        path = os.path.join(tempfile.mkdtemp(), "t.zip")
        with open(path, "wb") as f:
            f.write(bio.getvalue())
        return path

    # -- APP-07 (P3): event date/time converted to Tehran ----------
    def test_app07_api_event_tehran_conversion(self):
        # 10:00 UTC -> 13:30 Tehran, same date.
        self.assertEqual(
            google_sync._api_event_date({"dateTime": "2026-12-04T10:00:00+00:00"}),
            "2026-12-04")
        self.assertEqual(
            google_sync._api_event_time({"dateTime": "2026-12-04T10:00:00+00:00"}),
            "13:30")
        # 23:30 in New York (-05:00) -> 08:00 NEXT day in Tehran:
        # the foreign zone's date (Dec 4) must NOT be reported.
        self.assertEqual(
            google_sync._api_event_date({"dateTime": "2026-12-04T23:30:00-05:00"}),
            "2026-12-05")
        self.assertEqual(
            google_sync._api_event_time({"dateTime": "2026-12-04T23:30:00-05:00"}),
            "08:00")
        # 01:00 at +02:00 -> 02:30 Tehran, same date.
        self.assertEqual(
            google_sync._api_event_time({"dateTime": "2026-12-04T01:00:00+02:00"}),
            "02:30")
        # All-day parts are unchanged.
        self.assertEqual(google_sync._api_event_date({"date": "2026-12-04"}),
                         "2026-12-04")
        self.assertEqual(google_sync._api_event_time({"date": "2026-12-04"}), "")
        # Unparseable input falls back to the raw slice (old behaviour).
        self.assertEqual(google_sync._api_event_date({"dateTime": "not-a-date"}),
                         "not-a-date")
        self.assertEqual(google_sync._api_event_time({"dateTime": "not-a-date"}), "")

    # -- APP-08 (P3): RECURRENCE-ID;RANGE=THISANDFUTURE -------------
    def _ics_master(self):
        return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
                "BEGIN:VEVENT\r\nUID:master1\r\nSUMMARY:Weekly class\r\n"
                "DTSTART:20261124T090000\r\nDTEND:20261124T100000\r\n"
                "RRULE:FREQ=WEEKLY;COUNT=4\r\nEND:VEVENT\r\n")

    def test_app08_thisandfuture_move(self):
        ics = (self._ics_master()
               + "BEGIN:VEVENT\r\nUID:master1\r\n"
               "SUMMARY:Weekly class (moved)\r\n"
               "DTSTART:20261201T110000\r\nDTEND:20261201T120000\r\n"
               "RECURRENCE-ID;RANGE=THISANDFUTURE:20261201T090000\r\n"
               "END:VEVENT\r\nEND:VCALENDAR\r\n")
        evs = {e["uid"]: e for e in google_sync.parse_ics(ics)}
        self.assertEqual(len(evs), 4)
        # Instance before the exception is untouched.
        self.assertEqual(evs["master1#20261124T0900"]["start_dt"].strftime("%H:%M"), "09:00")
        # Target + every later instance shift by +2h and KEEP their
        # instance UIDs (the merge updates the same boxes).
        for uid in ("master1#20261201T0900", "master1#20261208T0900",
                    "master1#20261215T0900"):
            self.assertEqual(evs[uid]["start_dt"].strftime("%H:%M"), "11:00")
            self.assertEqual(evs[uid]["title"], "Weekly class (moved)")

    def test_app08_thisandfuture_cancelled_tail(self):
        ics = (self._ics_master()
               + "BEGIN:VEVENT\r\nUID:master1\r\nSUMMARY:Weekly class\r\n"
               "DTSTART:20261201T090000\r\nDTEND:20261201T100000\r\n"
               "STATUS:CANCELLED\r\n"
               "RECURRENCE-ID;RANGE=THISANDFUTURE:20261201T090000\r\n"
               "END:VEVENT\r\nEND:VCALENDAR\r\n")
        evs = {e["uid"]: e for e in google_sync.parse_ics(ics)}
        self.assertEqual(len(evs), 4)
        self.assertEqual(evs["master1#20261124T0900"]["status"], "confirmed")
        for uid in ("master1#20261201T0900", "master1#20261208T0900",
                    "master1#20261215T0900"):
            self.assertEqual(evs[uid]["status"], "cancelled")

    def test_app08_single_exception_wins_over_thisandfuture(self):
        ics = (self._ics_master()
               + "BEGIN:VEVENT\r\nUID:master1\r\n"
               "SUMMARY:Weekly class (moved)\r\n"
               "DTSTART:20261201T110000\r\nDTEND:20261201T120000\r\n"
               "RECURRENCE-ID;RANGE=THISANDFUTURE:20261201T090000\r\n"
               "END:VEVENT\r\n"
               "BEGIN:VEVENT\r\nUID:master1\r\nSUMMARY:S special\r\n"
               "DTSTART:20261208T150000\r\nDTEND:20261208T160000\r\n"
               "RECURRENCE-ID:20261208T090000\r\n"
               "END:VEVENT\r\nEND:VCALENDAR\r\n")
        evs = {e["uid"]: e for e in google_sync.parse_ics(ics)}
        self.assertEqual(evs["master1#20261201T0900"]["start_dt"].strftime("%H:%M"), "11:00")
        self.assertEqual(evs["master1#20261215T0900"]["start_dt"].strftime("%H:%M"), "11:00")
        # The single-instance exception wins for its own instance.
        self.assertEqual(evs["master1#20261208T0900"]["start_dt"].strftime("%H:%M"), "15:00")
        self.assertEqual(evs["master1#20261208T0900"]["title"], "S special")

    # -- APP-06 (P3): POST /api/shutdown ---------------------------
    def test_app06_shutdown_endpoint(self):
        httpd, base = self._serve()
        try:
            status, body = self._req(base, "GET", "/api/health")
            self.assertEqual(status, 200)
            status, body = self._req(base, "POST", "/api/shutdown", raw=b"")
            self.assertEqual(status, 200)
            self.assertEqual(body, {"ok": True, "stopping": True})
            # The serve thread must actually exit (shutdown is called
            # from the handler's daemon thread, not serve_forever's):
            # a second health probe must fail within 5 s.
            deadline = time.time() + 5
            while time.time() < deadline:
                try:
                    with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
                        r.read()
                except Exception:
                    break
                time.sleep(0.1)
            else:
                self.fail("server still answering 5s after /api/shutdown")
        finally:
            try:
                httpd.server_close()
            except Exception:
                pass

    # -- DSK-07 (P2): health token ---------------------------------
    def test_dsk07_health_token_echo(self):
        httpd, base = self._serve()
        old = os.environ.get("STUDYFLOW_HEALTH_TOKEN")
        try:
            if "STUDYFLOW_HEALTH_TOKEN" in os.environ:
                del os.environ["STUDYFLOW_HEALTH_TOKEN"]
            status, body = self._req(base, "GET", "/api/health")
            self.assertEqual(status, 200)
            self.assertNotIn("token", body)
            os.environ["STUDYFLOW_HEALTH_TOKEN"] = "test-token-123"
            status, body = self._req(base, "GET", "/api/health")
            self.assertEqual(status, 200)
            self.assertEqual(body.get("token"), "test-token-123")
        finally:
            if old is None:
                os.environ.pop("STUDYFLOW_HEALTH_TOKEN", None)
            else:
                os.environ["STUDYFLOW_HEALTH_TOKEN"] = old
            try:
                httpd.server_close()
            except Exception:
                pass

    # -- DSK-08 (P2): backup / restore ------------------------------
    def _fake_tree(self, root, marker):
        for rel in update_mod.UPDATE_REQUIRED:
            p = os.path.join(root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(marker + "\n")
        with open(os.path.join(root, "version.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"version": "1.11.95", "build_date": "2026-12-04"}, f)

    def _tree_marker(self, root):
        with open(os.path.join(root, "server.py"), encoding="utf-8") as f:
            return f.read().strip()

    def test_dsk08_broken_tree_backup_and_restore_snapshot(self):
        fake = tempfile.mkdtemp(prefix="sf-faketree-")
        self._fake_tree(fake, "v1")
        old_base = update_mod.BASE
        update_mod.BASE = fake
        try:
            meta = update_mod.create_code_backup()
            self.assertIn(meta["name"],
                          [b["name"] for b in update_mod.list_code_backups()])
            # Rewrite the tree to v2, then restore v1: a pre-restore
            # snapshot of v2 must appear, so the rollback is reversible.
            before = {b["name"] for b in update_mod.list_code_backups()}
            self._fake_tree(fake, "v2")
            ok, err = update_mod.restore_code_backup(meta["name"])
            self.assertTrue(ok, err)
            self.assertEqual(self._tree_marker(fake), "v1")
            after = {b["name"] for b in update_mod.list_code_backups()}
            new_names = after - before
            self.assertEqual(len(new_names), 1)
            snapshot = new_names.pop()
            # Restoring the snapshot returns the tree to v2.
            ok, err = update_mod.restore_code_backup(snapshot)
            self.assertTrue(ok, err)
            self.assertEqual(self._tree_marker(fake), "v2")
            # A broken tree is never backed up, and a restore over it
            # proceeds WITHOUT a snapshot (nothing valid to preserve).
            os.remove(os.path.join(fake, "srv", "common.py"))
            with self.assertRaises(ValueError):
                update_mod.create_code_backup()
            before = {b["name"] for b in update_mod.list_code_backups()}
            ok, err = update_mod.restore_code_backup(meta["name"])
            self.assertTrue(ok, err)
            self.assertEqual(self._tree_marker(fake), "v1")
            after = {b["name"] for b in update_mod.list_code_backups()}
            self.assertEqual(after - before, set())
        finally:
            update_mod.BASE = old_base

    def test_dsk08_install_over_broken_tree_proceeds_without_backup(self):
        fake = tempfile.mkdtemp(prefix="sf-faketree-")
        self._fake_tree(fake, "v1")
        old_base = update_mod.BASE
        update_mod.BASE = fake
        try:
            os.remove(os.path.join(fake, "srv", "common.py"))
            names = list(update_mod.UPDATE_REQUIRED) + ["version.json"]
            version, backup, err = update_mod.install_update_zip(
                self._make_zip(names, version="1.11.96"))
            self.assertIsNone(err, err)
            self.assertIsNone(backup)
            self.assertEqual(version["version"], "1.11.96")
            self.assertTrue(os.path.exists(os.path.join(fake, "srv", "common.py")))
        finally:
            update_mod.BASE = old_base

    # -- DSK-10 (P2): shared install lock ---------------------------
    def test_dsk10_install_lock_unit(self):
        self.assertTrue(update_mod.install_try_claim())
        try:
            self.assertFalse(update_mod.install_try_claim())
        finally:
            update_mod.install_release()
        self.assertTrue(update_mod.install_try_claim())
        update_mod.install_release()

    def test_dsk10_install_lock_http_upload_and_rollback(self):
        httpd, base = self._serve()
        old_install = server.install_update_zip
        old_restore = server.restore_code_backup
        old_restart = server.schedule_restart
        zip_path = self._make_zip(
            list(update_mod.UPDATE_REQUIRED) + ["version.json"])
        with open(zip_path, "rb") as f:
            zip_bytes = f.read()
        try:
            def slow_install(path):
                time.sleep(0.5)
                return ({"version": "1.11.96", "build_date": "2026-12-05"},
                        {"name": "fake"}, None)
            server.install_update_zip = slow_install
            server.schedule_restart = lambda: None
            results = []

            def post_upload():
                results.append(self._req(
                    base, "POST", "/api/update/upload", raw=zip_bytes,
                    headers={"Content-Type": "application/zip"})[0])

            threads = [threading.Thread(target=post_upload) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=20)
            self.assertEqual(sorted(results), [200, 409])
            # A successful install HOLDS the lock until the process
            # exits (schedule_restart) — release it here so later
            # tests are not wedged.
            update_mod.install_release()

            def slow_restore(name):
                time.sleep(0.5)
                return True, None
            server.restore_code_backup = slow_restore
            results = []

            def post_rollback():
                results.append(self._req(
                    base, "POST", "/api/update/rollback",
                    obj={"backup": "whatever"})[0])

            threads = [threading.Thread(target=post_rollback) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=20)
            self.assertEqual(sorted(results), [200, 409])
        finally:
            server.install_update_zip = old_install
            server.restore_code_backup = old_restore
            server.schedule_restart = old_restart
            update_mod.install_release()
            try:
                httpd.server_close()
            except Exception:
                pass

    # -- DSK-24 (P3): prune stale update leftovers ------------------
    def test_dsk24_prune_update_leftovers(self):
        os.makedirs(update_mod.UPDATE_STAGING_DIR, exist_ok=True)
        stale_bat = os.path.join(update_mod.DATA_DIR, "restart-helper.bat")
        stale_sh = os.path.join(update_mod.DATA_DIR, "restart-helper.sh")
        staged = os.path.join(update_mod.UPDATE_STAGING_DIR, "stale.zip")
        for p in (stale_bat, stale_sh, staged):
            with open(p, "w", encoding="utf-8") as f:
                f.write("stale")
        update_mod.prune_update_leftovers()
        self.assertFalse(os.path.exists(stale_bat))
        self.assertFalse(os.path.exists(stale_sh))
        self.assertFalse(os.path.exists(staged))
        # The staging directory itself is kept.
        self.assertTrue(os.path.isdir(update_mod.UPDATE_STAGING_DIR))
        # Idempotent: a second run with nothing stale is a no-op.
        update_mod.prune_update_leftovers()

    # -- DSK-25 (P3): auto-config manifest URL pinned to official ---
    def test_dsk25_auto_config_url_gate(self):
        httpd, base = self._serve()
        orig = update_mod.load_update_config()
        try:
            status, _ = self._req(base, "POST", "/api/update/auto-config",
                                  obj={"manifest_url": "https://example.com/evil.json"})
            self.assertEqual(status, 400)
            status, _ = self._req(base, "POST", "/api/update/auto-config",
                                  obj={"manifest_url": "http://raw.githubusercontent.com/ParhammPm/studyflow/main/latest.json"})
            self.assertEqual(status, 400)
            status, _ = self._req(base, "POST", "/api/update/auto-config",
                                  obj={"manifest_url": "https://raw.githubusercontent.com/Other/repo/main/latest.json"})
            self.assertEqual(status, 400)
            status, body = self._req(base, "POST", "/api/update/auto-config",
                                     obj={"manifest_url": update_mod.DEFAULT_MANIFEST_URL})
            self.assertEqual(status, 200)
            self.assertEqual(body.get("manifest_url"), update_mod.DEFAULT_MANIFEST_URL)
            status, body = self._req(base, "POST", "/api/update/auto-config",
                                     obj={"manifest_url": ""})
            self.assertEqual(status, 200)
            self.assertEqual(body.get("manifest_url"), update_mod.DEFAULT_MANIFEST_URL)
        finally:
            update_mod.save_update_config(orig)
            try:
                httpd.server_close()
            except Exception:
                pass


class TestSingleInstanceGuard_1198(unittest.TestCase):
    """1.11.98 (RT4): a second `server.py` process must not start
    while one is already healthy on 8765. On Windows a second bind
    succeeds (SO_REUSEADDR) and two servers would share one
    state.json, so the pre-bind /api/health probe must stop the
    second process fast — well under the 12 s bind-retry loop."""

    def _port_free(self):
        try:
            with socket.create_connection(("127.0.0.1", 8765), timeout=1.0):
                return False
        except OSError:
            return True

    def _wait_health(self, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", 8765, timeout=2)
                conn.request("GET", "/api/health")
                resp = conn.getresponse()
                body = resp.read()
                conn.close()
                if resp.status == 200 and json.loads(body.decode("utf-8")).get("ok") is True:
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    def _wait_port_free(self, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._port_free():
                return True
            time.sleep(0.5)
        return False

    def test_second_server_exits_fast_with_guard_message(self):
        import subprocess
        self.assertTrue(self._wait_port_free(10),
                        "port 8765 busy before the guard test")
        data_dir = tempfile.mkdtemp(prefix="sf-guard-")
        env = dict(os.environ, KONKUR_DATA_DIR=data_dir)
        first = subprocess.Popen(
            [sys.executable, server.__file__], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True)
        try:
            self.assertTrue(self._wait_health(30),
                            "first server did not become healthy")
            t0 = time.time()
            second = subprocess.Popen(
                [sys.executable, server.__file__], env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True)
            try:
                out, _ = second.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                second.kill()
                out, _ = second.communicate()
                self.fail("second server did not exit within 30 s")
            elapsed = time.time() - t0
            self.assertEqual(second.returncode, 1,
                             "second server exit=%s (expected 1)\n%s"
                             % (second.returncode, out))
            self.assertLess(elapsed, 10,
                            "second server took %.1f s to exit — the "
                            "guard probe should stop it in ~2 s, not "
                            "via the 12 s bind-retry loop" % elapsed)
            self.assertIn("already running", out,
                          "second server printed no guard message:\n%s" % out)
            self.assertTrue(self._wait_health(5),
                            "first server lost health after the second exit")
        finally:
            if first.poll() is None:
                first.terminate()
                try:
                    first.wait(timeout=15)
                except Exception:
                    first.kill()
                    first.wait(timeout=10)
        self.assertTrue(self._wait_port_free(10),
                        "port 8765 still busy after the first server stopped")


class TestCalendarCleanup_11100(unittest.TestCase):
    """v1.11.100 — calendar cleanup (Today tab): preview classification
    (linked/Maz/sleep/extra), delete re-validation, OAuth-missing
    error path. A FAKE Google API answers both seams
    (google_sync.google_api for the list, server.google_api for the
    delete — the provider is built with get_provider(api=google_api));
    real Google is never hit.
    """

    NEW_KEYS = ("calCleanupBtn", "calCleanupTitle", "calCleanupLoading",
                "calCleanupEmpty", "calCleanupCount", "calCleanupKept",
                "calCleanupNote", "calCleanupConfirm", "calCleanupDone",
                "calCleanupFailed", "calCleanupError")

    def _reset(self):
        for name in ("calendar_data.json", "google_push_state.json",
                     "google_oauth.json", "backup_meta.json"):
            p = os.path.join(server.DATA_DIR, name)
            if os.path.exists(p):
                os.unlink(p)
        if os.path.isdir(server.BACKUP_DIR):
            for f in os.listdir(server.BACKUP_DIR):
                os.unlink(os.path.join(server.BACKUP_DIR, f))
        for f in os.listdir(server.DATA_DIR):
            if ".corrupt-" in f:
                os.unlink(os.path.join(server.DATA_DIR, f))
        server.save_state(dict(common.DEFAULT_STATE))

    def setUp(self):
        self._reset()

    def tearDown(self):
        self._reset()
        self._unpatch_fake()

    def _state(self, **over):
        st = dict(common.DEFAULT_STATE)
        st.update(over)
        return st

    def _fixture(self):
        prog = {"boxes": [
            {"id": "b900", "title": "حسابان: جلسه", "date": "2026-11-24",
             "start": "12:30", "end": "14:00", "subject": "حسابان"},
            {"id": "b901", "title": "فیزیک: جلسه", "date": "2026-11-24",
             "start": "15:00", "end": "16:30", "subject": "فیزیک"},
        ], "uid_map": {"ev900@google.com": "b900"},
            "tombstone_uids": [], "tombstone_box_ids": [], "meta": {}}
        server.save_programme(prog)
        server.save_state(self._state())
        server.save_push_state({
            "event_map": {"b900": "ev900"},
            "ical_map": {"ev900@google.com": "ev900"},
            "created_event_ids": [], "last_pushed": {},
            "app_edited_at": {}, "pending": [], "done_synced": {}})
        server.atomic_write_json(
            server.GOOGLE_OAUTH_FILE,
            {"access_token": "x", "refresh_token": "y"})
        return prog

    def _live(self):
        # One event per bucket. ev901 has NO stored link — only the
        # exact (date, start, title) triple of b901. evtest carries a
        # bare «آزمون» (no «ماز»/«زودبیست»): the trap — it is EXTRA.
        return {
            "ev900@google.com": {"id": "ev900", "title": "حسابان: جلسه",
                                 "date": "2026-11-24", "start": "12:30",
                                 "end": "14:00", "done": None},
            "u-triple": {"id": "ev901", "title": "فیزیک: جلسه",
                         "date": "2026-11-24", "start": "15:00",
                         "end": "16:30", "done": None},
            "u-maz": {"id": "evmaz", "title": "آزمون ماز مرحله ۵ (۱۳ آذر)",
                      "date": "2026-12-04", "start": "08:00",
                      "end": "11:45", "done": None},
            "u-zb": {"id": "evzb",
                     "title": "آزمون تشریحی زودبیست — شیمی فصل ۱ (ص ۱ تا ۳۰)",
                     "date": "2026-12-10", "start": "09:00",
                     "end": "10:30", "done": None},
            "u-sleep": {"id": "evsleep", "title": "گوشی رو بذار کنار",
                        "date": "2026-11-24", "start": "00:30",
                        "end": "00:31", "done": None},
            "u-extra": {"id": "evestra", "title": "جلسه اضافی",
                        "date": "2026-11-25", "start": "10:00",
                        "end": "11:00", "done": None},
            "u-test": {"id": "evtest", "title": "آزمون آزمایشی ریاضی",
                       "date": "2026-11-25", "start": "12:00",
                       "end": "13:00", "done": None},
        }

    def _patch_fake(self, fake):
        self._real_gs = google_sync.google_api
        self._real_srv = server.google_api
        google_sync.google_api = fake
        server.google_api = fake

    def _unpatch_fake(self):
        if getattr(self, "_real_gs", None) is not None:
            google_sync.google_api = self._real_gs
            server.google_api = self._real_srv
            self._real_gs = None
            self._real_srv = None

    def _make_fake(self, live, fail_delete_ids=()):
        """Stateful fake: GET lists the window (minus deleted ids),
        DELETE removes (or raises for fail_delete_ids)."""
        calls = []
        deleted = set()

        def _fake(method, path, body=None):
            calls.append((method, path))
            if method == "GET" and path.startswith(
                    "/calendars/primary/events"):
                items = [{"iCalUID": uid, "id": ev["id"],
                          "summary": ev["title"], "status": "confirmed",
                          "start": {"dateTime": "{}T{}:00+03:30".format(
                              ev["date"], ev["start"])},
                          "end": {"dateTime": "{}T{}:00+03:30".format(
                              ev["date"], ev["end"])}}
                         for uid, ev in live.items()
                         if ev["id"] not in deleted]
                return {"items": items}
            if method == "DELETE":
                eid = path.rsplit("/", 1)[-1]
                if eid in fail_delete_ids:
                    raise ValueError("boom")
                deleted.add(eid)
                return {}
            raise AssertionError("unexpected google call %s %s"
                                 % (method, path))
        _fake.calls = calls
        _fake.deleted = deleted
        return _fake

    def _handler(self, body):
        h = server.Handler.__new__(server.Handler)
        h._read_json = lambda: body
        sent = []
        h._send_json = lambda status, obj: sent.append((status, obj))
        return h, sent

    # ---- classification (pure) ----

    def test_classify_buckets(self):
        self._fixture()
        cls = server.classify_cleanup_events(
            self._live(), server.load_programme(), server.load_state(),
            server.load_push_state())
        self.assertEqual([e["id"] for e in cls["linked"]],
                         ["ev900", "ev901"])
        self.assertEqual({e["reason"] for e in cls["linked"]},
                         {"linked", "triple"})
        self.assertEqual([e["id"] for e in cls["maz"]],
                         ["evmaz", "evzb"])
        self.assertEqual([e["id"] for e in cls["sleep"]], ["evsleep"])
        # The bare-«آزمون» event is EXTRA: «آزمون» alone is no Maz marker.
        self.assertEqual([e["id"] for e in cls["extra"]],
                         ["evestra", "evtest"])

    def test_classify_edited_title_triple_keeps(self):
        self._fixture()
        server.save_state(self._state(
            edits={"b901": {"title": "فیزیک: جلسه — ویرایش‌شده"}}))
        live = {"u-new": {"id": "evnew",
                          "title": "فیزیک: جلسه — ویرایش‌شده",
                          "date": "2026-11-24", "start": "15:00",
                          "end": "16:30", "done": None}}
        cls = server.classify_cleanup_events(
            live, server.load_programme(), server.load_state(),
            server.load_push_state())
        self.assertEqual([e["id"] for e in cls["linked"]], ["evnew"])
        self.assertEqual(cls["extra"], [])

    def test_cleanup_window_seed_range(self):
        # No stored programme: _programme_range falls back to the
        # shipped seed (2026-10-24..2026-12-18).
        first, last, tmin, tmax = server._cleanup_window()
        self.assertEqual(first.isoformat(), "2026-10-24")
        self.assertEqual(last.isoformat(), "2026-12-18")
        self.assertEqual(tmin, "2026-10-24T00:00:00+03:30")
        self.assertEqual(tmax, "2026-12-19T00:00:00+03:30")

    # ---- preview endpoint ----

    def test_preview_lists_extras_only(self):
        self._fixture()
        fake = self._make_fake(self._live())
        self._patch_fake(fake)
        status, payload = server.calendar_cleanup_preview()
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["counts"],
                         {"total": 7, "linked": 2, "maz": 2,
                          "sleep": 1, "extra": 2})
        self.assertEqual([e["id"] for e in payload["extras"]],
                         ["evestra", "evtest"])
        self.assertEqual(payload["extras"][0]["date"], "2026-11-25")
        self.assertEqual(payload["extras"][0]["start"], "10:00")
        self.assertEqual(payload["window"]["start"], "2026-11-24")
        self.assertEqual(payload["window"]["end"], "2026-11-24")
        # Preview lists only: one GET, no DELETE.
        self.assertEqual(len(fake.calls), 1)
        self.assertTrue(fake.calls[0][0] == "GET"
                        and fake.calls[0][1].startswith(
                            "/calendars/primary/events"))

    def test_preview_oauth_missing_lists_nothing(self):
        self._fixture()
        os.unlink(server.GOOGLE_OAUTH_FILE)
        fake = self._make_fake(self._live())
        self._patch_fake(fake)
        status, payload = server.calendar_cleanup_preview()
        self.assertEqual(status, 502)
        self.assertFalse(payload["ok"])
        self.assertNotIn("extras", payload)
        self.assertEqual(fake.calls, [])

    def test_preview_list_failure_lists_nothing(self):
        self._fixture()

        def _boom(method, path, body=None):
            raise ValueError("boom")
        self._patch_fake(_boom)
        status, payload = server.calendar_cleanup_preview()
        self.assertEqual(status, 502)
        self.assertFalse(payload["ok"])
        self.assertNotIn("extras", payload)

    def test_handler_preview_end_to_end(self):
        self._fixture()
        self._patch_fake(self._make_fake(self._live()))
        h, sent = self._handler({})
        h._post_api_calendar_cleanup_preview()
        self.assertEqual(len(sent), 1)
        status, payload = sent[0]
        self.assertEqual(status, 200)
        self.assertEqual([e["id"] for e in payload["extras"]],
                         ["evestra", "evtest"])

    # ---- delete endpoint ----

    def test_delete_removes_only_confirmed_extras(self):
        self._fixture()
        fake = self._make_fake(self._live())
        self._patch_fake(fake)
        status, payload = server.calendar_cleanup_delete(
            ["evestra", "evtest"])
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["deleted_count"], 2)
        self.assertEqual(payload["failed_count"], 0)
        self.assertEqual([d["id"] for d in payload["deleted"]],
                         ["evestra", "evtest"])
        self.assertEqual(payload["remaining_extra"], 0)
        self.assertEqual(
            [c for c in fake.calls if c[0] == "DELETE"],
            [("DELETE", "/calendars/primary/events/evestra"),
             ("DELETE", "/calendars/primary/events/evtest")])
        # The linked/Maz/sleep events were never DELETE targets.
        for eid in ("ev900", "ev901", "evmaz", "evzb", "evsleep"):
            self.assertNotIn(eid, fake.deleted)

    def test_delete_revalidates_became_linked(self):
        self._fixture()
        fake = self._make_fake(self._live())
        self._patch_fake(fake)
        status, payload = server.calendar_cleanup_preview()
        self.assertEqual([e["id"] for e in payload["extras"]],
                         ["evestra", "evtest"])
        # Between preview and confirm the extra became linked.
        ps = server.load_push_state()
        ps["event_map"]["b901"] = "evestra"
        server.save_push_state(ps)
        status, payload = server.calendar_cleanup_delete(
            ["evestra", "evtest"])
        self.assertEqual(status, 200)
        self.assertEqual([d["id"] for d in payload["deleted"]], ["evtest"])
        self.assertEqual(len(payload["failed"]), 1)
        self.assertEqual(payload["failed"][0]["id"], "evestra")
        self.assertIn("دیگر اضافه نیست", payload["failed"][0]["error"])
        self.assertNotIn("evestra", fake.deleted)

    def test_delete_unknown_and_empty(self):
        self._fixture()
        self._patch_fake(self._make_fake(self._live()))
        status, payload = server.calendar_cleanup_delete(["nope"])
        self.assertEqual(status, 200)
        self.assertEqual(payload["deleted_count"], 0)
        self.assertEqual(len(payload["failed"]), 1)
        self.assertEqual(payload["failed"][0]["id"], "nope")
        status, payload = server.calendar_cleanup_delete([])
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])

    def test_delete_failure_listed_not_swallowed(self):
        self._fixture()
        fake = self._make_fake(self._live(), fail_delete_ids=("evtest",))
        self._patch_fake(fake)
        status, payload = server.calendar_cleanup_delete(
            ["evestra", "evtest"])
        self.assertEqual(status, 200)
        self.assertEqual([d["id"] for d in payload["deleted"]], ["evestra"])
        self.assertEqual(len(payload["failed"]), 1)
        self.assertEqual(payload["failed"][0]["id"], "evtest")
        self.assertIn("boom", payload["failed"][0]["error"])
        self.assertEqual(payload["remaining_extra"], 1)

    def test_delete_oauth_missing_deletes_nothing(self):
        self._fixture()
        os.unlink(server.GOOGLE_OAUTH_FILE)
        fake = self._make_fake(self._live())
        self._patch_fake(fake)
        status, payload = server.calendar_cleanup_delete(["evestra"])
        self.assertEqual(status, 502)
        self.assertFalse(payload["ok"])
        self.assertEqual(fake.calls, [])

    def test_handler_delete_end_to_end(self):
        self._fixture()
        self._patch_fake(self._make_fake(self._live()))
        h, sent = self._handler({"ids": ["evestra"]})
        h._post_api_calendar_cleanup_delete()
        self.assertEqual(len(sent), 1)
        status, payload = sent[0]
        self.assertEqual(status, 200)
        self.assertEqual(payload["deleted_count"], 1)

    # ---- wiring ----

    def test_routes_registered(self):
        for path in ("/api/calendar/cleanup-preview",
                     "/api/calendar/cleanup-preview/",
                     "/api/calendar/cleanup-delete",
                     "/api/calendar/cleanup-delete/"):
            self.assertIn(path, server.POST_ROUTES)

    def test_today_button_modal_and_js_present(self):
        with open(os.path.join(TREE, "public", "index.html"),
                  encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(TREE, "public", "app.js"),
                  encoding="utf-8") as f:
            app = f.read()
        for node in ('id="calCleanupBtn"', 'id="calCleanupModal"',
                     'id="calCleanupBody"', 'id="calCleanupConfirmBtn"',
                     'id="calCleanupCancelBtn"'):
            self.assertIn(node, html)
        # The button lives in the Today tab, next to «بستن روز».
        today = html[html.index('id="tab-today"'):]
        self.assertLess(today.index('id="calCleanupBtn"'),
                        today.index('id="todayStats"'))
        for marker in ("function openCalCleanup(",
                       "function renderCalCleanupPreview(",
                       "function applyCalCleanup(",
                       "function closeCalCleanup(",
                       'fetch("/api/calendar/cleanup-preview"',
                       'fetch("/api/calendar/cleanup-delete"',
                       'getElementById("calCleanupBtn")'):
            self.assertIn(marker, app)

    def test_i18n_cleanup_keys(self):
        with open(os.path.join(TREE, "public", "i18n.js"),
                  encoding="utf-8") as f:
            src = f.read()
        fa = src[src.index("  fa: {"):src.index("  en: {")]
        en = src[src.index("  en: {"):]
        get = lambda b: set(re.findall(r"^    ([A-Za-z0-9_]+):", b, re.M))
        fa_keys, en_keys = get(fa), get(en)
        for k in self.NEW_KEYS:
            self.assertIn(k, fa_keys)
            self.assertIn(k, en_keys)
        self.assertEqual(fa_keys, en_keys)
        self.assertEqual(len(fa_keys), 1719)


class TestPort_11101(unittest.TestCase):
    """v1.11.101 — web moves to port 8766, desktop stays on 8765.

    server.py gains a port parameter (srv/common.py resolve_port):
    --port N (or --port=N) wins, then the KONKUR_PORT env var, else
    the default 8765. start.bat (web) starts on 8766; the desktop
    launcher passes no port and sets no KONKUR_PORT, so desktop stays
    on 8765 with its OAuth redirect untouched. Invalid values fall
    back to 8765 instead of failing to start.
    1.11.104: the launcher now READS KONKUR_PORT too (default 8765)
    so the CI harness can run the stack on test port 18765 — it
    still never sets it, and the product default is unchanged.
    """

    def _port_free(self, port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                return False
        except OSError:
            return True

    def _wait_health(self, port, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                conn.request("GET", "/api/health")
                resp = conn.getresponse()
                body = resp.read()
                conn.close()
                if resp.status == 200 and json.loads(body.decode("utf-8")).get("ok") is True:
                    return json.loads(body.decode("utf-8"))
            except Exception:
                pass
            time.sleep(0.5)
        return None

    def _wait_port_free(self, port, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._port_free(port):
                return True
            time.sleep(0.5)
        return False

    def _spawn(self, args, env_extra):
        import subprocess
        data_dir = tempfile.mkdtemp(prefix="sf-port-")
        env = dict(os.environ, KONKUR_DATA_DIR=data_dir)
        env.update(env_extra)
        proc = subprocess.Popen(
            [sys.executable, server.__file__] + args, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True)
        return proc

    def _stop(self, proc, port):
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except Exception:
                    proc.kill()
                    proc.wait(timeout=10)
        finally:
            self.assertTrue(self._wait_port_free(port, 10),
                            "port %d still busy after the server stopped" % port)

    # ---- resolve_port() unit tests (explicit argv/env — never sys.argv) ----

    def test_default_is_8765(self):
        self.assertEqual(common.resolve_port(["server.py"], {}), 8765)
        self.assertEqual(server.resolve_port(["server.py"], {}), 8765)
        self.assertEqual(common.PORT, 8765)

    def test_cli_port(self):
        self.assertEqual(
            common.resolve_port(["server.py", "--port", "8766"], {}), 8766)
        self.assertEqual(
            common.resolve_port(["server.py", "--port", "8777"], {}), 8777)

    def test_cli_port_equals_form(self):
        self.assertEqual(
            common.resolve_port(["server.py", "--port=8766"], {}), 8766)

    def test_env_port(self):
        self.assertEqual(
            common.resolve_port(["server.py"], {"KONKUR_PORT": "8766"}), 8766)
        self.assertEqual(
            common.resolve_port(["server.py"], {"KONKUR_PORT": " 8766 "}), 8766)

    def test_cli_wins_over_env(self):
        self.assertEqual(
            common.resolve_port(["server.py", "--port", "8777"],
                                {"KONKUR_PORT": "8766"}), 8777)

    def test_invalid_falls_back_to_default(self):
        for argv, env in (
                (["server.py", "--port", "abc"], {}),
                (["server.py", "--port", "0"], {}),
                (["server.py", "--port", "65536"], {}),
                (["server.py", "--port", "-1"], {}),
                (["server.py", "--port"], {}),
                (["server.py", "--port="], {}),
                (["server.py"], {"KONKUR_PORT": "abc"}),
                (["server.py"], {"KONKUR_PORT": "0"}),
                (["server.py"], {"KONKUR_PORT": "70000"}),
                (["server.py"], {"KONKUR_PORT": ""})):
            self.assertEqual(common.resolve_port(argv, env), 8765,
                             "argv=%r env=%r" % (argv, env))

    # ---- static pins: start.bat, launcher, OAuth redirect ----

    def test_start_bat_targets_8766(self):
        with open(os.path.join(TREE, "start.bat"), encoding="utf-8") as f:
            bat = f.read()
        self.assertIn("python -u server.py --port 8766", bat)
        self.assertIn("http://localhost:8766/api/health", bat)
        self.assertIn('start "" "http://localhost:8766"', bat)
        self.assertIn("port 8766 is already in use", bat)
        self.assertNotIn("http://localhost:8765", bat)

    def test_launcher_passes_no_port(self):
        # 1.11.104: the launcher still passes no --port to the child
        # and never SETS KONKUR_PORT — but it now READS it (default
        # 8765) so the CI harness can run the stack on test port
        # 18765. The product default is unchanged.
        with open(os.path.join(TREE, "desktop", "launcher.py"),
                  encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("--port", src)
        # No assignment to KONKUR_PORT anywhere (only .get() reads).
        self.assertNotIn('["KONKUR_PORT"] =', src)
        # The frozen --server branch runs server.py with a bare argv.
        self.assertIn('sys.argv = ["server.py"]', src)
        # The port resolves from KONKUR_PORT with default 8765, and
        # the health/version URLs are built from the resolved port.
        self.assertIn("def _resolve_launcher_port", src)
        self.assertIn("PORT = _resolve_launcher_port()", src)
        self.assertIn(
            'HEALTH_URL = "http://127.0.0.1:{}/api/health".format(PORT)',
            src)
        self.assertIn(
            'VERSION_URL = "http://127.0.0.1:{}/api/version".format(PORT)',
            src)

    def test_oauth_redirect_still_8765(self):
        # The fresh-connect redirect is registered for 8765 only, so a
        # fresh Google connect stays a desktop-side action; the web
        # server on 8766 only ever refreshes stored tokens (no
        # redirect involved — see refresh_access_token).
        self.assertEqual(
            google_sync.GOOGLE_REDIRECT_URI,
            "http://127.0.0.1:8765/oauth/callback")
        with open(os.path.join(TREE, "srv", "google_sync.py"),
                  encoding="utf-8") as f:
            src = f.read()
        self.assertIn(
            'GOOGLE_REDIRECT_URI = "http://127.0.0.1:8765/oauth/callback"',
            src)
        # refresh_access_token posts grant_type=refresh_token with no
        # redirect_uri — it works on any port.
        self.assertIn('"grant_type": "refresh_token"', src)

    # ---- live spawns (throwaway KONKUR_DATA_DIR, ports freed after) ----

    def test_live_cli_port_8766(self):
        self.assertTrue(self._wait_port_free(8766, 10),
                        "port 8766 busy before the live --port test")
        proc = self._spawn(["--port", "8766"], {})
        try:
            health = self._wait_health(8766, 30)
            self.assertIsNotNone(health, "server on 8766 did not become healthy")
            self.assertEqual(health.get("port"), 8766)
            conn = http.client.HTTPConnection("127.0.0.1", 8766, timeout=5)
            conn.request("GET", "/api/version")
            resp = conn.getresponse()
            ver = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(ver.get("version"), "1.11.106")
        finally:
            self._stop(proc, 8766)

    def test_live_env_port_8766(self):
        self.assertTrue(self._wait_port_free(8766, 10),
                        "port 8766 busy before the live KONKUR_PORT test")
        proc = self._spawn([], {"KONKUR_PORT": "8766"})
        try:
            health = self._wait_health(8766, 30)
            self.assertIsNotNone(health, "server on 8766 (env) did not become healthy")
            self.assertEqual(health.get("port"), 8766)
        finally:
            self._stop(proc, 8766)

    def test_live_default_still_8765(self):
        self.assertTrue(self._wait_port_free(8765, 10),
                        "port 8765 busy before the live default-port test")
        proc = self._spawn([], {})
        try:
            health = self._wait_health(8765, 30)
            self.assertIsNotNone(health, "default server did not become healthy")
            self.assertEqual(health.get("port"), 8765)
        finally:
            self._stop(proc, 8765)


class TestWeekGrid_11102(unittest.TestCase):
    """v1.11.102 — weekly calendar density (Program tab week grid):
    overlapping boxes lay out side-by-side in lanes (weekLanes),
    rows are roomier (48px/hour), the grid scrolls vertically inside
    .wk-wrap with a sticky day-header row and a sticky time column,
    so the hour labels always match the rows in view. Static checks
    only — the live DOM behaviour is covered by the §38 harness +
    driver checks.
    """

    def _read(self, rel):
        with open(os.path.join(TREE, rel), encoding="utf-8") as f:
            return f.read()

    def test_week_lanes_function(self):
        js = self._read(os.path.join("public", "app.js"))
        self.assertIn("function weekLanes(", js)
        # Lanes are used when the day's boxes render (not a dead helper).
        self.assertIn("weekLanes(dayBoxes)", js)
        self.assertIn("laneOf.get(b.id)", js)
        # Roomier rows: 48px/hour (was 32).
        self.assertIn("const PX_H = 48;", js)
        self.assertNotIn("const PX_H = 32;", js)

    def test_week_grid_scroll_and_sticky_css(self):
        css = self._read(os.path.join("public", "styles.css"))
        # The grid scrolls vertically inside .wk-wrap (bounded height).
        self.assertIn("overflow-y: auto;", css)
        self.assertIn("max-height: min(680px, calc(100vh - 280px));", css)
        # Sticky day-header row on top + sticky time column on the
        # inline-start side (right in RTL) — both on the --z-sticky
        # token (the z-index scale forbids literal z-index values).
        self.assertIn("position: sticky; top: 0; z-index: var(--z-sticky);", css)
        self.assertIn("position: sticky; inset-inline-start: 0; z-index: var(--z-sticky);", css)
        # 24h x 48px = 1152px columns (was 768px).
        self.assertEqual(css.count("height: 1152px;"), 2)
        self.assertNotIn("height: 768px;", css)
        # .wk-grid must NOT be overflow:hidden — it would make the grid
        # itself the sticky scrollport and the header would scroll away
        # with it instead of sticking to the wrap.
        m = re.search(r"\.wk-grid \{[^}]*\}", css)
        self.assertIsNotNone(m, ".wk-grid rule missing")
        self.assertNotIn("overflow", m.group(0))
        # .wk-box must not set `right:` — with inline left+width, a
        # stray `right` would fight the lane offset in RTL.
        m = re.search(r"\.wk-box \{[^}]*\}", css)
        self.assertIsNotNone(m, ".wk-box rule missing")
        self.assertNotIn("right:", m.group(0))

    def test_version_bump(self):
        with open(os.path.join(TREE, "version.json"), encoding="utf-8") as f:
            ver = json.load(f)
        self.assertEqual(ver.get("version"), "1.11.106")
        self.assertIn("v1.11.106 Stuck-listener recovery for the CI test harness", ver.get("notes", ""))


class TestStartup_11103(unittest.TestCase):
    """v1.11.103 — startup-architecture fix (10 Dec 2026).

    The desktop app failed to start with "server did not answer" in
    60 s while the spawned child was still alive. Verified root
    cause: on Windows SO_REUSEADDR let a second server bind 8765
    silently while a stuck first holder owned the port; the 1.11.98
    guard fell through on any non-healthy probe answer; Windows
    routes new connections to the first-bound listener, so the
    launcher's token-checked health polls never reached the new
    child, which was then killed while the stuck holder survived.
    Fixes: (1) listener first — the socket serves before any sync
    thread starts; (2) no silent second bind — SO_EXCLUSIVEADDRUSE
    on Windows + the pre-bind probe exits on a "stuck" listener;
    (3) launcher self-heal for a stuck OWN backend (covered by
    tests/test_launcher.py); (4) a dead Google refresh token latches
    Google disconnected instead of retry-spamming every push/pull.
    """

    def _free_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    def _port_free(self, port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                return False
        except OSError:
            return True

    def _wait_health(self, port, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                conn.request("GET", "/api/health")
                resp = conn.getresponse()
                body = resp.read()
                conn.close()
                if resp.status == 200 and json.loads(body.decode("utf-8")).get("ok") is True:
                    return json.loads(body.decode("utf-8"))
            except Exception:
                pass
            time.sleep(0.5)
        return None

    def _wait_port_free(self, port, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._port_free(port):
                return True
            time.sleep(0.5)
        return False

    def _spawn(self, args, env_extra=None, data_dir=None):
        import subprocess
        if data_dir is None:
            data_dir = tempfile.mkdtemp(prefix="sf-11103-")
        env = dict(os.environ, KONKUR_DATA_DIR=data_dir)
        if env_extra:
            env.update(env_extra)
        proc = subprocess.Popen(
            [sys.executable, server.__file__] + args, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True)
        return proc, data_dir

    def _stop(self, proc, port):
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except Exception:
                    proc.kill()
                    proc.wait(timeout=10)
        finally:
            self.assertTrue(self._wait_port_free(port, 10),
                            "port %d still busy after the server stopped" % port)

    # ---- fix 2: pre-bind probe classification ----

    def test_pre_bind_probe_classification(self):
        # Free port -> "none".
        port = self._free_port()
        state, _detail = server._classify_pre_bind_probe(port)
        self.assertEqual(state, "none")
        # Healthy server -> "healthy".
        self.assertTrue(self._wait_port_free(port, 10),
                        "port %d busy before the probe test" % port)
        proc, _dd = self._spawn(["--port", str(port)])
        try:
            self.assertIsNotNone(self._wait_health(port, 30),
                                 "server did not become healthy")
            state, _detail = server._classify_pre_bind_probe(port)
            self.assertEqual(state, "healthy")
        finally:
            self._stop(proc, port)
        # Silent listener (bound, never answers) -> "stuck".
        port2 = self._free_port()
        stub = socket.socket()
        stub.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        stub.bind(("127.0.0.1", port2))
        stub.listen(5)
        try:
            state, detail = server._classify_pre_bind_probe(port2)
            self.assertEqual(state, "stuck", detail)
        finally:
            stub.close()
        # HTTP listener answering non-200 on /api/health -> "stuck".
        port3 = self._free_port()
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _NotFound(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):  # noqa: ARG002
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", port3), _NotFound)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            state, _detail = server._classify_pre_bind_probe(port3)
            self.assertEqual(state, "stuck")
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ---- fix 2: second server on a healthy port exits fast ----

    def test_second_server_exits_fast_on_healthy(self):
        port = 18765
        self.assertTrue(self._wait_port_free(port, 10),
                        "port %d busy before the guard test" % port)
        first, _dd = self._spawn(["--port", str(port)])
        try:
            self.assertIsNotNone(self._wait_health(port, 30),
                                 "first server did not become healthy")
            t0 = time.time()
            second, _dd2 = self._spawn(["--port", str(port)])
            try:
                out, _ = second.communicate(timeout=30)
            except Exception:
                second.kill()
                out, _ = second.communicate()
                self.fail("second server did not exit within 30 s")
            elapsed = time.time() - t0
            self.assertEqual(second.returncode, 1,
                             "second server exit=%s (expected 1)\n%s"
                             % (second.returncode, out))
            self.assertLess(elapsed, 10,
                            "second server took %.1f s to exit — the "
                            "guard probe should stop it in ~2 s, not "
                            "via the 12 s bind-retry loop" % elapsed)
            self.assertIn("already running", out,
                          "second server printed no guard message:\n%s" % out)
            self.assertIsNotNone(self._wait_health(port, 5),
                                 "first server lost health after the second exit")
        finally:
            self._stop(first, port)

    # ---- fix 2: stuck listener -> fast exit, distinct message, no shadow bind ----

    def test_stuck_listener_exits_fast_with_distinct_message(self):
        port = 18766
        self.assertTrue(self._wait_port_free(port, 10),
                        "port %d busy before the stuck-listener test" % port)
        stub = socket.socket()
        stub.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        stub.bind(("127.0.0.1", port))
        stub.listen(5)
        try:
            t0 = time.time()
            proc, _dd = self._spawn(["--port", str(port)])
            try:
                out, _ = proc.communicate(timeout=30)
            except Exception:
                proc.kill()
                out, _ = proc.communicate()
                self.fail("server on a stuck port did not exit within 30 s")
            elapsed = time.time() - t0
            self.assertEqual(proc.returncode, 1,
                             "server exit=%s (expected 1)\n%s"
                             % (proc.returncode, out))
            self.assertLess(elapsed, 10,
                            "server on a stuck port took %.1f s to exit — "
                            "the 1.11.103 probe must fail fast, not via "
                            "the 12 s bind-retry loop" % elapsed)
            self.assertIn("does not answer as StudyFlow", out,
                          "no distinct stuck-listener message:\n%s" % out)
            self.assertNotIn("already running", out,
                             "stuck listener misreported as healthy:\n%s" % out)
            # No shadow bind: the stub still owns the port and no
            # StudyFlow server answers health on it.
            self.assertIsNone(self._wait_health(port, 3),
                              "a StudyFlow server answers on the stuck port")
        finally:
            stub.close()
        self.assertTrue(self._wait_port_free(port, 10),
                        "port %d still busy after the stub closed" % port)

    # ---- fix 1: listener first — health answers while a sync fetch hangs ----

    def test_health_answers_fast_while_sync_blocked(self):
        # Silent TLS stub: accepts TCP, never speaks, so the ICS
        # fetch's TLS handshake hangs until the 25 s fetch timeout.
        # The calendar sync thread starts its pull ~5 s after server
        # start and then blocks in that fetch; /api/health must still
        # answer the whole time (listener first).
        stub_port = self._free_port()
        stub = socket.socket()
        stub.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        stub.bind(("127.0.0.1", stub_port))
        stub.listen(5)
        held = []

        def _accept_hold():
            while True:
                try:
                    conn, _addr = stub.accept()
                except OSError:
                    return
                held.append(conn)

        threading.Thread(target=_accept_hold, daemon=True).start()
        port = 18767
        self.assertTrue(self._wait_port_free(port, 10),
                        "port %d busy before the listener-first test" % port)
        data_dir = tempfile.mkdtemp(prefix="sf-11103-sync-")
        server.atomic_write_json(
            os.path.join(data_dir, "calendar_config.json"),
            {"ics_url": "https://127.0.0.1:%d/cal.ics" % stub_port,
             "enabled": True, "interval_minutes": 5, "log": []})
        proc, _dd = self._spawn(["--port", str(port)], data_dir=data_dir)
        try:
            t0 = time.time()
            health = self._wait_health(port, timeout=10)
            self.assertIsNotNone(health, "server did not become healthy")
            self.assertLess(time.time() - t0, 5,
                            "health took %.1f s after spawn — the "
                            "listener must answer within ~1 s, before "
                            "any sync thread can delay it"
                            % (time.time() - t0))
            # ~9 s after spawn the sync thread is blocked in the
            # hanging ICS fetch; health must still answer fast.
            while time.time() - t0 < 9:
                time.sleep(0.5)
            t1 = time.time()
            health2 = self._wait_health(port, timeout=5)
            self.assertIsNotNone(health2,
                                 "health stopped answering while the "
                                 "sync thread was blocked in its fetch")
            self.assertLess(time.time() - t1, 3,
                            "health answered slowly (%.1f s) while the "
                            "sync fetch was in flight"
                            % (time.time() - t1))
        finally:
            self._stop(proc, port)
            stub.close()
            for conn in held:
                try:
                    conn.close()
                except Exception:
                    pass

    # ---- fix 1: source order (bind + serve before sync threads) ----

    def test_listener_first_source_order(self):
        with open(server.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("class _StudyFlowHTTPServer(ThreadingHTTPServer):", src)
        self.assertIn("_SO_EXCLUSIVEADDRUSE = 15", src)
        main = src[src.index('if __name__ == "__main__":'):]
        self.assertLess(main.index("server = _StudyFlowHTTPServer("),
                        main.index("_serve_thread.start()"),
                        "the socket must bind before serving starts")
        self.assertLess(main.index("_serve_thread.start()"),
                        main.index("sync_thread.start()"),
                        "serving must start before any sync thread")
        self.assertIn("_serve_thread.join()", main)
        self.assertNotIn("\n        server.serve_forever()", main,
                         "serve_forever must not run on the main thread")

    # ---- fix 4: dead Google token backoff ----

    def _write_oauth(self, **extra):
        cfg = {"client_id": "cid", "client_secret": "csec",
               "access_token": "expired-access",
               "refresh_token": "dead-refresh",
               "expires_at": 0}
        cfg.update(extra)
        server.atomic_write_json(server.GOOGLE_OAUTH_FILE, cfg)
        return cfg

    def setUp(self):
        super().setUp()
        google_sync.clear_google_token_dead()
        try:
            os.remove(server.GOOGLE_OAUTH_FILE)
        except OSError:
            pass

    def tearDown(self):
        google_sync.clear_google_token_dead()
        try:
            os.remove(server.GOOGLE_OAUTH_FILE)
        except OSError:
            pass
        super().tearDown()

    def test_dead_token_backoff(self):
        calls = []

        def _fake_request(method, url, headers=None, data=None):
            calls.append((method, url))
            if "oauth2.googleapis.com/token" in url:
                return 400, {"error": "invalid_grant",
                             "error_description":
                                 "Token has been expired or revoked."}
            return 200, {}

        orig_request = google_sync._google_request
        google_sync._google_request = _fake_request
        try:
            self._write_oauth()
            # First refresh fails with invalid_grant (one POST).
            with self.assertRaises(ValueError) as cm:
                google_sync.refresh_access_token()
            self.assertIn("۷روزه", str(cm.exception))
            self.assertEqual(len(calls), 1)
            # The disconnect notice prints exactly once per process,
            # however often the dead state is observed.
            buf = io.StringIO()
            old_stdout = sys.stdout
            sys.stdout = buf
            try:
                for _ in range(3):
                    self.assertTrue(google_sync.google_token_dead())
            finally:
                sys.stdout = old_stdout
            self.assertEqual(
                buf.getvalue().count("Google disconnected (token expired)"),
                1)
            # A second refresh makes NO further network call.
            with self.assertRaises(ValueError):
                google_sync.refresh_access_token()
            self.assertEqual(len(calls), 1)
            # google_api also short-circuits without network.
            with self.assertRaises(ValueError):
                google_sync.google_api(
                    "GET", "/users/me/calendarList/primary")
            self.assertEqual(len(calls), 1)
            # The status shows Google disconnected.
            self.assertFalse(google_sync.masked_oauth_status()["connected"])
            # The done-status pull skips Google entirely.
            applied, conflicts, err, skipped = \
                google_sync.sync_done_from_google()
            self.assertEqual((applied, conflicts, skipped), (0, 0, 0))
            self.assertTrue(err)
            self.assertEqual(len(calls), 1)
            # Clearing the latch revives Google: a fresh (mocked)
            # refresh succeeds and the status is connected again.
            google_sync.clear_google_token_dead()

            def _fake_request_ok(method, url, headers=None, data=None):
                calls.append((method, url))
                return 200, {"access_token": "fresh-access",
                             "expires_in": 3600}

            google_sync._google_request = _fake_request_ok
            cfg = google_sync.refresh_access_token()
            self.assertEqual(cfg.get("access_token"), "fresh-access")
            self.assertEqual(len(calls), 2)
            self.assertTrue(google_sync.masked_oauth_status()["connected"])
        finally:
            google_sync._google_request = orig_request

    def test_push_skips_google_when_token_dead(self):
        self._write_oauth()
        orig_dead = server.google_token_dead
        orig_api = server.google_api
        server.google_token_dead = lambda: ("توکن ۷روزه منقضی شد — "
                                            "دوباره وصل شو")

        def _must_not_call(*args, **kwargs):  # noqa: ARG001
            raise AssertionError(
                "google_api must not be called when the token is dead")

        server.google_api = _must_not_call
        try:
            result = server.push_to_google()
        finally:
            server.google_token_dead = orig_dead
            server.google_api = orig_api
        self.assertFalse(result["ok"])
        self.assertIn("۷روزه", result["error"])

    def test_version_bump(self):
        with open(os.path.join(TREE, "version.json"), encoding="utf-8") as f:
            ver = json.load(f)
        self.assertEqual(ver.get("version"), "1.11.106")
        self.assertIn("v1.11.106 Stuck-listener recovery for the CI test harness", ver.get("notes", ""))
