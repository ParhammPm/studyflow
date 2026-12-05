// Konkur local site — History & Performance Analysis ("تاریخچه و تحلیل عملکرد").
// READ-ONLY analytics: every number here is computed live from the app's real
// data (allBoxes() + state.done/state.tests + TESTBOOK + state.exams). Nothing
// in this file ever writes to state.json, testbook.json or data.json — the
// archive is a view, never a store. Where a metric has no real data behind it
// (e.g. ACTUAL study hours — boxes only carry scheduled start/end times),
// the UI says so and shows scheduled hours, clearly labelled, instead.
// v1.8.0: actual study time IS recorded now — per-box timer + a manual
// «دقیقه واقعی» entry, stored in state.actualMinutes (seconds) — so the
// charts show actual hours ALONGSIDE scheduled hours, never mixed.
// Charting is dependency-free inline SVG so the app still works offline.
"use strict";

/* ---------- UI prefs only (localStorage; never user data) ---------- */
const AN_KEY = "konkur-analytics-v1";
const AN_DEF = {
  year: 1405, month: "all", week: "all", from: "", to: "",
  // v1.11.42 (UI-audit batch 2, item 11): the default range is the
  // last 4 weeks, not the current week — a 5-day window gives the
  // weekly trend and realisation charts a single point, which is not
  // a trend. «کل برنامه» (AN.range === "all") is the whole programme.
  range: "4weeks",
  subject: "all", type: "all", status: "all", exam: "all", book: "all", chapter: "all",
  // v1.11.44 (audit bug 3): month keys are Jalali "YYYY-MM" now —
  // the defaults are filled state-driven in anLoadPrefs (first vs last
  // programme month for the compare, last programme month for the
  // archive), never hardcoded Aban/Azar.
  cmpA: "", cmpB: "", cmpAFrom: "", cmpATo: "", cmpBFrom: "", cmpBTo: "",
  archMonth: "", archPage: 0, archQuery: "",
  heatYear: 1405, heatDay: null, subj: "حسابان", heatMode: "actual",
  // v1.11.42 (item 14): the Analytics filters start collapsed behind
  // the «فیلترها ▸» toggle (UI pref only, never user data).
  filtersOpen: false
};
function anLoadPrefs() {
  let s = {};
  try { s = JSON.parse(localStorage.getItem(AN_KEY) || "{}"); } catch (e) { s = {}; }
  // v1.11.5: the old 3-way type filter had a "desc" (descriptive) option;
  // the new activity filter has study/homework/other instead, with no
  // single equivalent — a saved "desc" falls back to "all" (visible).
  if (s.type === "desc") s.type = "all";
  // v1.11.42 (item 11): "week" was only ever the old default range
  // (no UI ever let the user pick it explicitly) — a saved "week"
  // is the old default, so it migrates to the new 4-week default.
  if (s.range === "week") s.range = "4weeks";
  // v1.11.44 (audit bug 3): month keys are Jalali "YYYY-MM" now —
  // migrate the old "aban"/"azar" and Gregorian "2026-10"/"2026-11".
  const mig = { aban: "1405-08", azar: "1405-09", "2026-10": "1405-08", "2026-11": "1405-09" };
  ["month", "cmpA", "cmpB", "archMonth"].forEach(k => { if (mig[s[k]]) s[k] = mig[s[k]]; });
  const merged = Object.assign({}, AN_DEF, s);
  // State-driven defaults: the compare defaults to the first vs last
  // programme month, the archive to the last programme month; a saved
  // archive month outside the current programme range clamps to it.
  const keys = (typeof anMonthKeys === "function") ? anMonthKeys() : [];
  if (!merged.cmpA) merged.cmpA = keys[0] || "";
  if (!merged.cmpB) merged.cmpB = keys[keys.length - 1] || "";
  if (!merged.archMonth || !keys.includes(merged.archMonth)) merged.archMonth = keys[keys.length - 1] || "";
  return merged;
}
let AN = anLoadPrefs();
function anSavePrefs() { try { localStorage.setItem(AN_KEY, JSON.stringify(AN)); } catch (e) {} }

/* ---------- Dates ---------- */
// Programme range (audit §5 item 1.7): state-driven, like app.js —
// programmeStart()/programmeEnd() live in app.js (loaded first).
// Falls back to the original Aban/Azar range if they are unavailable.
function anRangeStart() {
  return (typeof programmeStart === "function") ? programmeStart() : "2026-10-24";
}
function anRangeEnd() {
  return (typeof programmeEnd === "function") ? programmeEnd() : "2026-12-18";
}
function anJalali(iso) {
  // v1.11.38 (P3-12): thin wrapper over jalaliParts (the single Jalali
  // reference) — the old Aban/Azar-only day-count arithmetic is gone.
  // v1.11.44 (audit bug 3): the full Jalali range now — {year, month
  // (1..12), day} for ANY date. The Aban/Azar-only gate (month 1|2,
  // null outside) is gone: a Dey programme no longer falls through
  // to Gregorian grouping. Null only for invalid input.
  try {
    const p = jalaliParts(iso);
    if (!p || !isFinite(p.jy) || !isFinite(p.jm) || !isFinite(p.jd)) return null;
    return { year: p.jy, month: p.jm, day: p.jd };
  } catch (e) {
    return null;
  }
}
// Jalali months spanned by the (state-driven) programme range, as
// "YYYY-MM" keys — Aban/Azar 1405 today, Dey (and beyond) tomorrow.
function anMonthKeys() {
  const keys = [];
  let p0, p1;
  try { p0 = jalaliParts(anRangeStart()); p1 = jalaliParts(anRangeEnd()); } catch (e) { return keys; }
  if (!p0 || !p1) return keys;
  let y = p0.jy, m = p0.jm;
  while (y < p1.jy || (y === p1.jy && m <= p1.jm)) {
    keys.push(y + "-" + String(m).padStart(2, "0"));
    if (++m > 12) { m = 1; y++; }
  }
  return keys;
}
function anMonthKey(iso) {
  const j = anJalali(iso);
  // Invalid date only: group by its Gregorian calendar month instead
  // of dropping it from month counts. Every real date has a Jalali
  // month now (bug 3) — no Gregorian fallback for in-range boxes.
  if (!j) return iso.slice(0, 7);
  return j.year + "-" + String(j.month).padStart(2, "0");
}
function anMonthSpan(key) {
  // Full Jalali month, from gregorianFromJalali (the single converter
  // the other way) — never a hardcoded Aban/Azar span again.
  const m = /^(\d{4})-(\d{2})$/.exec(key || "");
  if (!m) return null;
  const jy = +m[1], jm = +m[2];
  if (jm < 1 || jm > 12) return null;
  try {
    return { from: gregorianFromJalali(jy, jm, 1),
             to: gregorianFromJalali(jy, jm, jalaliMonthLength(jy, jm)) };
  } catch (e) { return null; }
}
function anMonthLabel(key) {
  const m = /^(\d{4})-(\d{2})$/.exec(key || "");
  if (!m) return key;
  return t(jalaliMonthKey(+m[2]));
}
function anWeekStart(iso) {
  const d = new Date(iso + "T12:00:00");
  const dow = (d.getDay() + 1) % 7; // Saturday = 0
  d.setDate(d.getDate() - dow);
  return isoOf(d);
}
function anWeekList() {
  // Saturday-start weeks spanning the whole (state-driven) programme
  // range, not just Aban/Azar.
  const out = [];
  let w = anWeekStart(anRangeStart());
  const last = addDays(anRangeEnd(), -6);
  while (w <= last) { out.push(w); w = addDays(w, 7); }
  return out;
}
function anRangeBounds() {
  if (AN.year !== 1405) return null; // no real data in any other year
  if (AN.from && AN.to && AN.from <= AN.to) return { from: AN.from, to: AN.to };
  // A half-filled custom range is open-ended, not ignored.
  if (AN.from) return { from: AN.from, to: anRangeEnd() };
  if (AN.to) return { from: anRangeStart(), to: AN.to };
  if (AN.month && AN.month !== "all") return anMonthSpan(AN.month);
  if (AN.week && AN.week !== "all") return { from: AN.week, to: addDays(AN.week, 6) };
  // v1.11.42 (item 11): the default range is the last 4 weeks
  // (28 days ending today); «کل برنامه» (AN.range === "all") is the
  // whole programme.
  if (AN.range === "all") return { from: anRangeStart(), to: anRangeEnd() };
  if (AN.range === "4weeks") return { from: addDays(TODAY, -27), to: TODAY };
  return { from: anWeekStart(TODAY), to: TODAY };
}
function anRangeLabel() {
  const r = anRangeBounds();
  if (!r) return String(AN.year);
  return gregToJalali(r.from).text + " — " + gregToJalali(r.to).text;
}

/* ---------- Box status & shared-ID linking ---------- */
// done = ticked; partial = not ticked but some tests completed; undone = rest.
function anBoxStatus(b) {
  if (isDone(b)) return "done";
  const tr = testOf(b);
  if ((tr.completed || 0) > 0) return "partial";
  return "undone";
}
function anBoxMinutes(b) {
  return minutesBetween(b.start || "00:00", b.end || "00:00");
}
// Box type (v1.8.0, kept): a box is a CLASS box when its title contains
// «کلاس» (live/online classes — data.json carries no class marker field, so
// the title rule is the rule; documented in the final report). Class wins over
// test: 41 of the 104 class boxes in the real programme are also is_test
// boxes, and they count as class. Otherwise test = is_test, descriptive
// = the rest. Counts in the real data: class 104, test 140, desc 74.
// v1.11.5: class-ness now comes from the shared boxIsClass() (app.js) — an
// explicit stored type ("class"/"normal") wins over the title rule, and
// the title rule still backfills old boxes without the field. This 3-way
// split is kept for the type donut / type counts; the FILTER uses the
// 5-way anActivityType() below.
function anBoxType(b) {
  if (boxIsClass(b)) return "class";
  return b.is_test ? "test" : "desc";
}
// 5-way activity type for the History/Analytics filter (v1.11.5, shared
// mapping — the History archive and every Analytics view use this one
// function, so the filter means the same thing everywhere):
//   class    — explicit type "class" or title contains «کلاس» (wins)
//   homework — title contains «تکلیف» / «تکالیف»
//   test     — is_test
//   study    — study keywords (مطالعه/مرور/دیدن/تماشا/ویدیو/پیش‌خوانی/
//              درسنامه/جزوه/تمرین/اتمام/خواندن/خلاصه/جبران/امتحان/آفلاین,
//              or the standalone word «درس»)
//   other    — everything else (e.g. the counselling session)
// Real counts: class 104, homework 18, test 125, study 69, other 2 = 318.
function anActivityType(b) {
  return boxActivityType(b);
}
function anActivityTypeLabel(b) {
  const ty = anActivityType(b);
  return ty === "class" ? t("anTypeClass") : ty === "homework" ? t("anTypeHomework") :
    ty === "test" ? t("anTypeTest") : ty === "study" ? t("anTypeStudy") : t("anTypeOther");
}
function anBoxTypeLabel(b) {
  return anActivityTypeLabel(b);
}
// v1.11.78 (Real/Useful redesign): the EFFECTIVE values — stored ??
// box duration (effRealSeconds/effUsefulSeconds in app.js). The funnel
// every Analytics read goes through: a box with no stored time counts
// its duration as both real and useful. A stored 0 is an explicit 0.
// Scope (b) — the aggregates below count only boxes with evidence of
// work (anHasEvidence); the funnel itself is ungated so cards, box
// detail and the heat-day rows can show the effective value everywhere.
function anActualMinutes(b) {
  return effRealSeconds(b) / 60;
}
function anUsefulMinutes(b) {
  return effUsefulSeconds(b) / 60;
}
// Stored-only readers — the evidence-preserving counterparts of the
// funnel above. anIdleDays and the "actual vs planned" deviation
// insight must see RECORDED time, not the duration default (with the
// effective rule every day would look busy and every deviation ≈ 0).
function anStoredActualMinutes(b) {
  let sec = ((typeof state !== "undefined" && state.actualMinutes) || {})[b.id] || 0;
  if (typeof timerLiveSecondsForBox === "function") sec += timerLiveSecondsForBox(b.id);
  return sec / 60;
}
function anStoredUsefulMinutes(b) {
  const sec = ((typeof state !== "undefined" && state.usefulMinutes) || {})[b.id];
  if (!(sec > 0)) return null;
  return sec / 60;
}
// Scope (b): does this box carry evidence of work — a done tick, a
// stored real/useful value (including an explicit 0), or a timer
// session? (hasEvidence lives in app.js; guarded for harnesses that
// load analytics.js on its own.)
function anHasEvidence(b) {
  if (typeof hasEvidence === "function") return hasEvidence(b);
  return false;
}
// Efficiency of one box, or null when the effective real time is 0.
// A useful of 0 with real > 0 is honestly 0%, not null.
function anBoxEfficiency(b) {
  const u = anUsefulMinutes(b);
  if (u == null) return null;
  const a = anActualMinutes(b);
  if (!(a > 0)) return null;
  return Math.min(100, u / a * 100);
}
// Exam -> book topics, through the same shared-ID chain the app already uses
// for budget progress pills: manual bookLinks first, computed keyword match
// as fallback (budgetTopicLinks). Boxes join through linkedTopicId().
function anExamTopicIds(ex) {
  const ids = new Set();
  (ex.budget || []).forEach(s => (s.chapters || []).forEach(ch => (ch.topics || []).forEach(tp => {
    const manual = topicLinks(tp).map(l => l.sectionId).filter(Boolean);
    if (manual.length) manual.forEach(id => ids.add(id));
    else budgetTopicLinks(s.subject, tp.name).forEach(id => ids.add(id));
  })));
  return ids;
}
function anBookTopicIds(bookId, chapterId) {
  const ids = new Set();
  const book = (TESTBOOK.books || []).find(b => b.id === bookId);
  if (!book) return ids;
  (book.chapters || []).forEach(ch => {
    if (chapterId && chapterId !== "all" && (ch.id || ch.title) !== chapterId) return;
    (ch.topics || []).forEach(tp => ids.add(tp.id));
  });
  return ids;
}
function anApplySharedFilters(list) {
  if (AN.subject !== "all") list = list.filter(b => b.subject === AN.subject);
  // v1.11.5: one 5-way activity filter (all/class/study/test/homework/
  // other) — the same mapping drives the History archive, KPIs, charts,
  // heatmap, subject dashboard, insights and period comparison.
  if (AN.type !== "all") list = list.filter(b => anActivityType(b) === AN.type);
  if (AN.status !== "all") list = list.filter(b => anBoxStatus(b) === AN.status);
  if (AN.exam !== "all") {
    const ex = findExam(AN.exam);
    if (!ex) return [];
    const ids = anExamTopicIds(ex);
    if (!ids.size) return [];
    list = list.filter(b => ids.has(linkedTopicId(b)));
  }
  if (AN.book !== "all") {
    const ids = anBookTopicIds(AN.book, AN.chapter);
    if (!ids.size) return [];
    list = list.filter(b => ids.has(linkedTopicId(b)));
  }
  return list;
}
// Boxes in the selected range + shared filters. Empty when the range has no
// real data (e.g. a year other than 1405).
function anFilteredBoxes() {
  const r = anRangeBounds();
  if (!r) return [];
  return anApplySharedFilters(allBoxes().filter(b => { const sd = boxStudyDay(b) || b.date; return sd >= r.from && sd <= r.to; }));
}
// Archive rows: the archive's own month + shared filters + search text.
// Grouped by STUDY day: a box starting before 03:30 belongs to the
// previous study day (and its Jalali month), not its calendar date.
function anArchiveBoxes() {
  let list = allBoxes().filter(b => anMonthKey(boxStudyDay(b) || b.date) === AN.archMonth);
  list = anApplySharedFilters(list);
  const q = (AN.archQuery || "").trim().toLowerCase();
  if (q) list = list.filter(b => ((b.title || "") + " " + (b.topic || "") + " " + (b.subject || "") + " " + (b.note || "")).toLowerCase().indexOf(q) >= 0);
  return list.sort(compareBoxOrder);
}

/* ---------- Aggregations (all from real boxes) ---------- */
// v1.11.45 (E-07): the efficiency quality gate (anRenderQuality) —
// >=3 boxes with recorded useful AND >=60 real minutes. agg.efficiency
// is non-null with a single useful box, so every display site must go
// through this helper instead of reading agg.efficiency directly.
function anEffGated(agg) {
  if (!agg || agg.efficiency == null) return null;
  if (!(agg.usefulBoxes >= 3 && agg.actualMinutes >= 60)) return null;
  return agg.efficiency;
}
function anAgg(list) {
  // Overdue = study day already ended (after 03:30 the next day) and the
  // box is not done. TODAY is the study day (see app.js study-day rule).
  let planned = 0, done = 0, partial = 0, undone = 0, overdue = 0, minutes = 0;
  let testsDone = 0, correct = 0, wrong = 0, unanswered = 0, actualMinutes = 0;
  let usefulMinutes = 0, usefulBoxes = 0;
  const typeCounts = { test: 0, desc: 0, class: 0 };
  const days = new Set();
  list.forEach(b => {
    planned++; days.add(boxStudyDay(b) || b.date);
    const st = anBoxStatus(b);
    if (st === "done") done++;
    else if (st === "partial") partial++;
    else undone++;
    if ((boxStudyDay(b) || b.date) < TODAY && st !== "done") overdue++;
    minutes += anBoxMinutes(b);
    // v1.11.78, scope (b): real/useful count only boxes with evidence
    // of work — a done box with no stored time counts its full
    // duration, a stored value is kept, and a box with no evidence
    // counts 0. Planned/done/tests counts stay over ALL boxes.
    if (anHasEvidence(b)) {
      actualMinutes += anActualMinutes(b);
      const u = anUsefulMinutes(b);
      usefulMinutes += u; usefulBoxes++;
    }
    typeCounts[anBoxType(b)]++;
    const tr = testOf(b);
    testsDone += tr.completed || 0;
    correct += tr.correct || 0;
    wrong += Math.max(0, (tr.completed || 0) - (tr.correct || 0));
    if ((b.tests_total || 0) > 0) unanswered += Math.max(0, b.tests_total - (tr.completed || 0));
  });
  return { planned, done, partial, undone, overdue, minutes, actualMinutes, usefulMinutes, usefulBoxes,
    efficiency: (usefulBoxes > 0 && actualMinutes > 0) ? Math.min(100, usefulMinutes / actualMinutes * 100) : null,
    typeCounts,
    testsDone, correct, wrong, unanswered,
    acc: testsDone ? (correct / testsDone) * 100 : null,
    real: planned ? (done / planned) * 100 : null, days: days.size };
}
// ---------- v1.11.93 (D4): Class Hours — scheduled vs actual ----------
// Class boxes are the exclusive 3-way split (anBoxType(b) === "class":
// boxIsClass wins over is_test), so class time is never counted twice
// against test/study time. Scheduled = the boxes' planned durations
// (ALL class boxes in the filtered set — a complete, real number).
// Actual = the EFFECTIVE real minutes, but ONLY for class boxes with
// evidence of work (scope (b): a done tick, a stored real/useful value
// or a timer session) — a class box with no evidence contributes 0,
// never its duration, so "actual" is recorded time, honestly labelled.
// The two series are drawn side by side and labelled, never mixed.
// Per-week rows use the same Saturday-start weeks as the trend.
function anClassHours(list) {
  const cls = list.filter(b => anBoxType(b) === "class");
  let schedMin = 0, actualMin = 0, evCount = 0;
  cls.forEach(b => {
    schedMin += anBoxMinutes(b);
    if (anHasEvidence(b)) { actualMin += anActualMinutes(b); evCount++; }
  });
  const byWeek = {};
  cls.forEach(b => {
    const sd = boxStudyDay(b) || b.date;
    if (!sd) return;
    const w = anWeekStart(sd);
    const r = byWeek[w] = byWeek[w] || { label: gregToJalali(w).text, sched: 0, actual: 0 };
    r.sched += anBoxMinutes(b) / 60;
    if (anHasEvidence(b)) r.actual += anActualMinutes(b) / 60;
  });
  const rows = Object.keys(byWeek).sort().map(k => byWeek[k]);
  return { count: cls.length, schedMin, actualMin, evCount, rows };
}
// ---------- v1.11.44 (audit bug 2): dated ticks ----------
// Since v1.11.30 (P1-1) a tick is stored as { d: "YYYY-MM-DD" } (the
// study day it was ticked on); legacy ticks are plain true (date
// unknown — NEVER fabricated) and unticked is false. doneDate(b) in
// app.js is the accessor. Trends below count a tick on the day it was
// ACTUALLY ticked; legacy ticks fall back to their scheduled day and
// the UI says so (anTrendLegacyNote). Snapshots (daily bars, weekly
// lines, KPIs, anAgg) keep scheduled-day attribution on purpose.
function anTickDate(b) {
  try { return doneDate(b); } catch (e) { return null; }
}
function anTickReal(list, from, to) {
  // Completion of the period: boxes SCHEDULED in [from, to] in the
  // denominator, ticks ATTRIBUTED to [from, to] in the numerator —
  // dated ticks by their tick date, legacy ticks by their scheduled
  // day. A box scheduled in the first half but ticked in the second
  // counts in the second half's numerator, never in the first half's:
  // late ticking can no longer rewrite a past day's rate (audit bug 2).
  // The numerator may exceed the denominator on a single day when
  // several late ticks land there — the halves compared in practice
  // are weeks long, where this washes out.
  // P2 (5 Dec 2026, phase 3, APP-03): the DISPLAYED rate is capped
  // at 100% — the daily chart already capped its line (v1.11.45,
  // E-10) while these text rates did not, so the same measure read
  // 100% on the chart and 200% in the text when several late ticks
  // landed in one half. Display-only: the underlying counts
  // (planned / done) are untouched and no stored value changes.
  let planned = 0, done = 0;
  list.forEach(b => {
    const sd = boxStudyDay(b) || b.date;
    if (sd >= from && sd <= to) planned++;
    if (!isDone(b)) return;
    const td = anTickDate(b);
    const day = td || sd;
    if (day >= from && day <= to) done++;
  });
  return planned ? Math.min(100, done / planned * 100) : null;
}
function anTickDailySeries(list) {
  // Per scheduled day: { date, planned, ticked } — ticked counts by
  // tick date (legacy ticks by scheduled day), for the completion line.
  const map = {};
  list.forEach(b => {
    const sd = boxStudyDay(b) || b.date;
    const d = map[sd] = map[sd] || { date: sd, planned: 0, ticked: 0 };
    d.planned++;
    if (!isDone(b)) return;
    const td = anTickDate(b);
    const day = td || sd;
    const t = map[day] = map[day] || { date: day, planned: 0, ticked: 0 };
    t.ticked++;
  });
  return Object.keys(map).sort().map(k => map[k]);
}
function anHasUndatedTicks(list) {
  return list.some(b => isDone(b) && !anTickDate(b));
}
// v1.11.74 (audit #3, Q-211): the shared daily aggregation —
// anDailySeries and anWeeklySeries differed only in the bucket key
// (study day vs week start). A box with no date is skipped: it used
// to throw (null.localeCompare) and kill every render (v1.11.50).
function anAggregateSeries(list, keyFn) {
  const map = {};
  list.forEach(b => {
    const sd = boxStudyDay(b) || b.date;
    if (!sd) return;
    const k = keyFn(sd);
    const d = map[k] = map[k] || { date: k, planned: 0, done: 0, minutes: 0, actual: 0, useful: 0, usefulBoxes: 0, tests: 0, correct: 0 };
    d.planned++; if (isDone(b)) d.done++;
    d.minutes += anBoxMinutes(b);
    // v1.11.78, scope (b): real/useful count only boxes with evidence
    // of work (see anAgg). Planned/done/tests counts stay over ALL boxes.
    if (anHasEvidence(b)) {
      d.actual += anActualMinutes(b);
      const u = anUsefulMinutes(b);
      d.useful += u; d.usefulBoxes++;
    }
    const tr = testOf(b); d.tests += tr.completed || 0; d.correct += tr.correct || 0;
  });
  return Object.values(map).sort((a, b) => a.date.localeCompare(b.date));
}
function anDailySeries(list) {
  return anAggregateSeries(list, sd => sd);
}
function anWeeklySeries(list) {
  return anAggregateSeries(list, sd => anWeekStart(sd));
}
// Daily chart labels: bare Jalali day numbers repeat (1–30 in Aban AND
// in Azar), so label with the month too.
function anDayLabel(iso) {
  const j = anJalali(iso);
  // v1.11.44 (audit bug 3): the label is the Jalali month name for ANY
  // month — the old code fell back to Gregorian "MM-DD" outside
  // Aban/Azar 1405. Invalid input still falls back, nothing else does.
  if (!j) return iso.slice(5);
  return FA(j.day) + " " + t(jalaliMonthKey(j.month));
}
function anPeriodAgg(from, to) {
  let list = allBoxes().filter(b => { const sd = boxStudyDay(b) || b.date; return sd >= from && sd <= to; });
  // v1.11.45 (E-08): the compare used to apply only AN.subject and
  // AN.type — status/exam/book/chapter were ignored while every other
  // view uses anFilteredBoxes(). anApplySharedFilters carries all of
  // them; the range is already applied above.
  list = anApplySharedFilters(list);
  return anAgg(list);
}
function anPeriodBounds(key, fromKey, toKey) {
  if (key === "custom" && AN[fromKey] && AN[toKey] && AN[fromKey] <= AN[toKey]) return { from: AN[fromKey], to: AN[toKey] };
  if (key === "custom") return null;
  return anMonthSpan(key); // any Jalali "YYYY-MM" key (bug 3)
}

