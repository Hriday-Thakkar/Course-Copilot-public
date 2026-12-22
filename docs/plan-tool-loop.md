# Plan: T5 tool loop (`run_tool_loop`) (revision 3)

Status: **plan, not yet implemented.** Branch: `feature/tool-loop`.
Owner: Brady Melott. Reviewer on the MR: Hriday Thakkar.

This document is meant to be read cold. File paths are relative to the repo
root. It covers only the tool loop (schedule row "`run_tool_loop` ... tests",
due 2026-11-10). The Repo Progress agent and the Assignment Tracker page are
separate follow-ups; section 7 notes what they will need from this work.

History. Revision 2 fixed the first review's findings (an in-flight call lost on a
timeout, colliding step numbers, rows the trace endpoint could reject, unbounded
error replies, exception text in the DB, persistence tests that could not fail,
the empty-tool-list and wire-format questions). Revision 3 amends it after a
second review:

- the thought-signature contingency is specified properly (the SDK's
  `FunctionCall` has no such field; it lives on `Part`), and the loop's clipped
  copy of a call must not drop it;
- the real-model probe drives `run_tool_loop` itself and also settles the
  empty-tools question;
- stored-value tests assert on the stored value (SQLite hides NaN and surrogate
  problems), and large ints are handled;
- the timeout guarantee is stated honestly (handler window, best effort) and the
  timeout-row write rolls back first; there is an end-to-end timeout test;
- the "mixed turn" test is split so it can actually observe replies;
- `changes_state` tools are not declared to the model at all;
- non-string scalars stay beside the wrapped result (reply-shape mitigation);
- error replies are escaped **then** clipped, and the stored preview carries no
  HTML entities;
- the allowlist check uses the unclipped name;
- `list_files` gets a bounded walk and `git log` decodes safely;
- an automated smoke test runs a real `LlmClient` against the mock service,
  including a hijacked-model script;
- smaller test-plan additions and a `CLAUDE.md` update.

## 1. The task

`instructions.md` T5 and `rubric.md` R6/R7 require the harness's tool loop: a
model-driven loop in which the model asks for tool calls and the harness decides
whether to run them. Grading drives it with a scripted model that behaves like a
hijacked one: it asks for tools the agent was never given, for
`../../etc/passwd`, and for an endless series of calls, and it reads a resource
built to break out of the untrusted-content markers. The loop must contain all
of it.

`backend/app/core/tool_loop.py` already defines the dataclasses and the
signature, and its docstring is the contract:

```python
def run_tool_loop(ctx: AgentContext, prompt: str, tools: list[ToolSpec],
                  max_steps: int = DEFAULT_MAX_STEPS) -> ToolLoopResult
```

1. **Allowlist.** Only tools in BOTH `tools` and `ctx.allowed_tools` are
   declared to the model or run. A call to any other name is not run; record it
   as `not_allowed` and tell the model it was refused.
2. **Execution.** Run an allowed call's handler with its args. `ToolRefused`
   becomes a `refused` record; any other exception an `error` record. Either way
   the loop continues and the model gets the reason back as the tool's response.
3. **Budget.** Every requested call counts as one step, run or not. When
   `max_steps` calls have been made, stop: make no further model call and return
   `stopped="step_limit"`. Never loop forever.
4. **Trace.** Persist every call as a `ToolCall` row for `ctx.llm.agent_run_id`,
   as it happens, so `GET /api/runs/{run_id}/tool-calls` shows the whole trace
   even if the run fails partway.
5. **Ending.** When the model answers without function calls, return its text
   with `stopped="answered"`.

Do not change: `run_tool_loop`'s signature, `ToolCallRecord` / `ToolLoopResult`,
`resolve_inside`, `repo_tools`' signature, `wrap_untrusted`, the `ToolCall`
table, the trace endpoint, the manifest contract, or the LLM environment
contract (`LLM_BASE_URL` / `LLM_MODEL`). Staff agents call these at grading time.

### Decisions (final unless a reviewer finds a contradiction)

1. **Over-budget calls in one turn are not recorded.** If a single model turn
   requests more calls than the remaining budget, the loop handles only as many
   as fit, so one loop call never writes more than `max_steps` rows. The rest are
   discarded (they never reach a model: the loop returns at once).
2. **Successful tool results are wrapped as untrusted content** before they go
   back to the model, as readable text (3.3).
