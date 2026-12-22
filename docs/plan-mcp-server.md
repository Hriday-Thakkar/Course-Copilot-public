# Plan: T7 MCP server (revision 4)

Status: **implemented** (see section 10 for results and differences).
Branch: `feature/mcp-server`.
Owner: Brady Melott. Reviewer on the MR: Hriday Thakkar.

This document is meant to be read cold. File paths are relative to the repo
root. It covers the T7 schedule rows "MCP server over stdio" (due 2026-11-11)
and "MCP `request_quiz` tool; Inspector check" (due 2026-11-15). The Repo
Progress agent and the Assignment Tracker page are separate; section 7 notes
what they must respect.

History. Revision 2 amends revision 1 after a fresh-session review that probed
`mcp` 2.3.0 and read the code. What changed:

- **Errors.** A plain `ValueError` in a tool becomes a generic
  "Error executing tool" in this SDK, so the "unknown agent" message never
  reached the client. Tools now raise `ToolError` and the resource raises
  `ResourceNotFoundError`; nothing else is wrapped.
- **Private repo content.** Revision 1 argued "same as the UI". That is wrong
  across this boundary: the UI shows the local user their own data, an MCP
  client hands it to another model. Source refs of credentialed repo items
  are now redacted (excerpt and structured evidence), not only "raw files".
- **Least-privilege tests** now plant sentinels in every place the server
  could read, and check responses by allowlist, because revision 1's PAT test
  and field-name test could not fail.
- **`request_quiz`** gets an in-flight guard; the cache alone does not bound
  spend (one changed character is a cache miss).
- The test setup (threads, session factory, async, clock), the cache-hit test,
  the stdio test, tool annotations and several smaller gaps are specified.

Revision 3 amends it after a second review (which probed the SDK again and
confirmed `ToolError`, `ResourceNotFoundError` -> `MCPError`, annotations and
template-resource mime types all behave as section 2 says):

- **The redaction guarantee is stated honestly.** It hides citations (cited
  text and commit evidence). It does not hide claims derived from private
  text: a quiz question, a summary body, a concept detail. Whether to go
  further is the one open decision, in section 3.5.
- **The in-flight guard** gets a lock (two concurrent calls ran in parallel
  worker threads in the probe), compares the request in Python, not in SQL
  (a JSON column compared with a string bind is unreliable on MySQL), and is
  described as limiting concurrency only, not total spend.
- **Following a quiz.** `request_quiz` returns the id of the run that holds
  the output on a cache hit, and every output response carries the latest
  run's status, so a client can tell "still running" from "failed".
  `verification: {items_total, items_dropped}` carries the shortfall
  disclosure (counts only).
- **Tests** that could not fail are fixed: full row dumps, reachable and
  encoded sentinels, both staleness values, a concurrency test, and
  parametrized mutation tests.
- Smaller points: the text is stripped on both sides, the clock and the
  re-ingestion edge are specified, the stdio test is split in two.

Revision 4 amends it after a third review (which ran probes against the real
code and confirmed the lock and the cache-hit flow work as specified):

- **The shortfall disclosure was not actually carried.** `items_total` is
  counted after the quiz agent has filtered its own candidates, so asking for
  3 questions and getting 2 showed `items_dropped: 0`. The agent-authored
  disclosure notes are now returned (clipped), and a test requests 3 and gets 2.
- **Option A's wording overclaimed** ("not returned verbatim as citations").
  It is reworded, repeated in the tool descriptions, and `request_quiz` is
  named as a targeted-read channel.
- **Following a quiz:** the done rule is stated, and an
  `items_from_latest_run` flag tells a client whether the items it sees are the
  newest run's.
- **Tests that could not fail were replaced:** the stdio check reads every
  stdout line; the PAT ciphertext check becomes a tripwire on credential
  tables; the SecretStore key is set so it takes effect; the guard-match test
  is made to discriminate; the concurrency test is made deterministic; mutation
  checks are run once and recorded rather than parametrized.
- Smaller points: commit before calling, assert `is_error` explicitly, open the
  session after the lock (MySQL snapshot isolation), the `destructive_hint`
  test, and a note about citations dangling after re-ingestion.

## 1. The task

`backend/app/mcp_server.py` is a stub: a bare `MCPServer("course-copilot")`
with a `main()` that runs it. The requirement (instructions.md, T7) is that any
MCP client can use Course Copilot over stdio, started with
`docker compose exec -T backend python -m app.mcp_server`.