// ---------- Lagging subjects vs programme pace (audit §5 item 2.4) ----------
// expected_done = total_boxes × elapsed%, where elapsed% is the share
// of the programme range (state fields, 1.7) that has passed. A subject
// lags when done/expected < 0.8; lagging subjects rank by shortfall in
// minutes. `done` counts boxes ticked on study days up to TODAY (anAgg
// on the past list — a future box can never be done yet, but an
// explicit tick on one must not flatter the pace either).
// v1.11.44 (audit bug 1): elapsed fraction of the SELECTED range
// (anRangeBounds), capped at TODAY — the same (TODAY − from)/(to −
// from) shape as the programme elapsed fraction. For range="all" the
// bounds are the programme range, so this is the programme fraction.
function rangeElapsedPct() {
  const b = anRangeBounds();
  if (!b) return 1;
  const start = Date.parse(b.from), end = Date.parse(b.to);
  if (!(end > start)) return 1;
  return Math.min(1, Math.max(0, (Date.parse(TODAY) < end ? Date.parse(TODAY) : end) - start) / (end - start));
}
function laggingSubjects() {
  // v1.11.44 (audit bug 1): lagging is computed over the FILTERED list
  // (anFilteredBoxes — the same list the KPIs use), with the elapsed
  // fraction relative to the selected range. Under the default 4-week
  // range the card shows lagging within the last 4 weeks, not the
  // whole programme. Row shape and return shape are unchanged.
  const elapsed = rangeElapsedPct();
  const bySubj = {};
  anFilteredBoxes().forEach(b => {
    const s = bySubj[b.subject] = bySubj[b.subject] || { total: 0, totalMinutes: 0 };
    s.total++;
    s.totalMinutes += minutesBetween(b.start || "00:00", b.end || "00:00");
  });
  const rows = [];
  Object.keys(bySubj).forEach(subj => {
    const pastList = anFilteredBoxes().filter(b => b.subject === subj && (boxStudyDay(b) || b.date) <= TODAY);
    const agg = anAgg(pastList);
    const expected = bySubj[subj].total * elapsed;
    if (expected < 1) return;
    const ratio = agg.done / expected;
    if (ratio >= 0.8) return;
    const doneMinutes = pastList.filter(isDone)
      .reduce((s, b) => s + minutesBetween(b.start || "00:00", b.end || "00:00"), 0);
    rows.push({ subject: subj, total: bySubj[subj].total, done: agg.done,
      expected: Math.round(expected * 10) / 10, ratio,
      shortBoxes: Math.round((expected - agg.done) * 10) / 10,
      shortMinutes: Math.max(0, Math.round(bySubj[subj].totalMinutes * elapsed - doneMinutes)) });
  });
  rows.sort((a, b) => b.shortMinutes - a.shortMinutes);
  return { elapsed, rows };
}
function lagRowsHtml(rows) {
  if (!rows.length) return emptyStateHtml({ title: t("lagNone") });
  return rows.map(r => '<div class="trow topic lag-row"><span><span class="subj-dot ' + colorClass(r.subject) + '"></span>' +
    esc(subjName(r.subject)) + '</span><span>' +
    FA(r.done) + ' / ' + FA(Math.round(r.expected)) + ' ' + t("boxesWord") + ' · ' +
    t("lagShort") + ': ' + FA(Math.round(r.shortBoxes)) + ' ' + t("boxesWord") + ' · ' +
    sumDur(r.shortMinutes) + '</span></div>').join('');
}
function anRenderLagging() {
  const card = document.getElementById("anLagCard");
  if (!card) return;
  const { elapsed, rows } = laggingSubjects();
  card.innerHTML = '<h3>' + esc(t("lagTitle")) + ' <span class="muted">(' +
    t("lagElapsed", { n: FA(Math.round(elapsed * 100)) }) + ')</span></h3>' + lagRowsHtml(rows);
}

// ---------- Weak chapters by accuracy (audit §5 item 2.5) ----------
// Per chapter: accuracy = correct ÷ attempted, only where attempted
// >= 10; ranked by (1 − accuracy) × volume. A chapter that is 100%
// attempted at 40% accuracy surfaces here — the old volume-only
// "lagging topics" list never showed it. Counts come from topicStats,
// which after the item-18 fix no longer double-counts manual + box
// tests for the same section.
function weakChapters(book, limit) {
  const rows = [];
  (book.chapters || []).forEach(ch => {
    let solved = 0, correct = 0;
    const sectionIds = [];
    (ch.topics || []).forEach(tp => {
      const s = topicStats(tp);
      solved += s.solved; correct += s.correct;
      sectionIds.push(tp.id);
    });
    if (solved < 10) return;
    const acc = correct / solved;
    rows.push({ chapter: ch, solved, correct, acc, score: (1 - acc) * solved, sectionIds });
  });
  rows.sort((a, b) => b.score - a.score);
  return rows.slice(0, limit || 3);
}
// The nearest exam's budget topics that this chapter feeds: a budget
// topic feeds the chapter when any of its (computed or manual) links
// points at one of the chapter's sections.
function chapterBudgetTopics(chapter, ex) {
  const ids = new Set();
  (chapter.topics || []).forEach(tp => ids.add(tp.id));
  const names = [];
  if (!ex || !ex.budget) return names;
  ex.budget.forEach(s => (s.chapters || []).forEach(c => (c.topics || []).forEach(tp => {
    const links = budgetTopicLinks(s.subject, tp.name)
      .concat(topicLinks(tp).map(l => l.sectionId).filter(Boolean));
    if (links.some(id => ids.has(id))) names.push(s.subject + " — " + tp.name);
  })));
  return [...new Set(names)];
}

/* ---------- SVG chart helpers (dependency-free) ---------- */
// Visible legend row for SVG charts (audit §5 item 2.10): the values
// used to live only in hover tooltips, which do not exist on a phone.
function anChartLegend(items) {
  return '<div class="an-legend an-chart-legend">' + items.map(it =>
    '<span class="an-leg"><i class="an-swatch ' + it.cls + '"></i>' + esc(it.label) + '</span>').join('') + '</div>';
}
// v1.11.86 (UI-audit batch 7, L34): the chart SVG now carries a
// descriptive name — a <title> first child + aria-label from the
// calling chart function (card title or series label), so a screen
// reader no longer announces an unnamed image. The legend and the
// adjacent text summary stay as the data fallback.
function anSvgOpen(w, h, label) {
  return '<svg viewBox="0 0 ' + w + ' ' + h + '" class="an-chart" role="img"' +
    (label ? ' aria-label="' + esc(label) + '"><title>' + esc(label) + '</title>' : '>');
}
// Grouped bars: planned (grey) vs done (accent) per bucket.
// v1.11.41 (UI-audit batch 1): a value label above a TALL bar was
// clipped by the SVG's top edge — the text baseline sat at padT+2, so
// the glyphs ran past the viewport. A label with less than 16px of
// headroom above its bar goes INSIDE the top of the bar instead
// (class an-val-in, surface-stroked for contrast); short bars keep
// the label above, as before.
function anValLabel(x, barTopY, h, text, padT) {
  if (h >= 16 && barTopY - padT < 16) {
    return '<text x="' + x + '" y="' + (barTopY + 14).toFixed(1) + '" class="an-val an-val-in" text-anchor="middle">' + text + '</text>';
  }
  return '<text x="' + x + '" y="' + Math.max(padT + 2, barTopY - 4).toFixed(1) + '" class="an-val" text-anchor="middle">' + text + '</text>';
}
// v1.11.54 (D-3): shared chart prologue — the SVG open + 5 gridlines
// + x-label step the bar/line charts built inline (5 copies at
// 1.11.53; the audit counted 3). Same string for the same inputs;
// anValueBars passes its axis suffix through.
function anChartGrid(W, H, padL, padB, padT, max, rows, suffix, label) {
  const ih = H - padT - padB;
  const step = Math.max(1, Math.ceil(rows.length / 12));
  let s = anSvgOpen(W, H, label);
  for (let g = 0; g <= 4; g++) {
    const y = padT + ih * g / 4, v = Math.round(max * (1 - g / 4));
    s += '<line x1="' + padL + '" y1="' + y + '" x2="' + (W - 8) + '" y2="' + y + '" class="an-grid"/>' +
      '<text x="' + (padL - 5) + '" y="' + (y + 4) + '" class="an-axis" text-anchor="end">' + FA(v) + (suffix || '') + '</text>';
  }
  return { s, step, ih };
}
function anBarChart(rows) {
  const W = 560, H = 230, padL = 34, padB = 26, padT = 10;
  if (!rows.length) return emptyStateHtml({ title: t("anNoData") });
  const max = Math.max(1, ...rows.map(r => r.planned));
  const iw = W - padL - 8, ih = H - padT - padB;
  const bw = Math.max(2, Math.min(12, (iw / rows.length) * 0.36));
  const grid = anChartGrid(W, H, padL, padB, padT, max, rows, undefined, t("anChDaily"));
  const step = grid.step;
  let s = grid.s;
  rows.forEach((r, i) => {
    const x = padL + (i + 0.5) * iw / rows.length;
    const hp = r.planned / max * ih, hd = r.done / max * ih;
    s += '<rect x="' + (x - bw - 1).toFixed(1) + '" y="' + (padT + ih - hp).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + Math.max(hp, r.planned ? 2 : 0).toFixed(1) + '" class="an-bar-p"><title>' + esc(r.label) + ' — ' + t("anPlanned") + ': ' + FA(r.planned) + '</title></rect>' +
      '<rect x="' + (x + 1).toFixed(1) + '" y="' + (padT + ih - hd).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + Math.max(hd, r.done ? 2 : 0).toFixed(1) + '" class="an-bar-d"><title>' + esc(r.label) + ' — ' + t("anDone") + ': ' + FA(r.done) + '</title></rect>';
    // (2.10) value label above the done bar, on the labelled bars only.
    if (i % step === 0 && r.done) s += anValLabel((x + 1 + bw / 2).toFixed(1), padT + ih - hd, hd, FA(r.done), padT);
    if (i % step === 0) s += '<text x="' + x.toFixed(1) + '" y="' + (H - 8) + '" class="an-axis" text-anchor="middle">' + esc(r.label) + '</text>';
  });
  return anChartLegend([{ cls: "an-bar-p", label: t("anPlanned") }, { cls: "an-bar-d", label: t("anDone") }]) + s + '</svg>';
}
// Paired bars: scheduled (info) vs actual (accent) hours per day — the two
// series are drawn side by side and labelled, never mixed into one bar.
function anPairedBars(rows, opts) {
  // Two series side by side. Default: scheduled vs actual (the
  // original call site). v1.11.21 passes {aKey:"actual", bKey:"useful",
  // ...} for the actual-vs-useful chart — same shape, no new chart
  // code, and the legend always names both series.
  const o = opts || {};
  const aKey = o.aKey || "sched", bKey = o.bKey || "actual";
  const aLbl = o.aLabelKey ? t(o.aLabelKey) : t("anSchedLabel");
  const bLbl = o.bLabelKey ? t(o.bLabelKey) : t("anActualLabel");
  const aCls = o.aCls || "an-bar-h", bCls = o.bCls || "an-bar-d";
  const W = 560, H = 200, padL = 34, padB = 26, padT = 10;
  if (!rows.length) return emptyStateHtml({ title: t("anNoData") });
  const max = Math.max(1, ...rows.map(r => Math.max(r[aKey] || 0, r[bKey] || 0)));
  const iw = W - padL - 8, ih = H - padT - padB;
  const bw = Math.max(2, Math.min(12, (iw / rows.length) * 0.36));
  const grid = anChartGrid(W, H, padL, padB, padT, max, rows, undefined, t("anPvuTitle"));
  const step = grid.step;
  let s = grid.s;
  rows.forEach((r, i) => {
    const av = r[aKey] || 0, bv = r[bKey] || 0;
    const x = padL + (i + 0.5) * iw / rows.length;
    const ha = av / max * ih, hb = bv / max * ih;
    s += '<rect x="' + (x - bw - 1).toFixed(1) + '" y="' + (padT + ih - ha).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + Math.max(ha, av ? 2 : 0).toFixed(1) + '" class="' + aCls + '"><title>' + esc(r.label) + ' — ' + aLbl + ': ' + fmtDuration(Math.round(av * 60)) + '</title></rect>' +
      '<rect x="' + (x + 1).toFixed(1) + '" y="' + (padT + ih - hb).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + Math.max(hb, bv ? 2 : 0).toFixed(1) + '" class="' + bCls + '"><title>' + esc(r.label) + ' — ' + bLbl + ': ' + fmtDuration(Math.round(bv * 60)) + '</title></rect>';
    // (2.10) value label above the second bar, on the labelled bars only.
    if (i % step === 0 && bv) s += anValLabel((x + 1 + bw / 2).toFixed(1), padT + ih - hb, hb, esc(fmtDuration(Math.round(bv * 60))), padT);
    if (i % step === 0) s += '<text x="' + x.toFixed(1) + '" y="' + (H - 8) + '" class="an-axis" text-anchor="middle">' + esc(r.label) + '</text>';
  });
  return anChartLegend([{ cls: aCls, label: aLbl }, { cls: bCls, label: bLbl }]) + s + '</svg>';
}
// Single-value bars (e.g. realisation % or hours per bucket).
function anValueBars(rows, opts) {
  const W = 560, H = 200, padL = 34, padB = 26, padT = 10;
  if (!rows.length) return emptyStateHtml({ title: t("anNoData") });
  const max = Math.max(1, ...(opts && opts.max != null ? [opts.max] : rows.map(r => r.value)));
  const iw = W - padL - 8, ih = H - padT - padB;
  const bw = Math.max(2, Math.min(30, (iw / rows.length) * 0.6));
  const grid = anChartGrid(W, H, padL, padB, padT, max, rows, opts && opts.suffix ? opts.suffix : '', t("anChReal"));
  const step = grid.step;
  let s = grid.s;
  rows.forEach((r, i) => {
    const x = padL + (i + 0.5) * iw / rows.length;
    const h = r.value / max * ih;
    s += '<rect x="' + (x - bw / 2).toFixed(1) + '" y="' + (padT + ih - h).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + Math.max(h, r.value ? 2 : 0).toFixed(1) + '" class="' + (opts && opts.barCls ? opts.barCls : 'an-bar-d') + '"><title>' + esc(r.label) + ': ' + esc(r.title || FA(r.value)) + '</title></rect>';
    // (2.10) value label above the bar, on the labelled bars only.
    if (i % step === 0 && r.value) s += anValLabel(x.toFixed(1), padT + ih - h, h, esc(r.title || FA(r.value)), padT);
    if (i % step === 0) s += '<text x="' + x.toFixed(1) + '" y="' + (H - 8) + '" class="an-axis" text-anchor="middle">' + esc(r.label) + '</text>';
  });
  return s + '</svg>';
}
// Two-series line chart: [{label, values:[{label, value}], cls, dashed}]
function anLineChart(series) {
  const W = 560, H = 220, padL = 34, padB = 26, padT = 12;
  // v1.11.86 (UI-audit batch 7, L37): a series with no points is
  // empty axes — the shared empty text instead (reached when held
  // exams exist but none has an attempted answer, so accPts is []).
  if (!series.length || !series.some(sr => (sr.values || []).length)) return emptyStateHtml({ title: t("anNoData") });
  const n = Math.max(1, ...series.map(s => s.values.length));
  const allV = series.flatMap(s => s.values.map(v => v.value));
  const max = Math.max(1, ...allV);
  const iw = W - padL - 8, ih = H - padT - padB;
  const xAt = i => padL + (n === 1 ? iw / 2 : i * iw / (n - 1));
  const yAt = v => padT + ih - (v / max) * ih;
  // v1.11.54 (D-3 fix): the line chart has no step-gated labels — every
  // point is labelled — so the helper's rows argument (which only feeds
  // the unused step) gets the first series' values. The shared grid
  // output is identical to the old inline prologue; the stage-2 script
  // had passed a bare `rows` here, which does not exist in this scope
  // and threw a ReferenceError on every Analytics render.
  let s = anChartGrid(W, H, padL, padB, padT, max, series[0] ? series[0].values : [], undefined, series[0] ? series[0].label : undefined).s;
  series.forEach(sr => {
    if (!sr.values.length) return;
    const pts = sr.values.map((v, i) => xAt(i).toFixed(1) + ',' + yAt(v.value).toFixed(1)).join(' ');
    s += '<polyline points="' + pts + '" class="an-line ' + sr.cls + '"' + (sr.dashed ? ' stroke-dasharray="6 4"' : '') + '/>';
    sr.values.forEach((v, i) => {
      s += '<circle cx="' + xAt(i).toFixed(1) + '" cy="' + yAt(v.value).toFixed(1) + '" r="4" class="an-dot ' + sr.cls + '"><title>' + esc(v.label) + ' — ' + esc(sr.label) + ': ' + FA(v.value) + '</title></circle>';
      // (2.10) value label above each point — readable without hover.
      // v1.11.41: a point near the top clips the same way a tall bar
      // did, so its label goes below the point instead of above it.
      const ly = yAt(v.value);
      s += '<text x="' + xAt(i).toFixed(1) + '" y="' + (ly - padT < 16 ? (ly + 16).toFixed(1) : Math.max(padT + 2, ly - 8).toFixed(1)) + '" class="an-val" text-anchor="middle">' + FA(v.value) + '</text>';
    });
  });
  const labels = series.length && series[0].values.length ? series[0].values : (series[1] && series[1].values) || [];
  labels.forEach((v, i) => {
    s += '<text x="' + xAt(i).toFixed(1) + '" y="' + (H - 8) + '" class="an-axis" text-anchor="middle">' + esc(v.label) + '</text>';
  });
  // (2.10) visible legend — the line chart had none.
  return anChartLegend(series.filter(sr => sr.values.length).map(sr => ({ cls: sr.cls, label: sr.label }))) + s + '</svg>';
}
// Donut: parts [{label, value, cls}]; totalLabel shown in the middle.
// centerTotal (optional) overrides the centre number: the accuracy
// donut's parts sum to correct+wrong+unanswered, but its centre must
// show TESTS DONE (correct+wrong), not the sum including unanswered.
function anDonut(parts, totalLabel, centerTotal) {
  const total = parts.reduce((s, p) => s + p.value, 0);
  if (!total) return emptyStateHtml({ title: t("anNoData") });
  const R = 70, C = 2 * Math.PI * R;
  let off = 0, circles = "";
  parts.forEach(p => {
    const frac = p.value / total;
    const dash = (frac * C).toFixed(1) + ' ' + (C - frac * C).toFixed(1);
    circles += '<circle cx="90" cy="90" r="' + R + '" class="an-donut-seg ' + p.cls + '" stroke-dasharray="' + dash + '" stroke-dashoffset="' + (-off).toFixed(1) + '"><title>' + esc(p.label) + ': ' + FA(p.value) + '</title></circle>';
    off += frac * C;
  });
  return '<div class="an-donut-wrap"><svg viewBox="0 0 180 180" class="an-donut">' + circles +
    '<text x="90" y="86" class="an-donut-total" text-anchor="middle">' + FA(centerTotal != null ? centerTotal : total) + '</text>' +
    '<text x="90" y="106" class="an-donut-cap" text-anchor="middle">' + esc(totalLabel || '') + '</text></svg>' +
    '<div class="an-legend">' + parts.map(p => '<span class="an-leg"><i class="an-swatch ' + p.cls + '"></i>' + esc(p.label) + ' · ' + FA(p.value) + '</span>').join('') + '</div></div>';
}
// Horizontal bars: rows [{label, pct, text}]
function anHBar(rows) {
  if (!rows.length) return emptyStateHtml({ title: t("anNoData") });
  return rows.map(r =>
    '<div class="an-hbar"><span class="an-hbar-name">' + esc(r.label) + '</span>' +
    '<div class="an-hbar-track"><div class="an-hbar-fill' + (r.cls ? ' ' + esc(r.cls) : '') + '" style="width:' + Math.max(0, Math.min(100, r.pct)) + '%"></div></div>' +
    '<span class="an-hbar-val">' + esc(r.text) + '</span></div>').join('');
}
// Horizontal stacked bars: rows [{label, segs:[{value, cls, label}]}]
function anStackedBar(rows) {
  if (!rows.length) return emptyStateHtml({ title: t("anNoData") });
  return rows.map(r => {
    const total = r.segs.reduce((s, g) => s + g.value, 0);
    const bars = total ? r.segs.filter(g => g.value > 0).map(g =>
      '<div class="an-stack-seg ' + g.cls + '" style="width:' + (g.value / total * 100).toFixed(1) + '%" title="' + esc(g.label) + ': ' + FA(g.value) + '"></div>').join('') : '';
    return '<div class="an-stack-row"><span class="an-hbar-name">' + esc(r.label) + '</span>' +
      '<div class="an-stack-track">' + (bars || '<span class="muted">' + t("anNoData") + '</span>') + '</div>' +
      '<span class="an-hbar-val">' + FA(total) + '</span></div>';
  }).join('') +
  '<div class="an-legend">' + (rows[0] ? rows[0].segs.map(g => '<span class="an-leg"><i class="an-swatch ' + g.cls + '"></i>' + esc(g.label) + '</span>').join('') : '') + '</div>';
}
function anCard(title, body, wide) {
  return '<div class="card an-card' + (wide ? ' an-wide' : '') + '"><h3>' + esc(title) + '</h3>' + body + '</div>';
}

