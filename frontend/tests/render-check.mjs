// Server-render the Assignment Tracker from the typed fixtures and assert on the HTML.
//
//   node frontend/tests/render-check.mjs
//
// Not a browser: no clicks, no layout, no polling. It checks that every captured state
// renders without throwing and says what docs/plan-assignment-tracker.md says it says,
// and that hostile text stays text. It bundles the real page with esbuild (present only
// because Vite depends on it, so it may not resolve after a dependency change) into a
// temporary directory, and needs no other dependency. Local check only; CI does not run it.
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const FRONT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..").replaceAll("\\", "/");
const { build } = createRequire(FRONT + "/package.json")("esbuild");
const WORK = fs.mkdtempSync(path.join(os.tmpdir(), "tracker-render-"));
const OUT = path.join(WORK, "render_bundle.mjs");

const entry = `
import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { TrackerBody } from "${FRONT}/src/pages/AssignmentTracker";
import { FIXTURES } from "${FRONT}/src/lib/trackerFixtures";
import { deriveView, parseServerTime } from "${FRONT}/src/lib/tracker";
import { TimelineItemView } from "${FRONT}/src/archetypes/TimelineItemView";
import { CardItemView } from "${FRONT}/src/archetypes/CardItemView";
import { QaItemView } from "${FRONT}/src/archetypes/QaItemView";
import { StatusItemView } from "${FRONT}/src/archetypes/StatusItemView";
import { TextBlockView } from "${FRONT}/src/archetypes/TextBlockView";

const VIEWS = { timeline: TimelineItemView, card: CardItemView, qa: QaItemView, status: StatusItemView, text: TextBlockView };
export function renderView(name, payload) {
  return renderToStaticMarkup(createElement(VIEWS[name], { payload: { source_refs: [], ...payload } }));
}

export { FIXTURES };
export function render(scenario, { output, listing, local = null, openAll = true, now, lastGood = null, listingError = null, outputError = null, previousCount = 0, reloaded = false, actionError = null, traces: tracesOverride = null } = {}) {
  const base = FIXTURES[scenario];
  const out = output === undefined ? base.output : output;
  const lst = listing === undefined ? base.listing : listing;
  const finished = out && out.run ? parseServerTime(out.run.finished_at ?? out.run.created_at) : Date.UTC(2026, 10, 9, 15);
  const view = deriveView({ listing: lst, output: out, listingError, outputError, lastGood, previousCount,
    reloadedForMismatch: reloaded, local, now: now ?? finished + 60000 });
  const traces = new Map();
  for (const [name, f] of Object.entries(FIXTURES)) {
    if (f.toolcalls && f.listing.latest_run) traces.set(f.listing.latest_run.id, f.toolcalls);
  }
  if (tracesOverride) for (const [id, rows] of tracesOverride) traces.set(id, rows);
  const outId = out && out.run ? out.run.id : null;
  const labels = new Set(view.rows.filter((r) => r.kind === "card").map((r) => r.label));
  const details = out && out.run && out.run.verification_summary ? out.run.verification_summary.agent_details : null;
  const repos = details && Array.isArray(details.repos) ? details.repos.map((r) => ({ repo: r.repo, title: r.title, refreshed: r.refreshed, stopped: r.stopped, calls: r.calls })) : [];
  return renderToStaticMarkup(createElement(TrackerBody, {
    view, repos, traces, outputRunId: outId, open: openAll ? labels : new Set(), showAllTrace: false, actionError,
    onToggle() {}, onShowAll() {}, onCheck() {},
  }));
}
`;
const entryFile = path.join(WORK, "render_entry.tsx");
fs.writeFileSync(entryFile, entry);
await build({
  entryPoints: [entryFile], bundle: true, platform: "node", format: "esm", outfile: OUT,
  jsx: "automatic", nodePaths: [path.join(FRONT, "node_modules")], logLevel: "error",
  banner: { js: "import { createRequire } from 'module'; const require = createRequire(import.meta.url);" },
});
const { render, renderView, FIXTURES } = await import(pathToFileURL(OUT).href + "?" + Date.now());