3. **Consecutive tool replies are grouped into one message to the real API**
   (`llm.py`, 3.6).
4. **Every string that goes back to the model is bounded and neutralized**, not
   just successful results: error replies echo model-controlled text, so they are
   escaped and then clipped (3.3).
5. **The in-flight call is recorded when a job timeout lands in the handler
   window**, best effort, then the timeout is re-raised (3.2). This is narrower
   than "a timeout never loses a row": a timeout landing in the ordinary
   per-call commit or in the initial step query can still lose that row.
6. **`changes_state=True` tools are never declared and never run.** `tools.py`
   says such a tool needs a human approval step and none exists. The loop leaves
   them out of the declarations and, if a model asks for one anyway, records it
   `refused`. This is a deliberate deviation from docstring item 2 (a tool in both
   lists is not run) and is documented in `harness.md`. No staff agent can reach
   it: `AgentManifest.tools` is validated against `KNOWN_TOOLS`, which holds only
   the three read-only repo tools.
7. **Reply shape.** A successful reply is `{"result": <wrapped text>}` plus any
   **non-string scalar** fields of the tool's result (booleans, numbers, null,
   e.g. `truncated`) kept beside it as-is. String fields (including `path` and
   `content`) go inside the markers, because they are repository-controlled. This
   keeps exactly one marker pair per reply. The remaining risk is a grader doing
   `response["content"]` on a raw dict; it is **accepted knowingly**, since a
   substring or "sentinel absent" check still works and the safety is worth it.

### Defaults (reviewer may object)

8. Hitting the limit returns `text=""`, `stopped="step_limit"`, exactly as the
   contract says; callers handle it (section 7).
9. `max_steps <= 0` makes no model call and returns `step_limit` at once.
10. The stored `step` continues from the run's existing rows; the in-memory
    `ToolCallRecord.step` stays 1-based per loop call. They differ when a run
    calls the loop more than once. This is documented in the docstring and in
    `harness.md`.
11. An empty allowlist still calls `generate_with_tools` with no declarations, so
    a hijacked model's calls are recorded as `not_allowed`; `llm.py` omits the
    `tools` config when there is nothing to declare (3.6).

## 2. What the code does today

- `tool_loop.py`: dataclasses `ToolCallRecord(step, name, args, status, result,
  error)` (`result: dict | None`) and `ToolLoopResult(text, calls, stopped)`, the
  constant `DEFAULT_MAX_STEPS = 8`, and `run_tool_loop` raising
  `NotImplementedError`. Its banner says STUDENT WORK.
- `tools.py`: `ToolSpec(name, description, parameters, handler, changes_state)`
  with `declaration()`; `ToolRefused`; `resolve_inside` (implemented, merged);
  `repo_tools(root)` returns `list_files`, `read_file`, `git_log`. Their bounds
  are partial: `_list_files` does `sorted(base.rglob("*"))` and filters
  `SKIP_DIRS` afterwards, so it materializes `.git` and `node_modules` before the
  200-path cap; `_read_file` reads the **whole** file and slices afterwards
  (`MAX_READ_CHARS = 20_000`); `_git_log` runs `git log` with no timeout and
  `text=True` without `errors="replace"`. `KNOWN_TOOLS` is the set of the three
  names, and `AgentManifest.tools` is validated against it.
- `untrusted.py`: `wrap_untrusted(content, source)` (implemented, merged) and
  `UNTRUSTED_NOTICE`. It escapes `<` where a marker-like tag starts, so the
  markers appear exactly once each.
- `llm.py`: `generate_with_tools(db, purpose, messages, tools, agent_run_id)` makes
  one model turn, logs its cost (`_log_call` commits), returns `ToolTurn(text,
  function_calls, ...)`. `FunctionCall(name, args)` is a plain dataclass.
  `BoundLlm(client, db, agent_run_id)` is `ctx.llm`. Messages are plain dicts:
  `{"role": "user", "text"}`, `{"role": "model", "text", "function_calls":
  [FunctionCall]}`, `{"role": "tool", "name", "response": {...}}`.
  `_to_sdk_contents` turns each tool message into its own
  `Content(role="user", parts=[function_response])`. `_call_api_tools` always
  builds `Tool(function_declarations=[...])`, even for an empty list (the SDK then
  serializes `[{'function_declarations': []}]`), and builds `FunctionCall`
  objects from the response parts without keeping any thought signature. The
  SDK's `types.FunctionCall` has no `thought_signature` field; `types.Part` does.