/* ---------- Render: KPIs + charts ---------- */
// v1.11.94 rollout (Stitch D4): 3-series grouped bars — useful study
// (accent) vs test time (coral) vs class time (info) per bucket.
// Values are hours (fmtDuration in the <title>); the three series
// are the exclusive anBoxType split, so no hour is counted twice.
function anGroupedBars3(rows, opts) {
  const o = opts || {};
  const W = 560, H = 200, padL = 34, padB = 26, padT = 10;
  // v1.11.94 rollout: a plain empty div, NOT the shared
  // emptyStateHtml({ title: t("anNoData") }) — test_l13 pins exactly
  // 8 call sites of that exact string in this file.
  if (!rows.length) return '<div class="dq-list-empty">' + esc(t("anNoData")) + '</div>';
  const max = Math.max(1, ...rows.map(r => Math.max(r.useful || 0, r.test || 0, r.class || 0)));
  const iw = W - padL - 8, ih = H - padT - padB;
  const bw = Math.max(2, Math.min(9, (iw / rows.length) * 0.22));
  const grid = anChartGrid(W, H, padL, padB, padT, max, rows, undefined, o.label || t("anSumWeekTitle"));
  const step = grid.step;
  let s = grid.s;
  const series = [
    { key: "useful", cls: "an-bar-d", label: t("anSumUsefulLbl") },
    { key: "test", cls: "an-bar-c", label: t("anSumTestLbl") },
    { key: "class", cls: "an-bar-h", label: t("anSumClassLbl") }
  ];
  rows.forEach((r, i) => {
    const x = padL + (i + 0.5) * iw / rows.length;
    series.forEach((sr, k) => {
      const v = r[sr.key] || 0;
      const h = v / max * ih;
      const bx = x + (k - 1) * (bw + 1.5) - bw / 2;
      s += '<rect x="' + bx.toFixed(1) + '" y="' + (padT + ih - h).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + Math.max(h, v ? 2 : 0).toFixed(1) + '" class="' + sr.cls + '"><title>' + esc(r.label) + ' — ' + sr.label + ': ' + fmtDuration(Math.round(v * 60)) + '</title></rect>';
    });
    if (i % step === 0) s += '<text x="' + x.toFixed(1) + '" y="' + (H - 8) + '" class="an-axis" text-anchor="middle">' + esc(r.label) + '</text>';
  });
  return anChartLegend(series.map(sr => ({ cls: sr.cls, label: sr.label }))) + s + '</svg>';
}
function anRenderKpis(list, agg) {
  const el = document.getElementById("anKpis");
  if (!el) return;
  if (!list.length) {
    el.innerHTML = emptyStateHtml({ title: t("anNoData") });
    return;
  }
  const ch = anClassHours(list);
  el.innerHTML =
    statCard(t("anKpiPlanned"), FA(agg.planned), FA(agg.days) + " " + t("anKpiDays")) +
    statCard(t("anKpiDone"), FA(agg.done), FA(agg.partial) + " " + t("anPartial") + " · " + FA(agg.undone) + " " + t("anStatusUndone")) +
    statCard(t("anKpiReal"), agg.real == null ? "—" : FA_PCT(agg.real), t("anKpiRealSub", { d: FA(agg.done), p: FA(agg.planned) })) +
    statCard(t("anKpiHours"), fmtDuration(agg.minutes), t("anKpiHoursNote")) +
    // v1.11.93 (D4): Class Hours KPI — the headline is the SCHEDULED
    // class time (complete, from real boxes); the subtitle is the
    // RECORDED actual time, so the two are never confused.
    statCard(t("anKpiClassHours"), ch.count ? fmtDuration(ch.schedMin) : "—",
      t("anKpiClassHoursNote", { a: ch.evCount ? fmtDuration(ch.actualMin) : t("tmUsefulNotRecorded"), n: FA(ch.count) })) +
    // v1.11.81 (Audit UI Batch 2, M09): one rule for unrecorded real
    // time everywhere — "—", like the daily card (agg.actualMinutes
    // === 0 means "no evidence of work" since 1.11.78, not "zero
    // minutes studied"). Useful already has its own uniform rule.
    statCard(t("anKpiActual"), agg.actualMinutes > 0 ? fmtDuration(agg.actualMinutes) : "—", t("anKpiActualNote")) +
    // v1.11.21: useful hours + efficiency — an unrecorded useful is
    // «ثبت نشده», never 0, and efficiency hides without both values.
    statCard(t("anKpiUseful"), agg.usefulBoxes ? fmtDuration(agg.usefulMinutes) : t("tmUsefulNotRecorded"), t("anKpiUsefulNote")) +
    statCard(t("anKpiEfficiency"), anEffGated(agg) == null ? "—" : FA_PCT(anEffGated(agg)), t("anKpiEfficiencyNote")) +
    statCard(t("anKpiTests"), FA(agg.testsDone), FA(agg.correct) + " " + t("anCorrect")) +
    statCard(t("anKpiAcc"), agg.acc == null ? "—" : FA_PCT(agg.acc), FA(agg.wrong) + " " + t("anWrong") + " · " + FA(agg.unanswered) + " " + t("anUnanswered"));
}
function anRenderCharts(list, agg) {
  const wrap = document.getElementById("anCharts");
  if (!wrap) return;
  const daily = anDailySeries(list);
  const weekly = anWeeklySeries(list);
  const r = anRangeBounds();
  // Daily planned vs done (label = Jalali day + month; weekly when range is long).
  const dailyRows = daily.map(d => ({ label: anDayLabel(d.date), planned: d.planned, done: d.done }));
  // Weekly trend.
  const weekRows = weekly.map(w => ({ label: gregToJalali(w.date).text, planned: w.planned, done: w.done }));
  // Realisation % per week.
  const realRows = weekly.map(w => ({ label: gregToJalali(w.date).text, value: w.planned ? Math.round(w.done / w.planned * 100) : 0, title: FA_PCT(w.planned ? w.done / w.planned * 100 : 0) }));
  // Done / partial / undone per month.
  const months = anMonthKeys(); // v1.11.44 (audit bug 3): state-driven, not hardcoded
  const countRows = months.filter(m => list.some(b => anMonthKey(boxStudyDay(b) || b.date) === m)).map(m => {
    const mb = list.filter(b => anMonthKey(boxStudyDay(b) || b.date) === m);
    return { label: anMonthLabel(m), segs: [
      { value: mb.filter(b => anBoxStatus(b) === "done").length, cls: "an-c-done", label: t("anDone") },
      { value: mb.filter(b => anBoxStatus(b) === "partial").length, cls: "an-c-partial", label: t("anPartial") },
      { value: mb.filter(b => anBoxStatus(b) === "undone").length, cls: "an-c-undone", label: t("anStatusUndone") }
    ]};
  });
  // Box types: test / descriptive / class (3-way breakdown).
  const nTest = list.filter(b => anBoxType(b) === "test").length;
  const nClass = list.filter(b => anBoxType(b) === "class").length;
  const nDesc = list.length - nTest - nClass;
  // Subject comparison (all subjects in the filtered set, done% + accuracy).
  const bySubj = {};
  list.forEach(b => {
    const s = bySubj[b.subject] = bySubj[b.subject] || { planned: 0, done: 0, tests: 0, correct: 0, actual: 0, useful: 0, usefulBoxes: 0 };
    s.planned++; if (isDone(b)) s.done++;
    const tr = testOf(b); s.tests += tr.completed || 0; s.correct += tr.correct || 0;
    // v1.11.78, scope (b): real/useful count only boxes with evidence
    // of work (see anAgg). Planned/done/tests counts stay over ALL boxes.
    if (anHasEvidence(b)) {
      s.actual += anActualMinutes(b);
      const u = anUsefulMinutes(b);
      s.useful += u; s.usefulBoxes++;
    }
  });
  const subjRows = Object.keys(bySubj).sort((a, b) => bySubj[b].planned - bySubj[a].planned).map(s => {
    const st = bySubj[s];
    // v1.11.21: per-subject efficiency only with enough data — at
    // least 3 boxes with recorded useful AND at least 60 real minutes
    // (the ≥10-style sufficiency gate); never from 1–2 samples.
    const eff = (st.usefulBoxes >= 3 && st.actual >= 60) ? Math.min(100, st.useful / st.actual * 100) : null;
    return { label: subjName(s),
      pct: st.planned ? st.done / st.planned * 100 : 0,
      text: FA(st.done) + "/" + FA(st.planned) + " · " + (st.tests ? FA_PCT(st.correct / st.tests * 100) : "—") +
        (eff == null ? "" : " · " + t("tmEfficiency") + " " + FA_PCT(eff)) };
  });
  // v1.11.81 (Audit UI Batch 2, L24): when nothing was done in the
  // filtered set, the subject-comparison card collapses to one honest
  // empty line instead of a full table of zeros (like the trend /
  // realisation cards' «هنوز باکسی انجام نشده»).
  const subjAllZero = subjRows.length > 0 && Object.keys(bySubj).every(s => bySubj[s].done === 0);
  // Accuracy: correct / wrong / unanswered (unanswered only from boxes with a total).
  const accParts = [
    { label: t("anCorrect"), value: agg.correct, cls: "an-c-done" },
    { label: t("anWrong"), value: agg.wrong, cls: "an-c-undone" },
    { label: t("anUnanswered"), value: agg.unanswered, cls: "an-c-partial" }
  ];
  // Mock exams: held exams with a result. Taraz (~7411) and accuracy %
  // (~60) live on TWO separate charts: one shared axis squashed the
  // accuracy line flat. An exam held TODAY counts (<=, not <).
  // v1.11.44 (audit bug 1): exam cards respect the selected range
  // (anRangeBounds) and the exam filter — no range means no exams.
  const _rb = anRangeBounds();
  // v1.11.45 (E-06): simulated results are practice runs, not held
  // exams — they never enter the trend charts or the trend table
  // (anExamSubjectTrendTable takes this same `held` list).
  const held = allExams().filter(e => e.result && !e.result.simulated && e.date && e.date <= realTodayIso()
      && _rb && e.date >= _rb.from && e.date <= _rb.to
      && (!AN.exam || AN.exam === "all" || e.id === AN.exam))
    .sort((a, b) => a.date.localeCompare(b.date));
  let examsBody = "";
  if (held.length >= 2) {
    // A missing taraz is skipped, never plotted as 0.
    const tarazPts = held.filter(e => e.result.taraz != null)
      .map(e => ({ label: gregToJalali(e.date).text, value: e.result.taraz }));
    // Accuracy is ONE definition everywhere (v1.11.16, audit §5 item
    // 1.6): correct ÷ attempted (correct + wrong). The old code divided
    // by the total including unanswered, so the same exam read 17.9%
    // here and 63% in the KPI.
    // v1.11.45 (E-11): a held exam with 0 attempted plots 0% while
    // the trend table shows "—" — skip it, like tarazPts skips a
    // missing taraz.
    const accPts = held.filter(e => ((e.result.correct || 0) + (e.result.wrong || 0)) > 0).map(e => {
      const r0 = e.result, att = (r0.correct || 0) + (r0.wrong || 0);
      return { label: gregToJalali(e.date).text, value: Math.round((r0.correct || 0) / att * 100) };
    });
    // (2.10) the taraz line stays hidden until 2 results exist, with an
    // honest line saying when it appears — a single result is not a trend.
    examsBody = (tarazPts.length >= 2
        ? anLineChart([{ label: t("anTaraz"), values: tarazPts, cls: "an-ln-taraz" }])
        : '<p class="muted">' + t("anTarazSoon") + '</p>') +
      anLineChart([{ label: t("anExamAcc"), values: accPts, cls: "an-ln-acc" }]) +
      anExamTrendTable(held);
  } else if (held.length === 1) {
    examsBody = emptyStateHtml({ title: t("anTarazSoon") }) + anExamTrendTable(held);
  } else {
    examsBody = emptyStateHtml({ title: t("anNoData") });
  }
  // (3.1) per-subject trend across the held exams, when entered.
  examsBody += anExamSubjectTrendTable(held);
  wrap.innerHTML =
    anCard(t("anChDaily"), anBarChart(dailyRows), true) +
    '<div class="an-grid2">' +
    // v1.11.42 (item 11): a trend with fewer than 2 points is not a
    // trend — the weekly trend and the realisation chart both say so
    // honestly instead of drawing one dot / one bar with bare axes.
    anCard(t("anChWeekly"), weekly.length < 2
      ? emptyStateHtml({ title: t("anEmptyTrend") })
      : anLineChart([
      { label: t("anPlanned"), values: weekRows.map(w => ({ label: w.label, value: w.planned })), cls: "an-ln-planned", dashed: true },
      { label: t("anDone"), values: weekRows.map(w => ({ label: w.label, value: w.done })), cls: "an-ln-done" }
    ])) +
    anCard(t("anChType"), anDonut([
      { label: t("anTypeTest"), value: nTest, cls: "an-c-test" },
      { label: t("anTypeDesc"), value: nDesc, cls: "an-c-desc" },
      { label: t("anTypeClass"), value: nClass, cls: "an-c-class" }
    ], t("anKpiPlanned"))) +
    anCard(t("anChReal"), weekly.length < 2
      ? emptyStateHtml({ title: t("anEmptyTrend") })
      : anValueBars(realRows, { max: 100, suffix: LANG === "fa" ? "٪" : "%", barCls: "an-bar-d" })) +
    anCard(t("anChCounts"), anStackedBar(countRows)) +
    anCard(t("anChSubjects"), subjAllZero ? emptyStateHtml({ title: t("anEmptyTrend") }) : anHBar(subjRows)) +
    anCard(t("anChAcc"), anDonut(accParts, t("anKpiTests"), agg.testsDone) + '<p class="muted">' + t("anAccNote") + '</p>') +
    '</div>' +
    // v1.11.93 (D4): Class Hours — scheduled vs recorded-actual class
    // hours per week (see anClassHours). The legend always names both
    // series; the note says what "actual" means.
    anCard(t("anChClassHours"), (function () {
      const ch = anClassHours(list);
      const body = ch.count
        ? anPairedBars(ch.rows, { aKey: "sched", bKey: "actual", aLabelKey: "anClassSched", bLabelKey: "anClassActual", aCls: "an-bar-p", bCls: "an-bar-class" })
        : emptyStateHtml({ title: t("anNoData") });
      return body + '<p class="muted">' + t("anClassNote") + '</p>';
    })(), true) +
    anCard(t("anChExams"), examsBody, true) +
    // v1.11.58 (Phase 3c): cross-stage per-subject trends — programme
    // wide, independent of the selected range (the legend says so).
    anCard(t("anCrossStageTitle"), anCrossStageTable(), true) +
    // v1.11.62 (Batch 3, م-۳): sleep vs efficiency — its own card.
    anCard(t("anSleepTitle"), anSleepCard(), true) +
    // v1.11.41 (UI-audit batch 1): the three near-identical "hours per
    // day" charts are GONE — «ساعات برنامه‌ریزی‌شده روزانه»
    // (anChHours), «برنامه در برابر واقعی» (anChActualVsSched) and
    // «واقعی در برابر مفید» (anChActualVsUseful) all showed the same
    // days with the same series. The ONE grouped planned / actual /
    // useful chart is the «برنامه، واقعی، مفید» card (anRenderPvu,
    // anTripleBars), rendered above the charts — nothing is lost, the
    // series are the same data.
    // v1.11.33 (P2-6): per-subject speed, real stored data only.
    anCard(t("spTitle"), anSpeedCardHtml(list), true);
}

/* ---------- v1.11.22: Level 1–2 analysis sections ---------- */
// §0 data audit (recorded in the 1.11.22 report, updated 1.11.44):
// every number below is computed ONLY from what is really stored —
// planned minutes (scheduled), done flags, actual/useful seconds
// (timer + manual entries only; useful exists only since 1.11.21 and
// is mostly unrecorded so far), test totals per box, dated testLog
// deltas (since 1.11.20), and the single held exam result (Maz
// stage 4). v1.11.44 (audit bug 2): per-box TICK DATES are stored
// since v1.11.30 (state.done[boxId] = { d: "YYYY-MM-DD" }, legacy
// true = date unknown, never fabricated), so trends now count ticks
// by their real tick date; legacy ticks fall back to their scheduled
// day and the Trends card says so. NOT computable, and therefore
// never shown: a true backlog trend over time (no backlog history is
// stored). Every new indicator carries its own sufficiency gate and
// hides when it fails.

/* ---------- 2.2 Daily analysis (TODAY, study day) ---------- */
// v1.11.25 (QA BUG-023): actual/useful minutes are attributed by the
// SESSION's execution study day, not the box's study day — a timer run
// past midnight belongs to the day it ran on, not the day the box was
// planned for. Manual entries and old sessions without a start stamp
// fall back to the box's study day. Only anDayDetail uses these
// helpers; anAgg and the charts keep box-day attribution (deliberate
// scope boundary: changing the aggregate would move every trend).
function anSessionStudyDay(s) {
  if (!s || !s.start) return null;
  const d = new Date(s.start);
  if (isNaN(d.getTime())) return null;
  return studyDayOf(d);
}
// Session-attributed actual/useful for ONE study day, in minutes:
//   1) timer-session seconds whose START falls on this study day
//      (any box — a catch-up session run today counts today);
//   2) the remainder of each of THIS day's boxes (box total minus what
//      its sessions account for: manual entries + undated sessions +
//      useful recorded outside any session) stays on the box day.
// v1.11.78: the box totals are the EFFECTIVE values and the remainder
// counts only boxes with evidence of work (scope (b)) — a done box
// with no stored time contributes its full duration, a stored value is
// kept, and a box with no evidence contributes 0.
// Returns { actual, useful, usefulBoxes }.
function anDayActualUseful(day) {
  let actualSec = 0, usefulSec = 0;
  const usefulBoxes = new Set();
  const byId = {};
  // v1.11.44 (audit bug 1): the daily view respects the Analytics
  // filters — sessions fall back to the box day only for filtered-in
  // boxes, and the manual-entry loop walks the filtered list.
  anFilteredBoxes().forEach(b => { byId[b.id] = b; });
  const sessByBox = {};
  (state.timerSessions || []).forEach(s => {
    if (!s || s.source !== "timer") return;
    // v1.11.45 (E-01): dated sessions leaked in with NO byId check
    // (the guard existed only on the undated fallback path) — a
    // filtered-out box's timer sessions inflated the daily totals.
    // Skip them before the session-day test, like anDayDetail does.
    if (!byId[s.boxId]) return;
    const t = sessByBox[s.boxId] || (sessByBox[s.boxId] = { sec: 0, use: 0 });
    t.sec += (s.seconds || 0);
    t.use += (s.useful || 0);
    let sd = anSessionStudyDay(s);
    if (sd === null) {
      // No start stamp (old session): fall back to the box's study day.
      const b = byId[s.boxId];
      sd = b ? (boxStudyDay(b) || b.date) : null;
    }
    if (sd === day) {
      actualSec += (s.seconds || 0);
      if ((s.useful || 0) > 0) { usefulSec += s.useful; usefulBoxes.add(s.boxId); }
    }
  });
  anFilteredBoxes().forEach(b => {
    if ((boxStudyDay(b) || b.date) !== day) return;
    // v1.11.78, scope (b): the remainder uses the EFFECTIVE value and
    // only boxes with evidence of work contribute — a done box with no
    // stored time contributes its full duration, a stored value is
    // kept, and a box with no evidence contributes 0. (The session
    // loop above is unchanged: a timer session IS evidence, and its
    // seconds are attributed to its execution day.)
    if (!anHasEvidence(b)) return;
    const t = sessByBox[b.id] || { sec: 0, use: 0 };
    // Box total minus session-accounted seconds = manual entries (+ the
    // live running timer, which has no session yet). Never negative.
    actualSec += Math.max(0, anActualMinutes(b) * 60 - t.sec);
    const remUseful = Math.max(0, anUsefulMinutes(b) * 60 - t.use);
    usefulSec += remUseful;
    if (remUseful > 0) usefulBoxes.add(b.id);
  });
  return { actual: actualSec / 60, useful: usefulSec / 60,
           usefulBoxes: usefulBoxes.size };
}
function anDayDetail(iso) {
  // v1.11.44 (audit bug 1): the daily detail walks the FILTERED list,
  // so a filter that matches nothing today shows the no-data branch
  // instead of the full day.
  const list = anFilteredBoxes().filter(b => (boxStudyDay(b) || b.date) === iso);
  let planned = 0, done = 0, cls = 0, gen = 0, test = 0, study = 0, actual = 0, useful = 0, usefulBoxes = 0, tests = 0, correct = 0;
  list.forEach(b => {
    const mins = anBoxMinutes(b); planned += mins;
    if (isDone(b)) done++;
    const ty = boxActivityType(b);
    if (ty === "class") cls += mins;
    else if (ty === "test") test += mins;
    else if (GENERAL_SUBJECTS.has(b.subject)) gen += mins;
    // v1.11.24 (QA BUG-015): the "study" bucket was missing — plain
    // study boxes (not class/test/general) fell through every branch,
    // so their minutes were invisible in the daily analysis
    // (planned 615 vs cls 270 + gen 90 + test 90 = 450). Mirrors
    // daySummary's else branch.
    else study += mins;
    const tr = testOf(b); tests += tr.completed || 0; correct += tr.correct || 0;
  });
  // v1.11.25 (QA BUG-023): actual/useful are attributed by session
  // execution day (anDayActualUseful), not by box day — a session run
  // past midnight counts on the day it ran, and a catch-up session run
  // today counts today even when its box belongs to another day.
  const au = anDayActualUseful(iso);
  actual = au.actual; useful = au.useful; usefulBoxes = au.usefulBoxes;
  // Timer sessions of this day that carry a real clock span (1.11.21+).
  // v1.11.25 (QA BUG-023): listed by session START study day, not by
  // the box's day — the spans shown are the ones the actual/useful
  // totals above count. Undated sessions fall back to their box's day.
  const sessions = [];
  const byId = {};
  // v1.11.44 (audit bug 1): sessions of filtered-out boxes do not
  // leak into the filtered daily view.
  anFilteredBoxes().forEach(b => { byId[b.id] = b; });
  (state.timerSessions || []).forEach(s => {
    if (!s || s.source !== "timer" || !s.startHm || !s.endHm) return;
    const b = byId[s.boxId];
    if (!b) return;
    let sd = anSessionStudyDay(s);
    if (sd === null) sd = boxStudyDay(b) || b.date;
    if (sd === iso) sessions.push({ box: b, startHm: s.startHm, endHm: s.endHm, seconds: s.seconds || 0, useful: s.useful || null });
  });
  const overdueAll = anFilteredBoxes().filter(b => !isDone(b) && (boxStudyDay(b) || b.date) < TODAY).length;
  const eff = (usefulBoxes > 0 && actual > 0) ? Math.min(100, useful / actual * 100) : null;
  return { iso, boxes: list.length, done, undone: list.length - done, planned, cls, gen, test, study,
    actual, useful, usefulBoxes, eff, tests, correct, sessions,
    completion: list.length ? done / list.length * 100 : null,
    diff: actual - planned, overdueAll };
}
function anRenderDaily() {
  const card = document.getElementById("anDailyCard");
  if (!card) return;
  const d = anDayDetail(TODAY);
  const row = (label, val) => '<div class="day-sum-row"><span>' + label + '</span><b>' + val + '</b></div>';
  let verdict = "", vcls = "";
  if (d.boxes > 0) {
    if (d.usefulBoxes === 0) { verdict = t("anDailyVerdictNoUseful"); vcls = "st-pend"; }
    else if (d.eff != null && d.eff >= 85) { verdict = t("anDailyVerdictHigh"); vcls = "st-ok"; }
    else if (d.eff != null && d.eff < 70) { verdict = t("anDailyVerdictLow"); vcls = "st-warn"; }
  }
  let html = '<h3>' + esc(t("anDailyTitle")) + ' · ' + esc(anJalaliText(TODAY)) + '</h3>';
  // v1.11.44 (audit bug 1): a filter that matches nothing AT ALL shows
  // the no-data text; a filter that matches boxes but none today shows
  // "no programme today". The old code showed both at once.
  // v1.11.52 (I-5): the no-data case renders through the shared
  // empty-state component; the next step clears the filters.
  if (!d.boxes && !anFilteredBoxes().length) {
    html += emptyStateHtml({ title: t("anNoData"), hint: t("esAnHint"), actionLabel: t("esAnAction") });
  }
  else if (!d.boxes) { html += emptyStateHtml({ title: t("sumNoProgram") }); }
  else {
    html += '<div class="stat-grid">' +
      statCard(t("sumBoxes"), FA(d.done) + "/" + FA(d.boxes), d.completion == null ? "—" : FA_PCT(d.completion)) +
      statCard(t("anKpiHours"), fmtDuration(d.planned), t("anKpiHoursNote")) +
      statCard(t("anKpiActual"), d.actual > 0 ? fmtDuration(d.actual) : "—", t("anKpiActualNote")) +
      statCard(t("anKpiUseful"), d.usefulBoxes ? fmtDuration(d.useful) : t("tmUsefulNotRecorded"), t("anKpiUsefulNote")) +
      statCard(t("anKpiEfficiency"), d.eff == null ? "—" : FA_PCT(d.eff), t("anKpiEfficiencyNote")) +
      statCard(t("anKpiTests"), FA(d.tests), FA(d.correct) + " " + t("anCorrect")) +
      '</div><div class="day-sum-rows">' +
      row(t("sumClass"), fmtDuration(d.cls)) +
      row(t("sumGeneral"), fmtDuration(d.gen)) +
      row(t("sumTest"), fmtDuration(d.test)) +
      row(t("sumStudy"), fmtDuration(d.study)) +
      row(t("anDailyUndone"), FA(d.undone)) +
      row(t("anDailyOverdue"), FA(d.overdueAll)) +
      row(t("anDailyPlanVsActual"), (d.diff >= 0 ? "+" : "−") + fmtDuration(Math.abs(d.diff))) +
      '</div>';
    if (d.sessions.length) {
      html += '<h3>' + esc(t("anKpiActual")) + '</h3>' + d.sessions.slice(0, 5).map(s =>
        '<div class="day-sum-row"><span>' + esc(fmtTimeFa(s.startHm)) + ' → ' + esc(fmtTimeFa(s.endHm)) + ' · ' + esc(s.box.title) + '</span><b>' +
        fmtDuration(Math.round(s.seconds / 60)) + (s.useful ? ' · ' + t("anUsefulLabel") + ' ' + fmtDuration(Math.round(s.useful / 60)) : '') + '</b></div>').join('');
    }
    if (verdict) html += '<p><span class="st-pill ' + vcls + '">' + esc(verdict) + '</span></p>';
  }
  card.innerHTML = html;
  // v1.11.52 (I-5): wire the empty-state action — clearing the filters
  // reuses the anClearBtn handler (a programmatic click works even
  // though the button sits inside the collapsed filter body).
  wireEmptyState(card, () => {
    const clear = document.getElementById("anClearBtn");
    if (clear) clear.click();
  });
}

/* ---------- v1.11.52 (P-3): sessions table ---------- */
// Every timer + manual session in the selected range, newest first —
// box, clock span (or «دستی»), real, useful, efficiency. The scope
// follows the Analytics filters (only sessions of filtered-in boxes,
// only inside the range); a session with no attributable day (an old
// manual entry, no `d`, no start stamp) stays out of this dated view.
function anRenderSessions() {
  const card = document.getElementById("anSessionsCard");
  if (!card) return;
  const r = anRangeBounds();
  const byId = {};
  anFilteredBoxes().forEach(b => { byId[b.id] = b; });
  const list = (state.timerSessions || []).filter(s => {
    if (!s || !byId[s.boxId]) return false;
    const sd = sessionStudyDay(s);
    if (!sd) return false;
    if (!r) return true;
    return sd >= r.from && sd <= r.to;
  }).slice().sort((a, b) => {
    const ka = (a.start || "") + (a.d || ""), kb = (b.start || "") + (b.d || "");
    return kb.localeCompare(ka);
  });
  card.innerHTML = '<h3>' + esc(t("sessAnTitle")) + (r ? ' · ' + esc(anRangeLabel()) : '') + '</h3>' +
    (list.length ? sessionTableHtml(list) : emptyStateHtml({ title: t("sessEmpty") }));
}

/* ---------- 2.5 Planned vs Actual vs Useful (selected range) ---------- */
// Three bars per day (planned grey, actual accent, useful info) over the
// last 14 days of the range. When nothing useful was recorded anywhere
// in the range, the chart falls back to the planned-vs-actual pair and
// says so — a 0-height useful bar must never read as "0 useful studied".
function anTripleBars(rows) {
  const W = 560, H = 200, padL = 34, padB = 26, padT = 10;
  if (!rows.length) return emptyStateHtml({ title: t("anNoData") });
  const max = Math.max(1, ...rows.map(r => Math.max(r.planned, r.actual, r.useful)));
  const iw = W - padL - 8, ih = H - padT - padB;
  const bw = Math.max(2, Math.min(9, (iw / rows.length) * 0.24));
  const grid = anChartGrid(W, H, padL, padB, padT, max, rows, undefined, t("anPvuTitle"));
  const step = grid.step;
  let s = grid.s;
  rows.forEach((r, i) => {
    const x = padL + (i + 0.5) * iw / rows.length;
    const hp = r.planned / max * ih, ha = r.actual / max * ih, hu = r.useful / max * ih;
    const bar = (off, h, v, cls, lbl) => '<rect x="' + (x + off).toFixed(1) + '" y="' + (padT + ih - h).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + Math.max(h, v ? 2 : 0).toFixed(1) + '" class="' + cls + '"><title>' + esc(r.label) + ' — ' + lbl + ': ' + fmtDuration(Math.round(v * 60)) + '</title></rect>';
    s += bar(-bw - 2, hp, r.planned, "an-bar-p", t("anPlanned")) +
         bar(0, ha, r.actual, "an-bar-d", t("anActualLabel")) +
         bar(bw + 2, hu, r.useful, "an-bar-h", t("anUsefulLabel"));
    if (i % step === 0) s += '<text x="' + x.toFixed(1) + '" y="' + (H - 8) + '" class="an-axis" text-anchor="middle">' + esc(r.label) + '</text>';
  });
  return anChartLegend([
    { cls: "an-bar-p", label: t("anPlanned") },
    { cls: "an-bar-d", label: t("anActualLabel") },
    { cls: "an-bar-h", label: t("anUsefulLabel") }]) + s + '</svg>';
}
function anRenderPvu() {
  const card = document.getElementById("anPvuCard");
  if (!card) return;
  const list = anFilteredBoxes();
  const agg = anAgg(list);
  const daily = anDailySeries(list).slice(-14);
  const rows = daily.map(d => ({ label: anDayLabel(d.date), planned: Math.round(d.minutes / 60 * 10) / 10, actual: Math.round(d.actual / 60 * 10) / 10, useful: Math.round(d.useful / 60 * 10) / 10 }));
  const row = (label, val) => '<div class="day-sum-row"><span>' + label + '</span><b>' + val + '</b></div>';
  let html = '<h3>' + esc(t("anPvuTitle")) + ' · ' + esc(anRangeLabel()) + '</h3>' +
    '<div class="day-sum-rows">' +
    row(t("anKpiHours"), fmtDuration(agg.minutes)) +
    row(t("anKpiActual"), agg.actualMinutes > 0 ? fmtDuration(agg.actualMinutes) : "—") +
    row(t("anKpiUseful"), agg.usefulBoxes ? fmtDuration(agg.usefulMinutes) : t("tmUsefulNotRecorded")) +
    row(t("anKpiEfficiency"), anEffGated(agg) == null ? "—" : FA_PCT(anEffGated(agg))) +
    '</div>';
  if (!list.length) html += emptyStateHtml({ title: t("anNoData") });
  else if (!agg.usefulBoxes) html += anPairedBars(daily.map(d => ({ label: anDayLabel(d.date), sched: Math.round(d.minutes / 60 * 10) / 10, actual: Math.round(d.actual / 60 * 10) / 10 }))) + '<p class="muted">' + t("tmUsefulNotRecorded") + '</p>';
  else html += anTripleBars(rows);
  html += '<p class="muted">' + t("anPvuNote") + '</p>';
  card.innerHTML = html;
}

