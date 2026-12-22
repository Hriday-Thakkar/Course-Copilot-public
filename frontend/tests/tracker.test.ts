// Logic tests for the Assignment Tracker (docs/plan-assignment-tracker.md section 6).
//
// Run from the repo root, under two time zones (the age rule must not depend on the
// local date). PowerShell:  $env:TZ = "Pacific/Auckland"; node --experimental-strip-types --test "frontend/tests/*.test.ts"
// This file is outside src/, so `tsc` does not check it and CI (node 20) does not run
// it; the fixtures it uses are typed and under src/, so tsc does check those.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { AgentListing, AgentOutput, AgentRun, OutputItem, ToolCall } from "../src/lib/api.ts";
import { FIXTURES } from "../src/lib/trackerFixtures.ts";
import {
  JOB_LIMIT_MS,
  LOCK_CAP_MS,
  QUEUED_RELEASE_MS,
  argsText,
  buildRows,
  daysOld,
  deadlineRefsOf,
  deriveView,
  dueText,
  evidenceOf,
  localLock,
  parseServerTime,
  shouldClearLocal,
  stateTone,
  traceRowsFor,
  traceTone,
  type LocalRun,
  type ViewInputs,
} from "../src/lib/tracker.ts";

// The zone we asked for must be the zone we got: Git Bash silently ignores an inline
// TZ=..., which would make a two-zone run into one.
if (process.env.TZ) {
  assert.equal(Intl.DateTimeFormat().resolvedOptions().timeZone, process.env.TZ);
}

const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value));
const midDrop = FIXTURES.mid_drop;
const finished = (output: AgentOutput) => parseServerTime((output.run as AgentRun).finished_at as string);
const MIN = 60_000;
const DAY = 86_400_000;

function inputs(scenario: { listing: AgentListing; output: AgentOutput }, over: Partial<ViewInputs> = {}): ViewInputs {
  return {
    listing: scenario.listing,
    output: scenario.output,
    listingError: null,
    outputError: null,
    lastGood: null,
    previousCount: 0,
    reloadedForMismatch: false,
    local: null,
    now: scenario.output.run ? finished(scenario.output) + MIN : Date.UTC(2026, 10, 9, 15),
    ...over,
  };
}
const ids = (view: { banners: { id: string }[] }) => view.banners.map((b) => b.id);
const text = (view: { banners: { text: string }[] }) => view.banners.map((b) => b.text).join("\n");

// ── The state table ─────────────────────────────────────────────────────────

test("loading: nothing fetched yet shows no data and no 'never run'", () => {
  const view = deriveView({ ...inputs(midDrop), listing: null, output: null });
  assert.equal(view.phase, "loading");
  assert.equal(view.rows.length, 0);
  assert.equal(view.banners.length, 0);
});

test("a load error says so, keeps the last good cards labelled, and never claims 'never run'", () => {
  const view = deriveView({ ...inputs(midDrop), listing: null, output: null, listingError: "502 Bad Gateway", lastGood: midDrop.output });
  assert.equal(view.phase, "load_error");
  assert.equal(view.cardsAre, "could-not-refresh");
  assert.ok(view.rows.length > 0);
  assert.match(text(view), /Could not load the latest check: 502 Bad Gateway/);
  assert.doesNotMatch(text(view), /never|no check yet/i);
  assert.equal(view.checkEnabled, true);

  const noGood = deriveView({ ...inputs(midDrop), listing: null, output: null, outputError: "500" });
  assert.equal(noGood.phase, "load_error");
  assert.equal(noGood.cardsAre, "none");
  // /agents answered but /output failed for a listed agent: still a load error
  const outputOnly = deriveView({ ...inputs(midDrop), output: null, outputError: "404 Not Found" });
  assert.equal(outputOnly.phase, "load_error");
});

test("an agent the backend does not list is 'not installed', even if /output also failed", () => {
  const view = deriveView({ ...inputs(midDrop), listing: "missing", output: null, outputError: "404 Not Found" });
  assert.equal(view.phase, "not_installed");
  assert.match(text(view), /not installed/);
});