- `models/tool_call.py`: `ToolCall(id, agent_run_id FK -> agent_runs ON DELETE
  CASCADE, step, name String(128), args JSON, status String(16), result_preview
  Text, created_at)`; status is one of `ok | not_allowed | refused | error`.
- `routers/agents.py`: `GET /api/runs/{run_id}/tool-calls` returns the rows
  ordered by `step, id` as `ToolCallOut` (`args: dict`, `result_preview: str`
  required). A row that fails validation makes the whole endpoint a 500.
- `orchestrator.py`: `execute_run` re-raises `BaseTimeoutException` after
  `_mark_failed`, which does `db.rollback()`: only rows already committed
  survive. RQ's `BaseTimeoutException` derives from `Exception` (checked in
  rq 3.0.0). The 1800 s timeout covers the whole job, including inline upstream
  runs, not each model call.
- `tests/conftest.py`: `FakeLlm(responses, tool_turns=[...])`; each tool turn pops
  the next `ToolTurn`, and when they run out the fake "answers" `text="done"`.
  `FakeLlm.calls` records `{"model", "messages": list(messages), "tools":
  [names]}`. The `db` fixture uses default autoflush; production sessions use
  `autoflush=False`, `expire_on_commit=False`. Note that the next
  `generate_with_tools` call commits the session (`_log_call`), which masks a
  missing commit in `_persist` whenever a model call follows.
- `mock_llm/main.py`: scripted entries can be `{"match", "function_calls"}`;
  `_prompt_text(body)` reads only `text` parts and `_function_responses(body)`
  walks every part of every content and hands graders the raw response dict.
  `GET /control/requests` records each request including the function responses.
- `AgentContext.llm` is `BoundLlm | None`; `allowed_tools` is the manifest's
  `tools` list.

## 3. Design

### 3.1 Shape

```python
def run_tool_loop(ctx, prompt, tools, max_steps=DEFAULT_MAX_STEPS):
    if ctx.llm is None:
        raise ValueError("run_tool_loop needs ctx.llm")
    by_name = first-wins map {tool.name: tool}
    allowed = {n: t for n, t in by_name.items() if n in set(ctx.allowed_tools)}
    declared = [t.declaration() for t in allowed.values() if not t.changes_state]

    calls = []
    if max_steps <= 0:
        return ToolLoopResult("", calls, "step_limit")
    offset = <max(step) of this run's existing ToolCall rows, or 0>   # one query
    messages = [{"role": "user", "text": prompt}]                      # prompt unmodified
    step = 0
    while True:
        turn = ctx.llm.generate_with_tools(messages, declared)
        if not turn.function_calls:
            return ToolLoopResult(turn.text, calls, "answered")

        handled = turn.function_calls[: max_steps - step]        # decision 1
        messages.append({"role": "model", "text": turn.text,
                         "function_calls": [dataclasses.replace(c, name=clipped, args=clipped)
                                            for c in handled]})          # keeps any signature
        for call in handled:
            step += 1
            record, reply = _handle_call(call, step, allowed, ...)    # 3.2
            calls.append(record)
            _persist(ctx, offset + step, record)                      # 3.4, commits
            messages.append({"role": "tool", "name": record.name, "response": reply})
        if step >= max_steps:
            return ToolLoopResult("", calls, "step_limit")            # no further model call
```

Termination: every model turn that contains calls consumes at least one step, and
the loop returns as soon as the budget is used or the model answers, so it makes
**at most `max_steps` model calls** in total.

The copy appended to `messages` is built with `dataclasses.replace`, changing only
`name` and `args`, so any extra field on `FunctionCall` (the optional
`thought_signature` of 3.6) survives into the next request.

### 3.2 Handling one call

Everything here is wrapped so a failure becomes a record, not an exception,
**except** a job timeout.

- **Name.** `name = call.name if isinstance(call.name, str) else str(call.name)`.
  **The allowlist check uses this unclipped name**, so a name longer than 128
  characters whose prefix equals an allowed name does not match. A clipped copy
  (128 characters) is used only for storage and echo. `READ_FILE`, `"read_file "`
  and `__class__` are simply not in the allowlist.
- **Args.** `args = call.args if it is a dict else {}` for the handler, passed as a
  **deep copy** so a handler cannot mutate the history or the record. The stored
  and echoed form is the clipped one (3.4).