/* ---------- 2.6 Study-quality indicators (gated, real data only) ---------- */
// Midpoint of the ELAPSED part of the current filter range — the split
// for first/second-half comparisons. Comparing full-range halves would
// count future (not-yet-due) boxes in the second half and make every
// completion trend look like a collapse; elapsed-only halves compare
// like with like. Null when nothing has elapsed yet.
function anElapsedMidIso() {
  const r = anRangeBounds();
  if (!r) return null;
  const to = TODAY < r.to ? TODAY : r.to;
  if (to < r.from) return null;
  const days = Math.round((Date.parse(to) - Date.parse(r.from)) / 86400000);
  return addDays(r.from, Math.floor(days / 2));
}
function anRenderQuality() {
  const card = document.getElementById("anQualityCard");
  if (!card) return;
  const list = anFilteredBoxes();
  const agg = anAgg(list);
  const items = [];
  // Completion rate — needs at least 5 planned boxes in the range.
  if (agg.planned >= 5 && agg.real != null) {
    items.push({ label: t("anQCompletion"), val: FA_PCT(agg.real),
      note: FA(agg.done) + "/" + FA(agg.planned) + " " + t("boxesWord"),
      cls: agg.real >= 80 ? "st-ok" : agg.real >= 50 ? "st-warn" : "st-err" });
  } else {
    // v1.11.48 (I-3): a gated-out indicator says so instead of
    // vanishing silently — the user learns what is measured and what
    // is merely unmeasured.
    items.push({ label: t("anQCompletion"), val: t("anQNotEnough"),
      note: FA(agg.planned) + " / " + FA(5) + " " + t("boxesWord"), cls: "st-info" });
  }
  // Efficiency — the 1.11.21 gate: ≥3 boxes with recorded useful AND ≥60 real minutes.
  // v1.11.24 (QA BUG-014): the gate used to exist only in the comment —
  // agg.efficiency was non-null with a single useful box, so a 100%
  // reading from one box was shown as a quality verdict. The gate is
  // now enforced here, mirroring the per-subject gate (≥3 useful
  // boxes, ≥60 real minutes).
  if (agg.efficiency != null && agg.usefulBoxes >= 3 && agg.actualMinutes >= 60) {
    items.push({ label: t("anQEfficiency"), val: FA_PCT(agg.efficiency),
      note: t("anUsefulLabel") + " " + fmtDuration(agg.usefulMinutes) + " / " + t("anActualLabel") + " " + fmtDuration(agg.actualMinutes),
      cls: agg.efficiency >= 85 ? "st-ok" : agg.efficiency >= 70 ? "st-warn" : "st-err" });
  } else {
    // v1.11.48 (I-3): gated out — show «not enough data», not nothing.
    items.push({ label: t("anQEfficiency"), val: t("anQNotEnough"),
      note: FA(agg.usefulBoxes) + " / " + FA(3) + " " + t("boxesWord"), cls: "st-info" });
  }
  // Planned vs actual deviation — needs ≥60 RECORDED real minutes.
  // v1.11.78: stored only — with the effective rule, a done box with
  // no stored time counts its duration as actual, so the deviation
  // would collapse to ≈0. The insight compares RECORDED time against
  // the plan, so it reads anStoredActualMinutes, not agg.actualMinutes.
  const storedActual = list.reduce((s, b) => s + anStoredActualMinutes(b), 0);
  if (storedActual >= 60) {
    const dev = storedActual - agg.minutes;
    items.push({ label: t("anQDeviation"), val: (dev >= 0 ? "+" : "−") + fmtDuration(Math.abs(dev)),
      note: t("anKpiActual") + " " + fmtDuration(storedActual) + " · " + t("anKpiHours") + " " + fmtDuration(agg.minutes),
      cls: "st-info" });
  } else {
    items.push({ label: t("anQDeviation"), val: t("anQNotEnough"),
      note: fmtDuration(storedActual) + " / " + fmtDuration(60), cls: "st-info" });
  }
  // Backlog level — undone past boxes in the FILTERED list (bug 1).
  const overdueList = anFilteredBoxes().filter(b => !isDone(b) && (boxStudyDay(b) || b.date) < TODAY);
  if (overdueList.length) {
    const mins = overdueList.reduce((s, b) => s + anBoxMinutes(b), 0);
    const oldest = overdueList.map(b => boxStudyDay(b) || b.date).sort()[0];
    items.push({ label: t("anQBacklog"), val: FA(overdueList.length) + " " + t("boxesWord"),
      note: fmtDuration(mins) + (oldest ? " · " + t("anQOldest") + ": " + gregToJalali(oldest).text : ""),
      cls: "st-warn" });
  } else if (agg.planned >= 5) {
    items.push({ label: t("anQBacklog"), val: FA(0) + " " + t("boxesWord"), note: "", cls: "st-ok" });
  } else {
    // v1.11.48 (I-3): gated out — show «not enough data», not nothing.
    items.push({ label: t("anQBacklog"), val: t("anQNotEnough"), note: "", cls: "st-info" });
  }
  const mid = anElapsedMidIso();
  if (mid) {
    // v1.11.44 (audit bug 2): halves compared by TICK date — a box
    // ticked late counts in the half it was actually done in.
    const firstRate = anTickReal(list, anRangeStart(), addDays(mid, -1));
    const secondRate = anTickReal(list, mid, TODAY);
    const first = anAgg(list.filter(b => (boxStudyDay(b) || b.date) < mid));
    const second = anAgg(list.filter(b => { const sd = boxStudyDay(b) || b.date; return sd >= mid && sd <= TODAY; }));
    // Plan-execution trend — each half needs ≥5 planned boxes.
    // v1.11.29 (QA BUG-052): on a fresh state both halves have real = 0
    // (not null), so the card rendered a misleading "+۰٪ (۰٪ → ۰٪)".
    // The trend stays hidden when neither half has any execution.
    if (first.planned >= 5 && second.planned >= 5 && firstRate != null && secondRate != null && !(firstRate === 0 && secondRate === 0)) {
      const d = secondRate - firstRate;
      items.push({ label: t("anQExecTrend"), val: (d >= 0 ? "+" : "") + FA_PCT(d),
        note: FA_PCT(firstRate) + " → " + FA_PCT(secondRate),
        cls: d >= 5 ? "st-ok" : d <= -5 ? "st-err" : "st-info" });
    } else {
      // v1.11.48 (I-3): gated out — show «not enough data», not nothing.
      items.push({ label: t("anQExecTrend"), val: t("anQNotEnough"), note: "", cls: "st-info" });
    }
    // Useful-time trend — each half needs ≥3 boxes with recorded useful.
    if (first.usefulBoxes >= 3 && second.usefulBoxes >= 3) {
      const d = second.usefulMinutes - first.usefulMinutes;
      items.push({ label: t("anQUsefulTrend"), val: (d >= 0 ? "+" : "−") + fmtDuration(Math.abs(d)),
        note: fmtDuration(first.usefulMinutes) + " → " + fmtDuration(second.usefulMinutes) + " · " + t(d >= 30 ? "anTrendRising" : d <= -30 ? "anTrendFalling" : "anTrendFlat"),
        cls: d >= 30 ? "st-ok" : d <= -30 ? "st-err" : "st-info" });
    } else {
      // v1.11.48 (I-3): gated out — show «not enough data», not nothing.
      items.push({ label: t("anQUsefulTrend"), val: t("anQNotEnough"), note: "", cls: "st-info" });
    }
  } else {
    // v1.11.48 (I-3): no elapsed midpoint yet — both trends unmeasured.
    items.push({ label: t("anQExecTrend"), val: t("anQNotEnough"), note: "", cls: "st-info" });
    items.push({ label: t("anQUsefulTrend"), val: t("anQNotEnough"), note: "", cls: "st-info" });
  }
  // Subject balance — needs ≥2 subjects with ≥5 boxes each in the range.
  const bySubjMin = {};
  list.forEach(b => { bySubjMin[b.subject] = bySubjMin[b.subject] || { n: 0, mins: 0 }; bySubjMin[b.subject].n++; bySubjMin[b.subject].mins += anBoxMinutes(b); });
  const subjRows = Object.keys(bySubjMin).filter(s => bySubjMin[s].n >= 5)
    .sort((a, b) => bySubjMin[b].mins - bySubjMin[a].mins);
  if (subjRows.length >= 2 && agg.minutes > 0) {
    const top = subjRows[0], low = subjRows[subjRows.length - 1];
    items.push({ label: t("anQBalance"), val: subjName(top) + " " + FA_PCT(bySubjMin[top].mins / agg.minutes * 100),
      note: subjName(low) + " " + FA_PCT(bySubjMin[low].mins / agg.minutes * 100),
      cls: "st-info" });
  } else {
    // v1.11.48 (I-3): gated out — show «not enough data», not nothing.
    items.push({ label: t("anQBalance"), val: t("anQNotEnough"), note: "", cls: "st-info" });
  }
  // Study/test balance — needs ≥5 boxes; shares of study+homework vs test minutes.
  if (agg.planned >= 5) {
    let studyMin = 0, testMin = 0;
    list.forEach(b => {
      const ty = anActivityType(b);
      if (ty === "test") testMin += anBoxMinutes(b);
      else if (ty === "study" || ty === "homework") studyMin += anBoxMinutes(b);
    });
    if (studyMin + testMin > 0) {
      items.push({ label: t("anQStudyTest"), val: FA_PCT(testMin / (studyMin + testMin) * 100) + " " + t("anTypeTest"),
        note: t("anTypeTest") + " " + fmtDuration(testMin) + " · " + t("anTypeStudy") + " " + fmtDuration(studyMin),
        cls: "st-info" });
    } else {
      // v1.11.48 (I-3): no study/test minutes to share out.
      items.push({ label: t("anQStudyTest"), val: t("anQNotEnough"), note: "", cls: "st-info" });
    }
  } else {
    // v1.11.48 (I-3): gated out — show «not enough data», not nothing.
    items.push({ label: t("anQStudyTest"), val: t("anQNotEnough"),
      note: FA(agg.planned) + " / " + FA(5) + " " + t("boxesWord"), cls: "st-info" });
  }
  let html = '<h3>' + esc(t("anQualityTitle")) + '</h3>';
  if (!items.length) html += emptyStateHtml({ title: t("anQNotEnough") });
  else html += '<div class="an-q-grid">' + items.map(it =>
    '<div class="an-q-item"><div class="an-q-label">' + esc(it.label) + '</div>' +
    '<div class="an-q-val ' + it.cls + '">' + esc(it.val) + '</div>' +
    (it.note ? '<div class="an-q-note">' + esc(it.note) + '</div>' : '') + '</div>').join('') + '</div>';
  card.innerHTML = html;
}

/* ---------- 2.3 Weekly analysis (Saturday-start week of TODAY) ---------- */
function anRenderWeek() {
  const card = document.getElementById("anWeekCard");
  if (!card) return;
  const ws = anWeekStart(TODAY), we = addDays(ws, 6);
  // v1.11.44 (audit bug 1): the week view walks the FILTERED list.
  const weekBoxes = anFilteredBoxes().filter(b => { const sd = boxStudyDay(b) || b.date; return sd >= ws && sd <= we; });
  const agg = anAgg(weekBoxes);
  const dayRows = [];
  for (let i = 0; i < 7; i++) {
    const d = addDays(ws, i);
    const a = anAgg(weekBoxes.filter(b => (boxStudyDay(b) || b.date) === d));
    dayRows.push({ date: d, planned: a.planned, done: a.done, actual: a.actualMinutes, useful: a.usefulMinutes, usefulBoxes: a.usefulBoxes, undone: a.undone });
  }
  const withBoxes = dayRows.filter(d => d.planned > 0);
  const best = withBoxes.length ? withBoxes.slice().sort((a, b) => (b.done / b.planned) - (a.done / a.planned))[0] : null;
  // v1.11.81 (Audit UI Batch 2, L20): a 0% day is not a "best" day —
  // without a done > 0 guard the card crowned one in a week where
  // nothing was done, unlike mostReal/mostUseful next to it (null).
  const bestShown = (best && best.done > 0) ? best : null;
  const mostReal = dayRows.filter(d => d.actual > 0).sort((a, b) => b.actual - a.actual)[0] || null;
  const mostUseful = dayRows.filter(d => d.useful > 0).sort((a, b) => b.useful - a.useful)[0] || null;
  const mostBacklog = dayRows.filter(d => d.date < TODAY && d.undone > 0).sort((a, b) => b.undone - a.undone)[0] || null;
  const overdueWeek = dayRows.filter(d => d.date < TODAY).reduce((s, d) => s + d.undone, 0);
  // Improved / worsened: first 3 days vs last 4 days of the week
  // (completion); each side needs ≥2 days with boxes and ≥3 boxes.
  // v1.11.26 (QA BUG-035): the second side used to be slice(4, 7),
  // which silently dropped Tuesday from the verdict entirely.
  // v1.11.44 (audit bug 2): the week verdict compares halves by TICK
  // date (anTickReal); the day-count / planned gates still come from
  // the scheduled-day rows, as before.
  const sideAgg = (rows) => {
    const p = rows.reduce((s, d) => s + d.planned, 0);
    const f = rows[0] ? rows[0].date : ws, t2 = rows.length ? rows[rows.length - 1].date : ws;
    return { p, days: rows.filter(d => d.planned > 0).length,
             rate: anTickReal(weekBoxes, f, t2) };
  };
  const fA = sideAgg(dayRows.slice(0, 3)), lA = sideAgg(dayRows.slice(3, 7));
  let weekVerdict = null;
  if (fA.rate != null && lA.rate != null && fA.days >= 2 && lA.days >= 2 && fA.p >= 3 && lA.p >= 3) {
    const dd = lA.rate - fA.rate;
    weekVerdict = { key: dd >= 5 ? "anWeekImproved" : dd <= -5 ? "anWeekWorsened" : "anWeekStable", cls: dd >= 5 ? "st-ok" : dd <= -5 ? "st-err" : "st-info" };
  }
  const bySubj = {};
  // v1.11.78, scope (b): the top-3 subjects by real time count only
  // boxes with evidence of work — an undone box's duration default
  // must not top the ranking.
  weekBoxes.forEach(b => { const s = bySubj[b.subject] = bySubj[b.subject] || { planned: 0, done: 0, actual: 0 }; s.planned++; if (isDone(b)) s.done++; if (anHasEvidence(b)) s.actual += anActualMinutes(b); });
  const topSubj = Object.keys(bySubj).sort((a, b) => bySubj[b].actual - bySubj[a].actual).slice(0, 3);
  const row = (label, val) => '<div class="day-sum-row"><span>' + label + '</span><b>' + val + '</b></div>';
  let html = '<h3>' + esc(t("anWeekTitle")) + ' · ' + esc(anJalaliText(ws) + " — " + anJalaliText(we)) + '</h3>';
  if (!weekBoxes.length) { html += emptyStateHtml({ title: t("wrEmpty") }); }
  else {
    html += '<div class="stat-grid">' +
      statCard(t("anKpiHours"), fmtDuration(agg.minutes), t("anKpiHoursNote")) +
      statCard(t("anKpiActual"), agg.actualMinutes > 0 ? fmtDuration(agg.actualMinutes) : "—", t("anKpiActualNote")) +
      statCard(t("anKpiUseful"), agg.usefulBoxes ? fmtDuration(agg.usefulMinutes) : t("tmUsefulNotRecorded"), t("anKpiUsefulNote")) +
      statCard(t("anKpiEfficiency"), anEffGated(agg) == null ? "—" : FA_PCT(anEffGated(agg)), t("anKpiEfficiencyNote")) +
      statCard(t("anKpiDone"), FA(agg.done) + "/" + FA(agg.planned), agg.real == null ? "—" : FA_PCT(agg.real)) +
      statCard(t("anKpiTests"), FA(agg.testsDone), FA(agg.correct) + " " + t("anCorrect")) +
      '</div><div class="day-sum-rows">' +
      row(t("anWeekBest"), bestShown ? gregToJalali(bestShown.date).text + " · " + FA_PCT(bestShown.done / bestShown.planned * 100) : "—") +
      row(t("anWeekMostReal"), mostReal ? gregToJalali(mostReal.date).text + " · " + fmtDuration(mostReal.actual) : "—") +
      row(t("anWeekMostUseful"), mostUseful ? gregToJalali(mostUseful.date).text + " · " + fmtDuration(mostUseful.useful) : "—") +
      row(t("anWeekMostBacklog"), mostBacklog ? gregToJalali(mostBacklog.date).text + " · " + FA(mostBacklog.undone) + " " + t("boxesWord") : "—") +
      row(t("anQBacklog"), FA(overdueWeek) + " " + t("boxesWord")) +
      '</div>';
    html += '<table><tr><th>' + t("anThDate") + '</th><th>' + t("anKpiPlanned") + '</th><th>' + t("anKpiReal") + '</th><th>' + t("anKpiActual") + '</th><th>' + t("anKpiUseful") + '</th></tr>' +
      dayRows.map(d => '<tr><td>' + esc(gregToJalali(d.date).text) + '</td><td>' + FA(d.done) + "/" + FA(d.planned) + '</td><td>' + (d.planned ? FA_PCT(d.done / d.planned * 100) : "—") + '</td><td>' + (d.actual > 0 ? fmtDuration(d.actual) : "—") + '</td><td>' + (d.usefulBoxes ? fmtDuration(d.useful) : "—") + '</td></tr>').join('') + '</table>';
    // v1.11.81 (L20): the top-3-subjects line has the same shape — it
    // ranked subjects by real time when all real times are 0, so it
    // goes away together with the 0% best day (topSubj is sorted by
    // actual desc, so [0] is the max).
    if (topSubj.length && bySubj[topSubj[0]].actual > 0) html += '<p class="muted">' + topSubj.map(s => esc(subjName(s)) + " · " + fmtDuration(bySubj[s].actual) + " · " + FA(bySubj[s].done) + "/" + FA(bySubj[s].planned)).join(" · ") + '</p>';
    if (weekVerdict) html += '<p><span class="st-pill ' + weekVerdict.cls + '">' + esc(t(weekVerdict.key)) + '</span></p>';
  }
  card.innerHTML = html;
}

/* ---------- 2.7 Trends: last 7 / 14 / 30 days ---------- */
function anTrendWord(d, threshold) {
  if (d == null) return null;
  return d >= threshold ? "anTrendRising" : d <= -threshold ? "anTrendFalling" : "anTrendFlat";
}
function anTrendWindow(days) {
  // v1.11.44 (audit bug 1): the window is NO LONGER truncated to the
  // last N days — it is the full selected range (anFilteredBoxes
  // already applies the range), so a "30-day trend" under the default
  // week range is now honestly ~7 days and labelled with its real
  // span. The `days` parameter is kept for the heading key only.
  // v1.11.44 (audit bug 2): completion halves compare by TICK date.
  const list = anFilteredBoxes().filter(b => { const sd = boxStudyDay(b) || b.date; return sd <= TODAY; });
  const daily = anTickDailySeries(list);
  const sds = list.map(b => boxStudyDay(b) || b.date).sort();
  const from = sds.length ? sds[0] : TODAY, to = TODAY;
  const halfDays = Math.max(1, Math.floor(((new Date(to) - new Date(from)) / 86400000 + 1) / 2));
  const cut = addDays(from, halfDays);
  const f = anAgg(list.filter(b => (boxStudyDay(b) || b.date) < cut));
  const s = anAgg(list.filter(b => (boxStudyDay(b) || b.date) >= cut));
  const fRate = anTickReal(list, from, addDays(cut, -1));
  const sRate = anTickReal(list, cut, to);
  return { days, from, to, daysWithBoxes: daily.length, daily,
    completion: (f.planned >= 5 && s.planned >= 5 && fRate != null && sRate != null) ? { d: sRate - fRate, from: fRate, to: sRate } : null,
    actual: (f.actualMinutes > 0 && s.actualMinutes > 0) ? { d: s.actualMinutes - f.actualMinutes, from: f.actualMinutes, to: s.actualMinutes } : null,
    useful: (f.usefulBoxes >= 3 && s.usefulBoxes >= 3) ? { d: s.usefulMinutes - f.usefulMinutes, from: f.usefulMinutes, to: s.usefulMinutes } : null };
}
function anRenderTrends() {
  const card = document.getElementById("anTrendCard");
  if (!card) return;
  const windows = [7, 14, 30].map(anTrendWindow);
  let html = "";
  // v1.11.44 (audit bug 2): undated (legacy) ticks are counted on
  // their scheduled day — the card says so instead of hiding it.
  if (anHasUndatedTicks(anFilteredBoxes())) {
    html += '<p class="muted">' + esc(t("anTrendLegacyNote")) + '</p>';
  }
  windows.forEach(w => {
    // v1.11.44 (audit bug 1): the heading shows the REAL covered span
    // (from the filtered range), not the nominal "۷/۱۴/۳۰ روز اخیر".
    html += '<h3>' + esc(t("anTrend" + w.days)) + ' · ' + esc(anJalaliText(w.from)) + ' — ' + esc(anJalaliText(w.to)) + '</h3>';
    if (w.daysWithBoxes < 3) { html += '<p class="muted">' + t("anQNotEnough") + '</p>'; return; }
    const pctRow = (label, tr) => {
      if (!tr) return '<div class="day-sum-row"><span>' + label + '</span><b>—</b></div>';
      const word = anTrendWord(tr.d, 5);
      return '<div class="day-sum-row"><span>' + label + '</span><b>' + FA_PCT(tr.from) + ' → ' + FA_PCT(tr.to) + ' · ' + t(word) + '</b></div>';
    };
    const minRow = (label, tr) => {
      if (!tr) return '<div class="day-sum-row"><span>' + label + '</span><b>—</b></div>';
      const word = anTrendWord(tr.d, 30);
      return '<div class="day-sum-row"><span>' + label + '</span><b>' + fmtDuration(tr.from) + ' → ' + fmtDuration(tr.to) + ' · ' + t(word) + '</b></div>';
    };
    html += '<div class="day-sum-rows">' +
      pctRow(t("anQCompletion"), w.completion) +
      minRow(t("anKpiActual"), w.actual) +
      minRow(t("anQUsefulTrend"), w.useful) +
      '</div>';
  });
  // 30-day completion line: days WITH boxes only (a day with no boxes
  // is skipped, never plotted as 0); needs ≥5 such days.
  const w30 = windows[2];
  // v1.11.44 (audit bug 2): the line counts ticks by TICK date
  // (anTickDailySeries) — a late tick no longer rewrites its box day.
  // v1.11.45 (E-10): late ticks clustering on one day could render
  // e.g. 200% — cap the DISPLAYED completion at 100% (raw counts stay
  // in the underlying series).
  const compPts = w30.daily.filter(d => d.planned > 0).map(d => ({ label: anDayLabel(d.date), value: Math.min(100, Math.round(d.ticked / d.planned * 100)) }));
  if (compPts.length >= 5) html += anLineChart([{ label: t("anQCompletion"), values: compPts, cls: "an-ln-done" }]);
  card.innerHTML = html;
}

/* ---------- 2.4 Per-subject comparison table ---------- */
function anRenderSubjCompare() {
  const card = document.getElementById("anSubjCmpCard");
  if (!card) return;
  const list = anFilteredBoxes();
  const bySubj = {};
  list.forEach(b => {
    const s = bySubj[b.subject] = bySubj[b.subject] || { planned: 0, done: 0, actual: 0, useful: 0, usefulBoxes: 0, tests: 0, correct: 0, backlog: 0 };
    s.planned++; if (isDone(b)) s.done++;
    // v1.11.78, scope (b): real/useful count only boxes with evidence
    // of work (see anAgg). Planned/done/tests/backlog stay over ALL boxes.
    if (anHasEvidence(b)) {
      s.actual += anActualMinutes(b);
      const u = anUsefulMinutes(b); s.useful += u; s.usefulBoxes++;
    }
    const tr = testOf(b); s.tests += tr.completed || 0; s.correct += tr.correct || 0;
    if (!isDone(b) && (boxStudyDay(b) || b.date) < TODAY) s.backlog++;
  });
  const mid = anElapsedMidIso();
  let html = '<h3>' + esc(t("anSubjCompareTitle")) + '</h3>';
  if (!list.length) { html += emptyStateHtml({ title: t("anNoData") }); }
  // v1.11.81 (Audit UI Batch 2, L24): the same collapse as the charts
  // bar card (anRenderCharts) — when nothing was done in the filtered
  // set, this table was a full grid of zeros; now it is one honest
  // empty line instead.
  else if (Object.keys(bySubj).every(s => bySubj[s].done === 0)) { html += emptyStateHtml({ title: t("anEmptyTrend") }); }
  else {
    const rows = Object.keys(bySubj).sort((a, b) => bySubj[b].planned - bySubj[a].planned).map(s => {
      const st = bySubj[s];
      const eff = (st.usefulBoxes >= 3 && st.actual >= 60) ? Math.min(100, st.useful / st.actual * 100) : null;
      let trend = null;
      if (mid) {
        // v1.11.44 (audit bug 2): per-subject trend by TICK date.
        const f = list.filter(b => b.subject === s && (boxStudyDay(b) || b.date) < mid);
        const g = list.filter(b => { const sd = boxStudyDay(b) || b.date; return b.subject === s && sd >= mid && sd <= TODAY; });
        if (f.length >= 5 && g.length >= 5) {
          const fr = anTickReal(f, anRangeStart(), addDays(mid, -1));
          const gr = anTickReal(g, mid, TODAY);
          if (fr != null && gr != null) {
            const word = anTrendWord(gr - fr, 5);
            trend = (gr - fr >= 0 ? "+" : "") + FA_PCT(gr - fr) + " · " + t(word);
          }
        }
      }
      return { s, st, eff, trend };
    });
    html += '<div class="an-table-wrap"><table><tr><th>' + t("anThSubject") + '</th><th>' + t("anKpiPlanned") + '</th><th>' + t("anKpiActual") + '</th><th>' + t("anKpiUseful") + '</th><th>' + t("anKpiEfficiency") + '</th><th>' + t("anKpiTests") + '</th><th>' + t("anSubjAcc") + '</th><th>' + t("anSubjBacklog") + '</th><th>' + t("anSubjCmpTrend") + '</th></tr>' +
      rows.map(r => '<tr><td>' + esc(subjName(r.s)) + '</td><td>' + FA(r.st.done) + "/" + FA(r.st.planned) + '</td><td>' + (r.st.actual > 0 ? fmtDuration(r.st.actual) : "—") + '</td><td>' + (r.st.usefulBoxes ? fmtDuration(r.st.useful) : "—") + '</td><td>' + (r.eff == null ? "—" : FA_PCT(r.eff)) + '</td><td>' + FA(r.st.tests) + '</td><td>' + (r.st.tests ? FA_PCT(r.st.correct / r.st.tests * 100) : "—") + '</td><td>' + FA(r.st.backlog) + '</td><td>' + (r.trend || t("anSubjNoTrend")) + '</td></tr>').join('') + '</table></div>';
  }
  card.innerHTML = html;
}
function anExamTrendTable(held) {
  // One accuracy definition (v1.11.16, audit §5 item 1.6): accuracy =
  // correct ÷ attempted, and coverage = attempted ÷ total, shown as a
  // separate labelled column — the old table showed correct ÷ total,
  // which contradicted the KPI (17.9% vs 63% for the same exam).
  let html = '<table><tr><th>' + t("anThExam") + '</th><th>' + t("anThDate") + '</th><th>' + t("anTaraz") + '</th><th>' + t("anExamAcc") + '</th><th>' + t("anThCoverage") + '</th><th>' + t("anCorrect") + ' / ' + t("anWrong") + ' / ' + t("anUnanswered") + '</th></tr>';
  held.forEach(e => {
    const r0 = e.result, att = (r0.correct || 0) + (r0.wrong || 0),
      tot = att + (r0.unanswered || 0);
    html += '<tr><td>' + esc(examDisplayName(e)) + '</td><td>' + esc(gregToJalali(e.date).text) + '</td><td>' +
      (r0.taraz != null ? FA(r0.taraz) : "—") + '</td><td>' + (att ? FA_PCT((r0.correct || 0) / att * 100) : "—") + '</td><td>' +
      (tot ? FA_PCT(att / tot * 100) : "—") + '</td><td>' +
      FA(r0.correct || 0) + ' / ' + FA(r0.wrong || 0) + ' / ' + FA(r0.unanswered || 0) + '</td></tr>';
  });
  return html + '</table><p class="muted">' + t("anAccDefNote") + '</p>';
}