test("never run: a prompt to check, and no stale banner although the listing says stale", () => {
  const { listing, output } = FIXTURES.never_run;
  assert.equal(listing.stale, true);
  const view = deriveView(inputs({ listing, output }, { now: Date.UTC(2026, 10, 9) }));
  assert.equal(view.phase, "never_run");
  assert.equal(view.cardsAre, "none");
  assert.equal(view.rows.length, 0);
  assert.ok(!ids(view).includes("stale"));
});

test("a good run with a drop in the middle: cards, one lost row by position, and no unverified state or judge reason", () => {
  const view = deriveView(inputs(midDrop));
  assert.equal(view.phase, "current");
  assert.equal(view.cardsAre, "current");
  assert.deepEqual(view.rows.map((r) => [r.kind, r.position]), [
    ["card", 0], ["lost", 1], ["card", 2], ["card", 3], ["card", 4],
  ]);
  const lost = view.rows[1];
  assert.equal(lost.kind, "lost");
  assert.equal(lost.label, "Planner milestone — 2026-11-14"); // reported lines up with items_total
  assert.equal(Object.keys(lost).sort().join(), "kind,label,position"); // nothing else is carried
  assert.deepEqual([view.total, view.lost], [5, 1]);
  assert.deepEqual(view.notRepoWork, ["Course survey — 2026-11-10"]);
  const shown = JSON.stringify(view);
  assert.doesNotMatch(shown, /The evidence does not show this work/); // the judge's reason
  assert.ok(ids(view).includes("lost"));
  // the agent's own note is shown, the verifier's note for the dropped item is not
  assert.match(text(view), /Reading quiz — 2026-11-01: upcoming could not be supported/);
});

test("a latest run that failed keeps the older cards labelled as the previous check, and asks for both traces", () => {
  const { listing, output } = FIXTURES.failed_latest;
  const view = deriveView(inputs({ listing, output }));
  assert.equal(view.phase, "failed");
  assert.equal(view.cardsAre, "previous");
  assert.deepEqual(view.traceRunIds, [(output.run as AgentRun).id, (listing.latest_run as AgentRun).id]);
  assert.match(text(view), /worker crashed while verifying/);
  assert.equal(ids(view)[0], "failed"); // before everything else
  assert.equal(view.lastCheck, finished(output)); // the older run's time, not the failed run's
});

test("failed with no good run: the error and the failed run's trace, no stale banner", () => {
  const { listing } = FIXTURES.failed_latest;
  const view = deriveView(inputs({ listing: { ...listing, stale: true }, output: { run: null, items: [] } }));
  assert.equal(view.phase, "failed");
  assert.equal(view.cardsAre, "none");
  assert.deepEqual(view.traceRunIds, [(listing.latest_run as AgentRun).id]);
  assert.ok(!ids(view).includes("stale"));
});

test("a run found in flight is followed; the button stays enabled; after 30 minutes it 'may have stopped'", () => {
  const { listing, output } = FIXTURES.stuck_running;
  const started = parseServerTime((listing.latest_run as AgentRun).created_at);
  const soon = deriveView(inputs({ listing, output }, { now: started + 5 * MIN }));
  assert.equal(soon.phase, "in_flight");
  assert.equal(soon.cardsAre, "previous");
  assert.equal(soon.checkEnabled, true);
  assert.match(text(soon), /started 5 minutes ago/);
  assert.doesNotMatch(text(soon), /may have stopped/);
  const late = deriveView(inputs({ listing, output }, { now: started + JOB_LIMIT_MS + MIN }));
  assert.match(text(late), /may have stopped/);
  assert.equal(late.checkEnabled, true);
});

test("an unrecognised run status is never 'current'", () => {
  const listing = clone(midDrop.listing);
  (listing.latest_run as AgentRun).status = "exploded";
  const view = deriveView(inputs({ listing, output: midDrop.output }));
  assert.equal(view.phase, "unknown_status");
  assert.equal(view.cardsAre, "previous");
});