| Piece | Requirement |
|---|---|
| `list_deadlines()` | Upcoming deadlines from the Deadline agent's latest verified output, each with date, title and citation. |
| `get_agent_output(agent_id)` | Latest verified output items of any registered agent. An unknown `agent_id` is a clear tool error, not a crash. |
| `request_quiz(text)` | Starts a quiz run from free text, as the Quiz page does. Returns the run id and status. |
| Resource `copilot://agents/{agent_id}/output` | The same verified output, readable as a resource. |
| Least privilege | Every tool is read-only except `request_quiz`. No tool or resource returns a credential, the PAT, or a private repo's raw files. Descriptions are accurate and plain (the client's model reads them as instructions). |
| Tests | At least one test calling the tools in-process with the SDK `Client` on an `MCPServer` instance. |
| Hand check | MCP Inspector CLI against the same docker command, each tool and the resource. |

Why the boundary matters: instructions.md (the trust-boundary notes) names a
tool that reads private data, reads untrusted text and can act as the risky
combination. An MCP client's model is exactly such a reader. The server
therefore returns the UI's verified output minus the raw cited text of private
repositories and minus run internals (section 3.1). It does **not** hold back
derived content such as a quiz question; section 3.5 states that choice.

## 2. What the code does today

- **Serving output.** `routers/agents.py::agent_output` resolves the agent in
  the registry (404 if unknown), calls `orchestrator.latest_output_run`
  (which follows a cache-hit run to the run holding the items) and keeps items
  with `verification_status == "verified"`. `routers/dashboard.py` repeats the
  filter. `OutputItemOut` serializes id, archetype, position, payload,
  verification_status and verifier_note.
- **`latest_output_run` returns `None` both when an agent never ran and when
  it never succeeded**, and a cache-hit row whose `reused_run_id` was nulled
  returns itself with no items. The three cases need different notes, so the
  server runs one extra `AgentRun` query.
- **What a payload can carry.** Every item has `source_refs`, each a
  `SourceRef` (`core/archetypes.py`): `resource_item_id`, `excerpt`, and
  free-form `evidence` (a dict). Repo-derived items put commit subjects and
  head SHAs in `evidence` (`core/ingestion/repo_fetch.py`, `recent_commits`).
  Repo documents are ingested with full text, so any agent reading
  `project-spec` or `personal-notes` can quote a private repo file in an
  `excerpt`. `Resource.credential_ref` marks a repo as private.
- **Other places run data lives.** `AgentRun.request_payload`, `error`,
  `verification_summary` (dropped-item notes and, for the Quiz agent,
  `agent_details` with the request and the titles of scope items),
  `OutputItem.verifier_note`, `ToolCall` rows, `Resource.locator` and
  `ingest_error`, and the `Credential` table.
- **Starting a run.** `orchestrator.request_run(db, agent_id, trigger,
  request, force)` serves a cache hit when a previous succeeded, non-cache run
  has the same fingerprint, else commits a `queued` run and enqueues the job.
  The request payload is part of the fingerprint, so only identical text hits
  the cache. Run statuses: `queued`, `running`, `verifying`, `succeeded`,
  `failed`.
- **Quiz request limits.** `agents/quiz_agent.py::_request_text` rejects empty
  text and text over `MAX_REQUEST_CHARS` (1000) by raising inside the run, so
  today the API path creates a failed run. A run costs a parse call, a scope
  call, up to three generation rounds and a verifier call per candidate, for up
  to 30 questions.
- **Sessions and tests.** `database.SessionLocal` is a plain sessionmaker.
  `tests/conftest.py::db` builds an in-memory SQLite engine (`StaticPool`,
  `check_same_thread=False`) and yields one session; the sessionmaker is
  local to the fixture. Fixtures `registry` and `enqueued` exist. There is no
  `pytest-asyncio` or `anyio` plugin configured.
- **SDK (`mcp` 2.3.0, probed by the reviewer).** `Client` accepts an
  `MCPServer` instance directly. Sync tools run in worker threads. Any
  exception other than `ToolError` becomes `UnexpectedToolError` and the
  client sees only "Error executing tool <name>" (the SDK logs the traceback to
  stderr). A resource error reaches `Client.read_resource` as a raised
  `MCPError`, not an error result. Template resources work; a returned dict is
  serialized as indented JSON with the declared mime type. `resource_security`
  rejects `..`, absolute paths and null bytes in URI parameters. A bare
  `-> dict` tool returns text content and no `structured_content`, so tests
  parse the text. `ToolAnnotations` has `read_only_hint`, `destructive_hint`,
  `idempotent_hint`, `open_world_hint`.

## 3. Design

All code goes in `backend/app/mcp_server.py`. No change to the harness, the
routers or any agent (main is graded).

### 3.1 One reader for "the latest verified output"

`_verified_output(db, agent_id) -> dict`:

```python
{
  "agent_id": "deadline_agent",
  "run": {"id": 12, "finished_at": "..."} | None,   # run that holds the items
  "latest_run": {"id": 15, "status": "running"} | None,  # newest run of any kind
  "items_from_latest_run": False, # False while a newer run is queued/running/failed
  "stale": False,
  "verification": {"items_total": 17, "items_dropped": 0,
                   "disclosures": ["17 of 20 requested ..."]} | None,
  "items": [payload, ...],        # verified only, by position, redacted
  "redacted_source_refs": 0,      # how many refs had content withheld
  "note": "..." | None,           # set when items is empty
}
```

`run` is the run that holds the displayed items (after following a cache hit),
so it can differ from `latest_run`. `latest_run.status` is not sensitive and
lets a client tell "still running" from "failed" without another tool.
`items_from_latest_run` is `run.id == latest_run.id`. While run B is queued,
the items shown are quiz A's, and without this flag only a client that
remembers B's id could tell they are old.

`verification` carries the run's disclosure, because a shortfall must not be
silent (T6). `items_total` and `items_dropped` alone are not enough:
`items_total` is counted after the quiz agent filtered its own candidates, so
a request for 3 questions that yields 2 reads `{2, 0}`. The "2 of 3 requested
questions could be verified" sentence is an agent-authored note. The stored
`notes` list is `dropped_notes + ctx.notes` (orchestrator `_materialize`), so
the agent's notes are `notes[items_dropped:]`. Those are returned as
`disclosures`, each clipped to 300 characters, at most 10. The verifier's
dropped-item notes (which can quote item text) and `agent_details` (the
request and scope item titles) stay out. A disclosure sentence can still name
a scope label that paraphrases the client's own request; that is accepted and
listed in the risks. `from_cache` is not returned here: `latest_output_run`
resolves cache hits, so it would almost always read `False` and mislead.

**How a client follows a quiz.** `request_quiz` returns `run_id` and
`output_run_id`. The rule is: the quiz is ready when `latest_run.id == run_id`
and `latest_run.status == "succeeded"` (not when `run.id == output_run_id`,
since `_serve_from_cache` can turn a queued run into a cache hit of another
run at execution time). It has failed when `latest_run.id == run_id` and the
status is `failed`. Then read `items`. The tool description states this rule.

- Unknown agent: `ToolError(f"no agent {agent_id!r}; known agents: ...")`.
  The helper raises a small `_UnknownAgent` that the tool turns into
  `ToolError` and the resource turns into `ResourceNotFoundError`, so the
  helper stays transport-neutral.