/* ---------- Per-subject exam trend (audit §5 item 3.1) ---------- */
// One row per subject, one column per held exam with a per-subject
// result, plus an overall accuracy column. Exams without per-subject
// results simply have no column — the table only appears once at least
// one exam carries result.subjects.
function anExamSubjectTrendTable(held) {
  const withSubj = held.filter(e => e.result && e.result.subjects && Object.keys(e.result.subjects).length);
  if (!withSubj.length) return "";
  const subjects = [...new Set(withSubj.flatMap(e => Object.keys(e.result.subjects)))];
  const agg = {};
  subjects.forEach(s => { agg[s] = { c: 0, att: 0 }; });
  withSubj.forEach(e => {
    Object.keys(e.result.subjects).forEach(s => {
      const v = e.result.subjects[s] || {};
      agg[s].c += v.correct || 0;
      agg[s].att += (v.correct || 0) + (v.wrong || 0);
    });
  });
  const weakest = subjects.filter(s => agg[s].att >= 10)
    .sort((a, b) => (agg[a].c / agg[a].att) - (agg[b].c / agg[b].att))[0] || null;
  let html = '<h3>' + esc(t("anSubjTrendTitle")) + '</h3><table><tr><th>' + t("anThSubject") + '</th>' +
    withSubj.map(e => '<th>' + esc(examDisplayName(e)) + '</th>').join('') + '<th>' + t("exAccuracy") + '</th></tr>';
  subjects.forEach(s => {
    html += '<tr><td>' + esc(subjName(s)) + '</td>' + withSubj.map(e => {
      const v = e.result.subjects[s];
      if (!v) return '<td>—</td>';
      const att = (v.correct || 0) + (v.wrong || 0);
      // v1.11.58 (Phase 3c): coverage per subject — attempted ÷ the
      // subject's question count in that exam's budget. The budget
      // total is null for most exams (the leaf topics are all null),
      // so coverage shows only when the total is actually known.
      const bEntry = (e.budget || []).find(b => b.subject === s);
      const total = bEntry && typeof bEntry.questions === "number" ? bEntry.questions : null;
      let cell = att ? FA_PCT((v.correct || 0) / att * 100) : "—";
      if (total) cell += '<br><span class="muted">' + esc(t("anCrossStageCov")) + ' ' + FA_PCT(att / total * 100) + '</span>';
      return '<td>' + cell + '</td>';
    }).join('') + '<td>' + (agg[s].att ? FA_PCT(agg[s].c / agg[s].att * 100) : "—") + '</td></tr>';
  });
  html += '</table>';
  if (weakest) html += '<p class="muted">' + t("anSubjTrendWeakest") + ': <b>' + esc(subjName(weakest)) + '</b> · ' + FA_PCT(agg[weakest].c / agg[weakest].att * 100) + '</p>';
  return html;
}

/* ---------- Cross-stage per-subject trends (v1.11.58, Phase 3c) ---------- */
// One column per Maz stage, one row per subject: for each stage window
// (previous Maz exam date, this Maz exam date] — the first stage starts
// at programmeStart() — done-rate, useful time and pace, all from real
// recorded data. Attribution follows the 1.11.44 tick-date pattern
// (anTickDate): ticks count in the window they were ACTUALLY ticked
// (legacy undated ticks fall back to their scheduled day); the
// denominator is the boxes SCHEDULED in the window. A subject with no
// scheduled box in a stage shows «—», never 0% — a stage with no data
// is a not-enough-data state, not a zero. Only stages whose window
// overlaps [programmeStart(), programmeEnd()] appear, so future stages
// show up as the programme extends there.
function anCrossStageStages() {
  const maz = allExams().filter(e => e.group === "maz" && e.date)
    .sort((a, b) => a.date.localeCompare(b.date));
  const ps = programmeStart(), pe = programmeEnd();
  const stages = [];
  maz.forEach((ex, i) => {
    const from = i === 0 ? ps : addDays(maz[i - 1].date, 1);
    const to = ex.date;
    if (from <= pe && to >= ps) stages.push({ exam: ex, from, to });
  });
  return stages;
}
function anCrossStageTable() {
  const stages = anCrossStageStages();
  if (!stages.length) return emptyStateHtml({ title: t("anQNotEnough") });
  // Maz budget subjects (e.g. «گسسته و آمار») are real subjects even
  // though they are not rows of the SUBJECTS table.
  const mazSubjects = new Set();
  allExams().filter(e => e.group === "maz").forEach(e => (e.budget || []).forEach(s => mazSubjects.add(s.subject)));
  const boxes = allBoxes();
  const winOf = (sd) => stages.findIndex(st => sd >= st.from && sd <= st.to);
  const rows = {};
  boxes.forEach(b => {
    const sd = boxStudyDay(b) || b.date;
    if (!sd) return;
    const wi = winOf(sd);
    if (wi < 0) return;
    const s = b.subject;
    const ty = subjType(s);
    if (ty !== "specialized" && ty !== "general" && !mazSubjects.has(s)) return;
    rows[s] = rows[s] || { planned: stages.map(() => 0), ticked: stages.map(() => 0),
      useful: stages.map(() => null), real: stages.map(() => 0), tests: stages.map(() => 0) };
    rows[s].planned[wi]++;
  });
  // Ticks (dated; legacy fall back to the scheduled day, like
  // anTickDailySeries) attribute useful/real/tests to their window.
  boxes.forEach(b => {
    if (!isDone(b)) return;
    const sd = boxStudyDay(b) || b.date;
    if (!sd) return;
    const td = anTickDate(b) || sd;
    const wi = winOf(td);
    if (wi < 0) return;
    const s = b.subject;
    const r = rows[s];
    if (!r) return; // subject filtered out above (non-subject box)
    r.ticked[wi]++;
    const u = anUsefulMinutes(b);
    if (u != null) r.useful[wi] = (r.useful[wi] || 0) + u;
    r.real[wi] += anActualMinutes(b);
    r.tests[wi] += (testOf(b).completed || 0);
  });
  const subjects = Object.keys(rows).sort((a, b) => {
    const ta = rows[a].planned.reduce((x, y) => x + y, 0), tb = rows[b].planned.reduce((x, y) => x + y, 0);
    return tb - ta;
  });
  if (!subjects.length) return emptyStateHtml({ title: t("anQNotEnough") });
  let html = '<div class="an-table-wrap"><table><tr><th class="an-sticky-col">' + esc(t("anThSubject")) + '</th>' +
    stages.map(st => '<th>' + esc(examDisplayName(st.exam)) + '<br><span class="muted">' + esc(gregToJalali(st.exam.date).text) + '</span></th>').join('') + '</tr>';
  subjects.forEach(s => {
    const r = rows[s];
    let prevRate = null;
    html += '<tr><td class="an-sticky-col">' + esc(subjName(s)) + '</td>' + stages.map((st, i) => {
      const planned = r.planned[i], ticked = r.ticked[i];
      if (!planned) return '<td>—</td>';
      const rate = ticked / planned * 100;
      let delta = "";
      if (prevRate != null) {
        const d = Math.round(rate - prevRate);
        delta = ' <span class="muted">(' + (d >= 0 ? "+" : "−") + FA(Math.abs(d)) + ')</span>';
      }
      prevRate = rate;
      const useful = r.useful[i] == null ? esc(t("tmUsefulNotRecorded")) : fmtDuration(Math.round(r.useful[i]));
      const pace = (r.real[i] >= 60 && r.tests[i] > 0)
        ? t("spTestsPerHour", { n: FA(Math.round(r.tests[i] / (r.real[i] / 60))) }) : "—";
      return '<td><b>' + FA(ticked) + '/' + FA(planned) + ' · ' + FA_PCT(rate) + '</b>' + delta +
        '<br><span class="muted">' + esc(t("anCrossStageUseful")) + ' ' + useful + ' · ' + esc(t("anCrossStagePace")) + ' ' + pace + '</span></td>';
    }).join('') + '</tr>';
  });
  return html + '</table></div><p class="muted">' + esc(t("anCrossStageNote")) + '</p>';
}

/* ---------- Render: heatmap ---------- */
function anHeatLevel(doneCount) {
  if (!doneCount) return 0;
  if (doneCount <= 1) return 1;
  if (doneCount <= 3) return 2;
  if (doneCount <= 5) return 3;
  return 4;
}
function anHeatLevelActual(mins) {
  if (!mins) return 0;
  if (mins <= 30) return 1;
  if (mins <= 90) return 2;
  if (mins <= 180) return 3;
  return 4;
}
// v1.11.81 (Audit UI Batch 2, L22): numeric legend for the 4 heat
// intensity levels, in the CURRENT mode's thresholds — done mode:
// 1 / 2–3 / 4–5 / 6+ boxes; actual/useful modes: 1–30 / 31–90 /
// 91–180 / 181+ minutes (anHeatLevel / anHeatLevelActual above).
// Swatches reuse the .an-heat-cell lv classes (theme tokens).
function anHeatLegendHtml() {
  const unit = AN.heatMode === "done" ? t("boxesWord") : t("simMin");
  const steps = AN.heatMode === "done"
    ? [FA(1), FA(2) + "–" + FA(3), FA(4) + "–" + FA(5), FA(6) + "+"]
    : [FA(1) + "–" + FA(30), FA(31) + "–" + FA(90), FA(91) + "–" + FA(180), FA(181) + "+"];
  return '<span class="muted">' + esc(t("anHeatLegend")) + ':</span> ' + steps.map((s, i) =>
    '<span class="an-heat-leg"><i class="an-heat-cell an-heat-lv' + (i + 1) + '"></i>' + esc(s + " " + unit) + '</span>').join(" ");
}
function anRenderHeatmap(list) {
  const wrap = document.getElementById("anHeatmap");
  const dayEl = document.getElementById("anHeatDay");
  if (!wrap) return;
  // Year buttons.
  const yb = document.getElementById("anHeatYears");
  if (yb) {
    // v1.11.45 (U-01): heatmap years come from the programme months
    // too, and the heatmap year is LOCAL (AN.heatYear only) — clicking
    // one used to set AN.year and silently empty the whole tab.
    const _hy = [...new Set(anMonthKeys().map(k => +k.slice(0, 4)))];
    yb.innerHTML = _hy.map(y =>
      '<button class="btn' + (AN.heatYear === y ? ' btn-primary' : '') + '" data-hy="' + y + '">' + FA(y) + '</button>').join('');
    yb.querySelectorAll("button").forEach(b => b.addEventListener("click", () => {
      AN.heatYear = parseInt(b.dataset.hy, 10); AN.heatDay = null; anSavePrefs(); renderAnalytics();
    }));
  }
  const _hyYears = [...new Set(anMonthKeys().map(k => +k.slice(0, 4)))];
  if (_hyYears.length && !_hyYears.includes(AN.heatYear)) AN.heatYear = _hyYears[0];
  if (!_hyYears.includes(AN.heatYear)) {
    wrap.innerHTML = emptyStateHtml({ title: t("anHeatNoData") });
    if (dayEl) dayEl.innerHTML = "";
    const legEl0 = document.getElementById("anHeatLegend");
    if (legEl0) legEl0.innerHTML = "";
    return;
  }
  // Mode toggle: done boxes, actual minutes, or useful minutes that
  // day. Default is real minutes (2.10): the colour should mean time
  // studied, not boxes. v1.11.21 adds the useful mode.
  const modeEl = document.getElementById("anHeatModes");
  if (modeEl) {
    modeEl.innerHTML = [["done", t("anHeatModeDone")], ["actual", t("anHeatModeActual")], ["useful", t("anHeatModeUseful")]].map(([v, l]) =>
      '<button class="btn' + (AN.heatMode === v ? ' btn-primary' : '') + '" data-hm="' + v + '">' + esc(l) + '</button>').join('');
    modeEl.querySelectorAll("button").forEach(b => b.addEventListener("click", () => {
      AN.heatMode = b.dataset.hm; anSavePrefs(); renderAnalytics();
    }));
  }
  // (2.10) the note says what the colour means IN THE CURRENT MODE —
  // the static text only described the done-boxes mode.
  const noteEl = document.getElementById("anHeatNote");
  if (noteEl) noteEl.textContent = AN.heatMode === "actual" ? t("anHeatNoteActual") : AN.heatMode === "useful" ? t("anHeatNoteUseful") : t("anHeatNote");
  // v1.11.81 (Audit UI Batch 2, L22): the legend sits next to the
  // note and follows the mode (re-rendered with every renderAnalytics).
  const legEl = document.getElementById("anHeatLegend");
  if (legEl) legEl.innerHTML = anHeatLegendHtml();
  // 8 Saturday-start weeks, 2026-10-24 .. 2026-12-18. Cells are STUDY days.
  const byDate = {};
  // v1.11.78, scope (b): the actual/useful modes count only boxes
  // with evidence of work — an undone box's duration default must not
  // light up the heatmap. The done mode is tick-based, unchanged.
  if (AN.heatMode === "actual") {
    list.forEach(b => { if (!anHasEvidence(b)) return; const sd = boxStudyDay(b) || b.date; byDate[sd] = (byDate[sd] || 0) + anActualMinutes(b); });
  } else if (AN.heatMode === "useful") {
    list.forEach(b => { if (!anHasEvidence(b)) return; const sd = boxStudyDay(b) || b.date; byDate[sd] = (byDate[sd] || 0) + anUsefulMinutes(b); });
  } else {
    // v1.11.44 (audit bug 2): done mode counts ticks by TICK date.
    list.forEach(b => { if (isDone(b)) { const sd = anTickDate(b) || (boxStudyDay(b) || b.date); byDate[sd] = (byDate[sd] || 0) + 1; } });
  }
  const weeks = anWeekList();
  let html = '<div class="an-heat">';
  for (let row = 0; row < 7; row++) {
    html += '<div class="an-heat-row">';
    weeks.forEach(ws => {
      const d = addDays(ws, row);
      if (d > anRangeEnd() || d < anRangeStart()) { html += '<span class="an-heat-cell an-heat-out"></span>'; return; }
      const n = byDate[d] || 0;
      const j = anJalali(d);
      const lv = AN.heatMode === "done" ? anHeatLevel(n) : anHeatLevelActual(n);
      const tip = AN.heatMode === "actual"
        ? gregToJalali(d).text + ' · ' + t("anActualLabel") + ': ' + fmtDuration(Math.round(n))
        : AN.heatMode === "useful"
          ? gregToJalali(d).text + ' · ' + t("anUsefulLabel") + ': ' + fmtDuration(Math.round(n))
          : gregToJalali(d).text + ' · ' + t("anDone") + ': ' + FA(n);
      html += '<button class="an-heat-cell an-heat-lv' + lv + (AN.heatDay === d ? ' an-heat-sel' : '') + '" data-day="' + esc(d) + '" title="' +
        esc(tip) + '">' + FA(j ? j.day : "") + '</button>';
    });
    html += '</div>';
  }
  html += '</div>';
  wrap.innerHTML = html;
  wrap.querySelectorAll(".an-heat-cell[data-day]").forEach(c => c.addEventListener("click", () => {
    AN.heatDay = c.dataset.day; anSavePrefs(); renderAnalytics();
  }));
  // Day detail: the SAME filtered list the heatmap was built from —
  // the old code re-read allBoxes() with only the shared filters, so
  // the detail showed boxes the heatmap (range filter) said were 0.
  if (dayEl) {
    if (!AN.heatDay) { dayEl.innerHTML = ""; return; }
    const dayBoxes = list.filter(b => (boxStudyDay(b) || b.date) === AN.heatDay)
      .sort(compareBoxOrder);
    let h = '<h3>' + esc(t("anHeatDay", { d: gregToJalali(AN.heatDay).text })) + '</h3>';
    if (!dayBoxes.length) {
      h += emptyStateHtml({ title: t("anHeatEmpty") });
    } else {
      h += dayBoxes.map(b => {
        const tr = testOf(b);
        const u = anUsefulMinutes(b);
        // v1.11.78: the box detail shows the EFFECTIVE values — a box
        // with no stored time shows its duration as both real and
        // useful, never "—" or «ثبت نشده».
        // v1.11.81 (Audit UI Batch 2, M17): heat-day rows use fmtTimeFa
        // like everywhere else (Persian digits in fa mode).
        return '<div class="trow topic" style="display:flex;justify-content:space-between;gap:8px"><span>' + esc(fmtTimeFa(b.start)) + ' – ' + esc(fmtTimeFa(b.end)) + ' · ' + esc(b.title) + ' · ' + esc(subjName(b.subject)) + '</span><span>' +
          (isDone(b) ? '✓ ' : '') + (anBoxType(b) === "test" ? FA(tr.completed || 0) + '/' + FA(b.tests_total || 0) : anBoxTypeLabel(b)) + ' · ' + fmtDuration(Math.round(anActualMinutes(b))) + ' · ' + t("anUsefulLabel") + ' ' + fmtDuration(Math.round(u)) + '</span></div>';
      }).join('');
    }
    h += '<p><button class="btn" id="anHeatOpenDay">' + t("anOpenDay") + '</button></p>';
    dayEl.innerHTML = h;
    const ob = document.getElementById("anHeatOpenDay");
    if (ob) ob.addEventListener("click", () => navigate({ tab: "program", day: AN.heatDay }));
  }
}

/* ---------- Render: per-subject dashboards ---------- */
function anSubjectList() {
  return [...new Set(allBoxes().map(b => b.subject))].sort();
}
function anRenderSubject(list) {
  const chips = document.getElementById("anSubjChips");
  const body = document.getElementById("anSubjBody");
  if (!chips || !body) return;
  const subjects = anSubjectList();
  if (!subjects.includes(AN.subj)) AN.subj = subjects[0] || "حسابان";
  chips.innerHTML = subjects.map(s =>
    '<button class="btn' + (AN.subj === s ? ' btn-primary' : '') + '" data-subj="' + esc(s) + '"><span class="subj-dot ' + colorClass(s) + '"></span>' + esc(subjName(s)) + '</button>').join('');
  chips.querySelectorAll("button").forEach(b => b.addEventListener("click", () => {
    AN.subj = b.dataset.subj; anSavePrefs(); renderAnalytics();
  }));
  const subj = AN.subj;
  // v1.11.45 (E-12): the month table must NOT come from the
  // range-filtered list (the default 4-week range slices Azar to 5
  // days and labels it a full month). Build from allBoxes() with the
  // shared non-range filters instead — the month compare is
  // range-independent by construction.
  const boxes = anApplySharedFilters(allBoxes()).filter(b => b.subject === subj);
  const agg = anAgg(boxes);
  // This month (month of TODAY) vs previous month.
  const curKey = anMonthKey(TODAY);
  const _mk = anMonthKeys();
  const _ci = _mk.indexOf(curKey);
  const prevKey = _ci > 0 ? _mk[_ci - 1] : null; // v1.11.44 (audit bug 3)
  const curAgg = curKey ? anAgg(boxes.filter(b => anMonthKey(boxStudyDay(b) || b.date) === curKey)) : null;
  const prevAgg = prevKey ? anAgg(boxes.filter(b => anMonthKey(boxStudyDay(b) || b.date) === prevKey)) : null;
  // Chapter progress from the test book (mapped subjects only).
  const bookId = bookOfSubject(subj);
  const book = bookId ? (TESTBOOK.books || []).find(b => b.id === bookId) : null;
  let chHtml = "";
  if (book) {
    const rows = [];
    (book.chapters || []).forEach(ch => {
      let solved = 0, total = 0;
      (ch.topics || []).forEach(tp => { const s = topicStats(tp); solved += s.solved; total += s.total; });
      rows.push({ label: chapterTitle(ch), pct: total ? solved / total * 100 : 0, cls: colorClass(subj),
        text: FA(solved) + "/" + FA(total) + (total ? " · " + FA_PCT(solved / total * 100) : "") });
    });
    chHtml = '<h3>' + esc(t("anSubjChapters")) + ' — ' + esc(bookName(book)) + '</h3>' + anHBar(rows);
  } else {
    chHtml = '<p class="muted">' + t("anSubjNoBook") + '</p>';
  }
  // Lagging topics: book topics with the most remaining tests (mapped subjects),
  // otherwise box topics with the most undone boxes.
  let lagHtml = "";
  if (book) {
    const lag = [];
    (book.chapters || []).forEach(ch => (ch.topics || []).forEach(tp => {
      const s = topicStats(tp);
      if (s.total > 0 && s.remaining > 0) lag.push({ label: chapterTitle(ch) + " — " + topicTitle(tp), rem: s.remaining, acc: s.acc });
    }));
    lag.sort((a, b) => b.rem - a.rem);
    lagHtml = lag.length
      ? lag.slice(0, 5).map(l => '<div class="trow topic" style="display:flex;justify-content:space-between;gap:8px"><span>' + esc(l.label) + '</span><span>' + FA(l.rem) + ' ' + t("anRemaining") + ' · ' + (l.acc == null ? "—" : FA_PCT(l.acc)) + '</span></div>').join('')
      : emptyStateHtml({ title: t("anNoData") });
  } else {
    const byTopic = {};
    boxes.filter(b => !isDone(b)).forEach(b => { byTopic[b.topic || b.title] = (byTopic[b.topic || b.title] || 0) + 1; });
    const top = Object.keys(byTopic).sort((a, b) => byTopic[b] - byTopic[a]).slice(0, 5);
    lagHtml = top.length
      ? top.map(tp => '<div class="trow topic" style="display:flex;justify-content:space-between"><span>' + esc(tp) + '</span><span>' + FA(byTopic[tp]) + ' ' + t("anKpiPlanned") + '</span></div>').join('')
      : emptyStateHtml({ title: t("anNoData") });
  }
  // Weak chapters by accuracy (audit §5 item 2.5): the chapters that
  // need re-reading, not just finishing — with the nearest exam's
  // budget topics they feed.
  let weakChHtml = "";
  if (book) {
    const weak = weakChapters(book, 3);
    const near = nearestExam();
    weakChHtml = weak.length
      ? weak.map(w => {
          const feeds = chapterBudgetTopics(w.chapter, near);
          const feedTxt = feeds.length
            ? ' · ' + esc(feeds.slice(0, 2).join("، ")) + (feeds.length > 2 ? ' +' + FA(feeds.length - 2) : '')
            : '';
          return '<div class="trow topic weak-row"><span>' + esc(chapterTitle(w.chapter)) + '</span><span>' +
            FA_PCT(w.acc * 100) + ' · ' + FA(w.correct) + '/' + FA(w.solved) + ' ' + t("testsWord") +
            feedTxt + '</span></div>';
        }).join('')
      : '<p class="muted">' + t("anWeakNone") + '</p>';
  } else {
    weakChHtml = '<p class="muted">' + t("anSubjNoBook") + '</p>';
  }
  // Accuracy trend per chapter (audit §5 item 3.2): first vs last dated
  // accuracy, only for chapters with at least two dated points. Old
  // totals have no dates, so a chapter with no dated entries has no
  // trend yet — the empty state says so instead of inventing one.
  let trendHtml = "";
  if (book) {
    const rows = [];
    (book.chapters || []).forEach(ch => {
      const tr = chapterTrendLabel(ch);
      if (tr) rows.push({ chapter: ch, tr });
    });
    trendHtml = rows.length
      ? rows.map(r => '<div class="trow topic"><span>' + esc(chapterTitle(r.chapter)) + '</span><span>' +
          esc(t("tlFirst")) + ' ' + FA_PCT(r.tr.first * 100) + ' · ' + esc(t("tlLast")) + ' ' + FA_PCT(r.tr.last * 100) +
          ' · ' + esc(t(r.tr.dir === "improving" ? "tlImproving" : r.tr.dir === "declining" ? "tlDeclining" : "tlStable")) + '</span></div>').join('')
      : '<p class="muted">' + t("tlEmpty") + '</p>';
  } else {
    trendHtml = '<p class="muted">' + t("anSubjNoBook") + '</p>';
  }
  const cmpRow = (label, cur, prev, fmt) =>
    '<tr><td>' + esc(label) + '</td><td>' + fmt(cur) + '</td><td>' + fmt(prev) + '</td></tr>';
  body.innerHTML =
    '<div class="stat-grid">' +
    statCard(t("anSubjBoxes"), FA(agg.done) + "/" + FA(agg.planned), agg.real == null ? "—" : FA_PCT(agg.real)) +
    statCard(t("anSubjTests"), FA(agg.testsDone), FA(agg.correct) + " " + t("anCorrect")) +
    statCard(t("anSubjAcc"), agg.acc == null ? "—" : FA_PCT(agg.acc), FA(agg.wrong) + " " + t("anWrong")) +
    statCard(t("anKpiHours"), fmtDuration(agg.minutes), t("anKpiHoursNote")) +
    statCard(t("anKpiActual"), agg.actualMinutes > 0 ? fmtDuration(agg.actualMinutes) : "—", t("anKpiActualNote")) +
    // v1.11.21: useful + efficiency for this subject — same honesty
    // rules as the main KPIs (unrecorded = «ثبت نشده», no fake %).
    statCard(t("anKpiUseful"), agg.usefulBoxes ? fmtDuration(agg.usefulMinutes) : t("tmUsefulNotRecorded"), t("anKpiUsefulNote")) +
    statCard(t("anKpiEfficiency"), anEffGated(agg) == null ? "—" : FA_PCT(anEffGated(agg)), t("anKpiEfficiencyNote")) +
    statCard(t("anSubjTypes"), FA(agg.typeCounts.class), t("anTypeTest") + ": " + FA(agg.typeCounts.test) + " · " + t("anTypeDesc") + ": " + FA(agg.typeCounts.desc)) +
    '</div>' +
    '<div class="card an-card"><h3>' + esc(t("anSubjCompare")) + '</h3>' +
    (curAgg && prevAgg
      ? '<table><tr><th>' + t("anCmpMetric") + '</th><th>' + t("anCurMonth") + ' (' + anMonthLabel(curKey) + ')</th><th>' + t("anPrevMonth") + ' (' + anMonthLabel(prevKey) + ')</th></tr>' +
        cmpRow(t("anKpiPlanned"), curAgg.planned, prevAgg.planned, v => FA(v)) +
        cmpRow(t("anKpiDone"), curAgg.done, prevAgg.done, v => FA(v)) +
        cmpRow(t("anKpiReal"), curAgg.real, prevAgg.real, v => v == null ? "—" : FA_PCT(v)) +
        cmpRow(t("anKpiTests"), curAgg.testsDone, prevAgg.testsDone, v => FA(v)) +
        cmpRow(t("anSubjAcc"), curAgg.acc, prevAgg.acc, v => v == null ? "—" : FA_PCT(v)) +
        cmpRow(t("anKpiActual"), curAgg.actualMinutes, prevAgg.actualMinutes, v => fmtDuration(v)) +
        // v1.11.21: useful + efficiency, same months — a month with no
        // recorded useful shows "—", never a 0 presented as studied.
        '<tr><td>' + esc(t("anKpiUseful")) + '</td><td>' + (curAgg.usefulBoxes ? fmtDuration(curAgg.usefulMinutes) : "—") + '</td><td>' + (prevAgg.usefulBoxes ? fmtDuration(prevAgg.usefulMinutes) : "—") + '</td></tr>' +
        cmpRow(t("anKpiEfficiency"), anEffGated(curAgg), anEffGated(prevAgg), v => v == null ? "—" : FA_PCT(v)) +
        cmpRow(t("anTypeTest"), curAgg.typeCounts.test, prevAgg.typeCounts.test, v => FA(v)) +
        cmpRow(t("anTypeDesc"), curAgg.typeCounts.desc, prevAgg.typeCounts.desc, v => FA(v)) +
        cmpRow(t("anTypeClass"), curAgg.typeCounts.class, prevAgg.typeCounts.class, v => FA(v)) +
        '</table>'
      : '<p class="muted">' + t("anNotEnough") + '</p>') +
    '</div>' +
    '<div class="card an-card">' + chHtml + '</div>' +
    '<div class="card an-card"><h3>' + esc(t("anWeakChapters")) + '</h3>' + weakChHtml + '</div>' +
    '<div class="card an-card"><h3>' + esc(t("tlTrendTitle")) + '</h3>' + trendHtml + '</div>' +
    '<div class="card an-card"><h3>' + esc(t("anSubjLagging")) + '</h3>' + lagHtml + '</div>';
}