test("succeeded but the output is another run: reload once, then show it as possibly old", () => {
  const listing = clone(FIXTURES.not_refreshed.listing); // its latest run is not mid_drop's
  const first = deriveView(inputs({ listing, output: midDrop.output }));
  assert.equal(first.phase, "out_of_step");
  assert.equal(first.needsReload, true);
  assert.equal(first.cardsAre, "previous");
  const again = deriveView(inputs({ listing, output: midDrop.output }, { reloadedForMismatch: true }));
  assert.equal(again.phase, "current");
  assert.equal(again.cardsAre, "maybe-old");
  assert.equal(again.needsReload, false);
  // a cache hit points at the run that holds the items: that is a match
  const hit = clone(midDrop.listing);
  Object.assign(hit.latest_run as AgentRun, { id: 999, from_cache: true, reused_run_id: (midDrop.output.run as AgentRun).id });
  assert.equal(deriveView(inputs({ listing: hit, output: midDrop.output })).phase, "current");
});

test("a run that succeeds with nothing to show says why, and what the page showed before", () => {
  const { listing, output } = FIXTURES.empty;
  const view = deriveView(inputs({ listing, output }, { previousCount: 4 }));
  assert.equal(view.phase, "current");
  assert.equal(view.empty, "nothing");
  assert.match(text(view), /No git repository has files tagged project-code/);
  assert.match(text(view), /The previous check showed 4 assignment/);
});

test("every item lost and no cards: 'all lost', not 'nothing to show', with a positional label", () => {
  const { listing, output } = FIXTURES.activity_dropped;
  const view = deriveView(inputs({ listing, output }));
  assert.equal(view.empty, "all-lost");
  assert.deepEqual(view.rows.map((r) => [r.kind, r.label]), [["lost", "item 1 of 1"]]); // no `reported` entry
  assert.match(text(view), /1 of 1 item\(s\) were left out/);
  assert.doesNotMatch(text(view), /The evidence does not support the count/); // the judge's reason
});

test("a clone that could not be refreshed is flagged on each card", () => {
  const { listing, output } = FIXTURES.not_refreshed;
  const view = deriveView(inputs({ listing, output }));
  const cards = view.rows.filter((r) => r.kind === "card");
  assert.ok(cards.length > 0 && cards.every((c) => c.kind === "card" && c.notRefreshed));
  assert.match(text(view), /could not be refreshed/); // the agent's own note
});

test("old statuses: judged in UTC from the oldest as_of; unreadable age is said, not silent", () => {
  const output = midDrop.output;
  const same = deriveView(inputs(midDrop));
  assert.ok(!ids(same).includes("old"));
  const later = deriveView(inputs(midDrop, { now: finished(output) + 3 * DAY }));
  assert.match(text(later), /as of 2026-11-09 \(3 days ago\)/);
  // no readable as_of on any card: fall back to the run's finish time
  const bare = clone(output);
  for (const item of bare.items) for (const ref of item.payload.source_refs) if (ref.evidence) delete ref.evidence.as_of;
  assert.match(text(deriveView(inputs({ listing: midDrop.listing, output: bare }, { now: finished(output) + 2 * DAY }))), /2 days ago/);
  // nothing readable at all
  (bare.run as AgentRun).finished_at = "not a time";
  assert.ok(ids(deriveView(inputs({ listing: midDrop.listing, output: bare }))).includes("age-unknown"));
});

test("inputs-changed banner: only with a run to compare, and never mid-run", () => {
  const stale = (s: { listing: AgentListing; output: AgentOutput }) => ({ listing: { ...s.listing, stale: true }, output: s.output });
  assert.ok(ids(deriveView(inputs(stale(midDrop)))).includes("stale"));
  assert.ok(ids(deriveView(inputs(stale(FIXTURES.failed_latest)))).includes("stale")); // failed, older good run
  assert.ok(!ids(deriveView(inputs(stale(FIXTURES.stuck_running)))).includes("stale")); // running
  assert.ok(!ids(deriveView(inputs(stale(FIXTURES.never_run)))).includes("stale"));
});