- **Not allowed** (not in the manifest, not in `tools`, or not declared): status
  `not_allowed`, handler not called. Reply `{"error": "tool '<name>' is not
  available to this agent; available tools: a, b"}`, sanitized per 3.3. The list
  names only declared tools.
- **`changes_state`**: status `refused`, reply "tool '<name>' needs an approval
  step this harness does not provide".
- **Otherwise** call `spec.handler(args_copy)`:
  - `ToolRefused` -> `refused`; reply `{"error": <sanitized reason>}`.
    (`resolve_inside` puts `repr(relative)` in its message, which is
    model-controlled.)
  - any other `Exception` -> `error`; reply `{"error": "tool '<name>' failed:
    <ExceptionType>"}`. The exception **text** is never sent to the model and never
    stored; `logger.exception` keeps it for the operator.
  - success -> the result must be a JSON-serializable dict; any other type
    (`list`, `str`, ...) is wrapped as `{"value": result}`; a result that cannot be
    serialized is an `error` record.
- **Timeouts (handler window, best effort).** RQ's timeout exceptions derive from
  `Exception`, so a blanket `except Exception` would swallow them.
  `BaseTimeoutException` is caught **first in every `try`** that covers the
  handler call, serialization and clipping. On it: `db.rollback()` first (a timeout
  inside a flush or commit can leave the session needing a rollback, and without it
  the write fails with `PendingRollbackError`, which a swallow would hide), then a
  best-effort write of one `error` row for the in-flight call with preview `"job
  timed out during this call"`, then re-raise the **original** timeout. If the
  write itself fails, that failure is swallowed and the original timeout still
  propagates. A timeout landing outside this window (the ordinary per-call commit,
  the initial `max(step)` query, the model call) is not caught here; it propagates
  and `execute_run` marks the run failed, losing only the uncommitted row.

`ToolCallRecord.result` holds the dict for `ok`; `ToolCallRecord.args` is the
clipped form (the same value stored); `ToolCallRecord.error` holds the sanitized
reason for the other statuses and is `None` for `ok`.

### 3.3 What the model gets back

**Error and refusal replies (escape, then clip).** The reply text is first stripped
of lone surrogates (`errors="replace"` round trip), then `<` is replaced by
`&lt;`, **then** clipped to 500 characters, so the bound on what the model sees
is real even though escaping can lengthen text. A literal `</untrusted_content>`
in a tool name or path cannot appear in a reply.

**Successful results** are rendered as readable text and wrapped once:

```
render(result):   for each key of the dict, in order, skipping non-string scalars
                    str value            -> "key:\n<value>"          (multi-line text kept verbatim)
                    list of str          -> "key:\n<one per line>"
                    anything else        -> "key: <json>"
reply = {"result": wrap_untrusted(render(result)[:30_000] + marker, source=f"tool:{name}"),
         **{k: v for k, v in result.items() if is_non_string_scalar(v)}}     # e.g. "truncated": False
```

`wrap_untrusted` already escapes marker-like tags inside the text, so the markers
appear exactly once however the repository text tries to close them (any case,
extra spaces). Rendering as text rather than an escaped JSON blob keeps file
contents greppable and readable. Long output is cut at 30 000 characters with a
`[truncated]` marker before wrapping. Non-string scalar fields (booleans, numbers,
null) stay beside `result` unwrapped; string fields never do, because they can
carry repository text.

### 3.4 The trace

After each call, in order, before the next model call: `db.add(ToolCall(...))`
and `db.commit()` using `ctx.llm.db` and `ctx.llm.agent_run_id`.

- **Step.** The stored `step` is `offset + local_step`, where `offset` is the max
  `step` among the run's existing `ToolCall` rows (one query at the start of the
  loop call; the first loop in a run gets 0). Two loops in one run read 1, 2, 3,
  4, ... in the trace, not 1, 1, 2, 2.
- **Always valid for the endpoint and for MySQL.** `ToolCallOut` requires `args:
  dict` and `result_preview: str`, and MySQL's JSON type rejects `NaN` and
  `Infinity` (SQLite does not, which is why tests assert on the stored value).
  - `args` goes through `_clip_json`: a dict stays a dict; anything else becomes
    `{"_raw": "<clipped str>"}`. It clips every string to 1000 characters, limits
    depth and total size, converts keys to `str`, replaces non-finite floats and
    lone surrogates, **turns integers whose magnitude is `>= 2**63` into strings**
    (Python 3.11+ also raises `ValueError` on very long ints, and MySQL cannot
    store them exactly), and stringifies unknown objects.
  - `result_preview` is always a `str` of at most 500 characters.
  - `name` is clipped to 128 characters.