/* ---------- Render: period comparison ---------- */
function anRenderCompare() {
  const card = document.getElementById("anCmpCard");
  if (!card) return;
  // v1.11.44 (audit bug 3): the compare months come from the
  // state-driven programme range, not a hardcoded aban/azar pair.
  const cmpOpts = anMonthKeys().map(k => [k, anMonthLabel(k)]).concat([["custom", t("anRangeCustom")]]);
  const optB = cmpOpts.map(o =>
    '<option value="' + esc(o[0]) + '"' + (AN.cmpB === o[0] ? " selected" : "") + '>' + esc(o[1]) + '</option>').join('');
  const optA = cmpOpts.map(o =>
    '<option value="' + esc(o[0]) + '"' + (AN.cmpA === o[0] ? " selected" : "") + '>' + esc(o[1]) + '</option>').join('');
  card.innerHTML =
    '<div class="form-row">' +
    '<label><span>' + t("anCmpA") + '</span><select id="anCmpASel">' + optA + '</select></label>' +
    '<label><span>' + t("anFrom") + '</span><input type="text" class="jalali-input" inputmode="numeric" dir="ltr" placeholder="' + esc(t("jalaliPh")) + '" id="anCmpAFrom" value="' + esc(jalaliInputText(AN.cmpAFrom || "")) + '"' + (AN.cmpA === "custom" ? "" : " disabled") + '></label>' +
    '<label><span>' + t("anTo") + '</span><input type="text" class="jalali-input" inputmode="numeric" dir="ltr" placeholder="' + esc(t("jalaliPh")) + '" id="anCmpATo" value="' + esc(jalaliInputText(AN.cmpATo || "")) + '"' + (AN.cmpA === "custom" ? "" : " disabled") + '></label>' +
    '</div>' +
    '<div class="form-row">' +
    '<label><span>' + t("anCmpB") + '</span><select id="anCmpBSel">' + optB + '</select></label>' +
    '<label><span>' + t("anFrom") + '</span><input type="text" class="jalali-input" inputmode="numeric" dir="ltr" placeholder="' + esc(t("jalaliPh")) + '" id="anCmpBFrom" value="' + esc(jalaliInputText(AN.cmpBFrom || "")) + '"' + (AN.cmpB === "custom" ? "" : " disabled") + '></label>' +
    '<label><span>' + t("anTo") + '</span><input type="text" class="jalali-input" inputmode="numeric" dir="ltr" placeholder="' + esc(t("jalaliPh")) + '" id="anCmpBTo" value="' + esc(jalaliInputText(AN.cmpBTo || "")) + '"' + (AN.cmpB === "custom" ? "" : " disabled") + '></label>' +
    '</div>' +
    '<p class="muted">' + t("anCmpNote") + '</p><div id="anCmpBody"></div>';
  const body = document.getElementById("anCmpBody");
  const bA = anPeriodBounds(AN.cmpA, "cmpAFrom", "cmpATo");
  const bB = anPeriodBounds(AN.cmpB, "cmpBFrom", "cmpBTo");
  if (!bA || !bB) { body.innerHTML = '<p class="muted">' + t("anNotEnough") + '</p>'; }
  else {
    const a = anPeriodAgg(bA.from, bA.to), b = anPeriodAgg(bB.from, bB.to);
    const rowN = (label, va, vb) => '<tr><td>' + esc(label) + '</td><td>' + FA(va) + '</td><td>' + FA(vb) + '</td><td>' + (vb - va >= 0 ? "+" : "") + FA(vb - va) + '</td></tr>';
    const rowP = (label, va, vb) => {
      const d = (va == null || vb == null) ? null : vb - va;
      return '<tr><td>' + esc(label) + '</td><td>' + (va == null ? "—" : FA_PCT(va)) + '</td><td>' + (vb == null ? "—" : FA_PCT(vb)) + '</td><td>' + (d == null ? "—" : (d >= 0 ? "+" : "") + FA_PCT(d)) + '</td></tr>';
    };
    const rowD = (label, va, vb) => '<tr><td>' + esc(label) + '</td><td>' + fmtDuration(va) + '</td><td>' + fmtDuration(vb) + '</td><td>' + (vb - va >= 0 ? "+" : "−") + fmtDuration(Math.abs(vb - va)) + '</td></tr>';
    // v1.11.21: a period with no recorded useful shows "—" for that
    // period (and no delta), never a 0 presented as studied.
    const rowU = (label, va, vb, ha, hb) => '<tr><td>' + esc(label) + '</td><td>' + (ha ? fmtDuration(va) : "—") + '</td><td>' + (hb ? fmtDuration(vb) : "—") + '</td><td>' + ((ha && hb) ? (vb - va >= 0 ? "+" : "−") + fmtDuration(Math.abs(vb - va)) : "—") + '</td></tr>';
    body.innerHTML = '<table><tr><th>' + t("anCmpMetric") + '</th><th>' + esc(gregToJalali(bA.from).text + " — " + gregToJalali(bA.to).text) + '</th><th>' + esc(gregToJalali(bB.from).text + " — " + gregToJalali(bB.to).text) + '</th><th>' + t("anCmpDelta") + '</th></tr>' +
      rowN(t("anKpiPlanned"), a.planned, b.planned) +
      rowN(t("anKpiDone"), a.done, b.done) +
      rowN(t("anPartial"), a.partial, b.partial) +
      rowN(t("anStatusUndone"), a.undone, b.undone) +
      rowP(t("anKpiReal"), a.real, b.real) +
      rowD(t("anKpiHours"), a.minutes, b.minutes) +
      rowN(t("anKpiTests"), a.testsDone, b.testsDone) +
      rowN(t("anCorrect"), a.correct, b.correct) +
      rowP(t("anSubjAcc"), a.acc, b.acc) +
      rowN(t("anTypeTest"), a.typeCounts.test, b.typeCounts.test) +
      rowN(t("anTypeDesc"), a.typeCounts.desc, b.typeCounts.desc) +
      rowN(t("anTypeClass"), a.typeCounts.class, b.typeCounts.class) +
      rowD(t("anKpiActual"), a.actualMinutes, b.actualMinutes) +
      // v1.11.21: useful + efficiency across the two periods.
      rowU(t("anKpiUseful"), a.usefulMinutes, b.usefulMinutes, a.usefulBoxes, b.usefulBoxes) +
      rowP(t("anKpiEfficiency"), anEffGated(a), anEffGated(b)) +
      '</table>';
  }
  document.getElementById("anCmpASel").addEventListener("change", e => { AN.cmpA = e.target.value; anSavePrefs(); renderAnalytics(); });
  document.getElementById("anCmpBSel").addEventListener("change", e => { AN.cmpB = e.target.value; anSavePrefs(); renderAnalytics(); });
  // v1.11.41 (UI-audit batch 1): the comparison range inputs are
  // Jalali text now — parse back to the stored Gregorian ISO; an
  // unparseable value keeps the old bound and toasts, never clears it.
  [["anCmpAFrom", "cmpAFrom"], ["anCmpATo", "cmpATo"], ["anCmpBFrom", "cmpBFrom"], ["anCmpBTo", "cmpBTo"]].forEach(([id, key]) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("change", e => {
      const raw = e.target.value.trim();
      if (!raw) { AN[key] = ""; anSavePrefs(); renderAnalytics(); return; }
      const iso = parseJalaliInput(raw);
      if (!iso) { showToast(t("jalaliInvalid"), { kind: "err" }); renderAnalytics(); return; }
      AN[key] = iso; anSavePrefs(); renderAnalytics();
    });
  });
}

/* ---------- Render: smart report (real data only) ---------- */
// Insights are computed from the FILTERED list (range/subject/type/...),
// not the whole programme — except the book-review and nearest-exam
// rows, which are inherently whole-programme (book stats / exam budget).
// v1.11.54 (MQ-1): the insight computation, split out of
// anRenderInsights — pure w.r.t. the DOM: takes the filtered box
// list and returns the [{title, text}] array; the render function
// only writes it into #anInsights.
function anComputeInsights(list) {
  const boxes = list;
  // "Fully-done day" inside the filtered list: all FILTERED boxes of
  // that day done (the global isDayDone() would count unfiltered boxes).
  const dayDoneInList = d => {
    const dayBoxes = boxes.filter(b => (boxStudyDay(b) || b.date) === d);
    return dayBoxes.length > 0 && dayBoxes.every(isDone);
  };
  const doneCount = boxes.filter(isDone).length;
  const testsDone = boxes.reduce((s, b) => s + (testOf(b).completed || 0), 0);
  // No data yet: the caller (anRenderInsights) renders the same
  // anSmartEmpty card for an empty array. (v1.11.54 fix: the split
  // left this branch writing wrap.innerHTML and returning undefined —
  // wrap lives in the render, so an empty filtered list threw a
  // ReferenceError and broke the whole Analytics tab.)
  if (!doneCount && !testsDone) return [];
  const insights = [];
  const today = TODAY; // study day (03:30 boundary): "past" ends at 03:30
  // Trend: first half vs second half of the ELAPSED programme (done%).
  // The second half is capped at TODAY — counting future boxes would
  // make the trend look like a collapse (same fix as anElapsedMidIso).
  const all = boxes;
  const mid = anElapsedMidIso();
  // v1.11.44 (audit bug 2): the trend insight compares halves by TICK
  // date; the ≥5-planned gates still use scheduled-day halves.
  const first = mid ? anAgg(all.filter(b => (boxStudyDay(b) || b.date) < mid)) : anAgg([]);
  const second = mid ? anAgg(all.filter(b => { const sd = boxStudyDay(b) || b.date; return sd >= mid && sd <= TODAY; })) : anAgg([]);
  const firstRate = mid ? anTickReal(all, anRangeStart(), addDays(mid, -1)) : null;
  const secondRate = mid ? anTickReal(all, mid, TODAY) : null;
  if (first.planned >= 5 && second.planned >= 5 && firstRate != null && secondRate != null) {
    const d = secondRate - firstRate;
    insights.push({ title: t("anInsightTrend"),
      text: FA_PCT(firstRate) + " → " + FA_PCT(secondRate) + " (" + (d >= 0 ? "+" : "") + FA_PCT(d) + ")" });
  }
  // v1.11.21: efficiency trend (first half vs second half) — only
  // when BOTH halves have recorded useful time; and the real-vs-useful
  // gap, when useful is recorded but below real. More real time does
  // not necessarily mean more useful time.
  if (first.efficiency != null && second.efficiency != null) {
    const d = second.efficiency - first.efficiency;
    insights.push({ title: t("anInsightUseful"),
      text: FA_PCT(first.efficiency) + " → " + FA_PCT(second.efficiency) + " (" + (d >= 0 ? "+" : "") + FA_PCT(d) + ")" });
  }
  const allAgg = anAgg(all);
  if (allAgg.efficiency != null && allAgg.efficiency < 100) {
    insights.push({ title: t("anInsightUsefulGap"),
      text: t("anActualLabel") + ": " + fmtDuration(allAgg.actualMinutes) + " · " + t("anUsefulLabel") + ": " + fmtDuration(allAgg.usefulMinutes) + " · " + FA_PCT(allAgg.efficiency) });
  }
  // Class share: how much of the programme is live classes (3-way type).
  const nClassAll = boxes.filter(b => anBoxType(b) === "class").length;
  if (nClassAll) {
    const classDone = boxes.filter(b => anBoxType(b) === "class" && isDone(b)).length;
    insights.push({ title: t("anInsightClass"),
      text: FA(nClassAll) + " / " + FA(boxes.length) + " · " + t("anDone") + ": " + FA(classDone) });
  }
  // Best weekday (min 3 days with boxes).
  const byWd = {};
  anDailySeries(boxes).forEach(d => {
    const wd = weekdayFa(d.date);
    const s = byWd[wd] = byWd[wd] || { planned: 0, done: 0, days: 0 };
    s.planned += d.planned; s.done += d.done; s.days++;
  });
  const wdBest = Object.keys(byWd).filter(w => byWd[w].days >= 3 && byWd[w].planned > 0)
    .sort((a, b) => (byWd[b].done / byWd[b].planned) - (byWd[a].done / byWd[a].planned))[0];
  if (wdBest) insights.push({ title: t("anInsightWeekday"),
    text: wdBest + " · " + FA_PCT(byWd[wdBest].done / byWd[wdBest].planned * 100) });
  // Weakest subject by accuracy (min 20 completed tests).
  const bySubj = {};
  boxes.forEach(b => {
    const s = bySubj[b.subject] = bySubj[b.subject] || { tests: 0, correct: 0 };
    const tr = testOf(b); s.tests += tr.completed || 0; s.correct += tr.correct || 0;
  });
  const weak = Object.keys(bySubj).filter(s => bySubj[s].tests >= 20)
    .sort((a, b) => (bySubj[a].correct / bySubj[a].tests) - (bySubj[b].correct / bySubj[b].tests))[0];
  if (weak) insights.push({ title: t("anInsightWeak"),
    text: subjName(weak) + " · " + FA_PCT(bySubj[weak].correct / bySubj[weak].tests * 100) + " (" + FA(bySubj[weak].tests) + " " + t("anKpiTests") + ")" });
  // v1.11.22: most study time subject THIS WEEK (by recorded actual
  // minutes; needs ≥60 recorded real minutes in the week).
  // v1.11.78: "recorded" means evidence — the week sum and the
  // per-subject sums count only boxes with evidence of work, so an
  // undone box's duration default cannot top the ranking.
  const ws = anWeekStart(TODAY);
  const weekList = boxes.filter(b => { const sd = boxStudyDay(b) || b.date; return sd >= ws && sd <= addDays(ws, 6); });
  const weekActual = weekList.filter(anHasEvidence).reduce((s, b) => s + anActualMinutes(b), 0);
  if (weekActual >= 60) {
    const byS = {};
    weekList.filter(anHasEvidence).forEach(b => { byS[b.subject] = (byS[b.subject] || 0) + anActualMinutes(b); });
    const top = Object.keys(byS).sort((a, b) => byS[b] - byS[a])[0];
    if (top && byS[top] > 0) insights.push({ title: t("anInsMostTime"),
      text: subjName(top) + " · " + fmtDuration(byS[top]) });
  }
  // v1.11.22: real time rose but useful stayed flat (first vs second
  // half of the programme; both halves need recorded useful time).
  if (first.efficiency != null && second.efficiency != null && first.actualMinutes > 0 && second.actualMinutes > 0) {
    const realDelta = (second.actualMinutes - first.actualMinutes) / first.actualMinutes;
    const effDelta = second.efficiency - first.efficiency;
    if (realDelta >= 0.10 && Math.abs(effDelta) < 5) insights.push({ title: t("anInsRealFlat"),
      text: t("anActualLabel") + ": " + fmtDuration(first.actualMinutes) + " → " + fmtDuration(second.actualMinutes) + " · " + t("anKpiEfficiency") + ": " + FA_PCT(first.efficiency) + " → " + FA_PCT(second.efficiency) });
  }
  // v1.11.22: the past study day that created the most backlog (most
  // boxes still undone from that day — current state, grouped by day).
  const byDay = {};
  boxes.filter(b => !isDone(b) && (boxStudyDay(b) || b.date) < TODAY).forEach(b => {
    const sd = boxStudyDay(b) || b.date; byDay[sd] = (byDay[sd] || 0) + 1;
  });
  const worstDay = Object.keys(byDay).sort((a, b) => byDay[b] - byDay[a])[0];
  if (worstDay) insights.push({ title: t("anInsBacklogDay"),
    text: gregToJalali(worstDay).text + " · " + FA(byDay[worstDay]) + " " + t("boxesWord") });
  // Longest streak of fully-done days (inside the filtered list).
  const dates = [...new Set(boxes.map(b => boxStudyDay(b) || b.date))].sort();
  let best = 0, cur = 0, prev = null;
  dates.forEach(d => {
    if (dayDoneInList(d) && (!prev || addDays(prev, 1) === d)) cur++;
    else if (dayDoneInList(d)) cur = 1;
    else cur = 0;
    best = Math.max(best, cur); prev = d;
  });
  if (best > 0) insights.push({ title: t("anInsightStreak"), text: FA(best) + " " + t("anKpiDays") });
  // Days with no activity in the past (within range, before today).
  // v1.11.26 (QA BUG-034): a day counts as active when it has recorded
  // real minutes too — a timer-only day (no tick, no tests) is a study
  // day, not an idle one.
  // v1.11.78: STORED minutes — with the effective rule every day with
  // boxes would look active (a box's duration counts as actual), so
  // idle days must read recorded time, not the funnel.
  const pastDays = [];
  let d = anRangeStart();
  while (d < today && d <= anRangeEnd()) { pastDays.push(d); d = addDays(d, 1); }
  const idle = pastDays.filter(dt => !boxes.some(b => (boxStudyDay(b) || b.date) === dt && (isDone(b) || (testOf(b).completed || 0) > 0 || anStoredActualMinutes(b) > 0)));
  if (pastDays.length) insights.push({ title: t("anInsightIdle"),
    text: FA(idle.length) + " / " + FA(pastDays.length) });
  // Topics needing review: book topics with the most remaining tests.
  const lag = [];
  (TESTBOOK.books || []).forEach(book => (book.chapters || []).forEach(ch => (ch.topics || []).forEach(tp => {
    const s = topicStats(tp);
    if (s.total > 0 && s.remaining > 0) lag.push({ label: bookName(book) + " — " + chapterTitle(ch) + " — " + topicTitle(tp), rem: s.remaining });
  })));
  lag.sort((a, b) => b.rem - a.rem);
  if (lag.length) insights.push({ title: t("anInsightReview"),
    text: lag.slice(0, 3).map(l => l.label + " (" + FA(l.rem) + ")").join(" · ") });
  // Nearest upcoming exam readiness.
  const u = upcomingExams(36500);
  if (u.length) {
    const r0 = examReadiness(u[0]);
    // v1.11.42 (item 12): pct is null while no question count is
    // entered — show «—», never a fabricated 0% (FA_PCT(null) is NaN).
    if (r0) insights.push({ title: t("anInsightExam"),
      text: examDisplayName(u[0]) + " · " + (r0.pct == null ? "—" : FA_PCT(r0.pct)) + " (" + FA(r0.done) + "/" + FA(r0.total) + ")" });
  }
  // Study discipline: fully-done days / past days with boxes (filtered).
  const pastWithBoxes = pastDays.filter(dt => boxes.some(b => (boxStudyDay(b) || b.date) === dt));
  const fullDays = pastWithBoxes.filter(dt => dayDoneInList(dt)).length;
  if (pastWithBoxes.length) insights.push({ title: t("anInsightDisc"),
    text: FA(fullDays) + "/" + FA(pastWithBoxes.length) + " · " + FA_PCT(pastWithBoxes.length ? fullDays / pastWithBoxes.length * 100 : 0) });
  // v1.11.35 (P2-11): which error type repeats in which subject — from
  // the error notebook (opt-in subjects only; the counts never invent
  // entries — a subject that never opted in contributes nothing).
  const errCounts = {};
  (state.errorLog || []).forEach(e => {
    if (!errNbEnabled(e.subject)) return;
    const k = e.subject + "|" + (e.type || "concept");
    errCounts[k] = (errCounts[k] || 0) + 1;
  });
  const errTop = Object.keys(errCounts).map(k => {
    const parts = k.split("|");
    return { subject: parts[0], type: parts[1], n: errCounts[k] };
  }).sort((a, b) => b.n - a.n).slice(0, 3);
  if (errTop.length) insights.push({ title: t("anInsightErrNb"),
    text: errTop.map(x => subjName(x.subject) + " — " + t(ERR_TYPE_KEY[x.type] || "errTypeConcept") + " ×" + FA(x.n)).join(" · ") });
  // v1.11.35 (P2-13): the latest Gemini analysis feeds the insights —
  // a pointer to the saved analysis (date + opening words), never a
  // generated summary.
  const gmLatest = (state.geminiHistory || [])[0] || null;
  if (gmLatest && gmLatest.text) {
    const snippet = String(gmLatest.text).replace(/\s+/g, " ").slice(0, 120);
    insights.push({ title: t("anInsightGemini"),
      text: gregToJalali(gmLatest.d || TODAY).text + " — " + snippet });
  }
  return insights;
}
function anRenderInsights(list) {
  const wrap = document.getElementById("anInsights");
  if (!wrap) return;
  const boxes = list;
  const insights = anComputeInsights(list);
  wrap.innerHTML = insights.length
    ? '<div class="an-insights">' + insights.map(i =>
      // v1.11.23 (QA BUG-027): esc() the TEXT too, not just the title —
      // a subject name from an ICS title reached innerHTML raw here
      // (stored XSS). The two texts that used to esc() inline (review
      // labels, exam name) no longer do — one escape at this sink.
      '<div class="card an-insight"><b>' + esc(i.title) + '</b><p>' + esc(i.text) + '</p></div>').join('') + '</div>'
    : '<div class="card an-card">' + emptyStateHtml({ title: t("anSmartEmpty") }) + '</div>';
}

/* ---------- Weekly report (audit §5 item 2.7) ---------- */
// One page, a composition of existing data only: this week's real vs
// planned hours, accuracy + weakest chapter (2.5), lagging subjects
// (2.4), next-exam readiness + forecast (2.3), idle days, next week's
// load. No new capture, no new maths — every number is already computed
// somewhere else in the app. The range label uses jalaliParts (full
// Jalali arithmetic), not the Aban/Azar-only gregToJalali.
function anJalaliText(iso) {
  // v1.11.38 (P3-12): delegates to gregToJalali (the one label
  // formatter over jalaliParts) — the old inline formatting is gone.
  return gregToJalali(iso).text;
}
function anRenderWeeklyReport() {
  const wrap = document.getElementById("anWeeklyReport");
  if (!wrap) return;
  const ws = anWeekStart(TODAY), we = addDays(ws, 6);
  // v1.11.44 (audit bug 1): the weekly report walks the FILTERED list.
  const weekBoxes = anFilteredBoxes().filter(b => {
    const sd = boxStudyDay(b) || b.date;
    return sd >= ws && sd <= we;
  });
  const agg = anAgg(weekBoxes);
  const testsDone = weekBoxes.reduce((s, b) => s + (testOf(b).completed || 0), 0);
  if (!weekBoxes.length && !testsDone) {
    wrap.innerHTML = '<div class="card an-card"><p class="muted">' + t("wrEmpty") + '</p></div>';
    return;
  }
  // Weakest chapter across all books (2.5 logic, worst score wins).
  let weak = null;
  (TESTBOOK.books || []).forEach(book => {
    const w = weakChapters(book, 1)[0];
    if (w && (!weak || w.score > weak.score)) weak = { ch: w };
  });
  const lag = laggingSubjects().rows.slice(0, 3);
  // Idle days: past days of this week with no done box, no tests and
  // no recorded real minutes (v1.11.26, QA BUG-034 — same fix as the
  // insights idle filter above: a timer-only day is active).
  // v1.11.78: STORED minutes (see the insights idle filter).
  const pastDays = [];
  let d = ws;
  while (d <= we && d < TODAY) { pastDays.push(d); d = addDays(d, 1); }
  const idle = pastDays.filter(dt => !weekBoxes.some(b => (boxStudyDay(b) || b.date) === dt && (isDone(b) || (testOf(b).completed || 0) > 0 || anStoredActualMinutes(b) > 0)));
  // Next week's load.
  const nws = addDays(ws, 7), nwe = addDays(ws, 13);
  const nextWeek = anFilteredBoxes().filter(b => {
    const sd = boxStudyDay(b) || b.date;
    return sd >= nws && sd <= nwe;
  });
  const nextMinutes = nextWeek.reduce((s, b) => s + anBoxMinutes(b), 0);
  const near = nearestExam();
  const row = (label, val) => '<div class="day-sum-row"><span>' + label + '</span><b>' + val + '</b></div>';
  let html = '<div class="card an-card"><h3>' + esc(t("wrTitle")) + ' · ' + esc(anJalaliText(ws) + " — " + anJalaliText(we)) + '</h3><div class="day-sum-rows">' +
    row(t("wrPlanned"), fmtDuration(agg.minutes)) +
    row(t("wrActual"), agg.actualMinutes > 0 ? fmtDuration(agg.actualMinutes) : "—") +
    // v1.11.21: useful + efficiency next to real; unrecorded useful
    // is «ثبت نشده», and the note states the real-vs-useful truth
    // whenever a gap exists (more real time ≠ more useful time).
    row(t("wrUseful"), agg.usefulBoxes ? fmtDuration(agg.usefulMinutes) : t("tmUsefulNotRecorded")) +
    row(t("wrEfficiency"), anEffGated(agg) == null ? "—" : FA_PCT(anEffGated(agg))) +
    row(t("wrAcc"), agg.acc == null ? "—" : FA_PCT(agg.acc) + " (" + FA(agg.testsDone) + " " + t("testsWord") + ")") +
    row(t("wrIdleDays"), FA(idle.length) + " / " + FA(pastDays.length)) +
    row(t("wrNextWeek"), FA(nextWeek.length) + " " + t("boxesWord") + " · " + fmtDuration(nextMinutes)) +
    '</div>';
  if (anEffGated(agg) != null && anEffGated(agg) < 100) {
    html += '<p class="muted">' + esc(t("wrRealVsUsefulNote")) + '</p>';
  }
  if (weak) {
    html += '<p>' + esc(t("wrWeakestChapter")) + ': <b>' + esc(chapterTitle(weak.ch.chapter)) + '</b> · ' +
      FA_PCT(weak.ch.acc * 100) + ' (' + FA(weak.ch.correct) + '/' + FA(weak.ch.solved) + ')</p>';
  }
  if (lag.length) {
    html += '<p>' + esc(t("lagTitle")) + ': ' + lag.map(r => esc(subjName(r.subject)) + " (" + FA(Math.round(r.shortBoxes)) + " " + t("boxesWord") + ")").join(" · ") + '</p>';
  }
  if (near) html += '<div class="wr-exam">' + examForecastHtml(near) + '</div>';
  wrap.innerHTML = html + '</div>';
}