test("banners are ordered and a repeated note shows once", () => {
  const { listing, output } = FIXTURES.failed_latest;
  const noisy = clone(output);
  (noisy.run as AgentRun).verification_summary?.notes.push("Same note.", "Same note.");
  const view = deriveView(inputs({ listing: { ...listing, stale: true }, output: noisy }, { now: finished(output) + 3 * DAY }));
  const order = ids(view);
  assert.ok(order.indexOf("failed") < order.indexOf("lost"));
  assert.ok(order.indexOf("lost") < order.indexOf("old"));
  assert.ok(order.indexOf("old") < order.indexOf("stale"));
  assert.equal(view.banners.filter((b) => b.text === "Same note.").length, 1);
});

// ── Check now ───────────────────────────────────────────────────────────────

const polling = (status: string, age: number, now = 1_000_000): LocalRun => ({ phase: "polling", id: 7, startedAt: now - age, status });

test("Check now: locked while posting and while the run is running or verifying", () => {
  assert.deepEqual(localLock(null, 0), { locked: false, waiting: false });
  assert.deepEqual(localLock({ phase: "posting" }, 0), { locked: true, waiting: false });
  assert.equal(localLock(polling("running", 10 * MIN), 1_000_000).locked, true);
  assert.equal(localLock(polling("verifying", 10 * MIN), 1_000_000).locked, true);
});

test("Check now: a run still queued after 45 s releases the button, so a down worker cannot lock it", () => {
  assert.equal(localLock(polling("queued", QUEUED_RELEASE_MS - 1), 1_000_000).locked, true);
  assert.deepEqual(localLock(polling("queued", QUEUED_RELEASE_MS), 1_000_000), { locked: false, waiting: true });
  const view = deriveView(inputs(midDrop, { local: polling("queued", 2 * QUEUED_RELEASE_MS, 5), now: 5 }));
  assert.equal(view.checkEnabled, true);
  assert.equal(view.waitingForWorker, true);
});

test("Check now: nothing holds it past 35 minutes or after the run ended", () => {
  assert.equal(localLock(polling("running", LOCK_CAP_MS), 1_000_000).locked, false);
  assert.equal(localLock(polling("failed", 1000), 1_000_000).locked, false);
  assert.equal(localLock(polling("succeeded", 1000), 1_000_000).locked, false);
});

test("Check now stays enabled for a run found on arrival or started elsewhere", () => {
  const { listing, output } = FIXTURES.stuck_running;
  assert.equal(deriveView(inputs({ listing, output }, { local: null })).checkEnabled, true);
});

test("a load that shows this tab's run finished clears the local run (even if the tab was hidden)", () => {
  const { listing } = FIXTURES.failed_latest; // latest run failed
  const id = (listing.latest_run as AgentRun).id;
  assert.equal(shouldClearLocal({ phase: "polling", id, startedAt: 0, status: "running" }, listing), true);
  assert.equal(shouldClearLocal({ phase: "polling", id: id - 5, startedAt: 0, status: "running" }, listing), true); // a newer run exists
  assert.equal(shouldClearLocal({ phase: "polling", id: id + 5, startedAt: 0, status: "running" }, listing), false);
  assert.equal(shouldClearLocal({ phase: "posting" }, listing), false);
  assert.equal(shouldClearLocal(null, listing), false);
  assert.equal(shouldClearLocal({ phase: "polling", id, startedAt: 0, status: "running" }, "missing"), false);
  const running = FIXTURES.stuck_running.listing;
  const rid = (running.latest_run as AgentRun).id;
  assert.equal(shouldClearLocal({ phase: "polling", id: rid, startedAt: 0, status: "running" }, running), false);
});

// ── Rows ────────────────────────────────────────────────────────────────────