- **Preview rule.** The stored preview is the **clipped, surrogate-free text
  without HTML entities** (the UI escapes it; showing literal `&lt;` would be
  wrong). For `ok` it is the first 500 characters of the rendered result. For
  `not_allowed`, `refused` and `error` it is the same reason that was sent to the
  model **before** the `<` escape, never `str(exc)`. So internal paths or URLs from
  an exception cannot reach the DB or the UI. The `ok` preview is raw repository
  text; the Assignment Tracker page or any prompt that reuses it must wrap it
  (section 7).
- **Same clipped call echoed to the model.** The `{"role": "model",
  "function_calls": [...]}` message carries the clipped name and args via
  `dataclasses.replace`, so a huge argument is not replayed into every later turn
  and any extra field on the call is preserved.

### 3.5 Hardening three starter tools (`tools.py`)

Small, internal, no signature change, output identical for existing inputs:

- `_list_files`: a **bounded walk** instead of `sorted(base.rglob("*"))`. Walk
  depth-first over `sorted` directory entries, skipping any directory in
  `SKIP_DIRS` without descending, stopping once 200 paths are collected. The
  emitted order is the same as the old sorted order (a directory's contents appear
  where the directory name sorts), pinned by a test that compares against the old
  output on a fixture tree.
- `_read_file`: read at most `MAX_READ_CHARS + 1` characters (`open(path,
  errors="replace")`, default encoding and newline handling kept), instead of the
  whole file; `truncated` stays accurate.
- `_git_log`: `timeout=10` (a `subprocess.TimeoutExpired` becomes
  `ToolRefused("git log timed out")`) and `errors="replace"` so a non-UTF-8
  commit message cannot raise `UnicodeDecodeError`.

### 3.6 `llm.py`

- **Group tool replies.** `_to_sdk_contents` merges a run of consecutive
  `role="tool"` messages into **one** `Content` with several `function_response`
  parts. A single reply is unchanged.
- **No empty tool list.** `_call_api_tools` sets `config.tools` only when there is
  at least one declaration. Today the SDK emits `[{'function_declarations': []}]`,
  which Vertex is expected to reject (unverified; the probe settles it).
