# The Harness: Contracts and Extension Points

This document is the reference for how agents plug into Course Copilot's
orchestration engine, and for the exact places the starter expects you to
extend it. Read it before writing any agent.

## 1. The agent manifest contract

An agent is one Python module in `backend/app/agents/` defining two things:

```python
from app.core.manifest import AgentContext, AgentManifest

MANIFEST = AgentManifest(
    agent_id="syllabus_policy_qa",        # unique, stable
    display_name="Syllabus Policy Q&A",
    description="Answers policy questions from the syllabus, with citations.",
    required_resource_tags=["syllabus"],  # fixed vocabulary only (app/config.py)
    optional_upstream_agents=[],          # agent_ids whose output this agent consumes
    output_archetype="text_block",        # one of the registered archetypes
    trigger="on_demand",                  # or on_resource_change / on_upstream_update
    cacheable=True,
    dashboard_widget=False,
)

def run(ctx: AgentContext) -> list[dict]:
    ...
```

Dropping a conforming module into `agents/` is the **only** registration
step. If you find yourself editing `app/core/` to make a new agent work,
you are breaking the property the project is graded on: at grading time a
staff-authored mystery agent is copied into `agents/` and must run with
zero changes to core harness code.

`run(ctx)` returns a list of plain dicts, each conforming to the manifest's
`output_archetype` (see `app/core/archetypes.py`) and each carrying at
least one `source_ref` (`{resource_item_id, excerpt}` — or structured
`evidence` for `project-code`-derived claims). The harness validates,
verifies, and stores them; agents never touch the database or the UI.

What `ctx` provides:

- `ctx.resources` — `{tag: [ResourceItemView, …]}` for each required tag,
  resolved against **current** tag state (user edits included). Missing
  tags resolve to `[]`; degrade gracefully, never crash.
- `ctx.upstream` — `{agent_id: [verified payload dicts]}` for the declared
  upstream agents that are installed, fresh and have output (see §3 for what
  that means). An upstream that isn't installed, never ran, or failed is
  simply absent from the dict; one that ran and produced nothing maps to `[]`.
- `ctx.request` — the on-demand request payload (e.g. the quiz free-text).
- `ctx.llm.generate(prompt, response_schema=…)` — the only LLM access an
  agent gets; every call is token/cost-logged against the run automatically.
- `ctx.allowed_tools` — the manifest's optional `tools` list; the only tools
  the tool loop will run for this agent (§5).
- `ctx.notes` / `ctx.details` — optional, written by the agent: plain-text
  disclosures and a JSON dict. They are stored on the run's
  `verification_summary` (`notes`, `agent_details`) next to the verifier's own
  drops, so an agent can say "asked for 20, 17 could be verified" where the
  UI and the API already show the summary. Agents that ignore them behave
  exactly as before.

## 2. Output archetypes

Five fixed shapes, rendered generically by the frontend and verified
generically by the grounding verifier:

| archetype | payload fields (plus `source_refs`) |
|---|---|
| `timeline_item` | `date`, `title`, `description` |
| `status_item` | `label`, `detail` (optional extra `state` badge) |
| `qa_item` | `question`, `choices[]`, `correct_index` |
| `card_item` | `front`, `back` |
| `text_block` | `heading`, `body` |

A team may add **one new archetype** for its student-designed agent:
register the schema with `register_archetype()` in
`backend/app/core/archetypes.py` and the renderer with
`registerArchetype()` in `frontend/src/archetypes/registry.tsx`. The five
shipped archetypes must keep rendering and verifying exactly as before —
mystery agents use them.

## 3. The run lifecycle (what the starter already does)

`request_run → [cache check] → queue → execute_run → validate → verify → store`