function item(position: number, payload: Record<string, unknown>): OutputItem {
  return { id: position + 1, archetype: "status_item", position, payload: { source_refs: [], ...payload }, verification_status: "verified", verifier_note: null };
}
function runWith(items_total: number | null, agent_details?: Record<string, unknown>): AgentRun {
  return {
    id: 1, agent_id: "repo_progress_agent", status: "succeeded", trigger: "manual", from_cache: false, reused_run_id: null,
    verification_summary: items_total === null ? null : { items_total, items_dropped: 0, notes: [], agent_details },
    error: null, created_at: "2026-11-09T10:00:00", finished_at: "2026-11-09T10:01:00",
  };
}

test("rows: two items with one label are two positions", () => {
  const rows = buildRows({ run: runWith(2), items: [item(0, { label: "P2", detail: "a" }), item(1, { label: "P2", detail: "b" })] });
  assert.deepEqual(rows.rows.map((r) => r.kind), ["card", "card"]);
});

test("rows: a label is used for a lost item only when reported lines up with items_total", () => {
  const lined = buildRows({ run: runWith(3, { reported: [{ label: "A" }, { label: "B" }, { label: "C" }] }), items: [item(0, { label: "A" }), item(2, { label: "C" })] });
  assert.equal(lined.rows[1].label, "B");
  const off = buildRows({ run: runWith(3, { reported: [{ label: "A" }, { label: "B" }] }), items: [item(0, { label: "A" }), item(2, { label: "C" })] });
  assert.equal(off.rows[1].label, "item 2 of 3");
  const none = buildRows({ run: runWith(3), items: [item(0, { label: "A" }), item(2, { label: "C" })] });
  assert.equal(none.rows[1].label, "item 2 of 3");
});

test("rows: a missing summary or an inconsistent total still shows every verified item", () => {
  assert.equal(buildRows({ run: runWith(null), items: [item(0, { label: "A" }), item(3, { label: "D" })] }).total, 4);
  assert.equal(buildRows({ run: runWith(1), items: [item(0, { label: "A" }), item(1, { label: "B" })] }).total, 2);
  assert.deepEqual(buildRows(null), { rows: [], total: 0, lost: 0, notRepoWork: [] });
});

test("rows: an item with no state (the activity report) is a card with state null and no due text", () => {
  const rows = buildRows({ run: runWith(1), items: [item(0, { label: "Repository activity", detail: "3 commits" })] });
  const card = rows.rows[0];
  assert.equal(card.kind === "card" && card.state, null);
  assert.equal(card.kind === "card" && dueText(card.daysLeft), null);
});

test("rows: the tool steps of every ref are united", () => {
  const ev = (steps: number[]) => ({ evidence: { tool_steps: steps }, resource_item_id: 1 });
  const rows = buildRows({ run: runWith(1), items: [item(0, { label: "A", source_refs: [ev([3, 1]), ev([2, 3])] })] });
  const card = rows.rows[0];
  assert.deepEqual(card.kind === "card" && card.toolSteps, [1, 2, 3]);
});

test("due text: past is a phrase with no number, zero and one are worded", () => {
  assert.equal(dueText(-3), "past due, judged up to the due date");
  assert.doesNotMatch(dueText(-3) as string, /\d/);
  assert.equal(dueText(0), "due that day");
  assert.equal(dueText(1), "1 day left");
  assert.equal(dueText(12), "12 days left");
  assert.equal(dueText(undefined), null);
});

// ── Evidence, trace, time ───────────────────────────────────────────────────