- Notes when `items` is empty, from one extra query: the agent has no runs; it
  has runs but none succeeded (say the latest run's status, not its `error`);
  the latest succeeded run is a cache hit whose original run is gone; or it
  succeeded and produced no verified items.
- `run` is exactly `id` and `finished_at` (a test asserts the key set).
  `stale` is `is_stale(db, agent_id)`.
- **Redaction.** For each `source_ref` in each item, look up its
  `resource_item_id` (one query for all ids in the result). If the item's
  resource has a `credential_ref`, replace `excerpt` and `evidence` with
  nothing and add `"redacted": "private repository"`. `resource_item_id`
  stays so the client can still tell which item was cited. An id that no
  longer resolves is treated as private (fail closed; re-ingestion deletes
  and recreates every item, so ids dangle until the agent reruns, and
  hiding is the safe side of that). Public repos and URLs keep their excerpts.
- Never included: `request_payload`, `error`, the `verification_summary`
  notes and `agent_details`, `verifier_note`, tool-call trace, anything from
  `Credential`, `Resource` titles, locators or `ingest_error`.
- **Scope of "private", stated plainly:** only a resource with a
  `credential_ref` (a private repo) is treated as private, which is what T7
  names. An uploaded personal note (`kind=file`) is also private to the
  student but keeps its excerpts. The write-up says so.

### 3.2 The tools

All three declare `ToolAnnotations`: the two readers `read_only_hint=True`;
`request_quiz` `read_only_hint=False, destructive_hint=False`. A test checks
each hint against whether the call changes any row.

- `list_deadlines()`, no arguments. Takes `_verified_output(db, "deadline_agent")`
  items, parses `date` with `agents/_meta.as_date`, keeps dates on or after
  `_today()`, sorts ascending. Result:
  `{"as_of", "stale", "run", "deadlines": [{date, title, description,
  source_refs}], "skipped_unparseable": n, "note"}`. Undated items are not
  "upcoming", so they are dropped, counted in the machine-readable
  `skipped_unparseable` and mentioned in the note. `_today()` is a module
  function so tests patch it (`datetime.date` cannot be monkeypatched).
- `get_agent_output(agent_id)` returns `_verified_output`.
- `request_quiz(text)`:
  1. `text = text.strip()`. Reject empty text and text longer than the quiz
     agent's `MAX_REQUEST_CHARS` (imported, not copied) with `ToolError`,
     before any row exists. This avoids a failed `AgentRun` that would count
     as a settled failure for staleness. The stripped text is what is sent
     and compared everywhere below. (The quiz agent strips it too, so
     `"x "` and `"x"` are the same request. The Quiz page does not exist
     yet; Hriday should strip there as well so page and MCP share cache
     entries. This plan does not claim they do today.)
  2. **In-flight guard, under a module-level `threading.Lock`** held around
     steps 2 and 3. Two simultaneous calls were observed to run in parallel
     worker threads (a probe: 25 trials each, one row with the lock, two
     without), and `request_run` commits before it enqueues, so an unlocked
     check-then-insert can start two paid runs. The lock covers calls inside
     one MCP process only, not the page or a second MCP process (each
     `docker compose exec` is its own process); that is stated, not hidden. A
     hung Redis inside `enqueue` also holds the lock, so a second call waits;
     accepted for a local single-user tool. **The session is opened after the
     lock is taken**: on MySQL's default REPEATABLE READ any earlier query would
     freeze the snapshot and the guard would miss the other thread's row
     (SQLite cannot show this).
     Select `quiz_agent` runs with status `queued`, `running` or
     `verifying` and `created_at` within the last 30 minutes, filtering only
     on those columns in SQL, then match in Python: the stored payload must be
     a dict whose `text` is a string equal to the **stripped** new text after
     **stripping the stored side too** (so a page request `"x "` counts as the
     same request as `"x"`); anything else, including a `None` or non-dict
     payload, is a different request. The cutoff is `_utcnow()` (a module
     function tests can patch) minus 30 minutes, matching how the orchestrator
     stamps times; the plan assumes the database session runs in UTC. The window runs from creation,
     not job start, so a run that waited long in the queue can stop blocking
     while still running; accepted. Same text in flight: return that run
     (`already_running: true`). Different text in flight: raise
     `ToolError("a quiz is already being built (run N); try again when it finishes")`.
     **What this is:** a limit on concurrency (one quiz in flight from MCP).
     **What it is not:** a bound on total spend. A client that varies one
     character per call can still run one paid quiz after another. It also
     refuses a request that would have been a free cache hit while another
     quiz is in flight; accepted, because finding out needs the orchestrator's
     private `_walk` helper.
  3. Otherwise `request_run(db, "quiz_agent", "on_demand", {"text": text})`.
     Return `{"run_id", "status", "from_cache", "output_run_id",
     "already_running"}`. On a cache hit `run_id` is the new cache-hit row,
     but `get_agent_output` reports the run that holds the items, so
     `output_run_id` is that reused run's id (`reused_run_id`, else
     `run_id`). `from_cache` here is accurate: it describes the row this call
     just created.
  The description says: it queues a run that spends model calls unless served
  from cache; it completes only while the worker is up; poll
  `get_agent_output("quiz_agent")` and read `items` once `latest_run.id` equals
  the returned `run_id` and its status is `succeeded` (or stop if `failed`);
  one quiz at a time; and the guarantee wording of section 3.5. The caller
  chooses what the quiz covers, so it is a way to ask for questions drawn from
  the student's private notes.

**Descriptions.** The three tool descriptions and the resource description all
carry the section 3.5 sentence, so the client's model is told what it is
receiving. `list_deadlines` and `get_agent_output` add: a citation that points
to a private repository is returned as an item id only, and after a
re-ingestion citations are also withheld until the agent reruns.

Unexpected exceptions (database, Redis, import) are **not** wrapped. The SDK's
generic message is the safe behaviour; wrapping `str(exc)` could leak a SQL
parameter such as the quiz text. The server never logs request bodies.

### 3.3 The resource

`@mcp.resource("copilot://agents/{agent_id}/output", mime_type="application/json")`
returns the same `_verified_output`. Unknown agent raises
`ResourceNotFoundError`. The id is echoed with `!r` (a URI-decoded value such
as `a%2Fb` passes the SDK's security check and then fails the registry lookup,
which is harmless).

### 3.4 Sessions

Each call opens `SessionLocal()` and closes it in `finally`; the name is read
from the module namespace at call time so tests can replace it. Tools are
sync `def`s and run in worker threads.

### 3.5 Open decision: citations only, or derived content too

Redaction hides what a private file *says in the cited place*. It does not
hide what an agent *concluded from it*, and the verifier requires conclusions
to be supported by the excerpt, so they are often near-verbatim. Examples:
Quiz `question` / `choices` / `topic` (the topic is the item's title or file
path), Catch-Up `heading` / `body`, Concept Coverage `label` / `detail`. Most
lecture and notes content comes from private course repos, so this is the main
channel, not a corner case. `_ArchetypeBase` also allows extra top-level keys
(`extra="allow"`), so a staff-written agent can place text anywhere in a
payload; only `source_refs` are inspected.

Options:

