# Plan: T5 Assignment Tracker page (revision 4)

Status: **implemented; needs a person to look at it in a browser (section 11).** Branch: `feature/assignment-tracker-page`.
Owner: Brady Melott. Reviewer on the MR: Hriday Thakkar.

This document is meant to be read cold. File paths are relative to the repo
root. It covers the page only (schedule row "Assignment Tracker page: card per
assignment, tool-call trace, check now", due 2026-11-14). The agent it presents,
`repo_progress_agent`, is merged; `docs/repo-progress-agent.md` and
`docs/plan-repo-progress.md` §9 describe what it produces.

History. Revision 1 and 2 were each reviewed by someone who ran the real
orchestrator against the plan's claims. Revision 2 removed the unverified state and
judge reason from lost items, stopped relying on `stale` for age, counted lost
items, and made the state table a pure function. Revision 3 answers the second
review:

- **Check now is never disabled by a run this tab did not start** (§4.2). Revision 2
  could leave the one graded button dead for up to an hour behind a run from
  another tab, or a queue with no worker. The button is locked only from this tab's
  own click to its own run's end, by a ref (a double click cannot send two POSTs).
- **A status mismatch can no longer show a wrong card as current**: when the latest
  run succeeded, its id (or `reused_run_id`) must match the output's run, else the
  page reloads once (§4.2).
- **A tab left open no longer shows old cards as current**: a clock tick and a
  reload on focus (§4.2).
- **`not_repo_work` is the model's unverified claim** and is worded as such (§4.3);
  **a past deadline never shows a bare green chip or a negative number** (§3);
  **`downgraded.proposed` is a refused suggestion, not a state** (§4.4).
- **The state table is complete**: load failure, a missing agent, an unknown run
  status, items with no `state`, items lost with no cards, and a banner priority
  order (§3.1).
- **Time handling is corrected**: age is judged in UTC against the server's `as_of`,
  the "last check" time is the output run's, the "stuck" wording is a hint at the
  30-minute job limit and gates nothing (§3, §4.1).
- **Display hygiene is broader** (§4.5): a Unicode-category set, every outside
  string, `Map` lookups, and a note on the shared `SourceRefs` component.
- **The verification plan includes what CI runs** (§6): ruff, the full pytest suite,
  `tsc`, secret detection; fixtures are typed so `tsc` catches drift, and are built
  from a throwaway repository and scanned before commit.
- **No agent code changes** (§5): the one backend edit is a pinning test.

Revision 4 answers a short third review that tested only what revision 3 added:

- **A failed POST can no longer leave Check now dead**, and **a worker that is down
  no longer locks it for 35 minutes** (§4.2).
- **The poll loop is time-boxed and survives a hidden tab**; the local run clears
  itself when a load shows it finished; the page reloads every minute while visible
  (§4.2).
- **`deriveView` lists every input it needs** (§4.1), and a terminal local run is
  dropped rather than kept beside a newer result.
- **An unreadable `as_of` falls back to the run's `finished_at`, then to "age
  unknown"** (§3.1).
- **`displayParts` keeps ordinary text intact** (CRLF, emoji, Persian) and marks the
  dangerous characters with styled elements, not typeable text (§4.5).
- **The two-time-zone test checks that the zone it asked for is the zone it got**
  (§6), and the "agent not installed" versus "load error" priority is stated.

## 1. The task

`instructions.md` T5 and `rubric.md` R7 (last criterion):

> A dedicated page: one card per tracked assignment, expandable detail that
> includes the run's tool-call trace (`GET /api/runs/{run_id}/tool-calls`), and a
> **check now** button that forces a fresh run.

Graders run the application against a staff-provided repository and look at the
traces it produces, so the page has to be right when the data is awkward (a failed
latest run, an empty result, dropped items, a worker that is down), not only on a
good run, and **Check now must work whenever it is pressed**.

## 2. What the backend gives (read from the code and confirmed by running it)

| Need | Source | Notes |
|---|---|---|
| Latest verified output | `GET /api/agents/repo_progress_agent/output` (`api.agentOutput`) | The **latest succeeded** run and its **verified** items only. A dropped item is absent. After a failed run it still returns the older run. A run that succeeds with no items (every clone failed, no local clone) has `items_total` 0 and **no** `agent_details`, and replaces the older run here. |
| The newest run of any status | `GET /api/agents` (`api.agents`) | `latest_run` (`queued`/`running`/`verifying`/`succeeded`/`failed`, `error`, `created_at`, `finished_at`, `from_cache`, `reused_run_id`) and `stale`. |
| Force a run | `POST /api/agents/{id}/runs {payload: null, force: true}` (`api.triggerRun`) | The agent is not cacheable; `force` is sent so the button stays correct if that changes. |
| Poll a run | `GET /api/runs/{id}` (`api.run`) | There is no `started_at` on a run. |
| The trace | `GET /api/runs/{id}/tool-calls` | `[{id, step, name, args, status, result_preview, created_at}]`; `status` is `ok`, `not_allowed`, `refused` or `error`; `args` is an object; a `not_allowed` row records the model's own tool name. A failed run has rows. No client function exists yet. |
| What the agent recorded | `run.verification_summary` | `items_total`, `items_dropped`, `notes` (the verifier's notes for dropped items first, in position order, then the agent's) and `agent_details`: `repos`, `reported` (`label`, `state` of each item the agent meant to emit, **after** its own downgrade; a dropped item still reads `on_track`), `not_repo_work` (the model's `repo_work: false` choice, never seen by the verifier), `dropped_cites`, `dangling_refs`, `ignored_duplicates`, `unreadable_dates`. The "Repository activity" fallback returns before `reported` and `not_repo_work` are set. |
| Per-item data | `payload` of a `status_item` | `label`, `detail`, optional `state` (absent only for the activity fallback), `source_refs`. |
| Which refs an item has | `repo_progress_agent._build_item` | `on_track`: one ref with `evidence` per repo that supplied a commit or quote; every other state: one per tracked repo; the activity item: one per repo with a log. Non-`unavailable` items also carry the Deadline item's refs (`excerpt`). A card can have several refs, so several `tool_steps` lists. |
| Evidence shape | `docs/repo-progress-agent.md`, `_evidence` | `repo`, `as_of` (the server's `date.today()`, a UTC date in compose), `due`, `days_left` (**as of the run**, negative when past), `window`, `ref`, `head_sha`, `refreshed`, `log`, `commits` [{`line`, `changed`, `via?`}], `quotes`, `files?`, `tool_steps`, `downgraded?` {`proposed`, `reason`}. The activity item omits `due` and `days_left`. |

`stale` is true for a never-run agent and for a failed run with no output, and false
after a good run on unchanged inputs however old, and with a stuck `running` row.
It sees the repository only as of the last ingestion. It is a hint that inputs
changed, not about age and not about new commits. `mcp_server` never returns
`agent_details`.

Frontend facts: no test runner; CI's `frontend-typecheck` runs `npx tsc --noEmit`
on `node:20` (strict, `noUnusedLocals`, `include: ["src"]`); `pages/CatchUp.tsx` is
the pattern for polling and banners (but see 3.1: it shows "No catch-up yet" beside
an error); `pages/Quiz.tsx` formats naive server timestamps as UTC.

## 3. The page

Route `/assignments`, nav link "Assignments" after Catch-Up, file
`frontend/src/pages/AssignmentTracker.tsx`.

```
Assignment progress                                   [ Check now ]
What the team's repository shows for each deadline.   last check 11/8, 9:41 PM

  [warn: These statuses are as of 2026-11-06 (3 days ago). Check now to refresh.]
  [warn: Inputs changed since this check (resources, tags or deadlines).]
  [banner: notes from the run (skips, refresh failures, caps)]

  ▸ SecretStore implementation — 2026-11-08  [on_track]    as of 2026-11-08 · due that day
  ▸ Run tool loop — 2026-11-10  [unavailable] [clone not refreshed]  as of 2026-11-08 · 2 days left
  ▸ Past thing — 2026-11-05  [on_track]  past due, judged up to the due date
  ▾ Staleness propagation — 2026-11-09  [on_track]   as of 2026-11-08 · 1 day left
      <detail, in a "from the repository" box>
      ── What was cited ──  commits (with the paths they changed), quotes
      ── What was searched ── (every repo the run tracked)
      ── Tool calls behind this card (3 of 8) ──   [ show the whole trace ]
  ✕ 2 of 8 items left out: could not be verified (positions 4 and 6)
  · The model classified 3 of 11 deadlines as not repository work (not checked):
    Check-in 2, Check-in 3, Final exam
```

Card header rules:

- **as of** is `evidence.as_of`, printed as the date string, with `days_left` as of
  that run: "N days left", "due that day", never recomputed from today. A live count
  can contradict the status beside it (an `upcoming` card needed more than 7 days left
  when it was made).
- **Past deadlines** (`days_left < 0`): the label "past due, judged up to the due
  date" next to the chip, and no number of days. `on_track` on a past item never
  appears as a bare green chip.
- **No `state`** (the activity fallback): no chip, the label "activity", and no
  due or days-left line (the evidence has neither).
- **`refreshed: false` on any evidence:** a chip "clone not refreshed", and the "as
  of" line reads "as of 2026-11-08 (from the last successful fetch)".
- The "last check" time in the header is the **output run's `finished_at`**, never
  `latest_run`'s: a newer failed run must not make old cards read as fresh.

### 3.1 States, and what each shows

The state is one pure function of `(output, listing, loadError, local run, now)`
(§4.1). Banners are shown in this order and de-duplicated: load error; latest run
failed; a check running or stuck; items lost or nothing to show; old statuses;
inputs changed (**not** while a run is in flight); the run's own notes.

| State | Condition | What the page shows |
|---|---|---|
| Loading | first fetch pending | A quiet placeholder; no "never run" text. |
| Load error | `/agents` failed, or `/output` failed while `/agents` lists the agent | An error banner and a retry; **no** "never run" or "no data" text, and no cards unless an earlier load succeeded (then the last good ones, labelled "could not refresh"). The button works. |
| Agent not installed | `/agents` **succeeded** and lacks `repo_progress_agent` (this wins over a 404 from `/output`) | "This agent is not installed in this backend." |
| Never run | `latest_run` is null | "No check yet", what it needs (a repository whose files are tagged `project-code`, and the Deadline agent's output), Check now. No stale banner. |
| Posting (this tab) | Check now was clicked and the POST has not returned | Button locked (a ref, so a double click cannot send two); a failed POST shows its error, clears the lock and leaves the page as it was. |
| Running (this tab) | the POST returned a run id and the run is `running` or `verifying` | Button locked while the worker is working, status text, cards labelled "previous check". The loop is time-boxed to 35 minutes, then unlocks with a message. |
| Waiting for a worker (this tab) | the run is still `queued` 45 s after the click | "Still waiting for the worker, is it running?" and the **button is enabled again**: another click queues another run behind it (harmless, one worker runs them in turn). The lock never outlives 45 s of `queued`. |
| Running (found on arrival, or another tab) | `latest_run` in flight, not this tab's | A note: "A check started N minutes ago is still running (status). Check now will queue another behind it." **The button stays enabled.** Cards labelled "previous check". After 30 minutes (the job limit) the wording becomes "may have stopped" (a hint; it gates nothing). |
| Failed, older good run | `latest_run` failed, output has a run | Error banner (`run.error`), the **older** cards labelled "previous check", and the **failed** run's trace. |
| Failed, no good run | `latest_run` failed, output has no run | The error banner and the failed run's trace. No stale banner. |
| Current | `latest_run.status` is exactly `succeeded` and its id (or `reused_run_id` if `from_cache`) equals the output run's id | Cards from the output's run. |
| Out of step | `succeeded` but the ids differ | Reload once; if still different, show the output's cards labelled "may be out of date". |
| Unknown status | any other string | A neutral note "unrecognised run status", cards labelled "previous check". Only an explicit `succeeded` is Current. |
| Current, nothing to show | succeeded, zero items, zero lost | The run's notes as banners ("No git repository has files tagged project-code", ...) and "Nothing to show". If this page already showed N cards in this session: "The previous check showed N". |
| Items lost, no cards | succeeded, `items_total` N, zero verified | "N of N items could not be verified" in the body (not "Nothing to show"). |
| Items lost, some cards | `items_total` greater than verified | One "left out" row per lost item (§4.3). Never silently fewer. |
| Old statuses | any cards, and the **oldest** `as_of` among them (else the output run's `finished_at`) is more than a UTC day before now | The warning in the mock, with Check now. If neither an `as_of` nor a `finished_at` can be read: "age unknown" instead of silence. |
| Inputs changed | `stale` true, a run to compare with exists, no run in flight | A warning worded for inputs ("resources, tags or deadlines"). It does not claim new commits exist; Check now fetches them. Suppressed when never run, failed with no good run, or running. |

A tab left open ticks `now` once a minute and calls `load()` every minute while
visible, and when the tab becomes visible or focused, so "old statuses" appears
without a click and a run that finished on another tab shows up. Between those
reloads a visible but unfocused window can lag by up to a minute; the MR says so.

## 4. Design

### 4.1 One pure module for the logic

`frontend/src/lib/tracker.ts`: no React, no `fetch`, `import type` for anything from
`api.ts`, explicit `.ts` import paths (Node can run it; `tsc` accepts it). It holds:

- `parseServerTime(s)`: naive timestamps are taken as UTC (append `Z` when there is no
  offset, as `Quiz.tsx` does). `finished_at` is `utcnow()`; `created_at` is the
  database's `func.now()`, UTC only if the database server is (it is in compose; the
  stack run compares it with the wall clock). It feeds only the 30-minute wording and
  the 35-minute loop, never the button.
- `deriveView(inputs)`: the table above, returning `{phase, cards, cardsAre:
  "current" | "previous" | "maybe-old", banners (ordered), checkEnabled, traceRunIds,
  lastCheck}`. Its inputs are exactly: the latest `output` and `listing` and any
  `loadError` per fetch; `lastGood` (the last output that loaded, kept apart from a
  failed fetch); `previousCount` (cards shown earlier in the session);
  `reloadedForMismatch` (so "reload once" is decidable); `local`, which is one of
  nothing, `posting`, or `{id, startedAt}` for a run this tab started (a terminal local
  run is **dropped**: its outcome is read from the listing's `latest_run`, so a stale
  failure banner cannot sit beside a newer success); and `now`. `checkEnabled` is false
  only while `local` is `posting`, or `running`/`verifying` for less than 35 minutes;
  it is true for `queued` after 45 s, for a run found on arrival, and in every other
  state.
- `buildRows(output)`: the join in 4.3.
- `evidenceOf(payload)`: a typed, defensive read of every `source_refs[].evidence`:
  fields optional, wrong types ignored, never throws.
- `traceRowsFor(calls, steps)`: takes the **union** of `tool_steps` over all of a
  card's refs; ignores steps that are not in the trace.
- `daysOld(asOf, now)`: whole UTC days between the server's `as_of` date string and
  `now` in UTC (not the browser's local date, which gives a false "old" east of UTC).
- `displayParts(s)`: see 4.5.
- Lookups keyed by outside text use a `Map` or `Object.hasOwn`, never `obj[key]`.

### 4.2 Loading, polling and Check now

`load()` fetches `agentOutput` and `agents()` together. If they disagree for one
response (a run finished between them), `deriveView` reports "Out of step" and
`load()` runs once more; the view never shows an old run's cards as current.

Check now is the graded control, so it is simple and always works:

1. A `useRef` flag is set synchronously on click (state would update too late for a
   double click). The click handler is `set ref; try { POST } catch { show the error }
   finally { clear the ref unless a run id came back }`: a POST that throws (500, 422,
   a network drop) never leaves the button dead;
2. `triggerRun(AGENT_ID, undefined, true)` returns the run;
3. polling is **time-boxed with `Date.now()` stamps, not a counter**: a hidden tab
   throttles timers to about one a minute, so a count would run for a day. It polls
   `api.run(id)` every 1.5 s while visible, polls immediately on `visibilitychange`, and
   gives up at 35 minutes. A poll error is retried up to three times, then the lock
   clears with an error banner and a `load()`;
4. whenever `load()` shows a terminal `latest_run` whose id is at least the local run's,
   the local run and the ref are cleared (a run that finished while the tab was hidden
   unlocks the button on the next load, not the next poll);
5. a run `queued` for 45 s re-enables the button (§3.1), so a worker that is down does
   not lock it; nothing else disables it: not another tab's run, not a run found on
   arrival, not a stale flag.

`CatchUp` reads only the output, so a failed run leaves old results with no sign of
failure, and it says "Everything shown was checked against the passage it cites".
The tracker does neither: its copy is "Each status was checked against the evidence it
cites; a check can still be wrong", because the verifier approves when either of two
judge calls says supported.

### 4.3 Cards, and the items that are not cards

The run says how many items it emitted (`items_total`) and which were verified
(`position` on each). For positions `0 .. N-1` (`N` is `items_total`; if the summary
is missing, the larger of the `reported` length and the highest verified position
plus one):

- a verified item at that position: a card;
- otherwise one row "left out: could not be verified". Its label is
  `reported[i].label` **only when `reported.length === items_total`**, else "item i+1
  of N". It shows nothing else: not a state (an unverified status must not reach the
  UI, and `reported[i].state` is the agent's after-downgrade value) and not the
  judge's reason (the MCP server withholds it for the same reason). The header says
  "2 of 8 left out".

This covers a dropped "Repository activity" item. Two deadlines with one title and
date are two positions.

Other `agent_details` use:

- `not_repo_work` is **the model's choice, not checked by anything**, so the line
  reads "The model classified K of M deadlines as not repository work (not checked):
  ..." (M = tracked + classified);
- `repos` feeds "what was searched" (every tracked repo: `refreshed`, how the loop
  `stopped`, calls);
- the agent's own notes `notes[items_dropped:]` are banners; the verifier's notes
  `notes[0:items_dropped]` are not shown.

### 4.4 The expanded detail

A card header is a `<button aria-expanded>`. Which cards are open is keyed by the
card's label (it carries the due date) and is reset whenever the output's run id
changes, so a different assignment cannot open after Check now. The panel shows, as
text:

- `detail`, in the "from the repository" box (4.5);
- **cited**, from the item's evidence refs: commits (hash, date, author, subject, the
  paths changed, `via`) and quotes (path, text). If `downgraded` is present it reads
  "A status was refused: the model suggested <state>. <reason>", **with no state chip**;
- **searched**, from `agent_details.repos` and the evidence: per repo, `repo N` and
  its title, `ref`, refreshed or not, the log (returned of `commit_count`, oldest to
  newest, covers the window or not, commits in the window), files listed and whether
  truncated. The refs of an `on_track` item cover only the repos it cited, so the list
  comes from `agent_details.repos`;
- the Deadline item's own excerpt through the existing `SourceRefs` modal, given
  **only** the Deadline refs (an `excerpt` and no `evidence`);
- **the tool calls behind this card**: the trace rows in the union of its refs'
  `tool_steps`, with a toggle for the whole trace. Each row: step, tool name, arguments
  (guarded `JSON.stringify`), a status badge (`ok` green, `not_allowed`/`refused`
  amber, `error` red, anything else neutral), and `result_preview` in a `<pre>`.

A "Show the whole trace" control sits in the page header too, for a card that cites no
call and for a failed run.

### 4.5 Hostile text

Repository, schedule, judge and model text is printed only as React text children or
`<pre>`: no `dangerouslySetInnerHTML`, no markdown, and in the page's own markup no
`href`, `className`, `style`, `id` or `title` built from it; React keys are
positions. React escaping does not stop everything, so:

- **`displayParts()` is applied to every string that comes from outside**: the card
  label, `detail`, commit lines, quotes, paths, tool names, trace arguments and
  previews, `run.error` and the run's notes (which embed schedule titles). It returns
  segments `{text, marked}`; the page renders a marked segment as a styled element
  (`<span class="marker">U+202E</span>`), so a marker typed into a repository file is
  ordinary text and cannot pass as one. What it marks:
  - **always**: the bidi controls (U+061C, U+200E/F, U+202A-E, U+2066-2069), controls
    in category `Cc` except `\t`, `\n` and `\r` (so C1 controls and U+0085), U+2028 and
    U+2029, and the whole tag block U+E0000-E007F (including its unassigned points);
  - **only in a run of two or more, or when a whole word is invisible**: the other
    default-ignorable characters (`\p{Default_Ignorable_Code_Point}`: zero-width
    space and joiners, variation selectors, soft hyphen, U+034F, the Hangul fillers
    U+115F/U+1160/U+3164/U+FFA0, U+180B-E, U+17B4/5, U+2060-2064, U+FEFF). A single
    joiner, selector or ZWNJ passes, because it is legitimate in emoji sequences
    (a family, a heart with a selector), Persian words and English words that
    contain a soft hyphen. The cost is that one lone invisible character inside a word
    is not flagged; the MR says so;
  - `\r\n` is normalised to `\n` first, so a quote from a Windows-authored file is not
    full of markers.
- Repository text sits in a visibly labelled "from the repository" container
  (monospace, bordered). The status chip is drawn only by the page and never inside the
  same element as outside text.
- Every lookup keyed by outside text (`state`, trace `status`, a tool name, an
  archetype) is a `Map` or `Object.hasOwn` with a neutral fallback (a `not_allowed` row
  records the model's own tool name, so `"constructor"` is reachable).
- Long values wrap (`break-words`, `min-w-0` in flex rows) and long previews scroll
  (`max-h`).
- **`SourceRefs` is shipped and shared and is not modified.** It sets `title={excerpt}`
  and prints excerpts and the cited item's content unfiltered; React escapes both. The
  page passes it only the Deadline refs, so repository evidence never goes through it.
  The residual (a schedule excerpt with a bidi character) is noted in the MR, not fixed
  here.

## 5. Files

New: `frontend/src/pages/AssignmentTracker.tsx`, `frontend/src/lib/tracker.ts`,
typed fixtures `frontend/src/lib/trackerFixtures.ts` (a `src/` file, so `tsc` checks
them against `api.ts`; nothing imports it, so Vite does not bundle it),
`frontend/tests/tracker.test.ts`, and a "The page" section in
`docs/repo-progress-agent.md`.

Edited: `frontend/src/App.tsx` (route, nav link), `frontend/src/lib/api.ts` (additive
only: `ToolCall`, `api.toolCalls(runId)`, types for what the page reads), `CLAUDE.md`
(the "Still unimplemented" line is stale: Catch-Up is merged; after this branch it
lists nothing).

**No change to the agent.** The count-based join (§4.3) already handles an activity
item that was dropped, so the activity fallback does not need a `reported` entry. One
backend **test** is added to `tests/unit/test_repo_progress_agent.py`: with a drop in
the middle of the list, positions 0 and 2 are verified and `notes[0]` is the dropped
item's note (the existing note-order test is the quiz agent's; the repo-progress tests
drop only the last item). It pins the order the page's "left out" rows rely on for
their count, not for any attribution.

Not touched: the archetype renderers, `StatusItemView`, the dashboard, `SourceRefs`,
CI.

## 6. Verification

What the CI jobs run, and so what a green MR needs (`.gitlab-ci.yml`): `python-lint`
(`ruff check` and `ruff format --check` on `backend/ tests/ mock_llm/`),
`frontend-typecheck` (`npx tsc --noEmit`), `backend-tests` (`pytest tests/ -q`),
`sast` and `secret_detection`. All five are run locally before the MR, including the
full pytest suite, because the branch adds a backend test.

1. **`npx tsc --noEmit`**, strict, including `lib/tracker.ts`, `lib/trackerFixtures.ts`
   and the page. The typed fixtures mean a change to `api.ts` types that the fixtures
   no longer match fails CI.
2. **Logic tests with Node's own runner, no dependency:**
   `node --experimental-strip-types --test "frontend/tests/*.test.ts"` (a glob; a bare
   directory fails to resolve; checked on Node 22.23). The test imports
   `../src/lib/tracker.ts` with the extension. It sits outside `src/`, so `tsc` does not
   check it and CI's `node:20` cannot run it: a green MR proves nothing about
   `tracker.ts`, and the MR says so. The suite runs under **two time zones**
   (`TZ=UTC` and `TZ=Pacific/Auckland`) because the age rule must not depend on the
   local date. **The test first asserts that
   `Intl.DateTimeFormat().resolvedOptions().timeZone` equals `process.env.TZ`**: on this
   machine Git Bash silently ignores an inline `TZ=...`, so the two runs can be one;
   PowerShell (`$env:TZ = "Pacific/Auckland"`) works. Table-driven cases:
   - every row of the §3.1 table through `deriveView`, including: load error (no "never
     run" text), agent not installed, never run (no stale banner), running in this tab
     (button locked) and found on arrival (button **enabled**), stuck wording after 30
     minutes, failed with and without an older run, current, out of step, unknown status,
     nothing to show, items lost with zero cards, old statuses in UTC, banner order and
     de-duplication, stale suppressed while running;
   - `buildRows`: a drop in the middle, two items with one label, a lost activity item
     with no `reported`, `agent_details` missing, `reported.length` not equal to
     `items_total` (label falls back), an item with no `state`;
   - header rules: `days_left` negative (no number printed), zero, one; `refreshed:
     false`; no `due` in the evidence;
   - Check now: a POST that throws clears the ref; a run found terminal by `load()`
     clears the local run; `queued` after 45 s re-enables; `running` locks; a hidden-tab
     time-box (poll count is not the bound); a double click sends one POST;
   - `as_of` unreadable on every card (falls back to `finished_at`, then "age unknown"),
     and the oldest `as_of` driving the warning;
   - `parseServerTime`, `daysOld`, `evidenceOf` (full, `{}`, string, `null`, wrong
     types), `traceRowsFor` (union of several refs, steps missing from the trace);
   - `displayParts` on bidi, C1, U+2028, the tag block and its unassigned points, runs
     of invisibles, **and on text that must pass through intact**: CRLF, an emoji family
     and a heart with a selector, a Persian ZWNJ word, and a typed `U+202E` lookalike;
   - lookups with `"constructor"`, `"__proto__"` and `"toString"` as a state, a trace
     status and a tool name.
3. **Fixtures** are typed TypeScript built from real responses of the compose stack
   (mock LLM scripted as for the agent's stack check), but from a **throwaway
   repository** with a made-up author, and scanned (`grep` for `@`, `http`, `glpat`,
   the real repo's name) before commit, because `secret_detection` runs in CI. Cases: a
   good run, a mid-list drop, a dropped activity item, a failed run, a run left
   `running`, the empty result.
4. **A run against the compose stack** (port override outside the repo) reproducing for
   real: the stuck row (`status='running'` in MySQL, plus **a stopped worker with a
   queued run**, to confirm the button still works), a failed latest run with an older
   good run, no tagged repository, a mid-list drop, `refreshed: false`, and comparing
   `created_at` with the wall clock. I check what the page's own calls return for each.
5. **Only a person looking at a browser can confirm**, and the MR will list them: long
   unbroken strings (`break-words`/`min-w-0`); the `SourceRefs` modal opened from inside
   the panel (it is `fixed`, which breaks under any transformed ancestor, so the panel
   must have none); badge contrast in the dark theme; `aria-expanded`; keyboard focus
   after the list reloads; `aria-live` on status changes; narrow widths; clicks and
   polling. **The page's rendering (labels, details, chips) has no automated test.**
6. **Optional static render** with `esbuild` and `react-dom/server`, dropped if
   `esbuild` (present only through Vite's hoisting) does not resolve cleanly; it would
   not test clicks or polling.

## 7. Risks

- **Presenting a status as current or verified when it is not:** per-card "as of", an
  age warning (in UTC, ticking), "previous check" labels, no live recomputation, no
  state or judge reason for a lost item, no state for a refused suggestion, careful copy.
- **Check now not working:** it is gated only by this tab's own run; see §4.2.
- **Time zones:** `created_at` is database time (affects only hints); `as_of` is a UTC
  date compared in UTC.
- **Hostile or very long text** (§4.5), including the unfixed `SourceRefs` residual.
- **The model's `repo_work: false` hiding assignments:** worded as unchecked and
  counted.
- **No browser from me**, and CI cannot run the logic tests (§6).
- **A run where every clone fails** replaces the older cards; the page says what it
  showed before, but only within a session.

## 8. Open questions

1. **A test runner?** Recommended: none now (Node's runner locally). Alternative:
   `vitest` as a dev dependency plus a CI job, which changes `package.json`, the lock
   file and `.gitlab-ci.yml` and needs Hriday's agreement.
2. **A dashboard card for this agent?** No: `test_api.py` asserts the exact widget list,
   and a widget would run the agent's model calls on every dashboard load.
3. **Should the agent add a note when the model classifies deadlines as not repository
   work** (today only when none remain)? The page words it as unchecked either way; a
   note would also reach the MCP disclosures. Not done here.

## 9. Order of work

1. The pinning backend test.
2. Capture fixtures from the stack (throwaway repo), type them, scan them.
3. `lib/tracker.ts` and its table-driven tests (two time zones), before any markup.
4. `api.ts`, then the page with real data, one state at a time.
5. The hostile-text pass over the finished markup.
6. Docs, `CLAUDE.md`, the five CI-equivalent checks, the stack run, the MR notes.

## 10. Out of scope

Changes to the agent, the harness, the API or any archetype renderer; a dashboard
widget; choosing which repository or deadlines are tracked (the Resources page does
that); notifications; running the repository's tests; any change to CI unless
question 1 is decided that way.

## 11. Implementation notes and results

Built as planned: `lib/tracker.ts` (the state table as `deriveView`, the join in `buildRows`,
`localLock`, `shouldClearLocal`, UTC age rules, `displayParts`, `Map` lookups),
`lib/trackerFixtures.ts` (typed, real), `pages/AssignmentTracker.tsx`, the route and nav link,
additive edits to `api.ts`, `CLAUDE.md`, and one backend test. The agent was not changed.

Differences from the plan:

- The page is split into `TrackerBody` (props in, markup out, no state or effects) and
  `AssignmentTracker` (the effects). This made the static render check possible.
- The render check is committed as `frontend/tests/render-check.mjs` (section 6, item 6 was
  optional): it bundles the page with `esbuild` into a temporary directory and asserts on the
  HTML of each captured state. It depends on `esbuild` resolving through Vite.
- The typed fixtures found a real drift on their first `tsc` run: the backend's manifest has a
  `tools` field that `api.ts` never declared. It was added to `Manifest` (additive).
- "Show the whole trace" is a per-card control plus a "Tool-call trace" section listing the
  traces of the run shown and of a failed latest run, rather than a separate header control.
- Check now's ref guards only the POST window; what keeps the button disabled afterwards is
  `deriveView` from this tab's own run (the plan's "release after 45 s" needs the ref to be
  free by then).

Found by reading my own code: the polling loop read a ref that React updates only on
re-render, so it could exit at once and leave Check now locked. Every change of the local run
now goes through one function that updates the ref and the state together.

Verified:

- `npx tsc --noEmit`, strict, including the page and the typed fixtures; `vite build` succeeds
  and the fixtures are not in the bundle.
- 57 tests (Node's runner: 42 on the logic, 15 on the control flow) pass under UTC, Pacific/Auckland and America/Chicago; the test
  asserts the zone it got is the zone it asked for. Fixtures are real responses from the compose
  stack (mock LLM scripted) over a throwaway repository, scanned for emails, URLs, tokens and
  container paths before commit: never run, a good run with a drop in the middle, a failed latest
  run over a good one, a run left `running` for 40 minutes, a clone that could not be
  refreshed, a dropped activity item, and a run with nothing tagged.
- 18 hand mutations of `tracker.ts` are each caught by a test (queued release, stale-banner rule,
  lost-label alignment, UTC age, naive timestamps, invisible-character rules, tag block, `Map`
  lookups, out-of-step reload, clearing the local run, the lock itself, the 35-minute cap, past
  due text, unknown status, oldest `as_of`, agent missing, CRLF). Two survived at first and were
  real gaps: nothing asserted that `deriveView` disables the button, and the oldest-`as_of` test
  put the older card first.
- The static render check (52 assertions) passes: each state's wording; a lost item shows its
  label only, with no state and no judge reason; past due shows no negative number; the
  not-repository-work line is worded as unchecked; and hostile text (a `<script>` and an `<img
  onerror>` in a label, detail, commit, quote, path and note; bidi, zero-width, U+2028, NUL; a
  typed marker lookalike; a state named `constructor`) stays text, with markers drawn as styled
  elements and no attribute carrying outside text.
- Against the live stack: `created_at` is UTC (compared with the wall clock); with the worker
  stopped a forced run stays `queued` and a second click is accepted and queued behind it, which
  is the case the 45-second release exists for.
- CI-equivalent checks: ruff check and format, the full pytest suite (one test added), `tsc`.

**Not verified, and needs a person with a browser:** long unbroken strings (`break-words` and
`min-w-0`); the `SourceRefs` modal opened from inside an expanded card (it is `fixed`, and the
panel has no transformed ancestor); badge contrast in the dark theme; `aria-expanded`, keyboard
focus after a reload and `aria-live`; narrow widths; and the React wiring itself: the effects that
subscribe to the controller, the minute tick and the reload on focus, and clicking. There is no
DOM here, so the page's rendering is checked only as static HTML.

### Tests added after a coverage review

The first version had no automated test of the control flow behind Check now (`load`, `checkNow`,
`follow`), which is where the one real bug had been (a polling loop reading a ref React had not
updated yet). Three additions:

1. **The control flow was moved out of the component** into `lib/trackerController.ts`, a plain class
   that takes the API, the clock and the sleep as arguments, and is tested with a fake server and a
   fake clock (15 tests, no real waiting): two instant clicks send one POST; a POST that throws
   clears the lock, says why and the next click works; a run followed to the end; a queued run
   releases the button after 45 s and a running one locks it; polling is bounded by the clock, not
   a count (the loop took about 1,400 polls to reach 35 minutes); four failed polls in a row give
   up and reload while three are retried; a run that finished while the tab was hidden is cleared
   by the next load and the loop does not poll again; an out-of-step pair is looked at once and no
   more; a run found in flight on arrival leaves the button enabled; the card count is kept across
   an empty result; a failed load keeps the last good output; a missing agent; dispose and
   activate (React's StrictMode mounts twice); subscriptions. Node's type stripping rejects
   TypeScript parameter properties, so the class uses an explicit field.
2. **A backend contract test**, `test_the_output_has_what_the_tracker_page_reads` and a second for
   the activity report, runs the agent through the harness, reads the output as the API serves it
   (`list_agents`, `agent_output`, `get_run_tool_calls`) and asserts every field and type the page
   uses. The page shows less when a field is missing and never fails, so without this a renamed key
   in the agent would degrade it silently. Renaming each of `as_of`, `days_left`, `refreshed`,
   `commit_count`, `tool_steps`, `reported` and `not_repo_work`, or giving the activity item a state,
   fails it.
3. **More render checks:** hostile text in the repository's title, in trace rows (name, status,
   arguments, preview) and in a run's error; the trace that could not load; and this tab's own check
   in its states (starting, running, waiting for the worker, a run started elsewhere).

The new tests found two real problems, both fixed:

- **While this tab's own check was running, the page showed the previous cards as current.** The
  listing is only reloaded about once a minute, so until then it still named the last run as the
  latest. `deriveView` now treats a live local run as in flight whatever the listing says, and labels
  the cards "previous check".
- **Banner text was flattened before the page marked it.** `deriveView` turned a real bidi character
  in a run's error or a note into the plain characters `⟦U+202E⟧`, indistinguishable from a marker
  typed into a repository file. Banner text is now left raw and marked once, in the page, as a styled
  element; the render check asserts a real marker is a styled element and a typed one is not.

Mutation checks on the additions, each caught: 14 on the controller and the in-flight rule (no
double-click guard, a POST that does not release the flag, a failed POST that leaves the local run,
no clock time box, poll errors that never give up, polling after a load saw the run finish, a load
that does not clear a finished run, no second look at a mismatch, a mismatch flag that never resets,
a failed fetch that drops the last good output, the card count not remembered, dispose not stopping
the loops, the local run not released after following, a live local run not putting the page in
flight; the time-box one shows up as a test that never ends); 8 on the contract; and 6 on the page's
text handling (trace preview, repository title, tool name and banner printed without the guard,
`dangerouslySetInnerHTML` for the detail, 'Checking…' never shown). Two of the render mutations
survived at first because the hostile fixtures shared one bidi character, so removing the guard on
one field was hidden by another; each field now uses its own.
