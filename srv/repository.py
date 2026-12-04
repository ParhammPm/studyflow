#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""StudyFlow server — data layer (v1.11.38, P3-11): Repository.

All file access for state / programme / testbook / calendar config /
OAuth / push state goes through here. load_state() is split into a
side-effect-free read_state() + an explicit one-time migrate_state();
load_state() itself keeps the old behaviour (read + migrate if needed
+ recovery chain) so existing callers are unchanged. server.py keeps
thin re-exports of these names so tests and drivers keep working.
"""
import json
import os
import re
from datetime import datetime, timedelta

from srv.backup import (
    CLOUD_SYNC,
    cloud_restore_latest,
    create_backup,
    newest_verified_backup,
)
from srv.common import (
    APP_STATE_FILE,
    APP_TESTBOOK_FILE,
    BASE,
    CALENDAR_CONFIG_FILE,
    CALENDAR_DATA_FILE,
    GOOGLE_OAUTH_FILE,
    GOOGLE_PUSH_FILE,
    PUBLIC,
    SEQ_FILE,
    STATE_FILE,
    STATE_LOCK,
    STATE_SCHEMA_VERSION,
    TEHRAN,
    TESTBOOK_FILE,
    TESTBOOK_TOMBSTONES_FILE,
    DEFAULT_STATE,
    _preserve_corrupt,
    atomic_write_json,
    iso_now,
    merge_state,
    read_json_file,
    state_rejected_keys,
    valid_state,
    valid_testbook,
)


DEFAULT_GOOGLE_CLIENT_ID = ("695272599724-cv1g08aem3ajt079bj11dfdb96c1ibsg"
                            ".apps.googleusercontent.com")


# ---------- v1.11.67 (PR1, seq/ETag): save sequences ----------
# One monotonic counter per save stream, persisted in seq.json in the
# data dir: {"state": N, "testbook": N}. Every save_state /
# save_testbook call bumps its counter exactly once, under STATE_LOCK,
# so the counter orders every persisted change — including box
# create/update/delete, pull absorbs and Telegram-token saves, which
# all go through save_state. Restore / recovery writes that bypass
# those functions bump explicitly at the write site. The seq is NOT
# backed up and NOT a security boundary: it only orders writes. If
# seq.json is lost or corrupt the counters restart at 0 and a client
# whose seq is AHEAD is trusted (adopt_seq sets the server counter to
# exactly the client value — v1.11.68, audit #2 L6: it used to set
# client+1 and the save's own bump then made it client+2, an
# undocumented +2 jump per seq loss; now adopt sets client and the
# save's bump makes it client+1) — a stale client then 409s, rebases
# and retries, so no write is ever silently lost. NOTE: seq.json still
# holds BOTH streams in one file, so losing it resets both counters at
# once (splitting them into two files was considered and not done).
def _seq_int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def load_seq():
    data, _ = read_json_file(SEQ_FILE)
    if isinstance(data, dict):
        return {"state": _seq_int(data.get("state")),
                "testbook": _seq_int(data.get("testbook"))}
    if os.path.isfile(SEQ_FILE):
        # v1.11.73 (audit #3, L23): a corrupt/unparseable seq.json used
        # to restart both counters at 0 silently — preserve the corrupt
        # bytes first (same BUG-009 pattern as the other stores), then
        # rewrite the file with zeros so the next load does not
        # re-preserve the same bytes again. (A missing file is first
        # run, not corruption, and is not preserved.)
        _preserve_corrupt(SEQ_FILE)
        atomic_write_json(SEQ_FILE, {"state": 0, "testbook": 0})
    return {"state": 0, "testbook": 0}


def read_seq(kind):
    return load_seq().get(kind, 0)


def bump_seq(kind):
    """Increment one counter and persist it. Takes STATE_LOCK itself
    (an RLock, so calling it from inside save_state/save_testbook is
    safe); load-time recovery paths call it lock-free. Returns the
    new value."""
    with STATE_LOCK:
        seqs = load_seq()
        seqs[kind] = _seq_int(seqs.get(kind)) + 1
        atomic_write_json(SEQ_FILE, seqs)
        return seqs[kind]


def adopt_seq(kind, value):
    """A client seq ahead of the server's (seq.json was lost) — trust
    the client: set the server counter to EXACTLY the client value.
    The save that follows bumps it once, so the counter lands at
    client+1. (v1.11.68, audit #2 L6: this used to set value+1 and
    the save's bump then made it client+2 — a harmless but
    undocumented +2 jump per seq loss. The counter stays monotonic
    either way and the client takes the returned value, so no write
    is ever lost.) Takes STATE_LOCK itself. Returns the adopted
    value. Callers always follow with a save_state/save_testbook
    call, which bumps — never call adopt without the save."""
    with STATE_LOCK:
        seqs = load_seq()
        seqs[kind] = _seq_int(value)
        atomic_write_json(SEQ_FILE, seqs)
        return seqs[kind]


def load_testbook_tombstones():
    """Ids of books deliberately deleted by a seq-matched replace save
    (v1.11.68, audit #2 M2). Missing file -> empty set. v1.11.75
    (audit #4, D-401): this was the only store with ZERO corruption
    protection — a corrupt file silently dropped every tombstone and
    the next merge resurrected the deliberately deleted book
    (live-confirmed by the audit: GARBAGE-TOMB-{{{ in the file, a
    legacy merge carrying `geom` -> 200, `geom` back in the testbook,
    0 .corrupt-* copies). Mirror load_seq: when the file exists but
    is unparseable/malformed, preserve the corrupt bytes first, then
    rewrite a valid empty file so the corruption does not persist
    forever and the M2 guarantee holds for every tombstone recorded
    after the repair. (The tombstones lost to the corruption itself
    cannot be recovered from garbage bytes — only by re-deleting the
    book, which records them again.)"""
    data, _ = read_json_file(TESTBOOK_TOMBSTONES_FILE)
    if isinstance(data, dict) and isinstance(data.get("books"), list):
        return {b for b in data["books"] if isinstance(b, str) and b}
    if os.path.isfile(TESTBOOK_TOMBSTONES_FILE):
        _preserve_corrupt(TESTBOOK_TOMBSTONES_FILE)
        _write_testbook_tombstones(set())
    return set()


def _write_testbook_tombstones(ids):
    atomic_write_json(TESTBOOK_TOMBSTONES_FILE, {"books": sorted(ids)})


def _drop_tombstoned_books(data, tombs):
    """Return data with tombstoned books removed (the same object when
    nothing is dropped)."""
    if not tombs:
        return data
    if not (isinstance(data, dict) and isinstance(data.get("books"), list)):
        return data
    kept = [b for b in data["books"]
            if not (isinstance(b, dict) and b.get("id") in tombs)]
    if len(kept) == len(data["books"]):
        return data
    out = dict(data)
    out["books"] = kept
    return out


def _apply_testbook_tombstones(data):
    """Load the tombstones and drop those books from data (a copy when
    something is dropped). Used by load_testbook restore paths, so a
    deliberately deleted book is never resurrected by a backup/seed/
    cloud restore either."""
    return _drop_tombstoned_books(data, load_testbook_tombstones())


def load_testbook():
    data, _ = read_json_file(TESTBOOK_FILE)
    if data is not None and valid_testbook(data):
        return data
    if os.path.isfile(TESTBOOK_FILE):
        # Corrupt (unparseable, or valid JSON with the wrong shape) —
        # preserve it before any recovery overwrites it (BUG-009).
        _preserve_corrupt(TESTBOOK_FILE)
        print("testbook.json is corrupt — restoring from backup")
    entry, backup = newest_verified_backup("testbook")
    if backup is not None:
        backup = _apply_testbook_tombstones(backup)
        atomic_write_json(TESTBOOK_FILE, backup)
        bump_seq("testbook")  # v1.11.67 (PR1): a restore is a persisted change
        print("Restored testbook.json from backup {}".format(entry["file"]))
        return backup
    data, _ = read_json_file(APP_TESTBOOK_FILE)
    if data is not None and valid_testbook(data):
        data = _apply_testbook_tombstones(data)
        atomic_write_json(TESTBOOK_FILE, data)
        bump_seq("testbook")  # v1.11.67 (PR1)
        return data
    data = cloud_restore_latest("testbook")
    if data is not None:
        data = _apply_testbook_tombstones(data)
        atomic_write_json(TESTBOOK_FILE, data)
        bump_seq("testbook")  # v1.11.67 (PR1)
        return data
    return {"books": []}


def _compute_testbook_merge(data, mode, current):
    """Pure merge step of save_testbook: returns what would be stored
    for `data` in `mode` against the disk content `current`. No writes,
    no tombstone updates, no seq bump — so the handler can compare the
    result with the stored testbook before deciding to persist
    (v1.11.73, audit #3 P-102). In replace mode the body is stored
    as-is; in merge mode the book-level merge runs exactly as before
    (books present in the body replace the same-id book on disk, books
    absent from the body are preserved, tombstoned ids never come
    back)."""
    merged = data
    if (mode == "merge" and isinstance(current, dict)
            and isinstance(current.get("books"), list)
            and isinstance(data, dict) and isinstance(data.get("books"), list)):
        disk_by_id = {}
        for b in current["books"]:
            if isinstance(b, dict) and b.get("id"):
                disk_by_id[b["id"]] = b
        new_by_id = {}
        new_no_id = []
        for b in data["books"]:
            if isinstance(b, dict) and b.get("id"):
                new_by_id[b["id"]] = b
            else:
                new_no_id.append(b)
        merged_books = []
        for b in current["books"]:
            if isinstance(b, dict) and b.get("id") and b["id"] in new_by_id:
                merged_books.append(new_by_id[b["id"]])
            else:
                merged_books.append(b)
        for b in data["books"]:
            if isinstance(b, dict) and b.get("id") and b["id"] not in disk_by_id:
                merged_books.append(b)
        merged_books.extend(new_no_id)
        # v1.11.68 (M2): a tombstoned book never comes back through
        # the merge — whether the stale body still carries it or
        # the disk copy still has it.
        merged_books = [b for b in merged_books
                        if not (isinstance(b, dict)
                                and b.get("id") in load_testbook_tombstones())]
        merged = dict(data)
        merged["books"] = merged_books
    return merged


def save_testbook(data, mode="merge"):
    # v1.11.61 (M-DATA2): book-level merge — books present in the new
    # body replace the same-id book on disk; books absent from the body
    # are preserved from disk. Two tabs editing different books no
    # longer wipe each other's counts (the whole-replace save did:
    # tab A saved, tab B saved its older snapshot and A's counts were
    # silently gone). Order is the disk order, with genuinely new
    # books appended in body order; books without an id are appended
    # as-is.
    # v1.11.67 (PR1, seq/ETag): the merge above is now only the
    # LEGACY / stale-beacon fallback (mode="merge"). A seq-matched
    # full save uses mode="replace": the body replaces the testbook
    # wholesale, with NO book-level merge — so a deliberately deleted book
    # is NOT resurrected by a stale merge. The 1.11.61 caveat
    # ("a book-level merge would resurrect a deliberately deleted
    # book") is resolved by the seq protocol, not left as a comment:
    # the client sends X-Testbook-Seq / _seq with every save, a stale
    # full save is rejected (409) and rebased client-side (3-way
    # merge at topic granularity, which respects deletions), and only
    # a stale BEACON — which cannot be rebased — falls back to the
    # merge (safe: no book-delete UI exists, so a book absent from a
    # stale beacon body is a book added later, which the merge
    # correctly preserves). mode="merge" stays the default so direct
    # callers (tests, legacy clients) keep the old behaviour.
    # v1.11.68 (audit #2, M2): the 1.11.67 claim above was WRONG for
    # the beacon path — a stale beacon body still carries the deleted
    # book, so the merge resurrected it (live-confirmed by two audit
    # inspectors). The fix is a tombstone: a replace save records the
    # ids it deletes (testbook_tombstones.json, beside seq.json), and
    # the merge NEVER restores a tombstoned id — neither from disk
    # nor from the stale body. A later replace save containing the id
    # clears its tombstone (a deliberate re-add). load_testbook's
    # restore paths apply the same filter, so a backup/seed/cloud
    # restore cannot resurrect one either.
    with STATE_LOCK:
        merged = data
        try:
            current, _ = read_json_file(TESTBOOK_FILE)
        except Exception:
            current = None
        if (mode == "replace" and isinstance(data, dict)
                and isinstance(data.get("books"), list)):
            new_ids = {b.get("id") for b in data["books"]
                       if isinstance(b, dict) and b.get("id")}
            disk_ids = set()
            if (isinstance(current, dict)
                    and isinstance(current.get("books"), list)):
                disk_ids = {b.get("id") for b in current["books"]
                            if isinstance(b, dict) and b.get("id")}
            tombs = load_testbook_tombstones()
            new_tombs = (tombs | (disk_ids - new_ids)) - new_ids
            if new_tombs != tombs:
                _write_testbook_tombstones(new_tombs)
        # v1.11.73 (audit #3, P-102): the merge itself is now the pure
        # _compute_testbook_merge — save_testbook only persists.
        merged = _compute_testbook_merge(data, mode, current)
        atomic_write_json(TESTBOOK_FILE, merged)
        bump_seq("testbook")  # v1.11.67 (PR1): one bump per persisted change
        create_backup("testbook")
        CLOUD_SYNC.request()
    return merged


def save_testbook_if_changed(old_tb, merged):
    """v1.11.73 (audit #3, P-102): mirror of save_state_if_changed
    (L14) for the testbook stream. When the merged testbook is
    byte-identical to the stored one, skip the write + bump_seq
    entirely: a second open tab no longer eats an extra 409 (and a
    rebase + retry with a ~103KB payload) for a save that changed
    nothing, and a debounced no-op testbook save no longer churns the
    counter. Returns (testbook, changed). Callers pass the merged
    result of _compute_testbook_merge; a no-op is only possible when
    the book ids are identical, so skipping never drops a tombstone
    update. The adopt path bypasses this helper (see
    _post_api_testbook): an adopted save always writes + bumps, so the
    L6 contract adopt -> client+1 is kept."""
    if merged == old_tb:
        return old_tb, False
    return save_testbook(merged, mode="replace"), True


def read_state():
    """Side-effect-free state read (v1.11.38, P3-11): returns
    (data, status) where status is "ok", "missing", "corrupt" or
    "invalid". Reads the file and validates it — it never writes,
    migrates or restores anything. Callers that need the old
    load-then-migrate behaviour use load_state()."""
    data, _ = read_json_file(STATE_FILE)
    if data is not None and valid_state(data):
        return data, "ok"
    if os.path.isfile(STATE_FILE):
        return None, "corrupt"
    return None, "missing"


def migrate_state(data):
    """Explicit one-time state migration (v1.11.38, P3-11): merges
    `data` onto the schema and rewrites the file once when the stored
    version differs or rejected keys are present. Returns the merged
    state. Called only from load_state()."""
    merged = merge_state(data)
    # Migration on load (audit §5 item 1.9): a file written before
    # the schema existed (no version field) or carrying rejected
    # keys is rewritten once, migrated, so the disk copy is clean
    # and future loads need no migration.
    if data.get("version") != STATE_SCHEMA_VERSION or state_rejected_keys(data):
        try:
            atomic_write_json(STATE_FILE, merged)
            bump_seq("state")  # v1.11.67 (PR1): a migration is a persisted change
            print("Migrated state.json to schema v{}".format(STATE_SCHEMA_VERSION))
        except Exception as exc:
            print("state migration write failed: {}".format(exc))
    return merged


def load_state():
    data, status = read_state()
    if status == "ok":
        return migrate_state(data)
    if status == "corrupt":
        # Corrupt (unparseable, or valid JSON with the wrong shape) —
        # preserve it before any recovery overwrites it (BUG-009).
        _preserve_corrupt(STATE_FILE)
        print("state.json is corrupt — restoring from backup")
    entry, backup = newest_verified_backup("state")
    if backup is not None:
        atomic_write_json(STATE_FILE, backup)
        bump_seq("state")  # v1.11.67 (PR1): a restore is a persisted change
        print("Restored state.json from backup {}".format(entry["file"]))
        return merge_state(backup)
    data, _ = read_json_file(APP_STATE_FILE)
    if data is not None and valid_state(data):
        atomic_write_json(STATE_FILE, data)
        bump_seq("state")  # v1.11.67 (PR1)
        return merge_state(data)
    data = cloud_restore_latest("state")
    if data is not None:
        atomic_write_json(STATE_FILE, data)
        bump_seq("state")  # v1.11.67 (PR1)
        return merge_state(data)
    return dict(DEFAULT_STATE)


def save_state(data):
    with STATE_LOCK:
        merged = merge_state(data)
        # v1.11.73 (audit #3, L23): bump the counter BEFORE the state
        # write — if the process dies between the two atomic writes,
        # the counter is one generation AHEAD of the content (safe
        # direction: a client holding the old seq 409s and rebases onto
        # identical state) instead of the content being one generation
        # ahead of the counter. Pinned by
        # TestAudit3Batch1_1173.test_l23_seq_bumped_before_state_write.
        bump_seq("state")  # v1.11.67 (PR1): one bump per persisted change
        atomic_write_json(STATE_FILE, merged)
        create_backup("state")
        CLOUD_SYNC.request()
    return merged


def save_state_if_changed(old_state, merged):
    """v1.11.71 (audit #2, L14): server-side no-op short-circuit — the
    counterpart of the client's lastSentStateBody skip (app.js). When
    the merged state is byte-identical to the stored state, skip the
    write + bump_seq entirely: a second open tab no longer eats an
    extra 409 (and a rebase + retry) for a save that changed nothing,
    and a pagehide beacon that POSTs an unchanged state no longer
    churns the counter. Returns (state, changed). The comparison is
    on merge_state(merged) — exactly what save_state would persist —
    against the stored state (load_state already returns merge_state
    canonical form), so sanitization/clamping differences never count
    as changes. A skipped save leaves the seq untouched, so a second
    tab's next full save with the same seq is still current — that is
    the point, not a protocol break.

    v1.11.73 (audit #3, P-101): the skip ALSO removes the seq-bump
    side effect the L-PERF1 repro relied on — a same-seq stale
    in-flight POST can now land 200 instead of 409 + silent rebase,
    and the correction path is the queued save carrying the change as
    an explicit value (for `done` the real app unticks with
    `state.done[b.id] = false`, never `delete`, so the queued save
    overwrites the stale tick and the final state self-heals; the
    L-PERF1 repro was fixed to use that real toggle). The beacon-only
    revert of the skip (option (c) in the audit) was considered and
    DECLINED: one extra bump per pagehide is not worth re-introducing
    for a hole the queue already closes."""
    to_store = merge_state(merged)
    if to_store == old_state:
        return old_state, False
    return save_state(merged), True


def _programme_range():
    """(first, last) programme dates, for recurring-event expansion."""
    data, _ = read_json_file(CALENDAR_DATA_FILE)
    boxes = []
    if isinstance(data, dict) and isinstance(data.get("boxes"), list):
        boxes = data["boxes"]
    else:
        shipped, _ = read_json_file(os.path.join(BASE, "data.json"))
        if isinstance(shipped, dict) and isinstance(shipped.get("boxes"), list):
            boxes = shipped["boxes"]
    if boxes:
        # v1.11.45 (bug-hunt B-07): one bad box date used to kill every
        # pull/push via unguarded strptime. Skip unparseable dates; the
        # range falls back to the remaining valid min/max (or today+180d
        # when none parses, as before).
        parsed = []
        for b in boxes:
            d = b.get("date")
            if not d:
                continue
            try:
                parsed.append(datetime.strptime(d, "%Y-%m-%d").date())
            except Exception:
                continue
        if parsed:
            return (min(parsed), max(parsed))
    today = datetime.now(tz=TEHRAN).date()
    return (today, today + timedelta(days=180))


class ProgrammeCorruptError(Exception):
    """calendar_data.json exists but is unreadable and no verified backup
    restores it (v1.11.25, QA BUG-024). The shipped seed must NEVER be
    substituted silently here: it would drop every Google link and every
    programme change since install, and the next save would persist the
    stale seed over the real data. Handlers turn this into a 500 with
    this message; the sync path records it in the sync log."""


def load_programme():
    data, _ = read_json_file(CALENDAR_DATA_FILE)
    if isinstance(data, dict) and isinstance(data.get("boxes"), list):
        data.setdefault("uid_map", {})
        data.setdefault("tombstone_uids", [])
        data.setdefault("tombstone_box_ids", [])
        data.setdefault("meta", {})
        return data
    had_file = os.path.isfile(CALENDAR_DATA_FILE)
    if had_file:
        # Corrupt (unparseable, or valid JSON with the wrong shape) —
        # preserve it before any recovery overwrites it (v1.11.23, QA
        # BUG-009). Without this, a corrupt programme silently fell
        # back to the shipped 318-box seed with an empty uid_map —
        # every Google link lost.
        _preserve_corrupt(CALENDAR_DATA_FILE)
        print("calendar_data.json is corrupt — restoring from backup")
    entry, backup = newest_verified_backup("programme")
    if backup is not None:
        atomic_write_json(CALENDAR_DATA_FILE, backup)
        print("Restored calendar programme from backup {}".format(entry["file"]))
        return backup
    if had_file:
        # v1.11.25 (QA BUG-024): corrupt WITH no backup — never fall back
        # to the shipped seed. The corrupt bytes are already preserved
        # as .corrupt-<ts>; the user restores a backup or repairs the
        # file by hand. The seed is only for a first install (no file
        # ever existed).
        raise ProgrammeCorruptError(
            "فایل برنامه (calendar_data.json) خراب است و بکاپی برای بازیابی نیست — "
            "فایل خراب حفظ شده است؛ یک بکاپ را restore کن یا فایل را دستی برگردان")
    shipped, _ = read_json_file(os.path.join(BASE, "data.json"))
    if isinstance(shipped, dict) and isinstance(shipped.get("boxes"), list):
        return {"meta": dict(shipped.get("meta") or {}),
                "boxes": shipped["boxes"], "uid_map": {},
                "tombstone_uids": [], "tombstone_box_ids": []}
    return {"meta": {}, "boxes": [], "uid_map": {},
            "tombstone_uids": [], "tombstone_box_ids": []}


def save_programme(prog):
    with STATE_LOCK:
        atomic_write_json(CALENDAR_DATA_FILE, prog)
        create_backup("programme")
        CLOUD_SYNC.request()
    return prog


def load_calendar_config():
    data, _ = read_json_file(CALENDAR_CONFIG_FILE)
    if isinstance(data, dict):
        data.setdefault("log", [])
        return data
    # v1.11.45 (bug-hunt B-08): a corrupt config used to be silently
    # replaced by defaults and the next save destroyed the corrupt
    # bytes for good (the BUG-009 fix never extended here). Preserve
    # it first, exactly like load_state does.
    _preserve_corrupt(CALENDAR_CONFIG_FILE)
    return {"ics_url": "", "interval_minutes": 30, "enabled": False,
            "last_sync": None, "last_error": None, "last_summary": None,
            "log": []}


def save_calendar_config(cfg):
    atomic_write_json(CALENDAR_CONFIG_FILE, cfg)


def load_oauth():
    data, _ = read_json_file(GOOGLE_OAUTH_FILE)
    if isinstance(data, dict):
        # Backfill the default Client ID for installs that saved an empty
        # one before it existed (e.g. a cleared-credentials file).
        if not (data.get("client_id") or "").strip():
            data["client_id"] = DEFAULT_GOOGLE_CLIENT_ID
        return data
    # v1.11.45 (bug-hunt B-08): preserve a corrupt OAuth file before
    # falling back to defaults (BUG-009 pattern) — the tokens are the
    # one thing that cannot be re-derived from anywhere else.
    _preserve_corrupt(GOOGLE_OAUTH_FILE)
    return {"client_id": DEFAULT_GOOGLE_CLIENT_ID, "client_secret": "",
            "access_token": "", "refresh_token": "", "expires_at": 0,
            "account_email": "", "connected_at": "", "last_error": None,
            "pending_state": "", "pending_state_ts": 0,
            "pending_verifier": "", "pending_flows": {}}


def save_oauth(cfg):
    # Credential file (holds the Google OAuth tokens): 0600, owner only
    # (audit §5 item 1.10).
    atomic_write_json(GOOGLE_OAUTH_FILE, cfg, mode=0o600)


def load_push_state():
    """Load google_push_state.json (the push bookkeeping: event_map,
    ical_map, created event ids, what the app edited, what is pending,
    last push, done_synced). v1.11.25 (QA BUG-025): this file had NO
    backup or recovery — losing it meant the next push re-created every
    event and duplicated Google's calendar. It now recovers exactly like
    the other stores: preserve the corrupt file (.corrupt-<ts>), restore
    the newest verified push backup."""
    data, _ = read_json_file(GOOGLE_PUSH_FILE)
    had_file = os.path.isfile(GOOGLE_PUSH_FILE)
    if not isinstance(data, dict):
        if had_file:
            _preserve_corrupt(GOOGLE_PUSH_FILE)
            print("google_push_state.json is corrupt — restoring from backup")
        entry, backup = newest_verified_backup("push")
        if backup is not None and isinstance(backup, dict):
            atomic_write_json(GOOGLE_PUSH_FILE, backup)
            print("Restored push state from backup {}".format(entry["file"]))
            data = backup
    if not isinstance(data, dict):
        data = {}
        if had_file:
            # v1.11.45 (bug-hunt B-20): corrupt with NO verified backup —
            # the maps reset to empty and the next push would silently
            # re-create every event (duplicates). Surface the reset in
            # last_push so push_status_payload shows it instead of
            # looking like a clean first run.
            data["last_push"] = {
                "ts": iso_now(), "ok": False,
                "error": "وضعیت همگام‌سازی خراب بود و بکاپی برای بازیابی نبود — پیوندها بازنشانی شدند؛ همگام‌سازی بعدی رویدادها را دوباره می‌سازد"}
    data.setdefault("event_map", {})
    data.setdefault("ical_map", {})
    data.setdefault("created_event_ids", [])
    data.setdefault("app_edited_at", {})
    data.setdefault("last_pushed", {})
    data.setdefault("pending", [])
    data.setdefault("conflicts", [])
    data.setdefault("last_push", None)
    # done_synced (v1.11.7): boxId -> the done value Google last had
    # (True/False). The loop-prevention record for the two-way done
    # sync: a push PATCHes only when local != done_synced, and a pull
    # applies Google's flag only when local == done_synced (or the
    # box was never synced — first sync, Google wins).
    data.setdefault("done_synced", {})
    return data


def save_push_state(ps):
    with STATE_LOCK:
        atomic_write_json(GOOGLE_PUSH_FILE, ps)
    # v1.11.25 (QA BUG-025): the push state is backed up like the other
    # stores now — create_backup dedupes identical content, so the
    # frequent small saves stay cheap.
    create_backup("push")



_SUBJECTS_FALLBACK = [
    {"id": "exam-analysis", "fa": "تحلیل آزمون", "en": "Exam Analysis", "type": "other"},
    {"id": "error-review", "fa": "مرور دفترچه خطا", "en": "Error Notebook Review", "type": "other"},
    {"id": "exam-review", "fa": "مرور و جمع‌بندی آزمون", "en": "Exam Review & Summary", "type": "other"},
    {"id": "advising", "fa": "جلسه مشاور درسی", "en": "Study Counselling Session", "type": "other"},
    {"id": "english", "fa": "زبان انگلیسی", "en": "English", "type": "general", "core": True},
    {"id": "calculus", "fa": "حسابان", "en": "Calculus", "type": "specialized", "core": True},
    {"id": "chemistry", "fa": "شیمی", "en": "Chemistry", "type": "specialized", "core": True},
    {"id": "physics", "fa": "فیزیک", "en": "Physics", "type": "specialized", "core": True},
    {"id": "geometry", "fa": "هندسه", "en": "Geometry", "type": "specialized", "core": True},
    {"id": "discrete", "fa": "گسسته", "en": "Discrete Math", "type": "specialized", "core": True},
    {"id": "literature", "fa": "ادبیات", "en": "Literature", "type": "general", "core": True},
    {"id": "persian", "fa": "فارسی", "en": "Persian", "type": "general"},
    {"id": "arabic", "fa": "عربی", "en": "Arabic", "type": "general", "core": True},
    {"id": "dini", "fa": "دینی", "en": "Religion", "type": "general", "core": True},
    {"id": "language", "fa": "زبان", "en": "Language", "type": "general"},
    {"id": "exam", "fa": "آزمون", "en": "Exam", "type": "exam"},
]
_SUBJECTS_CACHE = None


def load_subjects():
    """The single SUBJECTS table (v1.11.38, P3-12): read from
    public/i18n.js (between the SUBJECTS_TABLE_BEGIN/END markers —
    strict JSON), cached after the first read. Falls back to the
    embedded copy if the markers are missing (e.g. a hand-edited
    i18n.js) so ICS title parsing never breaks."""
    global _SUBJECTS_CACHE
    if _SUBJECTS_CACHE is not None:
        return _SUBJECTS_CACHE
    try:
        with open(os.path.join(PUBLIC, "i18n.js"), encoding="utf-8") as f:
            text = f.read()
        m = re.search(r"// SUBJECTS_TABLE_BEGIN\s*\nconst SUBJECTS = (\[.*?\]);\s*\n// SUBJECTS_TABLE_END",
                      text, re.S)
        if m:
            rows = json.loads(m.group(1))
            if isinstance(rows, list) and rows and all(
                    isinstance(r, dict) and r.get("fa") for r in rows):
                _SUBJECTS_CACHE = rows
                return rows
    except Exception as exc:
        print("load_subjects fell back to embedded table: {}".format(exc))
    _SUBJECTS_CACHE = list(_SUBJECTS_FALLBACK)
    return _SUBJECTS_CACHE