test("evidenceOf: a full object, and never an exception for anything else", () => {
  const card = midDrop.output.items[0];
  const [first] = evidenceOf(card.payload);
  assert.equal(first.refreshed, true);
  assert.ok(first.commits.length > 0 && first.commits[0].changed.length > 0);
  assert.ok(first.toolSteps.length > 0);
  for (const bad of [{}, "text", null, undefined, 5, { source_refs: "x" }, { source_refs: [null, 3, "x", { evidence: "x" }, { evidence: null }] }]) {
    assert.deepEqual(evidenceOf(bad), []);
  }
  const wrong = evidenceOf({ source_refs: [{ evidence: { as_of: 5, days_left: "x", refreshed: "yes", commits: [{ line: 3 }, null, { line: "ok" }], quotes: "x", tool_steps: ["a", 2, null], log: [] } }] });
  assert.equal(wrong.length, 1);
  assert.deepEqual([wrong[0].asOf, wrong[0].daysLeft, wrong[0].refreshed, wrong[0].log], [undefined, undefined, undefined, undefined]);
  assert.deepEqual(wrong[0].commits, [{ line: "ok", changed: [], via: undefined }]);
  assert.deepEqual(wrong[0].toolSteps, [2]);
});

test("deadline refs are the ones with an excerpt and no evidence", () => {
  const refs = deadlineRefsOf(midDrop.output.items[0].payload);
  assert.ok(refs.length > 0 && refs.every((r) => typeof r.excerpt === "string"));
  assert.deepEqual(deadlineRefsOf({ source_refs: [{ resource_item_id: 1, excerpt: "x", evidence: {} }, { resource_item_id: "1", excerpt: "x" }] }), []);
});

test("traceRowsFor: the union of steps in trace order; steps that are not in the trace are ignored", () => {
  const calls = midDrop.toolcalls as ToolCall[];
  const { cited, rest } = traceRowsFor(calls, [2, 99]);
  assert.deepEqual(cited.map((c) => c.step), [2]);
  assert.deepEqual(rest.map((c) => c.step), calls.filter((c) => c.step !== 2).map((c) => c.step));
  assert.deepEqual(traceRowsFor(calls, []).cited, []);
});

test("parseServerTime treats a naive timestamp as UTC and respects an offset", () => {
  assert.equal(parseServerTime("2026-11-08T12:00:00"), Date.UTC(2026, 10, 8, 12));
  assert.equal(parseServerTime("2026-11-08T12:00:00Z"), Date.UTC(2026, 10, 8, 12));
  assert.equal(parseServerTime("2026-11-08T12:00:00+02:00"), Date.UTC(2026, 10, 8, 10));
  assert.ok(Number.isNaN(parseServerTime("not a time")));
});

test("daysOld compares UTC dates, whatever the local zone is", () => {
  const lateEvening = Date.UTC(2026, 10, 9, 23, 0); // the 9th in UTC, already the 10th in Auckland
  assert.equal(daysOld("2026-11-09", lateEvening), 0);
  assert.equal(daysOld("2026-11-06", lateEvening), 3);
  assert.equal(daysOld("2026-11-09", Date.UTC(2026, 10, 10, 0, 1)), 1);
  assert.equal(daysOld("garbage", lateEvening), null);
});

// ── Lookups keyed by outside text ───────────────────────────────────────────

test("lookups by outside text are neutral for anything unknown, including inherited names", () => {
  for (const odd of ["constructor", "__proto__", "toString", "hasOwnProperty", "", "ON_TRACK"]) {
    assert.equal(stateTone(odd), "neutral", odd);
    assert.equal(traceTone(odd), "neutral", odd);
  }
  assert.equal(stateTone("on_track"), "good");
  assert.equal(stateTone("behind"), "bad");
  assert.equal(stateTone(null), "neutral");
  assert.equal(traceTone("refused"), "warn");
  assert.equal(traceTone("error"), "bad");
});

test("argsText never throws", () => {
  assert.equal(argsText({ n: 20 }), '{"n":20}');
  const circular: Record<string, unknown> = {};
  circular.self = circular;
  assert.equal(typeof argsText(circular), "string");
  assert.equal(argsText(undefined), "");
});

// ── Added after the mutation checks: two rules the first tests did not pin ───