- **Triggers.** `on_resource_change` fires from resource add/edit/re-tag
  events via deterministic tag matching (no LLM — it must stay cheap).
  `on_demand` fires from the API (`POST /api/agents/{id}/runs`).
  `on_upstream_update` fires when a declared upstream finishes a run that
  produced new output (§3.1).
  A resource event also reaches agents that *depend on* the changed
  resource: an `on_resource_change` or `on_upstream_update` agent matches on
  its own tags and on the tags of everything upstream of it, so a dependent
  that shares no tag with a changed upstream is still refreshed. `on_demand`
  agents are only marked stale.
- **Caching (§13's required cost optimization).** For a `cacheable` agent,
  `request_run` fingerprints the currently-resolved inputs (item ids +
  content hashes + item metadata + request payload + the run ids of the
  upstream outputs it consumed); a match with the last verified run is
  recorded as a `from_cache` AgentRun and costs zero LLM calls. The
  Dashboard cost panel reports "N of M requested runs served from cache".
  The report counts every `AgentRun` row the harness creates, so upstream
  runs executed inline, cycle failures and cache hits for queued duplicates
  all appear in it; that is deliberate, it shows every run and every LLM
  call avoided.
- **Forced runs.** `force=True` (the "run" / "check now" buttons) regenerates
  the requested agent regardless of the cache, is recorded with
  `trigger="manual"`, and is never converted to a cache hit. It does not
  force the agent's upstreams; they run only if stale.

### 3.1 Dependencies between agents

- **Freshness.** An agent is *fresh* when its latest materialized run was
  computed from its current inputs, including the run ids of the upstream
  outputs it consumed. Staleness is transitive: an agent is stale when
  anything in its upstream closure is. A forced re-run of an upstream gets a
  new run id, so its dependents become stale even if the output is identical.
- **Running a dependent.** `execute_run` first walks the agent's upstream
  closure once, leaf-first (topological order, diamonds run the shared
  upstream once), and runs every stale upstream **inline** in the same job.
  An agent is attempted at most once per job. An upstream that fails is
  recorded as a failed run and contributes nothing; the dependent still runs.
  An upstream is never fed its old output after a failed re-run.
- **Settled failures.** An agent whose latest run failed on exactly the
  inputs it has now is not retried automatically and does not hold its
  dependents stale. It is retried when its inputs change or when it is forced
  itself.
- **Cycles.** A dependency cycle is detected before anything runs. The
  request is recorded as a `failed` run whose `error` names the cycle
  (`dependency cycle: a -> b -> a`); nothing is queued and nothing loops.
  Listing endpoints report such agents as stale.
- **Notifying dependents.** After a job settles, every `on_upstream_update`
  agent that lists an agent which just produced new output is requested once;
  the fingerprint decides whether it actually runs. A notification failure
  never changes the status of the run that finished.
- **Queued duplicates.** When a queued automatic run's inputs turn out to be
  unchanged since the last materialized run (for example it was already
  satisfied inline by a dependent), it is served from cache instead of
  regenerating.
- **Jobs.** The agents queue allows a job 1800 seconds, because one job can
  run a whole chain. A job timeout marks the current run failed and stops the
  job; a run left `running` by a hard kill is not reaped.
- **Verification.** Every output item passes the generic grounding check in
  `app/core/verifier.py`: an LLM-as-judge decides whether the cited
  evidence supports the item. The DEFAULT failure policy is *retry the
  judgment once, then drop the item and disclose the drop* in
  `verification_summary` (shown in the UI). This policy is deliberately
  replaceable — document whatever your team ships.

## 4. STUDENT WORK: the marked extension points

Search the backend for `STUDENT WORK` — every stub is marked. In summary:

1. **Upstream dependency resolution** — implemented
   (`orchestrator.resolve_upstream_outputs`, `app/core/dependency_graph.py`):
   topological execution order, missing-or-stale upstreams run first,
   cycle detection and rejection, and upstream payloads + run ids feeding the
   fingerprint. See §3.1 for the behavior.
2. **Upstream update propagation** — implemented
   (`orchestrator.propagate_upstream_update`) for `on_upstream_update`
   agents, plus the chain-following resource events described in §3.
3. **SecretStore** — `app/core/secret_store.py`: encrypted-at-rest PAT
   storage. The private-repo fetch path is already wired to it; public
   repos clone anonymously and never touch it. The raw token must never
   exist in plaintext in the DB, config, or logs.
4. **Path confinement and untrusted content** — `tools.resolve_inside`
   and `untrusted.wrap_untrusted` (§5, §6).
5. **The tool loop** — implemented (`tool_loop.run_tool_loop`); see §5 for
   the rules it enforces.
6. **The MCP server** — `app/mcp_server.py` (§7).
7. **Your agents** — Quiz (on_demand, parses free text itself; its page
   persists attempts to the shipped `quiz_attempts` tables through
   `routers/quiz.py`, see docs/quiz-agent.md), Repo Progress (uses
   the tool loop, see docs/repo-progress-agent.md), and your own
   student-designed agent + UI.

Things that are grading infrastructure and must NOT change: the 11-tag
vocabulary, the manifest contract's shape (including the `tools` field),
the five shipped archetypes' behavior, the plug-in discovery mechanism,
the signatures of `run_tool_loop`, `resolve_inside`, `repo_tools` and
`wrap_untrusted`, the `ToolCall` table and its endpoint, and the LLM
environment contract (`LLM_BASE_URL` / `LLM_MODEL` honored by all LLM traffic —
grading runs your containers against the mock service in `mock_llm/` with
scripted responses).

## 5. Tools and the tool loop

Most agents here are one structured `generate()` call inside a fixed graph:
a *workflow*. An agent that lists `tools` in its manifest gets a
model-driven loop instead: the model decides which tool to call next, and
the harness decides whether to run it.

```python
MANIFEST = AgentManifest(..., tools=["list_files", "read_file", "git_log"])

def run(ctx: AgentContext) -> list[dict]:
    root = repo_fetch.local_clone_path(item.locator)
    result = run_tool_loop(ctx, prompt, repo_tools(root), max_steps=6)
    ...
```

- `app/core/tools.py` — `ToolSpec` (what the model sees, plus a handler
  it never sees), the three read-only repo tools, and `resolve_inside`,
  which every path-taking tool calls (student work).
- `app/core/llm.py` — `generate_with_tools(messages, tools)` makes one
  model turn and returns its `function_calls` (empty when the model
  answers). It is cost-logged like every other call. The message format
  is documented there; no SDK types reach harness code.
- `app/core/tool_loop.py` — `run_tool_loop`. Its docstring is the contract:
  allowlist from `ctx.allowed_tools`, refusals and errors returned to the
  model, a step budget, and a `ToolCall` row per requested call. In detail:
  - **Allowlist.** Only tools in both the `tools` argument and
    `ctx.allowed_tools` are declared to the model or run; any other name is
    recorded `not_allowed`. The check uses the name exactly as the model sent
    it. A tool with `changes_state=True` is never declared or run (there is no
    approval step) and a call to one is recorded `refused`; this is a
    deliberate tightening of the docstring, and no manifest can reach it
    because manifest `tools` are limited to the read-only repo tools.
  - **What the model gets back.** A refusal or error reply is plain text,
    escaped (`<` becomes `&lt;`) and clipped to 500 characters; for an
    unexpected exception it names only the exception's type, never its
    message. A successful result is rendered as readable text and wrapped in
    exactly one pair of `<untrusted_content>` markers (non-text scalars such
    as `truncated` stay beside it), because everything a repo tool returns is
    repository text.
  - **Budget.** Every requested call is a step. After `max_steps` calls the loop
    returns `stopped="step_limit"` with empty text and makes no further model
    call, so it makes at most `max_steps` model calls. If one model turn asks for
    more calls than the budget has left, the extras are dropped and not
    recorded. A caller must handle the empty text, for example with a final
    tool-free call over the evidence in `result.calls`.
  - **Trace.** Each call is committed as a `ToolCall` row before the next model
    call. The stored `step` continues from the run's existing rows, so an agent
    that runs the loop twice in one run gets one numbering; `ToolCallRecord.step`
    is 1-based within each call. Stored `args` are always a bounded JSON object
    and `result_preview` a bounded string (an `ok` preview is raw repository text:
    anything that puts it in a prompt must wrap it). If a job timeout hits while
    a handler runs, that call is recorded as an `error` row and the timeout is
    re-raised.
- **Real-model note.** Gemini 3 attaches an opaque `thought_signature` to a
  function call and returns a 400 unless the next request sends the call
  back with it. `FunctionCall.thought_signature` carries it through the
  loop untouched; code that copies or rebuilds a call must keep it.
- `GET /api/runs/{run_id}/tool-calls` — the trace, refused calls included.

Design for a compromised model. A crawled page or a repo file can talk the
model into asking for anything; the loop is safe only if the allowlist,
the argument checks and the budget hold no matter what it asks for.
Grading tests exactly that, with a scripted model.

## 6. Untrusted content

Resource text goes into a prompt only through
`wrap_untrusted(content, source)` (`app/core/untrusted.py`, student work),
with `UNTRUSTED_NOTICE` in the prompt. The markers tell the model which
text is data. They lower the odds an injection works; they don't replace
§5's containment.

## 7. The MCP server

`app/mcp_server.py` (student work) exposes Course Copilot over the Model
Context Protocol, stdio transport, from inside the backend container:

```bash
docker compose exec -T backend python -m app.mcp_server
```

Any MCP client can launch that command; instructions.md (T7) shows how
to check it with the MCP Inspector. stdout belongs to the protocol: log to
stderr, never a request body.

What it offers (design and reasons: `docs/plan-mcp-server.md`):

| | |
|---|---|
| `list_deadlines()` | Deadline agent output dated today or later, earliest first, with citations. Undated items are counted in `skipped_unparseable`. |
| `get_agent_output(agent_id)` | Latest verified items of any registered agent. An unknown id is a tool error listing the known ones. |
| `request_quiz(text)` | Queues one `quiz_agent` run (`request_run`, trigger `on_demand`, text stripped). Returns `run_id`, `status`, `from_cache`, `output_run_id`. |
| `copilot://agents/{agent_id}/output` | The same JSON as `get_agent_output`. |

All of it comes from one reader (`_verified_output`) that builds the response
from allowed fields only, so a new column cannot leak by being added. A result
carries the run that holds the items (`run`), the newest run of any kind
(`latest_run`, with its status), whether the items are that run's
(`items_from_latest_run`), and the run's disclosure notes
(`verification.disclosures`, for example "17 of 20 requested questions could
be verified"). A client follows a quiz by polling `get_agent_output`: it is
done when `latest_run.id` equals the returned `run_id` and the status is
`succeeded`.

**What is withheld.** Run internals (request payload, error text, verifier
notes, `agent_details`), the tool-call trace, resource titles and locators,
and credentials never leave. The cited `excerpt` and `evidence` of a resource
with a `credential_ref` (a private repository) are replaced by a `redacted`
marker, and so is a citation whose item no longer exists. When such a
citation carried structured `evidence` (a claim derived from repository
files, like the Repo Progress agent's), the item's free-text `detail` is
replaced by the same marker; `label` and `state` stay. **What is not:**
questions, summaries and topics an agent generated from private text are
returned and may closely follow the source, and an uploaded file keeps its
excerpts. `request_quiz` lets the caller choose what a quiz covers.

**Spend.** `request_quiz` allows one quiz in flight at a time from the MCP
process (a lock, and a check of `queued`/`running`/`verifying` runs from the
last 30 minutes). That limits concurrency, not total spend; the Quiz page is
not covered.