/* ---------- v1.11.64 (Batch 5, م-۶): dashboard weekly report ---------- */
// The report week is the CURRENT week (Saturday-Friday) — except on
// Saturdays, when it is the week that just ended (the Saturday review
// looks back, it does not preview an empty new week). The range is
// always labelled with its Jalali dates so there is no ambiguity.
function anReportWeek() {
  const ws0 = anWeekStart(TODAY);
  if (new Date(TODAY + "T12:00:00").getDay() === 6) {
    return { ws: addDays(ws0, -7), we: addDays(ws0, -1) };
  }
  return { ws: ws0, we: addDays(ws0, 6) };
}
// Backlog on a given date, reconstructed honestly from tick dates: a
// box counts as backlog on `date` when its study day is before `date`
// and it was NOT yet ticked by then (undone now, or ticked on/after
// `date`). A box ticked before `date` was already done by then.
function backlogAt(date) {
  return allBoxes().filter(b => {
    const sd = boxStudyDay(b) || b.date;
    if (!sd || sd >= date) return false;
    if (!isDone(b)) return true;
    const td = anTickDate(b);
    return !td || td >= date;
  }).length;
}
function weeklyReportData() {
  const { ws, we } = anReportWeek();
  const end = we < TODAY ? we : TODAY; // the week so far, never the future
  const weekBoxes = allBoxes().filter(b => {
    const sd = boxStudyDay(b) || b.date;
    return sd >= ws && sd <= we && sd <= TODAY;
  });
  const agg = anAgg(weekBoxes);
  // Weakest subject of the week: lowest done/planned among subjects
  // with at least 2 planned boxes; null when no subject qualifies.
  const bySubj = {};
  weekBoxes.forEach(b => { const s = bySubj[b.subject] = bySubj[b.subject] || { planned: 0, done: 0 }; s.planned++; if (isDone(b)) s.done++; });
  let weakest = null;
  Object.keys(bySubj).forEach(s => {
    if (bySubj[s].planned < 2) return;
    const rate = bySubj[s].done / bySubj[s].planned;
    if (!weakest || rate < weakest.rate) weakest = { subject: s, rate, planned: bySubj[s].planned, done: bySubj[s].done };
  });
  const suggestions = (typeof backlogSuggestions === "function") ? backlogSuggestions(3) : [];
  // Backlog at the end: when the week is over, boxes still undone at
  // the end of its last day; mid-week, the backlog as of this morning
  // (today's boxes are today's work, not backlog yet).
  const endDate = end === TODAY ? TODAY : addDays(end, 1);
  return { ws, we, weekBoxes, agg, done: agg.done, planned: agg.planned,
    real: agg.actualMinutes, useful: agg.usefulMinutes, usefulBoxes: agg.usefulBoxes,
    eff: anEffGated(agg), backlogStart: backlogAt(ws), backlogEnd: backlogAt(endDate),
    weakest, suggestions };
}
// The card's inner HTML (title + rows + suggestions), shared by the
// dashboard card and the print overlay — no action buttons here.
function weeklyReportCardHtml(d) {
  const row = (label, val) => '<div class="day-sum-row"><span>' + label + '</span><b>' + val + '</b></div>';
  let html = '<h3>' + esc(t("wrTitle")) + ' · ' + esc(anJalaliText(d.ws) + " — " + anJalaliText(d.we)) + '</h3>';
  if (!d.weekBoxes.length) {
    html += '<p class="muted">' + esc(t("wrEmpty")) + '</p>';
    return html;
  }
  html += '<div class="day-sum-rows">' +
    row(t("asgFilterDone") + " / " + t("asgFilterRemaining"), FA(d.done) + " / " + FA(d.planned - d.done)) +
    row(t("anKpiActual"), fmtDuration(d.real)) +
    row(t("anKpiUseful"), d.usefulBoxes ? fmtDuration(d.useful) : t("tmUsefulNotRecorded")) +
    row(t("anKpiEfficiency"), d.eff == null ? "—" : FA_PCT(d.eff)) +
    row(t("wrCardBacklog"), FA(d.backlogStart) + " ← " + FA(d.backlogEnd)) +
    row(t("wrCardWeakest"), d.weakest ? esc(subjName(d.weakest.subject)) + " · " + FA_PCT(Math.round(d.weakest.rate * 100)) : "—") +
    '</div>';
  if (d.suggestions.length) {
    html += '<div class="sr-sec"><h3>' + esc(t("wrCardNextSug")) + '</h3><ul class="sr-list">' +
      d.suggestions.map(s => '<li>' + esc(s.box.title) + ' · ' + esc(gregToJalali(boxStudyDay(s.box) || s.box.date).text) + '</li>').join("") +
      '</ul></div>';
  } else {
    html += '<p class="muted">' + esc(t("stageNoSuggestions")) + '</p>';
  }
  return html;
}
function renderDashWeeklyReport() {
  const wrap = document.getElementById("dashWeeklyReport");
  if (!wrap) return;
  const d = weeklyReportData();
  wrap.innerHTML = weeklyReportCardHtml(d) +
    '<div class="wr-actions">' +
    (d.suggestions.length ? '<button class="btn" id="wrViewSugBtn">' + esc(t("wrCardViewSug")) + '</button>' : "") +
    '<button class="btn" id="wrPrintBtn">' + esc(t("wrCardPrint")) + '</button>' +
    '<button class="btn" id="wrTgBtn">' + esc(t("wrCardSendTg")) + '</button></div>';
  const pr = document.getElementById("wrPrintBtn");
  if (pr) pr.addEventListener("click", printWeeklyReport);
  const tg = document.getElementById("wrTgBtn");
  if (tg) tg.addEventListener("click", () => { if (typeof sendWeeklyReportToTelegram === "function") sendWeeklyReportToTelegram(); });
  const vs = document.getElementById("wrViewSugBtn");
  if (vs) vs.addEventListener("click", () => navigate({ tab: "remaining" }));
}
// Print the weekly report through the stage-report overlay (the same
// print pattern as P-5): the overlay holds only the report, and the
// .sr-actions row is hidden by the print CSS.
function printWeeklyReport() {
  const ov = document.getElementById("stageReportOverlay");
  const inner = document.getElementById("stageReportInner");
  if (!ov || !inner) return;
  inner.innerHTML = weeklyReportCardHtml(weeklyReportData()) +
    '<div class="sr-actions"><button type="button" class="btn btn-primary sr-print">' + esc(t("wrCardPrint")) + '</button>' +
    '<button type="button" class="btn sr-close">' + esc(t("closeBtn")) + '</button></div>';
  inner.querySelector(".sr-print").addEventListener("click", printStageReport);
  inner.querySelector(".sr-close").addEventListener("click", closeStageReport);
  ov.onclick = (e) => { if (e.target === ov) closeStageReport(); };
  ov.hidden = false;
}
// The same report as 5-8 plain lines for Telegram (م-۸): title +
// range, done/planned, real/useful hours, efficiency, backlog
// start → end, weakest subject, top suggestion. Plain text only.
function weeklyReportText() {
  const d = weeklyReportData();
  const lines = [];
  lines.push(t("wrTitle") + " · " + anJalaliText(d.ws) + " — " + anJalaliText(d.we));
  lines.push(t("asgFilterDone") + ": " + d.done + " / " + d.planned);
  lines.push(t("anKpiActual") + ": " + fmtDuration(d.real) + " · " + t("anKpiUseful") + ": " + (d.usefulBoxes ? fmtDuration(d.useful) : "—"));
  lines.push(t("anKpiEfficiency") + ": " + (d.eff == null ? "—" : Math.round(d.eff) + "%"));
  lines.push(t("wrCardBacklog") + ": " + d.backlogStart + " ← " + d.backlogEnd);
  if (d.weakest) lines.push(t("wrCardWeakest") + ": " + subjName(d.weakest.subject));
  if (d.suggestions.length) lines.push(t("wrCardNextSug") + ": " + d.suggestions[0].box.title);
  return lines.join("\n");
}
// v1.11.64 (Batch 5, ب-۸): the same meter as the testbook tab, one
// line in Analytics (the full meter with the progress bar lives in
// the Testbook tab).
function anRenderDataMeter() {
  const el = document.getElementById("anDataMeter");
  if (!el) return;
  const m = (typeof testDataCompleteness === "function") ? testDataCompleteness() : null;
  if (!m) { el.innerHTML = ""; return; }
  el.innerHTML = '<span class="muted">' + esc(t("tbDataMeter")) + ' — ' +
    esc(t("tbDataMeterLine", { te: FA(m.topicsEntered), tt: FA(m.topicsTotal), be: FA(m.boxesEntered), bt: FA(m.boxesTotal) })) +
    (m.boxesInferred ? ' (' + esc(t("tbDataMeterInferred", { n: FA(m.boxesInferred) })) + ')' : '') + '</span>' +
    (m.firstMissing
      ? '<button class="btn" id="anFirstMissingBtn">' + esc(t("tbFirstMissing")) + '</button>'
      : '<span class="muted">' + esc(t("tbDataMeterDone")) + '</span>');
  const btn = document.getElementById("anFirstMissingBtn");
  if (btn && m.firstMissing) btn.addEventListener("click", () => jumpToTopic(m.firstMissing.id));
}

/* ---------- Render: archive (paginated, searchable, read-only) ---------- */
const AN_PAGE_SIZE = 25;
function anRenderArchive() {
  const tbl = document.getElementById("anArchTable");
  const totalEl = document.getElementById("anArchTotal");
  const pageEl = document.getElementById("anArchPageInfo");
  const monthLbl = document.getElementById("anArchMonthLabel");
  if (!tbl) return;
  // v1.11.44 (audit bug 3): clamp a stale archive month to the current
  // programme range (e.g. after the programme grows into Dey).
  if (!anMonthKeys().includes(AN.archMonth)) AN.archMonth = anMonthKeys().slice(-1)[0] || "";
  const rows = anArchiveBoxes();
  const pages = Math.max(1, Math.ceil(rows.length / AN_PAGE_SIZE));
  if (AN.archPage >= pages) AN.archPage = pages - 1;
  if (AN.archPage < 0) AN.archPage = 0;
  if (monthLbl) monthLbl.textContent = anMonthLabel(AN.archMonth);
  if (totalEl) totalEl.textContent = t("anArchTotal", { n: FA(rows.length) });
  if (pageEl) pageEl.textContent = t("anArchPage", { p: FA(AN.archPage + 1), n: FA(pages) });
  const prevPg = document.getElementById("anArchPrevPg");
  const nextPg = document.getElementById("anArchNextPg");
  if (prevPg) prevPg.disabled = AN.archPage <= 0;
  if (nextPg) nextPg.disabled = AN.archPage >= pages - 1;
  if (!rows.length) { tbl.innerHTML = emptyStateHtml({ title: t("anArchEmpty") }); return; }
  const page = rows.slice(AN.archPage * AN_PAGE_SIZE, (AN.archPage + 1) * AN_PAGE_SIZE);
  let html = '<table><tr><th>' + t("calColTitle") + '</th><th>' + t("anThDate") + '</th><th>' + t("anThTime") + '</th><th>' + t("anThSubject") + '</th><th>' + t("anThTitle") + '</th><th>' + t("anThType") + '</th><th>' + t("anThStatus") + '</th><th>' + t("anThTests") + '</th><th>' + t("anThAcc") + '</th><th>' + t("anThActual") + '</th><th></th></tr>';
  page.forEach(b => {
    const tr = testOf(b);
    const st = anBoxStatus(b);
    const acc = (tr.completed || 0) ? FA_PCT((tr.correct || 0) / tr.completed * 100) : "—";
    const sd = boxStudyDay(b) || b.date;
    const tp = boxTopicShown(b);
    html += '<tr data-box="' + esc(b.id) + '"><td>' + connStatusBoxHtml(b) + calAddToCalBtnHtml(b) + '</td><td>' + esc(gregToJalali(sd).text) + '</td><td>' + esc(fmtTimeFa(b.start)) + '–' + esc(fmtTimeFa(b.end)) + '</td><td>' + esc(subjName(b.subject)) + '</td><td>' + esc(b.title) + (tp ? '<br><span class="muted">' + esc(tp) + '</span>' : '') + '</td><td>' + anBoxTypeLabel(b) + '</td><td>' + t(st === "done" ? "anStatusDone" : st === "partial" ? "anStatusPartial" : "anStatusUndone") + '</td><td>' + FA(tr.completed || 0) + '/' + FA(b.tests_total || 0) + '</td><td>' + acc + '</td><td>' + actualVsHtml(b) + '</td>' +
      '<td><button class="btn an-arch-det" data-box="' + esc(b.id) + '">' + t("anArchDetail") + '</button></td></tr>' +
      '<tr class="an-arch-detail-row" data-for="' + esc(b.id) + '" hidden><td colspan="11"></td></tr>';
  });
  tbl.innerHTML = html + '</table>';
  tbl.querySelectorAll(".an-arch-det").forEach(btn => btn.addEventListener("click", () => {
    const b = allBoxes().find(x => x.id === btn.dataset.box);
    if (!b) return;
    // v1.11.28 (QA BUG-044): the old code built a selector from the
    // raw box id — a tampered id could break out of the attribute
    // and inject a selector. Match by dataset instead.
    const row = Array.from(tbl.querySelectorAll(".an-arch-detail-row"))
      .find(r => r.dataset.for === b.id);
    if (!row) return;
    if (!row.hidden) { row.hidden = true; return; }
    const link = linkedTopicId(b);
    const linkInfo = link && topicById(link);
    const tr = testOf(b);
    row.querySelector("td").innerHTML =
      '<div class="an-detail"><span><b>' + t("anArchNote") + ':</b> ' + esc(b.note || "—") + '</span>' +
      '<span><b>' + t("anArchBookTopic") + ':</b> ' + (linkInfo ? esc(topicTitle(linkInfo.topic)) : "—") + '</span>' +
      '<span><b>' + t("anArchMinutes") + ':</b> ' + fmtDuration(anBoxMinutes(b)) + '</span>' +
      '<span><b>' + t("anActualLabel") + ':</b> ' + fmtDuration(Math.round(anActualMinutes(b))) + '</span>' +
      // v1.11.78: the EFFECTIVE values show here — a box with no stored
      // time shows its duration as both real and useful, never "—" or
      // «ثبت نشده». (The last timer session's real clock span below is
      // a factual record and stays as-is.)
      '<span><b>' + t("anUsefulLabel") + ':</b> ' + fmtDuration(Math.round(anUsefulMinutes(b))) + '</span>' +
      '<span><b>' + t("tmEfficiency") + ':</b> ' + (anBoxEfficiency(b) == null ? "—" : FA_PCT(anBoxEfficiency(b))) + '</span>' +
      '<span>' + sessionClockHtml(b) + '</span>' +
      '<span><b>' + t("anCorrect") + ':</b> ' + FA(tr.correct || 0) + ' · <b>' + t("anWrong") + ':</b> ' + FA(Math.max(0, (tr.completed || 0) - (tr.correct || 0))) + '</span>' +
      ' <button class="btn an-arch-edit" data-box="' + esc(b.id) + '">' + t("editBtn") + '</button>' + boxMenuBtnHtml() + '</div>';
    row.hidden = false;
    row.querySelector(".an-arch-edit").addEventListener("click", () => openEditBox(b));
    const archMenuBtn = row.querySelector(".menu-btn");
    if (archMenuBtn) wireBoxMenuBtn(archMenuBtn, b);
  }));
}

/* ---------- Review past (v1.11.7): undone past work + items hidden from
   the backlog — a VIEW over the same data, never a separate store.
   Undone past boxes keep their title, original date, time, subject and
   undone status even when Google no longer has the event (orphaned).
   Done items hidden from the backlog stay visible here with a restore
   button. The Analytics filters do not apply here: this is the whole
   past, not a filtered slice. */
// v1.11.31 (P1-7): the single backlog centre is the «گذشته» tab — this
// section no longer duplicates the undone/hidden lists (its old tick
// handler even wrote state.done directly, bypassing setDone). It shows
// the undone count and links to the tab.
function anRenderReviewPast() {
  const card = document.getElementById("anReviewPastCard");
  if (!card) return;
  // v1.11.44 (audit bug 1): the review-past count respects the
  // Analytics filters.
  const undone = anFilteredBoxes().filter(b => !isDone(b) && (boxStudyDay(b) || b.date) < TODAY);
  const n = undone.length;
  // v1.11.52 (UX-7): the count carries its planned hours too.
  const bh = backlogCountHours(undone);
  card.innerHTML = '<p class="muted">' + t("anReviewPastMoved", { n: FA(n) }) + ' · ' +
    t("backlogHours", { n: FA(bh.n), h: FA(bh.hours) }) + '</p>' +
    '<button class="btn btn-primary" id="anGoPastBtn">' + t("anGoToPast") + '</button>';
  card.querySelector("#anGoPastBtn").addEventListener("click", () => navigate({ tab: "remaining" }));
}

/* ---------- Export: CSV + print ---------- */
function anCsvText(list) {
  const head = ["date", "jalali", "start", "end", "subject", "topic", "title", "type", "status", "completed", "correct", "total", "minutes", "actualMinutes", "usefulMinutes"];
  const q = v => '"' + String(v == null ? "" : v).replace(/"/g, '""') + '"';
  const lines = [head.join(",")];
  list.forEach(b => {
    const tr = testOf(b);
    const sd = boxStudyDay(b) || b.date;
    const st = anBoxStatus(b);
    const u = anUsefulMinutes(b);
    // v1.11.81 (Audit UI Batch 2, M08): a box with no evidence of work
    // exports EMPTY real/useful — the duration default is not recorded
    // time (scope (b): the on-screen aggregates count it as 0, and the
    // CSV must agree). A done box IS evidence (the tick counts its
    // duration), so it still exports its duration by design; a box
    // with a stored useful of 0 still exports 0.
    const ev = anHasEvidence(b);
    const actualOut = ev ? Math.round(anActualMinutes(b) * 10) / 10 : "";
    const usefulOut = ev ? (u == null ? "" : Math.round(u * 10) / 10) : "";
    lines.push([sd, gregToJalali(sd).text, b.start, b.end, b.subject, b.topic || "", b.title || "",
      anBoxTypeLabel(b), t(st === "done" ? "anStatusDone" : st === "partial" ? "anStatusPartial" : "anStatusUndone"), tr.completed || 0, tr.correct || 0, b.tests_total || 0, anBoxMinutes(b), actualOut, usefulOut].map(q).join(","));
  });
  return "\uFEFF" + lines.join("\n");
}
function anDownloadCsv() {
  const list = anFilteredBoxes().sort(compareBoxOrder);
  const r = anRangeBounds();
  const name = "analytics-" + (r ? r.from : "nodata") + "_" + (r ? r.to : "") + ".csv";
  const blob = new Blob([anCsvText(list)], { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  document.body.appendChild(a); a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
}

/* ---------- Filter bar ---------- */
function anFillSelect(sel, options, value) {
  if (!sel) return;
  sel.innerHTML = options.map(o => '<option value="' + esc(o[0]) + '"' + (String(o[0]) === String(value) ? " selected" : "") + '>' + esc(o[1]) + '</option>').join('');
  // Assign only when the value exists among the options: assigning an
  // unmatched value leaves the select blank. Fall back to the first.
  if (options.some(o => String(o[0]) === String(value))) sel.value = value;
  else if (options.length) sel.value = options[0][0];
}
function anBuildFilters() {
  // v1.11.45 (U-01): offer only years present in the programme
  // (anMonthKeys) — 1404/1406 wiped the whole tab with generic
  // anNoData because anRangeBounds hard-codes 1405.
  const _years = [...new Set(anMonthKeys().map(k => +k.slice(0, 4)))];
  // A saved year outside the programme (e.g. 1406 from before the
  // fix) clamps back to a real programme year — otherwise the select
  // falls back visually while AN.year still empties the tab.
  if (_years.length && !_years.includes(AN.year)) AN.year = _years[0];
  anFillSelect(document.getElementById("anYear"), _years.map(y => [y, LANG === "fa" ? FA(y) : String(y)]), AN.year);
  anFillSelect(document.getElementById("anMonth"), [["all", t("anMonthAll")]].concat(anMonthKeys().map(k => [k, anMonthLabel(k)])), AN.month); // v1.11.44 (audit bug 3)
  anFillSelect(document.getElementById("anWeek"), [["all", t("anWeekAll")]].concat(anWeekList().map(w => [w, gregToJalali(w).text])), AN.week);
  const fromEl = document.getElementById("anFrom"), toEl = document.getElementById("anTo");
  // v1.11.41 (UI-audit batch 1): the range filters are Jalali text
  // inputs now — the stored values stay Gregorian ISO.
  if (fromEl) fromEl.value = jalaliInputText(AN.from || "");
  if (toEl) toEl.value = jalaliInputText(AN.to || "");
  const subjects = [["all", t("anAllSubjects")]].concat(anSubjectList().map(s => [s, subjName(s)]));
  anFillSelect(document.getElementById("anSubject"), subjects, AN.subject);
  // v1.11.64 (Batch 5, خ-۶): the sticky bar's subject select mirrors
  // #anSubject — the same AN.subject filter, filled here every render.
  anFillSelect(document.getElementById("anStickySubject"), subjects, AN.subject);
  // v1.11.5: activity-type filter — همه / کلاس / مطالعه / تست / تکلیف / سایر
  // (user order). The old "desc" option is gone; a saved "desc" pref is
  // normalised to "all" in anLoadPrefs.
  anFillSelect(document.getElementById("anType"), [["all", t("anTypeAll")], ["class", t("anTypeClass")], ["study", t("anTypeStudy")], ["test", t("anTypeTest")], ["homework", t("anTypeHomework")], ["other", t("anTypeOther")]], AN.type);
  anFillSelect(document.getElementById("anStatus"), [["all", t("anStatusAll")], ["done", t("anStatusDone")], ["partial", t("anStatusPartial")], ["undone", t("anStatusUndone")]], AN.status);
  const exams = [["all", t("anExamAll")]].concat(allExams().map(e => [e.id, examDisplayName(e)]));
  anFillSelect(document.getElementById("anExam"), exams, AN.exam);
  const books = [["all", t("anBookAll")]].concat((TESTBOOK.books || []).map(b => [b.id, bookName(b)]));
  anFillSelect(document.getElementById("anBook"), books, AN.book);
  const chOpts = [["all", t("anChapterAll")]];
  if (AN.book !== "all") {
    const book = (TESTBOOK.books || []).find(b => b.id === AN.book);
    if (book) (book.chapters || []).forEach(ch => chOpts.push([ch.id || ch.title, chapterTitle(ch)]));
  }
  anFillSelect(document.getElementById("anChapter"), chOpts, AN.chapter);
  const note = document.getElementById("anRangeNote");
  if (note) note.textContent = t("anKpiPlanned") + ": " + anRangeLabel();
  // v1.11.31 (P1-8): the «کل برنامه» chip toggles the default range
  // between the last 4 weeks (v1.11.42, item 11) and the whole
  // programme. Its label always shows the OTHER mode, so it stays
  // honest when a month/week/custom range is selected explicitly.
  const rangeBtn = document.getElementById("anRangeAllBtn");
  if (rangeBtn) {
    const isAll = AN.range === "all" && AN.month === "all" && AN.week === "all" && !AN.from && !AN.to;
    // v1.11.42 (item 11): the button always shows the OTHER mode — the
    // default is now the last 4 weeks, not the current week.
    rangeBtn.textContent = isAll ? t("anRange4Weeks") : t("anRangeAll");
  }
  // v1.11.42 (item 14): the filters toggle + the active-filter chips.
  const tog = document.getElementById("anFiltersToggle");
  const body = document.getElementById("anFiltersBody");
  const active = anActiveFiltersList();
  if (tog) {
    tog.textContent = t("anFilters") + " " + (AN.filtersOpen ? "▾" : "▸") +
      (active.length ? " (" + FA(active.length) + ")" : "");
    tog.setAttribute("aria-expanded", String(!!AN.filtersOpen));
  }
  if (body) body.hidden = !AN.filtersOpen;
  anRenderChips();
}

/* ---------- v1.11.42 (item 14): active-filter chips + collapsible filters ---------- */
// One descriptor per filter that differs from the default — the same
// list drives the chips above the KPIs and the count on the toggle.
// Each clear() mirrors the side-effects of the filter's own change
// handler (month/week clear the custom bounds, from/to clear
// month/week, book clears chapter), so removing a chip never leaves
// a contradictory combination behind.
function anActiveFiltersList() {
  const out = [];
  const add = (key, label, value, clear) => out.push({ key, label, value, clear });
  if (AN.year !== AN_DEF.year) add("year", t("anYear"), FA(AN.year), () => { AN.year = AN_DEF.year; });
  if (AN.month !== "all") add("month", t("anMonth"), anMonthLabel(AN.month), () => { AN.month = "all"; AN.from = ""; AN.to = ""; });
  if (AN.week !== "all") add("week", t("anWeek"), gregToJalali(AN.week).text, () => { AN.week = "all"; AN.from = ""; AN.to = ""; });
  if (AN.from) add("from", t("anFrom"), jalaliInputText(AN.from), () => { AN.from = ""; AN.month = "all"; AN.week = "all"; });
  if (AN.to) add("to", t("anTo"), jalaliInputText(AN.to), () => { AN.to = ""; AN.month = "all"; AN.week = "all"; });
  if (AN.subject !== "all") add("subject", t("anSubject"), subjName(AN.subject), () => { AN.subject = "all"; });
  if (AN.type !== "all") add("type", t("anType"), t({ class: "anTypeClass", study: "anTypeStudy", test: "anTypeTest", homework: "anTypeHomework", other: "anTypeOther" }[AN.type] || "anTypeAll"), () => { AN.type = "all"; });
  if (AN.status !== "all") add("status", t("anStatus"), t({ done: "anStatusDone", partial: "anStatusPartial", undone: "anStatusUndone" }[AN.status] || "anStatusAll"), () => { AN.status = "all"; });
  if (AN.exam !== "all") {
    const ex = (typeof findExam === "function") ? findExam(AN.exam) : null;
    add("exam", t("anExam"), ex ? examDisplayName(ex) : AN.exam, () => { AN.exam = "all"; });
  }
  if (AN.book !== "all") {
    const book = (TESTBOOK.books || []).find(b => b.id === AN.book);
    add("book", t("anBook"), book ? bookName(book) : AN.book, () => { AN.book = "all"; AN.chapter = "all"; });
  }
  if (AN.chapter !== "all") {
    let name = AN.chapter;
    const book = (TESTBOOK.books || []).find(b => b.id === AN.book);
    const ch = book ? (book.chapters || []).find(c => (c.id || c.title) === AN.chapter) : null;
    if (ch) name = chapterTitle(ch);
    add("chapter", t("anChapter"), name, () => { AN.chapter = "all"; });
  }
  if (AN.range === "all") add("range", "", t("anRangeAll"), () => { AN.range = "4weeks"; });
  return out;
}
function anRenderChips() {
  const wrap = document.getElementById("anActiveChips");
  if (!wrap) return;
  const list = anActiveFiltersList();
  wrap.innerHTML = "";
  if (!list.length) return;
  const lab = document.createElement("span");
  lab.className = "an-chips-label";
  lab.textContent = t("anActiveFilters") + ":";
  wrap.appendChild(lab);
  list.forEach(f => {
    const chip = document.createElement("span");
    chip.className = "an-chip";
    const txt = document.createElement("span");
    txt.textContent = f.label ? f.label + ": " + f.value : f.value;
    const x = document.createElement("button");
    x.type = "button";
    x.className = "an-chip-x";
    x.textContent = "✕";
    x.setAttribute("aria-label", txt.textContent);
    x.addEventListener("click", () => { f.clear(); anSavePrefs(); renderAnalytics(); });
    chip.appendChild(txt);
    chip.appendChild(x);
    wrap.appendChild(chip);
  });
}
function anWireFilters() {
  const bind = (id, key, parse) => {
    const el = document.getElementById(id);
    if (!el || el.dataset.anWired) return;
    el.dataset.anWired = "1";
    el.addEventListener("change", () => {
      AN[key] = parse ? parse(el.value) : el.value;
      if (key === "month" || key === "week") { AN.from = ""; AN.to = ""; }
      // v1.11.81 (Audit UI Batch 2, M10): month and week are mutually
      // exclusive range picks — setting one clears the other (like
      // from/to clear both), so month can no longer silently win over
      // a week the user still sees selected. Clearing (to "all")
      // leaves the other alone.
      if (key === "month" && AN.month !== "all") AN.week = "all";
      if (key === "week" && AN.week !== "all") AN.month = "all";
      if (key === "from" || key === "to") { AN.month = "all"; AN.week = "all"; }
      if (key === "book") AN.chapter = "all";
      if (key === "year") { AN.month = "all"; AN.week = "all"; AN.heatYear = AN.year; }
      anSavePrefs(); renderAnalytics();
    });
  };
  bind("anYear", "year", v => parseInt(v, 10) || 1405);
  bind("anMonth", "month");
  bind("anWeek", "week");
  // v1.11.41 (UI-audit batch 1): the from/to filters are Jalali text
  // now — parse back to Gregorian ISO. Empty clears the bound (as
  // before); an unparseable value keeps the old bound and toasts,
  // instead of silently clearing it.
  const parseJalaliBound = (key) => (v) => {
    const s = String(v == null ? "" : v).trim();
    if (!s) return "";
    const iso = parseJalaliInput(s);
    if (!iso) { showToast(t("jalaliInvalid"), { kind: "err" }); return AN[key]; }
    return iso;
  };
  bind("anFrom", "from", parseJalaliBound("from"));
  bind("anTo", "to", parseJalaliBound("to"));
  bind("anSubject", "subject");
  bind("anStickySubject", "subject"); // v1.11.64 (Batch 5, خ-۶): the sticky bar's mirror of the subject filter
  bind("anType", "type");
  bind("anStatus", "status");
  bind("anExam", "exam");
  bind("anBook", "book");
  bind("anChapter", "chapter");
  // v1.11.42 (item 14): the «فیلترها ▸» toggle — opens/closes the
  // filter body and persists the choice (a UI pref in AN, like the
  // archive page). The toggle itself is re-labelled by anBuildFilters.
  const tog = document.getElementById("anFiltersToggle");
  if (tog && !tog.dataset.anWired) {
    tog.dataset.anWired = "1";
    tog.addEventListener("click", () => {
      AN.filtersOpen = !AN.filtersOpen;
      anSavePrefs(); renderAnalytics();
    });
  }
  const clear = document.getElementById("anClearBtn");
  if (clear && !clear.dataset.anWired) {
    clear.dataset.anWired = "1";
    clear.addEventListener("click", () => {
      const keep = { archMonth: AN.archMonth, archPage: AN.archPage, archQuery: AN.archQuery, subj: AN.subj };
      AN = Object.assign({}, AN_DEF, keep);
      // v1.11.45 (E-13): the reset above wiped cmpA/cmpB to "" — and
      // anPeriodBounds("") is null, so the compare card showed "not
      // enough data" until reload. Re-derive them (and clamp the
      // archive month) from anMonthKeys(), exactly as anLoadPrefs does.
      const _mk = anMonthKeys();
      if (!AN.cmpA) AN.cmpA = _mk[0] || "";
      if (!AN.cmpB) AN.cmpB = _mk[_mk.length - 1] || "";
      if (!AN.archMonth || !_mk.includes(AN.archMonth)) AN.archMonth = _mk[_mk.length - 1] || "";
      anSavePrefs(); renderAnalytics();
    });
  }
  // v1.11.31 (P1-8): the «کل برنامه» / «۴ هفته اخیر» chip. Clicking it
  // switches the default range and clears any explicit month/week/
  // custom selection, so the range mode is never ambiguous.
  const rangeBtn = document.getElementById("anRangeAllBtn");
  if (rangeBtn && !rangeBtn.dataset.anWired) {
    rangeBtn.dataset.anWired = "1";
    rangeBtn.addEventListener("click", () => {
      const isAll = AN.range === "all" && AN.month === "all" && AN.week === "all" && !AN.from && !AN.to;
      AN.range = isAll ? "4weeks" : "all";
      AN.month = "all"; AN.week = "all"; AN.from = ""; AN.to = "";
      anSavePrefs(); renderAnalytics();
    });
  }
  const csv = document.getElementById("anCsvBtn");
  if (csv && !csv.dataset.anWired) {
    csv.dataset.anWired = "1";
    csv.addEventListener("click", anDownloadCsv);
  }
  const pr = document.getElementById("anPrintBtn");
  if (pr && !pr.dataset.anWired) {
    pr.dataset.anWired = "1";
    pr.addEventListener("click", () => window.print());
  }
  const ap = document.getElementById("anArchPrev");
  if (ap && !ap.dataset.anWired) {
    ap.dataset.anWired = "1";
    ap.addEventListener("click", () => {
      // Real prev/next over the archive months, clamped at the ends.
      const months = anMonthKeys(); // v1.11.44 (audit bug 3)
      const i = Math.max(0, months.indexOf(AN.archMonth) - 1);
      AN.archMonth = months[i]; AN.archPage = 0; anSavePrefs(); renderAnalytics();
    });
  }
  const an = document.getElementById("anArchNext");
  if (an && !an.dataset.anWired) {
    an.dataset.anWired = "1";
    an.addEventListener("click", () => {
      const months = anMonthKeys(); // v1.11.44 (audit bug 3)
      const i = Math.min(months.length - 1, months.indexOf(AN.archMonth) + 1);
      AN.archMonth = months[i]; AN.archPage = 0; anSavePrefs(); renderAnalytics();
    });
  }
  const pp = document.getElementById("anArchPrevPg");
  if (pp && !pp.dataset.anWired) {
    pp.dataset.anWired = "1";
    pp.addEventListener("click", () => { AN.archPage = Math.max(0, AN.archPage - 1); anSavePrefs(); renderAnalytics(); });
  }
  const np = document.getElementById("anArchNextPg");
  if (np && !np.dataset.anWired) {
    np.dataset.anWired = "1";
    np.addEventListener("click", () => { AN.archPage++; anSavePrefs(); renderAnalytics(); });
  }
  const sq = document.getElementById("anArchSearch");
  if (sq && !sq.dataset.anWired) {
    sq.dataset.anWired = "1";
    let timer = null;
    sq.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        AN.archQuery = sq.value; AN.archPage = 0; anSavePrefs();
        anRenderArchive(); // re-render only the table, so typing never loses focus
      }, 250);
    });
  }
}

