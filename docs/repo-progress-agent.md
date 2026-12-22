# Repo Progress agent

`backend/app/agents/repo_progress_agent.py` (`repo_progress_agent`, display name
"Assignment Progress"): one status per assignment, from what read-only tools
found in the team's repository. Design and the reasons behind each rule:
`docs/plan-repo-progress.md`. No other core code knows about it.

Manifest: `status_item`, `on_demand`, **not cacheable**, tags `project-code`,
upstream `deadline_agent` (optional), tools `list_files`, `read_file`,
`git_log`. Not cacheable because the fingerprint has no date and sees the repo
only as of the last ingestion; every request runs the agent and refreshes the
clone. No dashboard widget.

## What a run does

1. **Scope (no model).** Repositories are the resources of kind `repo` that have
   `project-code` items (at most 3; anything else is skipped with a note).
   Assignments are the Deadline agent's dated items: today or later first
   (earliest), then past ones (most recent first), the first 16 shown to the
   model. Each gets a window `[min(due - 42 days, end - 14 days), end]` where
   `end = min(today, due)`.
2. **Refresh.** `repo_fetch.clone_or_pull` through `ctx.llm.db`. On failure an
   existing clone is used and marked `refreshed: false`; with no clone the repo
   is skipped. A job timeout is re-raised, never absorbed.
3. **Investigate.** `run_tool_loop` once per repo; the 16-call budget is shared
   (one or two repos get 8 calls each, three get 5). The loop's text is a hint,
   never evidence.
4. **Report.** One structured call over all repos: per assignment `repo_work`,
   `state`, `detail`, and `cites` (repo number and commit hash; or path and
   quote).
5. **Build the items (code).** The agent walks the assignments, not the model's
   answer, so there is exactly one item per assignment. Evidence is built from
   the successful tool results; the model's cites are looked up and dropped if
   they do not hold.

## Rules the code enforces