const text = (html) => html.replace(/<[^>]+>/g, " ").replace(/&#x27;/g, "'").replace(/&quot;/g, '"').replace(/&amp;/g, "&").replace(/\s+/g, " ").trim();
let failed = 0;
function check(name, ok, detail = "") {
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${ok ? "" : "  -> " + detail}`);
  if (!ok) failed++;
}
const clone = (v) => JSON.parse(JSON.stringify(v));

for (const name of Object.keys(FIXTURES)) {
  const html = render(name);
  const t = text(html);
  console.log(`\n== ${name}: ${html.length} bytes\n   ${t.slice(0, 600)}`);
}

console.log("\n--- assertions ---");
let html = render("mid_drop"), t = text(html);
check("mid_drop: cards for the verified items", /Search milestone — 2026-11-12/.test(t) && /Report milestone/.test(t) && /Warm-up exercise/.test(t));
check("mid_drop: the lost item is a plain row with its label only", /Planner milestone — 2026-11-14 was left out: it could not be verified/.test(t));
check("mid_drop: the judge's reason is not on the page", !/The evidence does not show this work/.test(t));
check("mid_drop: the lost item has no state chip (no 'on_track' beside Planner)", !/Planner milestone[^.]{0,80}on_track/.test(t));
check("mid_drop: not-repo-work line is worded as unchecked", /The model classified 1 of 6 deadline\(s\) as not repository work \(not checked\): Course survey/.test(t));
check("mid_drop: a past item says 'past due' and never a negative number", /past due, judged up to the due date/.test(t) && !/-\d+ days? left/.test(t));
check("mid_drop: as-of date shown", /as of 2026-11-09/.test(t));
check("mid_drop: evidence section shows commit text from the repository, boxed and labelled", /from the repository/.test(t) && /Search: breadth-first frontier/.test(t));
check("mid_drop: changed paths shown", /changed: src\/search\.py/.test(t));
check("mid_drop: the downgraded item says refused, with no state chip text for the suggestion", /A status was refused: the model suggested\s+upcoming\s*\(\s*the due date has passed\s*\)/.test(t));
check("mid_drop: tool calls behind the card", /Tool calls behind this card \(\d+ of \d+\)/.test(t) && /git_log/.test(t));
check("mid_drop: the whole-run trace section", /Tool-call trace/.test(t) && /The check shown \(run \d+\)/.test(t));
check("mid_drop: schedule excerpt offered through SourceRefs", /From the schedule/.test(t));
check("mid_drop: Check now is enabled", /<button[^>]*>Check now<\/button>/.test(html) && !/disabled=""[^>]*>Check now/.test(html));
check("mid_drop: 'previous check' is not claimed for a current run", !/previous check/.test(t));
check("mid_drop: age warning is absent on the same day", !/These statuses are as of/.test(t));

html = render("mid_drop", { now: Date.UTC(2026, 10, 12, 12) });
check("old statuses: the age warning appears 3 days on", /These statuses are as of 2026-11-09 \(3 days ago\)/.test(text(html)));

html = render("failed_latest"); t = text(html);
check("failed_latest: error banner and 'previous check' label", /The latest check failed: worker crashed while verifying/.test(t) && /These cards are from the previous check/.test(t));
check("failed_latest: both traces offered", /The check shown \(run \d+\)/.test(t) && /The check that failed \(run \d+\)/.test(t));
check("failed_latest: the failed run's trace rows are on the page", /read_file/.test(t));

html = render("stuck_running"); t = text(html);
check("stuck_running: follows the run, button enabled, cards labelled previous", /A check started .* is running/.test(t) && /previous check/.test(t) && /<button[^>]*>Check now<\/button>/.test(html));

html = render("stuck_running", { local: { phase: "polling", id: FIXTURES.stuck_running.listing.latest_run.id, startedAt: Date.UTC(2026, 10, 9, 20, 0), status: "running" }, now: Date.UTC(2026, 10, 9, 20, 0, 30) });
check("own running check: button disabled and says Checking…", /disabled=""[^>]*>Checking…/.test(html));

html = render("never_run", { now: Date.UTC(2026, 10, 9, 15) }); t = text(html);
check("never_run: a prompt, no cards, no stale banner", /No check yet/.test(t) && !/Inputs changed/.test(t));

html = render("not_refreshed"); t = text(html);
check("not_refreshed: chip and 'last successful fetch' wording", /clone not refreshed/.test(t) && /from the last successful fetch/.test(t));

html = render("activity_dropped"); t = text(html);
check("activity_dropped: 'all lost', not 'nothing to show'", /1 of 1 item\(s\) could not be verified, so there is nothing to show/.test(t) && !/Nothing to show for this check/.test(t));
check("activity_dropped: the judge's reason is not shown", !/does not support the count/.test(t));

html = render("empty", { previousCount: 5 }); t = text(html);
check("empty: nothing to show, why, and what it showed before", /Nothing to show for this check/.test(t) && /No git repository has files tagged project-code/.test(t) && /previous check showed 5/.test(t));

html = render("mid_drop", { listing: null, output: null, listingError: "502 Bad Gateway", lastGood: FIXTURES.mid_drop.output });
t = text(html);
check("load error: says so, keeps the last cards labelled, no 'never run'", /Could not load the latest check: 502 Bad Gateway/.test(t) && /Could not refresh/.test(t) && !/No check yet/.test(t));

html = render("mid_drop", { listing: "missing", output: null, outputError: "404" }); t = text(html);
check("agent missing: says not installed", /not installed/.test(t));

html = render("mid_drop", { actionError: "422 Unprocessable: bad request" }); t = text(html);
check("a failed Check now POST shows its error and the button stays enabled", /422 Unprocessable/.test(t) && /<button[^>]*>Check now<\/button>/.test(html));

// ── hostile text ──
const hostile = clone(FIXTURES.mid_drop);
const bad = hostile.output.items[0];
bad.payload.label = "Search \u202Emilestone</button><script>alert(1)</script> — 2026-11-12";
bad.payload.detail = "<img src=x onerror=alert(1)> [on_track] \u202E\u200B\u200B javascript:alert(1)";
for (const ref of bad.payload.source_refs) {
  if (ref.evidence) {
    ref.evidence.commits = [{ line: "abc1234 2026-11-09T10:00:00+00:00 <b>Eve</b>: \"><script>x</script>\u2028fake line", changed: ["a\u202Eb.py", "constructor"] }];
    ref.evidence.quotes = [{ path: "../../etc/passwd\u0000", text: "\u27E6U+202E\u27E7 typed lookalike" }];
  }
}
hostile.output.run.verification_summary.notes.push("note with <script>alert(2)</script> and \u202E");
hostile.output.items[1].payload.state = "constructor";
html = render("mid_drop", { output: hostile.output, listing: hostile.listing });
t = text(html);
check("hostile: no script element or injected tag reaches the HTML", !/<script/i.test(html) && !/<img/i.test(html) && !/<b>/i.test(html));
check("hostile: the markup text is shown as text", /&lt;script&gt;alert\(1\)&lt;\/script&gt;/.test(html));
check("hostile: bidi and invisible characters become styled markers", /U\+202E/.test(html) && /U\+200B U\+200B/.test(html) && /U\+2028/.test(html) && /U\+0000/.test(html));
check("hostile: a typed marker lookalike stays ordinary text", /⟦U\+202E⟧ typed lookalike/.test(t));
check("hostile: no attribute carries outside text (no onerror/javascript: in any attribute)", !/\s(onerror|onclick|href|style)="[^"]*(alert|javascript)/i.test(html));
check("hostile: an unknown state ('constructor') still renders", /constructor/.test(t));

// ── more hostile text: the repository's title, trace rows and a run's error ──
const outId = FIXTURES.mid_drop.output.run.id;
const hostileTrace = [
  { id: 1, step: 1, name: "constructor", args: { path: "<img src=x onerror=alert(1)>", "__proto__": "x" }, status: "__proto__", result_preview: "<script>alert(3)</script>\u202E\u200B\u200B end\r\nnext line", created_at: "2026-11-09T20:00:00" },
  { id: 2, step: 2, name: "read_file\u2068", args: {}, status: "<b>ok</b>", result_preview: "", created_at: "2026-11-09T20:00:01" },
];
const hostileRepo = clone(FIXTURES.mid_drop);
hostileRepo.output.run.verification_summary.agent_details.repos[0].title = "Repo <script>alert(2)</script>\u2067";
html = render("mid_drop", { output: hostileRepo.output, listing: hostileRepo.listing, traces: new Map([[outId, hostileTrace]]) });
t = text(html);
check("hostile repo title: shown as text, with a marker", /Repository 1 \(\s*Repo &lt;script&gt;alert\(2\)&lt;\/script&gt;/.test(html.replace(/<span[^>]*>/g, "").replace(/<\/span>/g, "")) || /Repo &lt;script&gt;/.test(html));
check("hostile repo title: no script element, and the bidi character is marked", !/<script/i.test(html) && /U\+2067/.test(html));
check("hostile trace row: the page renders, with the markup as text", /&lt;img src=x onerror=alert\(1\)&gt;/.test(html) && /&lt;script&gt;alert\(3\)&lt;\/script&gt;/.test(html));
check("hostile trace row: no injected element and no attribute from the outside text", !/<img/i.test(html) && !/<script/i.test(html) && !/<b>ok<\/b>/.test(html));
check("hostile trace row: bidi and zero-width are marked, CRLF is a plain newline", /U\+202E/.test(html) && /U\+200B U\+200B/.test(html) && !/\r/.test(html));
check("hostile trace row: 'constructor' tool and '__proto__' status render neutrally", /constructor/.test(t) && /__proto__/.test(t));
check("hostile trace row: the tool name's bidi character is marked", /U\+2068/.test(html));

const failedHostile = clone(FIXTURES.failed_latest);
failedHostile.listing.latest_run.error = "<script>alert(4)</script> \u202E boom";
html = render("failed_latest", { listing: failedHostile.listing, output: failedHostile.output });
check("hostile run error: shown as text with a marker, no element", /&lt;script&gt;alert\(4\)&lt;\/script&gt;/.test(html) && /U\+202E/.test(html) && !/<script/i.test(html));

html = render("mid_drop", { traces: new Map([[outId, "error"]]) });
check("a trace that could not be loaded says so", /The trace could not be loaded/.test(text(html)));

// ── this tab's own check, in each of its states ──
const own = (status, ageMs) => ({ local: { phase: "polling", id: 77, startedAt: Date.UTC(2026, 10, 9, 20, 0, 0), status }, now: Date.UTC(2026, 10, 9, 20, 0, 0) + ageMs });
const withLatest = (status) => { const l = clone(FIXTURES.mid_drop.listing); l.latest_run = { ...l.latest_run, id: 77, status, finished_at: null }; return l; };
html = render("mid_drop", { listing: withLatest("queued"), ...own("queued", 60_000) }); t = text(html);
check("waiting for the worker: says so and the button is enabled", /Still waiting for the worker/.test(t) && /<button[^>]*>Check now<\/button>/.test(html) && /previous check/.test(t));
html = render("mid_drop", { listing: withLatest("running"), ...own("running", 60_000) }); t = text(html);
check("own run is running: 'Checking…' disabled, cards labelled previous", /disabled=""[^>]*>Checking…/.test(html) && /Checking \(running\)/.test(t) && /previous check/.test(t));
html = render("mid_drop", { local: { phase: "posting" } }); t = text(html);
check("posting: 'Starting a check', disabled, cards labelled previous", /Starting a check/.test(t) && /disabled=""[^>]*>Checking…/.test(html) && /previous check/.test(t));
html = render("mid_drop", { listing: withLatest("running"), local: null }); t = text(html);
check("a run started elsewhere: followed in a note, the button stays enabled", /A check started .* is running/.test(t) && /<button[^>]*>Check now<\/button>/.test(html));


// ── a real marker is a styled element; a typed one stays ordinary text ──────
const noted = clone(FIXTURES.mid_drop);
noted.output.run.verification_summary.notes.push("real: a\u2069b", "typed: c\u27E6U+2069\u27E7d");
html = render("mid_drop", { output: noted.output, listing: noted.listing });
const styled = (code) => new RegExp('<span class="[^"]*fuchsia[^"]*">' + code + "</span>");
check("a note: a real bidi character is drawn as a styled marker element", styled("U\\+2069").test(html));
check("a note: a typed marker lookalike is plain text, not a styled element", /typed: c<\/span><span>\u27E6U\+2069\u27E7d|typed: c\u27E6U\+2069\u27E7d/.test(html.replace(/<\/?span[^>]*>/g, "")) && !styled("\u27E6U\\+2069\u27E7").test(html));
const failedMarker = clone(FIXTURES.failed_latest);
failedMarker.listing.latest_run.error = "crash \u2067 here";
html = render("failed_latest", { listing: failedMarker.listing, output: failedMarker.output });
check("a run's error: its bidi character is a styled marker element", styled("U\\+2067").test(html));


// ── the five shipped archetype views: hostile text is marked, ordinary text is unchanged ──
// Each field gets its own bidi character, so a view that stops guarding one field is not
// hidden by another that still does.
const BIDI_CODES = [0x202a, 0x202b, 0x202c, 0x202d, 0x202e, 0x2066, 0x2067, 0x2068, 0x2069];
const evilText = (i) => `<b>x</b>${String.fromCodePoint(BIDI_CODES[i])} end`;
const codeOf = (i) => "U+" + BIDI_CODES[i].toString(16).toUpperCase();
const stylesMarker = (html, i) => new RegExp('<span class="[^"]*fuchsia[^"]*">' + codeOf(i).replace("+", "\\+") + "</span>").test(html);
const VIEW_CASES = {
  timeline: { payload: { date: evilText(0), title: evilText(1), description: evilText(2) }, fields: 3 },
  card: { payload: { front: evilText(0), back: "plain" }, fields: 1 },
  qa: { payload: { question: evilText(0), choices: [evilText(1), evilText(2)], correct_index: 0 }, fields: 3 },
  status: { payload: { label: evilText(0), state: evilText(1), detail: evilText(2) }, fields: 3 },
  text: { payload: { heading: evilText(0), body: evilText(1) }, fields: 2 },
};
for (const [name, { payload, fields }] of Object.entries(VIEW_CASES)) {
  const out = renderView(name, payload);
  let marked = true;
  for (let i = 0; i < fields; i++) marked = marked && stylesMarker(out, i);
  check(`${name} view: every field's hostile character is a styled marker`, marked, text(out));
  check(`${name} view: markup in the text stays text`, /&lt;b&gt;x&lt;\/b&gt;/.test(out) && !/<b>x/.test(out));
}
const PLAIN = { timeline: { date: "2026-11-10", title: "Course survey", description: "Due soon" }, status: { label: "Search milestone", state: "on_track", detail: "Done" }, text: { heading: "Week 3", body: "Line one\r\nLine two" } };
for (const [name, payload] of Object.entries(PLAIN)) {
  const out = renderView(name, payload);
  check(`${name} view: ordinary text shows as before, with no marker`, !/fuchsia/.test(out) && Object.values(payload).every((v) => text(out).includes(v.replace("\r\n", "\n").split("\n")[0])), text(out));
}

console.log(failed ? `\n${failed} FAILED` : "\nall passed");
fs.rmSync(WORK, { recursive: true, force: true });
process.exit(failed ? 1 : 0);