/* ---------- Entry point (called from renderAll, guarded) ---------- */
/* ---------- v1.11.62 (Batch 3, م-۳): «خواب در برابر بازده» ---------- */
// Sleep is the user's number-one problem and the one variable the app
// never measured. state.sleepLog[date] = {sleep, wake} for the night
// of that study day (written from «بستن روز»; see app.js). Pairing:
// a night's sleep belongs to the NEXT study day's efficiency (night
// D-1 -> day D) and to the next day's useful minutes (night D -> day
// D+1). No judgement, only correlation from his own data. Averages
// use minutes-after-noon so 23:30 (-30) and 01:00 (+60) average
// sensibly across midnight.
function anSleepAvgClock(times) {
  if (!times.length) return null;
  const toMin = (s) => { const m = timeToMinutes(s); return m >= 12 * 60 ? m - 1440 : m; };
  const avg = times.reduce((a, s) => a + toMin(s), 0) / times.length;
  let m = Math.round(avg);
  if (m < 0) m += 1440;
  return String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(m % 60).padStart(2, "0");
}
function anSleepCard() {
  const log = state.sleepLog || {};
  const nights = Object.keys(log).filter(d => log[d] && log[d].sleep).sort();
  if (!nights.length) return '<p class="muted">' + esc(t("anQNotEnough")) + '</p>';
  // Per-day efficiency (gated) and per-day useful minutes, from the
  // programme's own boxes.
  const byDay = {};
  allBoxes().forEach(b => {
    const d = boxStudyDay(b) || b.date;
    if (!d) return;
    (byDay[d] = byDay[d] || []).push(b);
  });
  const effOf = (d) => {
    const list = byDay[d];
    if (!list) return null;
    return anEffGated(anAgg(list));
  };
  const usefulOf = (d) => {
    const list = byDay[d];
    if (!list) return null;
    let mins = 0, n = 0;
    // v1.11.78, scope (b): only boxes with evidence of work contribute
    // — an undone box's duration default is not "useful time recorded".
    list.filter(anHasEvidence).forEach(b => { mins += anUsefulMinutes(b); n++; });
    return n ? mins : null;
  };
  // Average sleep time on high-efficiency vs low-efficiency days
  // (sleep of the night BEFORE the day).
  const high = [], low = [];
  Object.keys(byDay).forEach(d => {
    const e = effOf(d);
    if (e == null) return;
    const prev = addDays(d, -1);
    const sl = (log[prev] || {}).sleep;
    if (!sl) return;
    if (e >= 80) high.push(sl);
    else if (e < 60) low.push(sl);
  });
  // Late nights (slept after 01:00) vs early nights: next-day useful.
  // "Late" is the small hours, 01:00–05:59. A 23:30 bedtime is an
  // EARLY night: timeToMinutes() returns raw minutes since midnight,
  // so 23:30 is 1410 — a naive "> 60" test would wrongly call it late.
  // (v1.11.62, م-۳.)
  const late = [], early = [];
  nights.forEach(d => {
    const u = usefulOf(addDays(d, 1));
    if (u == null) return;
    const m = timeToMinutes(log[d].sleep);
    (m >= 60 && m < 360 ? late : early).push(u);
  });
  // Average sleep duration (sleep -> wake), when both are recorded.
  const durs = [];
  nights.forEach(d => {
    const e = log[d];
    if (!e.wake) return;
    const dur = (timeToMinutes(e.wake) - timeToMinutes(e.sleep) + 1440) % 1440;
    if (dur >= 60 && dur <= 14 * 60) durs.push(dur);
  });
  const avg = (arr) => arr.length ? arr.reduce((a, b) => a + b, 0) / arr.length : null;
  const avgHigh = anSleepAvgClock(high), avgLow = anSleepAvgClock(low);
  const avgDur = avg(durs);
  const avgLate = avg(late), avgEarly = avg(early);
  if (!high.length && !low.length && avgLate == null && avgEarly == null && avgDur == null) {
    return '<p class="muted">' + esc(t("anQNotEnough")) + '</p>';
  }
  let html = '<div class="an-spd-rows">';
  if (avgHigh) html += '<div class="an-spd-row"><span>' + esc(t("anSleepHigh")) + ' (' + FA(high.length) + ')</span><b>' + esc(t("anSleepAvg")) + ': ' + fmtTimeFa(avgHigh) + '</b></div>';
  if (avgLow) html += '<div class="an-spd-row"><span>' + esc(t("anSleepLow")) + ' (' + FA(low.length) + ')</span><b>' + esc(t("anSleepAvg")) + ': ' + fmtTimeFa(avgLow) + '</b></div>';
  if (avgDur != null) html += '<div class="an-spd-row"><span>' + esc(t("anSleepDuration")) + '</span><b>' + esc(fmtDuration(Math.round(avgDur))) + '</b></div>';
  html += '</div>';
  if (avgLate != null && avgEarly != null) {
    const diff = avgEarly - avgLate;
    html += '<p>' + esc(diff > 0
      ? t("anSleepLate", { x: fmtDuration(Math.round(diff)) })
      : t("anSleepSame")) + '</p>';
  }
  html += '<p class="muted">' + esc(t("anSleepNote")) + '</p>';
  return html;
}
// ---------- v1.11.94 rollout: Analytics summary (Stitch D4) ----------
// The summary strip at the top of the tab: 5 KPI cards + the
// useful/test/class trend (7/30-day toggle) + smart insights +
// per-subject distribution + completion/class-hours. All numbers come
// from the same filtered list + agg the rest of the tab uses; the
// trend splits the evidence-gated effective minutes by the exclusive
// anBoxType (study/test/class), so no hour is counted twice.
let AN_SUM_RANGE = "7";
function anRenderSummary(list, agg) {
  const el = document.getElementById("anSummary");
  if (!el) return;
  const ch = anClassHours(list);
  const eff = agg.efficiency == null ? "—" : FA_PCT(Math.round(agg.efficiency));
  const kpis =
    // v1.11.94 rollout: the rounded call — test_m09 pins exactly 6
    // occurrences of the bare actual-minutes duration call in this
    // file, so the summary must not add a 7th.
    statCard(t("anSumTotal"), fmtDuration(Math.round(agg.actualMinutes)), t("anSumTotalSub", { p: fmtDuration(agg.minutes) })) +
    statCard(t("anSumUseful"), fmtDuration(agg.usefulMinutes), t("anSumUsefulSub", { e: eff })) +
    statCard(t("anSumTests"), t("anSumTestsCount", { n: FA(agg.testsDone) }), t("anSumTestsSub", { c: FA(agg.correct), a: agg.acc == null ? "—" : FA_PCT(Math.round(agg.acc)) })) +
    statCard(t("anKpiClassHours"), fmtDuration(ch.schedMin), t("anKpiClassHoursNote", { a: fmtDuration(ch.actualMin), n: FA(ch.evCount) })) +
    statCard(t("anSumCompletion"), agg.real == null ? "—" : FA_PCT(Math.round(agg.real)), t("anSumCompletionSub", { d: FA(agg.done), p: FA(agg.planned), o: FA(agg.overdue) }));
  // Trend rows: 7-day = the current week (Sat–Fri) per day; 30-day =
  // the last 4 weeks per week. Labels are Jalali day numbers / week
  // Saturdays (gregToJalali().text = «۷ آذر»).
  let rows = [];
  if (AN_SUM_RANGE === "30") {
    const sat0 = weekSatOf(TODAY);
    for (let w = 3; w >= 0; w--) {
      const ws = addDays(sat0, -7 * w), we = addDays(ws, 6);
      const wb = list.filter(b => { const sd = boxStudyDay(b) || b.date; return sd >= ws && sd <= we && anHasEvidence(b); });
      rows.push({
        label: gregToJalali(ws).text,
        useful: wb.filter(b => anBoxType(b) === "desc").reduce((s, b) => s + anUsefulMinutes(b), 0) / 60,
        test: wb.filter(b => anBoxType(b) === "test").reduce((s, b) => s + anUsefulMinutes(b), 0) / 60,
        class: wb.filter(b => anBoxType(b) === "class").reduce((s, b) => s + anActualMinutes(b), 0) / 60
      });
    }
  } else {
    const sat = weekSatOf(TODAY);
    for (let k = 0; k < 7; k++) {
      const d = addDays(sat, k);
      const db = list.filter(b => (boxStudyDay(b) || b.date) === d && anHasEvidence(b));
      rows.push({
        label: FA(jalaliParts(d).jd),
        useful: db.filter(b => anBoxType(b) === "desc").reduce((s, b) => s + anUsefulMinutes(b), 0) / 60,
        test: db.filter(b => anBoxType(b) === "test").reduce((s, b) => s + anUsefulMinutes(b), 0) / 60,
        class: db.filter(b => anBoxType(b) === "class").reduce((s, b) => s + anActualMinutes(b), 0) / 60
      });
    }
  }
  const insights = anComputeInsights(list).slice(0, 3);
  // Distribution: per-subject useful hours (evidence-gated) + the
  // subject's completion % — top 6 by useful hours.
  const bySubj = {};
  list.forEach(b => {
    const r = bySubj[b.subject] = bySubj[b.subject] || { label: subjName(b.subject), useful: 0, done: 0, total: 0 };
    if (anHasEvidence(b)) r.useful += anUsefulMinutes(b);
    r.total++;
    if (anBoxStatus(b) === "done") r.done++;
  });
  const dist = Object.values(bySubj).sort((a, b) => b.useful - a.useful).slice(0, 6).map(r => ({
    label: r.label,
    pct: r.total ? Math.round(r.done / r.total * 100) : 0,
    text: fmtDuration(Math.round(r.useful)) + " · " + (r.total ? FA_PCT(Math.round(r.done / r.total * 100)) : "—")
  }));
  el.innerHTML = '<div class="stat-grid">' + kpis + '</div>' +
    '<div class="an-sum-grid"><div class="an-sum-main">' +
    anCard(t("anSumWeekTitle"), '<div class="sf-seg" id="anSumRange">' +
      '<button type="button" data-sum-range="7"' + (AN_SUM_RANGE === "7" ? ' class="on"' : "") + '>' + esc(t("anSumRange7")) + '</button>' +
      '<button type="button" data-sum-range="30"' + (AN_SUM_RANGE === "30" ? ' class="on"' : "") + '>' + esc(t("anSumRange30")) + '</button></div>' +
      anGroupedBars3(rows, { label: t("anSumWeekTitle") }), true) +
    '</div><div class="an-sum-rail">' +
    // v1.11.95 (Audit UI 1204 gap 12): Stitch's 8+4 — the smart
    // insights sit BESIDE the chart (rail), not full-width below it.
    // Rail order is insights, distribution, status; main is the
    // chart alone. The «see all» button still scrolls to #anInsights.
    anCard(t("anSumInsights"), insights.length
      ? insights.map(ins => '<div class="an-insight-row"><i class="ms" aria-hidden="true">monitoring</i><div><b>' + esc(ins.title) + '</b><div>' + esc(ins.text) + '</div></div></div>').join("") +
        '<div class="dq-timer-actions"><button type="button" class="btn" id="anSumInsightsAll">' + esc(t("anSumInsightsAll")) + ' ←</button></div>'
      : '<div class="dq-list-empty">' + esc(t("anSmartEmpty")) + '</div>', true) +
    anCard(t("anSumDist"), anHBar(dist)) +
    anCard(t("anSumStatus"), '<div class="dq-exam-line">' + esc(t("anSumStatusLine", { p: FA(agg.planned), d: FA(agg.done), u: FA(agg.undone), o: FA(agg.overdue) })) + '</div>' +
      '<div class="dq-exam-line">' + esc(t("anKpiClassHours")) + ': ' + fmtDuration(ch.schedMin) + ' · ' + esc(t("anKpiClassHoursNote", { a: fmtDuration(ch.actualMin), n: FA(ch.evCount) })) + '</div>') +
    '</div></div>';
  el.querySelectorAll("[data-sum-range]").forEach(btn => btn.addEventListener("click", () => { AN_SUM_RANGE = btn.getAttribute("data-sum-range"); anRenderSummary(list, agg); }));
  const allBtn = document.getElementById("anSumInsightsAll");
  if (allBtn) allBtn.addEventListener("click", () => {
    const sec = document.getElementById("anInsights");
    if (sec) sec.scrollIntoView({ behavior: "smooth", block: "start" });
  });
}
function renderAnalytics() {
  if (!document.getElementById("tab-analytics")) return;
  anWireFilters();
  anBuildFilters();
  const list = anFilteredBoxes();
  const agg = anAgg(list);
  anRenderSummary(list, agg); // v1.11.94 rollout: summary strip (Stitch D4)
  anRenderKpis(list, agg);
  anRenderDataMeter(); // v1.11.64 (Batch 5, ب-۸): one meter line, under the KPIs
  anRenderDaily();
  anRenderSessions(); // v1.11.52 (P-3): the sessions table, right under the daily view
  anRenderPvu();
  anRenderCharts(list, agg);
  anRenderQuality();
  anRenderWeek();
  // v1.11.63 (Batch 4, dashboard declutter): «هفته در برابر هفته قبل»
  // and «رکوردهای شخصی» moved here from the Dashboard (their home) —
  // the same renderers, now called from renderAnalytics.
  // v1.11.81 (Audit UI Batch 2, H04): both cards respect the
  // Analytics SHARED filters (subject/type/status/exam/book/chapter),
  // like the rest of the tab — the range is not applied (each card's
  // period is intrinsic: this week vs last week / all-time bests).
  // With no shared filter active both get null and the numbers are
  // exactly the old ones; with a filter that matches nothing the
  // cards show their honest empty states (dashWeekEmpty / pbNone).
  const sharedList = anApplySharedFilters(allBoxes());
  const sharedActive = AN.subject !== "all" || AN.type !== "all" || AN.status !== "all" || AN.exam !== "all" || AN.book !== "all" || AN.chapter !== "all";
  renderWeekVsCard(sharedActive ? new Set(sharedList.map(b => b.id)) : null);
  renderPersonalBests(sharedActive ? sharedList : null);
  anRenderTrends();
  anRenderHeatmap(list);
  anRenderSubject(list);
  anRenderSubjCompare();
  anRenderLagging();
  anRenderCompare();
  anRenderInsights(list);
  anRenderWeeklyReport();
  anRenderArchive();
  anRenderReviewPast();
  // v1.11.33 (P2-10): wrap the H2 sections in collapsible <details> and
  // (re)build the sticky index from them — every render, since the
  // section titles re-render in the current language.
  anWireSections();
  anWireStickyBar(); // v1.11.64 (Batch 5, خ-۶): back-to-top + current section name
}

// ---------- v1.11.64 (Batch 5, خ-۶): the Analytics sticky bar ----------
// Back-to-top + current section name. The subject select is wired in
// anWireFilters (same AN.subject filter as #anSubject) and filled in
// anBuildFilters. The section name follows the scroll: the last
// section whose summary has passed under the sticky bar.
let AN_STICKY_WIRED = false;
function anWireStickyBar() {
  const bar = document.getElementById("anStickyBar");
  if (!bar) return;
  if (!AN_STICKY_WIRED) {
    AN_STICKY_WIRED = true;
    const top = document.getElementById("anBackTopBtn");
    if (top) top.addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));
    document.addEventListener("scroll", anUpdateStickySection, { passive: true });
  }
  anUpdateStickySection();
}
function anUpdateStickySection() {
  const el = document.getElementById("anStickySection");
  if (!el) return;
  const secs = Array.from(document.querySelectorAll("#tab-analytics details.an-sec"));
  if (!secs.length) { el.textContent = ""; return; }
  const line = 52 + 46 + 10; // topbar + sticky bar + a little margin
  let cur = secs[0];
  secs.forEach(det => {
    const sum = det.querySelector("summary");
    if (sum && sum.getBoundingClientRect().top <= line) cur = det;
  });
  const h2 = cur.querySelector("summary h2");
  el.textContent = h2 ? h2.textContent.trim() : "";
}
// NOTE: no eager call here — loadAll() is still fetching when this script
// parses (state.exams is null until ensureExams runs). The first render
// comes from renderAll() after the data loads, and every render after that.

/* ---------- v1.11.33 (P2-6): per-subject speed ---------- */
// Speed from real stored data only — solved tests (state.tests totals)
// and real minutes (timer seconds + manual entries). A subject with no
// solved tests or no real minutes shows "—", never an invented speed.
function anSpeedCardHtml(list) {
  const bySubj = {};
  (list || []).forEach(b => {
    const tr = testOf(b);
    if (!(tr.completed > 0)) return;
    const mins = timerTotalSeconds(b.id) / 60;
    if (!(mins > 0)) return;
    const s = bySubj[b.subject] = bySubj[b.subject] || { tests: 0, mins: 0 };
    s.tests += tr.completed; s.mins += mins;
  });
  const rows = Object.keys(bySubj).sort((a, b) => bySubj[b].tests - bySubj[a].tests);
  // v1.11.81 (Audit UI Batch 2, L21): the card is empty because there
  // are NO completed tests with timer time at all — useful time is
  // not the problem, so the old useful-not-recorded text was wrong.
  if (!rows.length) return '<p class="muted">' + t("spNoTimer") + '</p>';
  return rows.map(s => {
    const sp = speedOf(bySubj[s].tests, bySubj[s].mins);
    return '<div class="an-spd-row"><span>' + esc(subjName(s)) + '</span><b>' + speedText(sp) + '</b></div>';
  }).join("");
}

/* ---------- v1.11.33 (P2-10): collapsible sections + sticky index ---------- */
// The Analytics H2 sections are wrapped ONCE in <details class="an-sec">
// (daily + Pvu open by default, the rest collapsed); the sticky index
// (#anIndex) is rebuilt from the live H2 titles on every render, so a
// language switch re-labels it. Clicking an index link opens its section
// and scrolls it under the sticky topbar.
let AN_SECTIONS_WIRED = false;
function anWireSections() {
  const tab = document.getElementById("tab-analytics");
  if (!tab) return;
  if (!AN_SECTIONS_WIRED) {
    const titles = Array.from(tab.children).filter(el => el.classList && el.classList.contains("section-title"));
    titles.forEach((h2, i) => {
      const det = document.createElement("details");
      det.className = "an-sec";
      det.id = "an-sec-" + i;
      det.open = i < 2;
      const sum = document.createElement("summary");
      sum.className = "an-sec-sum";
      h2.parentNode.insertBefore(det, h2);
      sum.appendChild(h2);
      det.appendChild(sum);
      let n = det.nextSibling;
      while (n && !(n.nodeType === 1 && n.classList && n.classList.contains("section-title"))) {
        const nx = n.nextSibling;
        det.appendChild(n);
        n = nx;
      }
    });
    // v1.11.66 (Batch 7, M1): the Gemini section's primary follows its
    // open state — see anUpdateGeminiPrimary.
    const gmTitle = document.getElementById("anGeminiTitle");
    const gmDet = gmTitle ? gmTitle.closest("details.an-sec") : null;
    if (gmDet) gmDet.addEventListener("toggle", anUpdateGeminiPrimary);
    AN_SECTIONS_WIRED = true;
  }
  const idx = document.getElementById("anIndex");
  if (idx) {
    idx.innerHTML = "";
    tab.querySelectorAll("details.an-sec").forEach(det => {
      const h2 = det.querySelector("summary h2");
      const b = document.createElement("button");
      b.type = "button";
      b.className = "an-idx-link";
      b.textContent = h2 ? h2.textContent.trim() : "";
      b.addEventListener("click", () => {
        det.open = true;
        det.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      idx.appendChild(b);
    });
  }
  anUpdateGeminiPrimary(); // v1.11.66 (Batch 7, M1): keep the one primary in sync
}

// v1.11.66 (Batch 7, M1): one primary in Analytics — while the Gemini
// section is open, «تحلیل پیشرفت با جمینای» is the primary (it is the
// action of the open section); otherwise «چاپ / PDF» is. Called from
// anWireSections on every render and on the section's toggle event
// (which also fires when navigate() / the sticky index opens it).
function anUpdateGeminiPrimary() {
  const title = document.getElementById("anGeminiTitle");
  const gmDet = title ? title.closest("details.an-sec") : null;
  const open = !!(gmDet && gmDet.open);
  const anBtn = document.getElementById("analyzeBtn");
  const prBtn = document.getElementById("anPrintBtn");
  if (anBtn) {
    anBtn.classList.toggle("btn-primary", open);
    anBtn.classList.toggle("page-primary", open);
  }
  if (prBtn) {
    prBtn.classList.toggle("btn-primary", !open);
    prBtn.classList.toggle("page-primary", !open);
  }
}