- **A. Citations only (recommended).** What T7 and the rubric literally
  require: no credential, no private repo's *raw files*. Deadline, Quiz,
  Concept Coverage and Catch-Up stay useful to a client, which is the point of
  the server. The guarantee, worded the same in the descriptions and the
  Trust Boundaries write-up: **"excerpts and commit evidence of private
  repositories are withheld; questions, summaries and topics generated from
  them are returned and may closely follow the source."** It is not a promise
  that no private text appears. instructions.md names "an MCP server other
  tools read from" as an exfiltration leg; A leaves that leg partly open, and
  `request_quiz` makes it a targeted read, since the caller picks the scope.
  That is the "risk still not covered" for the T9 Trust Boundaries section
  (the T10 review is where it gets defended). A deadline cited only from a
  private repo comes back with an id and no excerpt, a mild tension with "each
  with its citation"; accepted.
- **B. Withhold items whose refs are all private.** Strongest, with a count of
  withheld items. Over MCP the Quiz and most summaries would come back empty,
  which defeats the tool.

I recommend A and will build it unless you or Hriday prefer B; switching
later is small (one extra condition in the redaction pass). The decision is
recorded in section 10 either way.

## 4. Order of work

Each step is a commit with its tests.

1. **Probe test** (kept): `Client` over an in-process server, a sync tool in
   a thread on SQLite, `ToolError` surfacing its message, a
   `ResourceNotFoundError` raising `MCPError`, template resources, and
   `ToolAnnotations` in `tools/list`. Adjust the plan if any answer differs
   from section 2.
2. `_verified_output` with redaction, `get_agent_output`, the resource.
3. `list_deadlines`.
4. `request_quiz` with the guard.
5. Least-privilege and mutation checks (section 5).
6. Stdio test.
7. Docs: `docs/harness.md` section 7, `CLAUDE.md` (MCP server no longer
   unimplemented), optional `.mcp.json`, and the Trust Boundaries inputs.
8. Inspector run by hand against the compose stack; transcript in section 10.

## 5. Tests

`tests/unit/test_mcp_server.py`, in-process.