test("deriveView disables Check now while this tab's own run is posting or running, and only then", () => {
  const view = (local: LocalRun | null, now = 1_000_000) => deriveView(inputs(midDrop, { local, now }));
  assert.equal(view({ phase: "posting" }).checkEnabled, false);
  assert.equal(view(polling("running", 10 * MIN)).checkEnabled, false);
  assert.equal(view(polling("verifying", 10 * MIN)).checkEnabled, false);
  assert.equal(view(polling("queued", 5_000)).checkEnabled, false); // the first 45 s, whatever the worker does
  assert.equal(view(null).checkEnabled, true);
  assert.equal(view(polling("succeeded", 1000)).checkEnabled, true);
});

test("the age warning is driven by the oldest as_of among the cards", () => {
  const output = clone(midDrop.output);
  const last = output.items[output.items.length - 1].payload.source_refs.find((r) => r.evidence);
  assert.ok(last && last.evidence);
  last.evidence.as_of = "2026-11-05"; // a LATER card is older than the rest (all others: 2026-11-09)
  const view = deriveView(inputs({ listing: midDrop.listing, output }, { now: finished(output) + 2 * DAY }));
  assert.match(text(view), /as of 2026-11-05 \(6 days ago\)/);
  assert.doesNotMatch(text(view), /as of 2026-11-09/);
});

test("a check this tab is following puts the page in flight even though the listing has not been reloaded", () => {
  // the listing still says the last run succeeded; this tab has just started another
  const running = deriveView(inputs(midDrop, { local: polling("running", 10_000, finished(midDrop.output) + MIN), now: finished(midDrop.output) + MIN }));
  assert.equal(running.phase, "in_flight");
  assert.equal(running.cardsAre, "previous");
  assert.match(text(running), /Checking \(running\)\. Showing the previous check until it finishes/);
  assert.equal(running.checkEnabled, false);

  const posting = deriveView(inputs(midDrop, { local: { phase: "posting" } }));
  assert.equal(posting.phase, "in_flight");
  assert.equal(posting.cardsAre, "previous");
  assert.match(text(posting), /Starting a check/);

  // released after 45 s queued: still in flight (the run exists), button enabled, says why
  const queued = deriveView(inputs(midDrop, { local: polling("queued", 2 * QUEUED_RELEASE_MS, finished(midDrop.output) + MIN), now: finished(midDrop.output) + MIN }));
  assert.equal(queued.phase, "in_flight");
  assert.equal(queued.checkEnabled, true);
  assert.match(text(queued), /Still waiting for the worker/);

  // a finished local run no longer counts: the listing decides
  const done = deriveView(inputs(midDrop, { local: polling("succeeded", 1000, finished(midDrop.output) + MIN), now: finished(midDrop.output) + MIN }));
  assert.equal(done.phase, "current");
  // a first-ever check: no cards to label, but it is still in flight
  const first = deriveView(inputs(FIXTURES.never_run, { local: polling("queued", 1000, Date.UTC(2026, 10, 9, 15)), now: Date.UTC(2026, 10, 9, 15) }));
  assert.equal(first.phase, "in_flight");
  assert.equal(first.cardsAre, "none");
});

test("banner text from outside is left raw, so the page can mark it once as a styled element", () => {
  const { listing, output } = FIXTURES.failed_latest;
  const hostile = clone(listing);
  (hostile.latest_run as AgentRun).error = "crash \u202E here \u27E6U+202E\u27E7 typed";
  const failed = deriveView(inputs({ listing: hostile, output }));
  const banner = failed.banners.find((b) => b.id === "failed");
  assert.ok(banner && banner.text.includes("\u202E")); // the real character is still there to be marked
  assert.ok(!banner.text.includes("\u27E6U+202E\u27E7 typed") || banner.text.indexOf("\u27E6") === banner.text.lastIndexOf("\u27E6")); // and nothing was flattened into a lookalike
  assert.equal(banner.text.split("\u27E6").length - 1, 1); // only the typed one
  const loadError = deriveView({ ...inputs(midDrop), listing: null, output: null, listingError: "bad \u2067 gateway" });
  assert.ok(loadError.banners[0].text.includes("\u2067"));
});