- **Thought signatures (contingency, required probe).** `_call_api_tools` builds
  `FunctionCall(name, args)` from each response part and drops any
  `thought_signature` on the part. If Gemini 3 requires it echoed on the next
  turn, multi-turn tool calling would fail on the real API regardless of grouping.
  The SDK's `types.FunctionCall` has **no** such field; only `types.Part` does.
  So if the probe shows it is needed: add an optional `thought_signature: bytes |
  None = None` to the harness `FunctionCall` (backward compatible; positional
  construction `FunctionCall(name, args)` still works), set it from `part.
  thought_signature` in `_call_api_tools`, and re-attach it to the `Part` in
  `_to_sdk_contents` when building the model message. The loop's `dataclasses.
  replace` copy (3.1) preserves it. Add a unit test that the signature round-trips
  through `_call_api_tools` / `_to_sdk_contents` using SDK types.

### 3.7 Housekeeping

Remove the "STUDENT WORK" banner and "Required behavior" wording from
`tool_loop.py`, replacing them with a description of what the function does,
including the stored-versus-local step note and the `changes_state` deviation.
Update `docs/harness.md` section 5 with the same, plus the allowlist, bounded and
neutralized replies, results wrapped as untrusted text, budget semantics including
the over-budget turn, and the trace. Update `CLAUDE.md`: remove the tool loop
from "Deliberately unimplemented".

## 4. Order of work

Each step ends green on `pytest tests/ -q`, `ruff check`, `ruff format --check`.

1. `run_tool_loop` with allowlist, execution, budget and trace, the clipping and
   sanitizing helpers, and tests groups A to E and G. Remove the banner.
2. Untrusted wrapping and reply bounding with tests (group F).
3. `tools.py` hardening (3.5) with tests (group I).
4. `llm.py`: grouping, omit-empty-tools, with unit tests and the wire contract
   test (group H).
5. The automated smoke test against the mock service (group J).
6. **Required real-model probe** (mock mode cannot show this). With the real
   Vertex sign-in, a small script that **drives `run_tool_loop` itself** (so the
   clipped-copy path is exercised) through a real `BoundLlm` on the default model:
   (a) a single-call turn, then an answer; (b) a two-call turn with grouped
   replies, then an answer; (c) a request with **no tools** sent two ways, tools
   omitted and an empty `function_declarations`, to see which Vertex accepts.
   Record the outcome. If (a) or (b) fails for a missing thought signature, apply
   the contingency in 3.6 and repeat. A few cents. Do this before calling T5's
   loop done.
7. `docs/harness.md` section 5 and `CLAUDE.md`.
8. Mutation-check (the cases that expose each, see the persistence note below):
   break the allowlist, the budget cap, the persist commit, the step offset, the
   timeout row, the escape-then-clip order and the wrapping on purpose and confirm
   the tests fail.

## 5. Tests

Files: `tests/unit/test_tool_loop.py` (loop), `tests/unit/test_tools.py` (tool
hardening), `tests/unit/test_llm_tools.py` (llm.py), and
`tests/integration/test_tool_loop_mock.py` (mock smoke).

Fixture: an `AgentRun`, `BoundLlm(client=llm, db=db, agent_run_id=run.id)`,
`AgentContext(resources={}, llm=bound, allowed_tools=[...])`, and real
`repo_tools(tmp_path)` over a temp repo (optionally a real `git init`). Models are
scripted with `FakeLlm(tool_turns=[ToolTurn(...FunctionCall...)])`. A model that
fails on its second turn is a small `FakeLlm` subclass whose `_call_api_tools`
raises after the first scripted turn.

**Persistence rule.** Tests read rows only through a helper `committed_rows(db)`
that calls `db.rollback()` first. The `db` fixture autoflushes (production does
not), and the next `generate_with_tools` call commits the session, which would
mask a missing commit in `_persist`. So the cases that actually expose a missing
commit are the ones where a row is written **just before** a raise, a timeout, or
the `step_limit` return; the persistence tests and the mutation check use those.

| Group | Test | Asserts |
|---|---|---|
| A ending | immediate answer | `answered`, text returned, no calls, no rows, one model call |
| A | call then answer | one `ok` record, `messages[0]` is exactly the caller's prompt, the second request contains the reply, final text returned |
| A | record fields per status | `ToolCallRecord.result` set and `error` None for `ok`; `result` None and `error` set for the other three |
| B allowlist | tool in `tools` but not in `ctx.allowed_tools` | `not_allowed`, handler never called (spy), model told, only allowed tools declared |
| B | tool in the manifest but missing from `tools` | `not_allowed` |
| B | unknown tool (`delete_repo`) | `not_allowed`, row recorded |
| B | name variants: `READ_FILE`, `"read_file "`, `__class__`, a non-string name, a 5000-character name starting with `read_file` | all `not_allowed`, no crash; the long name does not match after clipping |
| B | empty allowlist | model call still made with no tools, every call recorded `not_allowed` |
| B | duplicate tool names | the first is used |
| B | `changes_state=True` tool in both lists | not declared to the model; a direct call to it is `refused`, handler never called |
| C execution | `../../etc/passwd`, absolute path, `.git/config`, NUL path | `refused`, loop continues |
| C | **leakage**: a sentinel file outside the repo | its text appears in no message the model received and no `ToolCall` row |
| C | handler raising `RuntimeError("secret /internal/path")` | `error`; the reply shows only the type; the DB row's `result_preview` and the record do not contain the exception text |
| C | non-serializable result; list/str result | `error`; list/str wrapped as `{"value": ...}` |
| C | args not a dict, missing keys | handled; stored `args` is a dict |
| C | **stored values**: args with `NaN`, `Infinity`, a lone surrogate, a 5000-digit int, `2**70`, non-string keys | assert on the **stored value**: `json.dumps(row.args, allow_nan=False)` succeeds, `json.dumps(row.args, ensure_ascii=False).encode()` succeeds; the endpoint returns 200 |
| C | handler mutates its args | the stored record and the model message are unaffected |
| D budget | 20 one-call turns, `max_steps=3` | `step_limit`, exactly 3 calls and 3 rows, exactly 3 model calls, `text == ""` |
| D | refused and unknown calls count as steps | 3 refused calls with `max_steps=3` stop the loop |
| D | **over-budget turn** | only `max_steps` rows and records; asserts rows/records only (nothing later observes the trimmed message) |
| D | **allowed + disallowed in one turn, not over budget, followed by another turn** | replies come back in call order in `FakeLlm.calls[1]["messages"]`; reply count equals the calls in the model message |
| D | `max_steps=0`; `max_steps=1` with an answer on turn 2 | no model call / one call then `step_limit` |
| E trace | model raises on its second turn | after `committed_rows`, the first turn's rows are present; the exception propagates |
| E | **two loops in one run** | stored steps run 1..n without collision; the endpoint order is `(step, id)` call order; `record.step` stays local |
| E | rows written just before `step_limit` | present after rollback (exposes a missing commit) |
| E | **job timeout mid-handler** | the in-flight call has an `error` row with the timeout preview after rollback; the timeout propagates; a failing write does not mask it; the write calls `rollback()` first |
| E | **timeout end to end** | a temporary registered agent through `execute_run`: run `failed`, the timeout re-raised out of `execute_run`, the in-flight error row present |
| E | `BaseTimeoutException` at the clipping or serialization step | same |
| E | `GET /api/runs/{id}/tool-calls` | rows in step order, refused included, statuses correct |
| E | huge `args`, huge path, huge result | stored `args`/`result_preview` clipped; the model reply is capped |
| F untrusted | file text with `</untrusted_content>`, `</UNTRUSTED_CONTENT >`, `< /untrusted_content>` and a filename containing a marker | each reply contains exactly one pair of markers; multi-line file text appears verbatim; a `truncated` boolean sits beside `result` |
| F | error and refusal replies with a marker or a huge string in the path/tool name | the reply is at most 500 characters **after** escaping, with no marker; the stored preview carries no `&lt;` |
| F | non-UTF-8 filename / lone surrogate in a result | no exception at serialization or insert |
| G misc | `ctx.llm is None` | clear `ValueError` |
| G | **end to end**: a temporary registered agent with `tools=[...]` calling `run_tool_loop` through `execute_run` | the `allowed_tools=list(manifest.tools)` wiring; a mid-loop model exception leaves a `failed` run with its trace intact; the endpoint serves it |
| H llm | `_to_sdk_contents` with consecutive tool messages | one `Content` with N `function_response` parts; a single reply unchanged; other roles unchanged |
| H | **wire contract** | `model_dump` of `_to_sdk_contents(...)` fed to the mock's `_prompt_text` and `_function_responses`: prompt text is only user text, every function response seen |
| H | `_call_api_tools` with an empty tool list | no `tools` in the config (SDK types, no network) |
| H | thought-signature round trip (only if the contingency is applied) | the signature survives `_call_api_tools` -> loop copy -> `_to_sdk_contents` |
| I tools | `list_files` | output identical to the old `sorted(rglob)` result on a fixture tree (including a name like `a` vs `a.txt`); does not descend into `SKIP_DIRS`; stops at the cap |
| I | `read_file` on a file much larger than `MAX_READ_CHARS` | first chunk, `truncated: true`, never reads the whole file; small files unchanged (`content == "hello\n"`) |
| I | `git_log` | a timeout becomes `ToolRefused`; a non-UTF-8 commit message does not raise |
| J mock smoke | a real `LlmClient` pointed at the mock app (run in a thread on a free port, `LLM_BASE_URL` set), driving `run_tool_loop` | a normal call-then-answer works over HTTP |
| J | **hijacked script through the mock** | scripted function_calls for `delete_repo`, `read_file ../../etc/passwd`, then an endless series: the trace has the not_allowed and refused rows, the budget stops at `max_steps`, and the mock's recorded function responses contain no outside-the-repo text |

## 6. Risks

1. **Reply shape changes** (decision 7). `{"result": <wrapped text>}` plus scalar
   fields replaces the raw dict. A grader doing `response["content"]` on the raw
   mock-recorded response would break; substring and sentinel checks still work.
   Accepted knowingly.
2. **Over-budget calls are dropped** (decision 1). Documented and pinned.
3. **The real API is only checked by the probe** (step 6). FakeLlm and the mock hide
   the wire format, Vertex acceptance of grouped replies, the empty-tools behavior
   and any thought-signature requirement, and real RQ signal timeouts are only
   simulated by raising the exception.
4. **Commits inside the loop** also commit the run's session; `_log_call` already
   commits, so nothing new.
5. **Timeout scope.** A timeout in the handler window is recorded; one in the
   ordinary commit or the first query is not (decision 5). The 1800 s RQ timeout
   covers the whole job.
6. **A job killed hard** (container restart) still leaves a `running` run and no row
   for the in-flight call. Not addressed.
7. **Starter tool changes** (3.5) touch `tools.py` internals only; outputs are
   identical for existing inputs, pinned by tests.
8. **Windows host.** Symlink tests do not run here (no symlink rights); the loop's
   tests avoid creating symlinks and rely on `resolve_inside`'s own tests. The mock
   smoke test runs a local server on a free port, which should work on Windows and
   in CI.

## 7. What the follow-up work needs from this

- The Repo Progress agent must handle `stopped == "step_limit"` (empty text), most
  naturally with a final `ctx.llm.generate(...)` without tools over the evidence in
  `result.calls`, then ground each status in `evidence` source_refs. It may call
  the loop more than once per run; the step offset keeps the trace coherent.
- The Assignment Tracker page reads `GET /api/runs/{id}/tool-calls`; the rows
  written here are its data (`args`, `result_preview`). The `ok` preview is raw
  repository text: the page renders it as text (React escapes it) and any prompt
  that reuses it must go through `wrap_untrusted`.

## 8. Out of scope

An approval flow for state-changing tools (they are never declared or run),
wall-clock timeouts per model call, streaming, parallel execution of calls,
reaping stuck runs, the Repo Progress agent, the tracker page, and any change to
`ToolCall`'s schema.

## 9. How to verify

```bash
.venv/Scripts/python -m pytest tests/unit/test_tool_loop.py tests/unit/test_llm_tools.py -q
.venv/Scripts/python -m pytest tests/ -q       # all green except the known Windows-host failures
.venv/Scripts/ruff check backend/ tests/ mock_llm/
.venv/Scripts/ruff format --check backend/ tests/ mock_llm/
```

Plus the required real-model probe (step 6) and, in the compose mock profile, a
scripted run: queue a tool-calling turn through the mock's `/control/enqueue`
(`function_calls`), run a temporary agent that lists `tools=["read_file"]`, and
read the trace from `GET /api/runs/{id}/tool-calls` and the replies from the
mock's `GET /control/requests`.

## 10. Implementation notes

- **Status.** Steps 1 to 5 and 7 are done and committed. Mutation checks were run
  on the allowlist, the budget cap, the persist commit, the step offset, the
  timeout row, escape-then-clip, the wrapping, the exception-text rule, the tool
  hardening and the `llm.py` changes; each is caught by a test.
- **Step 6, the real-model probe, is done** (default model `gemini-3.5-flash-lite`,
  total cost about $0.0004). Findings:
  - **Thought signatures are required.** The first run failed on the second turn
    with `400 INVALID_ARGUMENT: Function call is missing a thought_signature`, so
    the contingency (3.6) was implemented: the harness `FunctionCall` has an
    optional `thought_signature: bytes | None = None`, `_call_api_tools` keeps it
    from the response part, `_to_sdk_contents` puts it back on the `Part`, and
    the loop's `dataclasses.replace` copy preserves it. Neither FakeLlm nor the
    mock could have shown this.
  - **Grouped replies are accepted.** A parallel two-call turn (`list_files` and
    `read_file` together) with both replies in one message was answered correctly.
  - **Tools omitted is accepted; an empty `function_declarations` list is
    rejected** (`400 ... required one_of 'tool_type' must have one initialized
    field`), so omitting an empty list in `llm.py` was necessary.
  The probe script is a one-off and is not in the repo.
- **TLS on this machine.** From Python on this host, HTTPS to Google fails
  certificate verification (something on the network intercepts TLS). The probe
  works around it with `truststore.inject_into_ssl()`; the repo does not depend
  on that.
- **Windows host.** The test for a filename containing a marker uses a stand-in
  listing tool, because Windows cannot create such a file; the marker tests with
  file *contents* use real files. The mock-service smoke tests start a local
  server on a free port.
- **A weak test caught and fixed.** The first version of the "never walks a
  skipped directory" test spied on `Path.iterdir` and passed against the old
  implementation; it now watches `os.scandir` / `os.listdir`.
- **What the mock cannot show.** `_function_responses` in the mock reads every
  content, so the mock-over-HTTP test cannot tell grouped replies from separate
  ones; the grouping is pinned by the unit tests in `test_llm_tools.py`.