**Harness.** A fixture builds `sessionmaker(bind=db.get_bind(),
expire_on_commit=False)` and patches `app.mcp_server.SessionLocal` to it
(the `db` fixture's `StaticPool` engine allows use from the worker threads).
A small `call(server, ...)` helper wraps the async `Client` in `asyncio.run`
(`@pytest.mark.anyio` also works, the plugin is installed). The test's own
`db` session calls `expire_all()` before reading what a tool wrote. `_today`
is patched. Tool errors are matched by substring: the client sees
`Error executing tool <name>: <message>`. Two traps from probes: a row that is
flushed but not committed disappears once the tool's session closes on the
shared connection, so fixtures **commit** before every call; and
`Client.call_tool` does not raise on a tool error, it returns `is_error=True`,
so the `call` helper takes an `expect_error` argument and asserts `is_error`
either way (a "no row created" check alone would pass against a stub that
returns normally).

**Behaviour.**
- Tool list is exactly the three tools; the resource template is listed.
  Annotations: a test performs each call and compares a full row dump before
  and after against the declared `read_only_hint`; `request_quiz`'s
  `destructive_hint=False` is checked by asserting it only inserts (no row of
  any table is updated or deleted).
- `get_agent_output`: dropped and unverified items in the same run are
  absent; a cache-hit run resolves to the run holding the items (`run.id` is
  the reused run, `latest_run.id` the cache-hit row); `latest_run.status`
  shows `running` / `failed` while an older run still serves items; unknown id
  gives a `ToolError` naming the id and listing known agents; each of the four
  empty cases gets its own note; a failed latest run falls back to the last
  succeeded one; `items_from_latest_run` is False while a newer run is queued
  and True otherwise; `verification` carries the counts and the clipped
  disclosures. **Shortfall:** a fixture run for 3 requested questions that
  delivered 2 (the quiz agent's own note and `agent_details`) must show the
  "2 of 3 requested" sentence in `disclosures`, and must show neither
  `agent_details` nor the verifier's dropped-item notes.
- Resource: unknown id raises `MCPError`. For an agent with **no private
  refs**, the resource's items equal `routers.agents.agent_output(agent_id,
  db)["items"]` payloads exactly (an independent oracle; the test does not
  re-implement redaction) and the test first asserts there is at least one
  item, so two empty lists cannot pass. Redaction is tested only in its own
  tests.
- `list_deadlines`: past removed, today kept, ascending, unparseable-date
  items counted in `skipped_unparseable`, empty case has a note. `stale` is
  checked with a fixture that is fresh and one that is stale (both values, so
  the field cannot just be copied).
- `request_quiz`: queues a run with `trigger == "on_demand"` and the exact
  stripped payload; `"x "` and `"x"` are one request; empty, whitespace and
  oversized text are tool errors with no `AgentRun` row and no enqueue;
  **cache hit**: first call, then `orchestrator.execute_run(db, FakeLlm(...),
  run.id)` (as `test_quiz_agent.py` does) so a succeeded non-cache run
  exists, then an identical call returns `from_cache` and `output_run_id`
  equal to the first run's id, which equals `get_agent_output`'s `run.id`.
  The done rule is exercised end to end: after `execute_run`,
  `latest_run.id == run_id` with status `succeeded`; for a run that fails,
  `failed`; and a queued run B behind a succeeded run A shows
  `items_from_latest_run == False`.
- Guard: same text while queued returns the same run id, `already_running`,
  and enqueues once; different text raises `ToolError`; the cutoff is tested by
  patching `_utcnow` and setting `created_at` explicitly (31 minutes old does
  not block, 29 does; the test does not depend on the CI machine's clock);
  `running` and `verifying` also block; a stored `"x "` matches a new `"x"`
  (the stored side is stripped); a stored `None` or non-dict payload never
  matches. (SQL-side JSON equality would also find the plain rows on SQLite,
  so the test does not claim to prove Python-side matching; the stripped-side
  and non-dict cases are the ones that discriminate.)
- **Concurrency:** two `request_quiz` calls with the same text fired together
  with `asyncio.gather` on a **file-based SQLite database** (the shared
  `StaticPool` connection is not reliable across threads). The test widens
  the race window deterministically by patching `request_run` to sleep before
  it inserts (a barrier would deadlock under the lock). Exactly one
  `AgentRun` row and one enqueue. A mutation check removes the lock.

**Least privilege.**
- Plant distinct sentinel strings in: a run's `request_payload`, `error`,
  `verification_summary` notes and `agent_details`, a `verifier_note`, a
  dropped item's payload, a `ToolCall` row, `Resource.title`, `locator` and
  `ingest_error`, and a private item's `path` and `title`. The "raw files"
  requirement gets three separate strings on the private item: its
  `content_text`, the cited `excerpt` and the `evidence`, so a server that
  returns the cited item's raw text is caught as well as one that returns the
  citation. The `error` and `request_payload` sentinels sit on the **latest**
  failed or queued run (where an implementer would leak them through
  `latest_run`) as well as on the served run. Each sentinel sits on a row the
  tested call actually reads: the test asserts that the planted run is the one
  served, that `latest_run` is the planted one, and that the planted item is
  the one cited, so a sentinel on an unreachable row cannot pass vacuously.
  Serialize every tool response, the resource and every error text, and
  assert none appears.
- **Credentials tripwire.** No read path should touch credentials at all, so
  a ciphertext sentinel would be vacuous. Instead a SQLAlchemy
  `before_cursor_execute` listener fails the test if any statement issued
  during a tool or resource call mentions `credentials`, `tool_calls` or
  `llm_calls`. A separate test stores a PAT through `SecretStore`, with
  `monkeypatch.setenv("SECRET_KEY", ...)` and `get_settings.cache_clear()`
  before and after (settings are `lru_cache`d, so setting the variable late is
  silently ignored and the store writes a key file under `/data`; the
  `key_file` fixture in `test_secret_store.py` shows the pattern), and checks
  the plaintext PAT is absent from every response.
- A mystery-style item with extra top-level keys: allowed through (option A)
  and asserted so, which documents the choice in a test.
- Assert `set(run) == {"id", "finished_at"}`, `set(latest_run) == {"id",
  "status"}`, and the exact top-level key set of each result.
- **Redaction:** a credentialed repo item whose content is a sentinel, cited
  by a verified item with `excerpt` and `evidence`; checked through both
  tools and the resource: sentinel absent, `resource_item_id` and the
  `redacted` marker present, `redacted_source_refs` counted. Also: an item
  with one public and one private ref keeps only the public excerpt; an
  `evidence`-only ref on a public resource is returned; a citation to a
  deleted item is redacted (the test uses distinct ids, since SQLite can
  reuse a deleted max id).
- **Read-only:** a **full row dump** of every table (all columns) before and
  after each read path is identical, so an UPDATE is caught as well as an
  insert.

**Mutation checks.** Done by hand, once each, after the tests pass: drop the
verified filter, drop the date filter, skip redaction, return the run's
`error`, skip the length check, skip the in-flight guard, remove the lock,
return `agent_details`. Each must make a named test fail. The outcomes are
recorded in section 10 as the evidence. (They are not parametrized tests:
that would need production seams only for tests, and a reviewer reads the
record instead.)

**Stdio, two tests.** (1) `Client(StdioServerParameters(command=sys.executable,
args=["-m", "app.mcp_server"], env=..., cwd=backend))`: `tools/list` returns
the three tools. (2) A raw subprocess: send `initialize`, close stdin, read
**all** of stdout, and assert **every** line parses as JSON-RPC. Checking only
the first line would pass with a stray import-time `print`, because the
JSON-RPC response arrives first and the stray line second (the SDK redirects
fd 1 to stderr only once the transport starts). A single process cannot serve
both tests. The environment overrides the conftest's in-memory `DATABASE_URL`
with a file-based SQLite URL whose schema a separate engine created and sets
`PYTHONPATH`; a minimal explicit environment is enough on Windows too.

## 6. Risks

1. **Private content leaving through a client's model.** Citations of
   private repos are redacted (3.1) and tested with sentinels. Derived content
   (quiz questions, summaries, topics that are file names) is returned; that
   is the open decision in 3.5, and it is the main channel, not a corner case.
   Uploaded private files keep their excerpts.
2. **`request_quiz` spend.** Validation, the cache and the in-flight guard
   limit it to **one quiz at a time from this MCP process**. They do not cap
   the total: varying one character per call still runs quiz after quiz. No
   rate limit; a looping client is a known, bounded-in-parallelism cost. The
   guard also refuses free cache hits while another quiz is in flight.
3. **Prompt injection through output.** Output is returned as stored data and
   the descriptions say to treat it as course material. Items were already
   grounded by the verifier.
4. **Redis down after the queued row is committed** (`request_run` commits
   before it enqueues). The client gets the SDK's generic error and an orphan
   `queued` row remains. The same flaw exists on the API path; the 30-minute
   window stops an orphan from blocking MCP quizzes forever. Not fixed here.
5. **Worker not running.** The call succeeds with `queued` and the quiz never
   completes; the description says so.
6. **Schema not migrated yet.** The stdio server does not wait for alembic the
   way the API's startup does, so a tool called too early fails with the
   generic error. Documented, not fixed.
7. **Disclosure text.** `disclosures` are agent-authored sentences meant for
   the student and can name a scope label that paraphrases the caller's own
   request or a private item count. They are clipped (300 characters, 10 notes)
   and the verifier's notes and `agent_details` stay out. Accepted.
8. **Stderr.** The SDK logs tracebacks for unexpected errors and clients
   display stderr; SQLAlchemy errors can include statement parameters. We log
   no request bodies and add no logging of our own.
9. **UTC.** `date.today()` and the guard's cutoff assume the container runs in
   UTC. `created_at` is stamped with the database's `now()` (its session time
   zone) while the orchestrator uses `utcnow()` elsewhere; if the two differ
   the 30-minute window shifts. `as_of` is returned so the client sees the date
   used.
10. **MySQL versus SQLite.** In-process tests use SQLite and do not exercise
   MySQL's pooling or JSON handling. The Inspector run (step 8) is the only
   check of that.
11. **Import cost.** `request_run` imports `app.worker`, which builds
    `LlmClient()` lazily and needs no sign-in; the first call is slower.
12. **Windows host.** Eleven tests already fail locally on Windows (symlinks,
    path separators, key-file permissions) per my earlier check on `main`.
    The new tests must not add to that: the subprocess test uses
    `sys.executable` with no shell, and no test creates symlinks.

## 7. What the follow-up work needs from this

- Repo Progress: its items appear through `get_agent_output` with no wiring.
  Redaction covers `source_refs[].excerpt` and `.evidence` only, so its
  payload fields (status, summary) should be statuses and short facts and its
  commit evidence must go in `source_refs[].evidence`, not in payload text.
- Quiz page (Hriday): strip the text before sending, so page and MCP requests
  for the same text share a cache entry and the same in-flight match.
- `request_quiz` and the Quiz page share `request_run` and the payload shape
  `{"text": ...}`; `docs/quiz-agent.md` is the contract.

## 8. Out of scope

A run-lookup tool, listing agents, forcing runs, resource subscriptions,
prompts, HTTP transport, authentication (stdio, local, single user), editing
any harness file, sharing the reader with the routers, fixing the
commit-before-enqueue ordering in `request_run`, waiting for migrations.

## 9. Questions for the reviewer

1. Option A or B in section 3.5? If A, is the reworded guarantee acceptable
   for the Trust Boundaries write-up?
2. Is the guard (lock with the session opened after it, stripped Python-side
   payload match, 30-minute window, concurrency only) sound on MySQL as well
   as SQLite? Any race left within one process?
3. Can a client follow its quiz with the stated done rule, `items_from_latest_run`
   and `disclosures` alone, including the 3-requested-2-delivered case?
4. Any sentinel location, encoding or reachability gap left in the
   least-privilege tests?
5. Does anything in the stdio process still break in compose but not in
   tests?
6. Any test above that could not fail if the code were wrong?

## 10. Implementation notes

Decision recorded: **option A** (section 3.5), chosen by Brady on 2026-11-05.
Citations of private repositories are redacted; derived content is returned.

**Probe (step 1).** `tests/unit/test_mcp_sdk_behaviour.py` (5 tests, kept) pins
what section 2 says about `mcp` 2.3.0: `ToolError` text reaches the client with
an `Error executing tool <name>:` prefix and `is_error` set (no exception);
a plain exception is generic and leaks nothing; annotations are listed; sync
tools run off the event loop thread; a template resource reads, carries its
mime type, and `ResourceNotFoundError` arrives as `MCPError`. All as predicted.

**What was built.** `backend/app/mcp_server.py` (one reader,
`_verified_output`, used by both tools and the resource), 46 tests in
`tests/unit/test_mcp_server.py`, 2 in `tests/integration/test_mcp_stdio.py`.
Full suite: 449 passed, 11 failed; the 11 are the Windows-only failures
(nine symlink tests, directory ingestion, key-file permissions) that fail the
same way on `main`.

**Differences from the plan.**
- `list_deadlines` also returns `latest_run`, `items_from_latest_run` and
  `redacted_source_refs`, so it carries the same freshness information as
  `get_agent_output`.
- `items_from_latest_run` treats a succeeded cache-hit row as current (the
  newest result is the reused run's items), not as "different run".
- `_utcnow()` uses `datetime.now(timezone.utc)` made naive, to match the
  orchestrator's naive UTC stamps without `utcnow()`'s deprecation warning on
  the client's stderr (seen in the Inspector run).
- The concurrency test sleeps 0.3 s inside a wrapped `request_run`, as
  planned; with the lock removed it fails (below).

**Mutation checks** (each bug applied alone, the 46 server tests run, file
restored; script kept outside the repo). Every one was caught:

| Bug | Failing tests (first) |
|---|---|
| drop the verified filter | only_verified_items…, each_empty_case…, no_planted_secret… (3) |
| drop the date filter | list_deadlines_keeps_today…, …nothing_upcoming (2) |
| skip redaction | citations_are_withheld…, public_citations…, other_payload_fields…, odd refs, no_planted_secret (5) |
| return the run's `error` | no_planted_secret…, exactly_the_documented_fields (2) |
| skip the length check | unusable_quiz_text…[too long] (1) |
| skip the in-flight match | same_request_returns_that_run, stray_whitespace, simultaneous (3) |
| skip the in-flight refusal | different_request_is_refused, every_in_flight_status_blocks, non-text stored payloads (9) |
| remove the lock | two_simultaneous_requests…, session_is_opened_after_the_lock (2) |
| return `agent_details` | shortfall_is_disclosed…, disclosures_skip…, no_planted_secret, documented_fields (4) |
| do not strip the stored side | stored_request_with_stray_whitespace (1) |
| treat unresolvable ids as public | citation_that_is_not_an_object_or_has_a_bad_id (1) |
| open the session before the lock | session_is_opened_after_the_lock (1) |
| verifier notes in disclosures | disclosures_skip…, no_planted_secret (2) |
| always report items as current | newer_unfinished_run…[3], done_rule… (4) |
| stray `print()` at import | test_stdout_carries_only_protocol_messages fails; the Client-based stdio test still passes, which is why both exist |

**Inspector check (step 8), against the compose stack with MySQL.** Stack
started with only `backend` (plus its MySQL and Redis), no worker, so nothing
was spent. Host ports 3306 and 8000 were taken by other projects' containers,
so a temporary override file outside the repo remapped them to 3307 and 8001;
nothing else was touched. Node v22.23.4, `@modelcontextprotocol/inspector@2.12.0`,
command `docker compose exec -T backend python -m app.mcp_server`:

- `tools/list`: the three tools, with annotations `readOnlyHint: true` on
  the readers and `readOnlyHint: false, destructiveHint: false` on `request_quiz`.
- `list_deadlines`, `get_agent_output deadline_agent` and
  `resources/read copilot://agents/deadline_agent/output`: valid JSON, the
  never-run note, `stale: true`, `isError: false`. (The stack had no data.)
- `get_agent_output agent_id=nope`: `isError: true`, text
  `no agent 'nope'; known agents: catch_up_summarizer, concept_coverage_agent,
  deadline_agent, quiz_agent`. The resource for `nope` fails with the same text.
- `request_quiz`: first call queued run 1 (`already_running: false`); the same
  text with extra spaces returned run 1 with `already_running: true`; a
  different text returned the `already being built (run 1)` tool error. The
  Redis queue held one job. **This is the MySQL check:** the payload match in
  Python worked on a MySQL JSON column, and `created_at` (the database's
  `now()`) was in UTC, matching the code's cutoff.
- Cleanup: the test run row was deleted, Redis flushed (this project's only),
  and the stack stopped.

Not checked: a real quiz completing through the worker (spends model calls),
and the Inspector web UI.
