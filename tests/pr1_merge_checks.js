// PR1 client-merge checks (v1.11.70, audit #2 L26).
//
// Runs the merge functions extracted VERBATIM from the CURRENT
// public/app.js (same brace-match extraction the PR1 builder used)
// through the audit's 12 Node checks plus the three edge cases the
// audit found uncovered: L3 (merge with a null base), L4 (duplicate
// identical array elements) and L5 (array reordering).
//
// Usage: node tests/pr1_merge_checks.js   (exit 0 iff all checks pass)
// The in-repo TestAudit2Batch3_1170.test_pr1_client_merge_edges
// runs this file and asserts exit 0 + "FAILS: 0".
const fs = require("fs");
const path = require("path");

const appPath = path.join(__dirname, "..", "public", "app.js");
const app = fs.readFileSync(appPath, "utf-8");
const start = app.indexOf("function _jeq1167");
const tbStart = app.indexOf("function threeWayMergeTestbook");
if (start === -1 || tbStart === -1) {
  console.log("FAIL extraction: merge functions not found in app.js");
  console.log("FAILS: 1");
  process.exit(1);
}
let depth = 0, end = -1;
for (let i = app.indexOf("{", tbStart); i < app.length; i++) {
  if (app[i] === "{") depth++;
  else if (app[i] === "}") { depth--; if (depth === 0) { end = i + 1; break; } }
}
if (end === -1) {
  console.log("FAIL extraction: threeWayMergeTestbook brace match failed");
  console.log("FAILS: 1");
  process.exit(1);
}
eval(app.slice(start, end)); // defines _threeWayValue1167 etc. in scope

function eq(a, b) { return JSON.stringify(a) === JSON.stringify(b); }
let fails = 0;
function ck(n, c, d) {
  if (!c) { fails++; console.log("FAIL " + n + " | " + JSON.stringify(d)); }
  else console.log("PASS " + n);
}

// ---- audit's 12 checks (1-10 pass/fail, 11 info-only) ----
// 1. two-tab: base done{}, A adds b001, B adds b002 -> merged takes mine
let base = { done: {}, daysDone: { "2026-11-26": true }, usefulMinutes: {}, custom_boxes: [] };
let mine = { done: { b001: true }, daysDone: { "2026-11-26": true }, usefulMinutes: { b001: 111 }, custom_boxes: [] };
let theirs = { done: { b002: true }, daysDone: { "2026-11-26": true }, usefulMinutes: {}, custom_boxes: [] };
let out = threeWayMergeState(base, mine, theirs);
ck("JS merged-keys take mine", eq(out.done, { b001: true }), out.done);
// 2. daysDone per-entry: mine deleted entry, theirs kept -> stays deleted
base = { daysDone: { "2026-11-26": true, "2026-11-27": true } }; mine = { daysDone: { "2026-11-27": true } }; theirs = { daysDone: { "2026-11-26": true, "2026-11-27": true } };
out = threeWayMergeState(base, mine, theirs);
ck("JS mine-deleted daysDone stays deleted", eq(out.daysDone, { "2026-11-27": true }), out.daysDone);
// 3. server deleted, mine untouched -> deletion wins
base = { daysDone: { "2026-11-26": true } }; mine = { daysDone: { "2026-11-26": true } }; theirs = { daysDone: {} };
out = threeWayMergeState(base, mine, theirs);
ck("JS server-deleted untouched entry wins", eq(out.daysDone, {}), out.daysDone);
// 4. server deleted, mine CHANGED entry -> mine wins (delete/modify conflict)
base = { daysDone: { "2026-11-26": true } }; mine = { daysDone: { "2026-11-26": false } }; theirs = { daysDone: {} };
out = threeWayMergeState(base, mine, theirs);
ck("JS server-deleted but mine-changed -> mine wins", eq(out.daysDone, { "2026-11-26": false }), out.daysDone);
// 5. activeTimer whole-object: mine unchanged -> theirs; mine changed -> mine
base = { activeTimer: { boxId: "bT", startedAt: 1000 } }; mine = { activeTimer: { boxId: "bT", startedAt: 1000 } }; theirs = { activeTimer: { boxId: "bT", startedAt: 5000 } };
out = threeWayMergeState(base, mine, theirs);
ck("JS activeTimer unchanged-in-mine takes theirs", eq(out.activeTimer, { boxId: "bT", startedAt: 5000 }), out.activeTimer);
mine = { activeTimer: null };
out = threeWayMergeState(base, mine, theirs);
ck("JS activeTimer changed-in-mine takes mine (null)", out.activeTimer === null, out.activeTimer);
// 6. custom_boxes array: both tabs append different boxes -> both survive, order base+mine+theirs
base = { custom_boxes: [{ id: "cb0" }] }; mine = { custom_boxes: [{ id: "cb0" }, { id: "cbA" }] }; theirs = { custom_boxes: [{ id: "cb0" }, { id: "cbB" }] };
out = threeWayMergeState(base, mine, theirs);
ck("JS array appends both survive", eq(out.custom_boxes, [{ id: "cb0" }, { id: "cbA" }, { id: "cbB" }]), out.custom_boxes);
// 7. array element deleted in mine stays deleted
base = { custom_boxes: [{ id: "cb0" }, { id: "cb1" }] }; mine = { custom_boxes: [{ id: "cb0" }] }; theirs = { custom_boxes: [{ id: "cb0" }, { id: "cb1" }] };
out = threeWayMergeState(base, mine, theirs);
ck("JS array mine-deleted stays deleted", eq(out.custom_boxes, [{ id: "cb0" }]), out.custom_boxes);
// 8. testbook: book deleted in mine stays deleted; other book count changed on server lands
base = { books: [{ id: "geom", chapters: [{ id: "g1", topics: [{ id: "t1", solved: 1 }] }] }, { id: "calc", chapters: [{ id: "c1", topics: [{ id: "t1", solved: 5 }] }] }] };
mine = { books: [{ id: "calc", chapters: [{ id: "c1", topics: [{ id: "t1", solved: 5 }] }] }] };
theirs = { books: [{ id: "geom", chapters: [{ id: "g1", topics: [{ id: "t1", solved: 1 }] }] }, { id: "calc", chapters: [{ id: "c1", topics: [{ id: "t1", solved: 9 }] }] }] };
out = threeWayMergeTestbook(base, mine, theirs);
ck("JS tb mine-deleted book stays deleted + server count lands", eq(out.books, [{ id: "calc", chapters: [{ id: "c1", topics: [{ id: "t1", solved: 9 }] }] }]), out.books);
// 9. subjects (primitive array): mine deletes one, theirs keeps -> stays deleted; theirs adds -> kept
base = { subjects: ["a", "b"] }; mine = { subjects: ["a"] }; theirs = { subjects: ["a", "b", "c"] };
out = threeWayMergeState(base, mine, theirs);
ck("JS primitive-array delete+add", eq(out.subjects, ["a", "c"]), out.subjects);
// 10. scalar: mine unchanged takes theirs; mine changed takes mine
base = { theme: "dark" }; mine = { theme: "dark" }; theirs = { theme: "light" };
out = threeWayMergeState(base, mine, theirs);
ck("JS scalar unchanged takes theirs", out.theme === "light", out.theme);
mine = { theme: "blue" };
out = threeWayMergeState(base, mine, theirs);
ck("JS scalar changed takes mine", out.theme === "blue", out.theme);
// 11. key added by BOTH sides (absent in base), different dict values -> mine wins wholesale (theirs sub-entries lost)
base = {}; mine = { examTargets: { a: 1 } }; theirs = { examTargets: { b: 2 } };
out = threeWayMergeState(base, mine, theirs);
console.log("INFO both-added-same-dict-key ->", JSON.stringify(out.examTargets), "(theirs entry b lost if mine wins wholesale)");