| | |
|---|---|
| Commit the model names | Found in that repo's `git_log` by the leading hash field, dated inside the window, not a merge (it must have changed paths, which code reads with `git show`), and about the assignment: a word of the title (4+ letters, or a letter and digit like "p2") occurs in its subject or changed paths. A title with no such word ("PAT UI milestone") matches nothing, so it cannot reach `on_track`: it is shown as `unavailable` and says why. |
| Commit from a file's history | For each validated quote, code runs `git log -- <path>` and takes up to two non-merge commits in the window (`via: "history of <path>"`) that changed something and are about the assignment, like a named commit. This reaches work older than the 20-commit log. |
| File quote | Path read by `read_file`; 20+ characters; occurs in the file; not a stub (`NotImplementedError`, `TODO`, `FIXME`, bare `pass`, `...`); not a comment, import or licence line; and if it is a block header (`def f():`, `class A:`), the first real line under it in the file is not a placeholder. A path alone is never evidence. |
| `on_track` | Needs at least one counted commit (named by the model, or from a validated quote's file history). A quote with no commit in the window does not carry it. |
| `behind` | No repository tagged `project-code` left uninspected (not git, over the cap, or not fetched); every repo refreshed; every repo's log reaches back over the window (oldest commit at or before its start, or the log holds the repo's whole history by the repo's own commit count); at most 5 commits in the window; due within 28 days or already past. |
| `upcoming` | More than 7 days left; never for a past date. |
| A refused state | Shown as `unavailable` with a concrete reason (days left, where the log starts) and a note; the proposed state and the reason are also in the evidence (`downgraded`) so the judge can see why. `unavailable` text is written by code and always says why (also for an item the model chose, or left out), and an unavailable item carries no Deadline refs. |
| Past due date | Judged up to the due date, with a fixed sentence that submission cannot be checked. |
| Text sent on | `detail` clipped to 300 characters; commit author and subject to 120 together; quotes and paths to 120; control characters removed. |

## What the run records

`verification_summary.notes` (after the verifier's own): skipped and
unrefreshed repos, dropped states with their reason, the reporting cap.
`agent_details`: `repos` (title, head sha, `refreshed`, how the loop stopped,
calls), `reported` (label and state of every item the agent intended to emit,
before verification, so a dropped item can be named), `not_repo_work`, and
counts of ignored duplicates, unreadable dates and dropped cites.

Each item has one `source_ref` per repo (every ref carries `evidence`, never an
`excerpt`: code items have no text to match one against) plus the Deadline item's
own refs, which ground the date. A repo ref's evidence records what was
searched: `ref` (`HEAD`, the default branch only), `refreshed`, the log's size,
its oldest and newest dates, whether it covers the window, the commits in the
window, the files listed, the cited commits with their changed paths, the
cited quotes, and `tool_steps`, the stored `ToolCall.step` numbers behind them.

## Reading git safely

The `git_log` tool splits its output on every line break Python knows, so a
commit message can make one commit look like two. The agent only accepts lines
that start like git's (`hash ISO-date`), then re-reads each commit from git by
hash for its real date and subject (`_truth`); a line naming a hash that git does
not know is not a commit. File history lists full hashes only and reads each one
the same way, with `--literal-pathspecs` so a file name is never a pattern.

## The page

The Assignment Tracker (`/assignments`, `frontend/src/pages/AssignmentTracker.tsx`)
shows one card per verified item, expandable to what was cited, what was searched and
the tool calls behind it, with a Check now button that forces a fresh run. Reasons and
the full state table: `docs/plan-assignment-tracker.md`. Logic is in
`frontend/src/lib/tracker.ts` (pure, tested); the page only renders.

What the page relies on from the agent, so changing these changes the page:

- `verification_summary.items_total` and each item's `position`: an item the verifier
  dropped is shown as "left out" by counting positions, with its label from
  `agent_details.reported` only when that list has `items_total` entries. Its state and
  the judge's reason are never shown.
- `agent_details.repos`, `not_repo_work` and the evidence fields listed above (`as_of`,
  `days_left`, `refreshed`, `log`, `commits`, `quotes`, `tool_steps`, `downgraded`).
  Every field is optional to the page, and an unexpected shape shows less, not an error.
- `evidence.as_of` and `days_left` are the run's own: the page prints them as "as of"
  and never recomputes them from today.
- The notes order (`notes[0:items_dropped]` are the verifier's, the agent's follow), pinned
  by `test_a_drop_in_the_middle_keeps_positions_and_notes_in_step`.

Checks: `npx tsc --noEmit` (includes the typed fixtures, so a change to the API types that
the captured responses no longer match fails CI); `node --experimental-strip-types --test
"frontend/tests/*.test.ts"` (the logic and the control flow behind Check now, run under more than
one `TZ`); `node frontend/tests/render-check.mjs` (every captured state rendered to static HTML).
The last two are local checks: CI's Node 20 cannot run them. The backend side of the contract is
in CI: `test_the_output_has_what_the_tracker_page_reads` asserts every field the page uses, because
the page shows less, not an error, when one is missing.

## Known limits

- **Default branch only.** `git_log` reads `HEAD`; work on an unmerged branch is
  invisible.
- **Topic relevance is mostly the judge's.** Code checks dates, coverage, quotes and a
  word of the title in a named commit's subject or paths. A file's history may include
  template commits (a bot's), and an in-window commit may be in another tracked repo.
- **The verifier's judge reads evidence unwrapped** and approves if either of two
  calls says supported. Rules that do not depend on it are enforced here.
- **`git pull` has no timeout** (`repo_fetch.clone_or_pull`); a hang blocks the
  single worker.
- **Past deadlines** are often `unavailable`: the 20-commit log rarely reaches
  back that far.
- **Cost** is bounded in calls (at most 16 loop calls, one report, the judge's
  calls) but not in tokens; see the probe results in the plan.
- Triggers are not rate-limited server-side; the Assignment Tracker page disables
  its button while a run is in flight. MCP can read this agent's output but cannot
  start it.

## Over MCP

`get_agent_output("repo_progress_agent")` returns `label` and `state`. For a
private repository the `evidence` and the `detail` are replaced by the
`redacted` marker (`app/mcp_server.py`, `_redact`); notes carry "repository N of
M", never a title or URL. A public repository's `detail` is returned.

## Database access

Besides the harness's own, the agent touches the database in three deliberate
places: the `Resource` row (for `credential_ref`), `max(ToolCall.step)` (the same
value the tool loop reads, to number the trace), and `SecretStore` inside
`clone_or_pull(db, ...)`.