// ---- L3: merge with a null base (no last-synced snapshot) ----
// A null base means "no agreed snapshot": keys present only on the
// server side read as "deleted in mine" and are dropped — the merge
// never crashes and stays deterministic.
out = threeWayMergeState(null, { theme: "dark" }, { theme: "light" });
ck("L3 null-base scalar takes mine", out.theme === "dark", out.theme);
out = threeWayMergeState(null, { daysDone: { "2026-11-26": true } }, { daysDone: { "2026-11-26": true, "2026-11-27": true } });
ck("L3 null-base dict takes mine only", eq(out.daysDone, { "2026-11-26": true }), out.daysDone);
out = threeWayMergeTestbook(null, { books: [{ id: "calc" }] }, { books: [{ id: "geom" }, { id: "calc" }] });
ck("L3 null-base testbook takes mine only", eq(out.books, [{ id: "calc" }]), out.books);
out = threeWayMergeState(null, null, { theme: "light" });
ck("L3 null-base + null-mine takes theirs", out.theme === "light", out.theme);

// ---- L4: duplicate identical array elements (Map key collision) ----
// Elements key by id (or JSON for primitives), so duplicates collapse
// to a single copy — the merge never emits the same element twice.
out = threeWayMergeState({ custom_boxes: [{ id: "cb0" }, { id: "cb0" }] }, { custom_boxes: [{ id: "cb0" }, { id: "cb0" }] }, { custom_boxes: [{ id: "cb0" }, { id: "cb0" }] });
ck("L4 duplicate id elements collapse to one", eq(out.custom_boxes, [{ id: "cb0" }]), out.custom_boxes);
out = threeWayMergeState({ custom_boxes: [{ id: "cb0" }] }, { custom_boxes: [{ id: "cb0" }, { id: "cb0" }, { id: "cbA" }] }, { custom_boxes: [{ id: "cb0" }] });
ck("L4 duplicate in mine + new element", eq(out.custom_boxes, [{ id: "cb0" }, { id: "cbA" }]), out.custom_boxes);
out = threeWayMergeState({ subjects: ["a", "a", "b"] }, { subjects: ["a", "a", "b"] }, { subjects: ["a", "a", "b"] });
ck("L4 duplicate primitives collapse to one", eq(out.subjects, ["a", "b"]), out.subjects);

// ---- L5: array reordering does not survive the merge ----
// The array merge walks the BASE order; a reorder on one side only
// (or both) comes back in base order — order is not a merged value.
out = threeWayMergeState({ custom_boxes: [{ id: "a" }, { id: "b" }] }, { custom_boxes: [{ id: "b" }, { id: "a" }] }, { custom_boxes: [{ id: "a" }, { id: "b" }] });
ck("L5 reorder in mine only -> base order", eq(out.custom_boxes, [{ id: "a" }, { id: "b" }]), out.custom_boxes);
out = threeWayMergeState({ custom_boxes: [{ id: "a" }, { id: "b" }] }, { custom_boxes: [{ id: "a" }, { id: "b" }] }, { custom_boxes: [{ id: "b" }, { id: "a" }] });
ck("L5 reorder in theirs only -> base order", eq(out.custom_boxes, [{ id: "a" }, { id: "b" }]), out.custom_boxes);
out = threeWayMergeState({ custom_boxes: [{ id: "a" }, { id: "b" }] }, { custom_boxes: [{ id: "b" }, { id: "a" }] }, { custom_boxes: [{ id: "b" }, { id: "a" }] });
ck("L5 reorder on both sides -> base order", eq(out.custom_boxes, [{ id: "a" }, { id: "b" }]), out.custom_boxes);

console.log("FAILS: " + fails);
process.exit(fails ? 1 : 0);
