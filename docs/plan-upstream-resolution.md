# Plan: T3 upstream dependency resolution (revision 4)

Status: **implemented** on `feature/upstream-resolution`; see "Implementation
notes" at the end for the few places where the code differs from this plan.
Owner: Brady Melott. Reviewer on the MR: Hriday Thakkar.

This document is meant to be read cold. Everything a reviewer needs about the
current code is in section 2. File paths are relative to the repo root.

History: revision 2 fixed the problems found in a review of revision 1 (no
nested `execute_run`, an execute-time cache re-check, explicit upstream states,
chain-following `resource_change_event`, a queue timeout, a larger test list).
Revision 3 amends it after a review of revision 2:

- staleness is computed in **one memoized leaf-first pass**, not recursively;
- forced runs are recorded with `trigger="manual"`, and the execute-time
  re-check converts every non-manual cacheable run whose fingerprint matches;
- propagation from inline upstream runs is **deferred** until the top-level run
  has settled, and done once for the union of dependents;
- the RQ timeout exception is **re-raised**, not swallowed;
- `on_upstream_update` agents also follow resource-change events through their
  closure (decision 3);
- (revision 3 also reused an existing queued run for automatic triggers; revision
  4 drops that);
- smaller fixes (duplicate ids in `optional_upstream_agents`, the root counted
  as installed, the exact meaning of "has output", timeout scoped to the agents
  queue) and many more tests.

Revision 4 amends it after a review of revision 3:

- a **settled-failure rule**: a node whose latest run failed with the same
  fingerprint we compute now is "settled" and is not re-attempted automatically,
  which gives the stored failure fingerprint a use and ends repeated attempts
  (decision 6);
- `_evaluate` takes the request through an `_UNSET` sentinel, because
  `request=None` is a real value in `request_run`;
- `resolve_upstream_outputs` keeps its 2-tuple return; an internal helper returns
  a result object that also carries `updated`;
- propagation sits **outside** the `try` in `execute_run`, with its own guard;
- **queued-row reuse is dropped** (it could permanently suppress automatic runs
  after a lost job); the execute-time re-check already absorbs duplicates for
  cacheable agents;
- a self-dependency is a cycle (de-duplication covers duplicate ids only);
- `is_stale` accepts a per-request memo so list endpoints stay linear;
- the agents-queue timeout is 1800 s;
- more tests (real routes, ingestion trigger, two sessions, exact call order).

## 1. The task

Project 4 (`instructions.md`, T3; `rubric.md`, R4 and R5) requires the
orchestrator to support agents that declare `optional_upstream_agents`,
including agents the team has never seen (staff "mystery agents" are copied
into `backend/app/agents/` at grading time and must run with **zero changes to
core harness code**).

| Requirement | Meaning |
|---|---|
| Upstream resolution | An agent receives its upstreams' **verified** output in `ctx.upstream`. A missing or stale upstream runs first. |
| Execution order | Correct topological order, however deep the chain. |
| Cycle rejection | A cycle gives a clear error. Never a hang, crash or infinite loop. |
| Upstream update propagation | `trigger="on_upstream_update"` agents re-run when a declared upstream produces new output. |
| Optionality | A declared upstream that is not installed resolves to no output. It is not an error. |
| Caching still works | A run consuming upstream output is stale when that upstream's output changes. Unchanged inputs are still served from cache, and the cost report reflects it. |
| Tests | Extend `tests/` (use `FakeLlm` and the fixture patterns): ordering, cycle rejection, staleness through a chain. |

R5 adds: editing, re-tagging or removing a resource "invalidates and re-runs
exactly the dependent agents, including through dependency chains".

Do not change: the 11-tag vocabulary, the `AgentManifest` shape, the five
archetypes, plug-in discovery, the LLM env contract, the `AgentRun` schema (no
migration), or the signatures of `run_tool_loop`, `resolve_inside`,
`repo_tools`, `wrap_untrusted`. New parameters on existing functions must be
optional so the old call shapes still work.

### Decisions (final unless a reviewer finds a contradiction)

1. **A cycle is reported as a failed run**, not an HTTP error: a `failed`
   `AgentRun` whose `error` names the cycle path, with nothing enqueued.
2. **The fingerprint records upstream run ids** (the existing
   `compute_fingerprint(..., upstream_run_ids, ...)` contract), not output
   digests. A forced upstream re-run with identical output therefore still
   re-runs its dependents.
3. **Both automatic trigger types follow dependency chains on resource
   changes.** `resource_change_event` considers every agent whose trigger is
   `on_resource_change` **or** `on_upstream_update`, and matches when a changed
   tag is in the agent's own required tags **or** in the required tags of any
   agent in its upstream closure. `on_demand` agents are marked stale only. This
   also covers `C(on_upstream_update) <- M(on_demand) <- A`: an edit to `A`'s
   tag queues `C`, which pulls `M` and `A` fresh inline before running.
   Propagation (3.4) still handles the common direct case. The fingerprint check
   makes any extra match cheap.
4. **A `cacheable=False` upstream re-runs only when stale**, like any other
   upstream. Otherwise its dependents' fingerprints would change on every
   request and could never be cached. Documented in `docs/harness.md`.
5. **Forced runs are recorded with `trigger="manual"`.** `request_run(...,
   force=True)` stores `"manual"` regardless of the trigger passed in (the API
   passes `on_demand` plus `force`, so its callers do not change). `manual` is
   already listed in the `AgentRun.trigger` comment, and no code or test
   switches on trigger values today.
6. **A failure is settled by its fingerprint.** A node whose latest terminal run
   (a materialized success or a failure, ignoring cache-hit rows) is a `failed`
   run whose `input_fingerprint` equals the fingerprint computed now is
   *settled*: it has no output (so it is omitted from consumers, see the state
   table in 3.2) but it is **not stale** and the walk does not re-attempt it. It
   is retried only when its inputs change (the fingerprint then differs) or when
   it is requested itself with `force=True`. A forced run on a *dependent* does
   not retry its failed upstream (default 7). The cost is that a transient LLM
   error needs a forced run to retry; the benefit is no repeated LLM spend on
   every request, a dependent whose stale badge clears once it has been served,
   and a use for the fingerprint committed on a failed run. Queued-row reuse
   (revision 3 decision 6) is **dropped**: duplicates of cacheable agents are
   absorbed by the execute-time re-check, and duplicates of `cacheable=False`
   agents are accepted.

### Defaults (reviewer may object)

7. A forced run applies only to the agent requested. Its upstreams still run
   only if stale.
8. Inline upstream re-runs reuse that upstream's last materialized
   `request_payload` (the one its staleness is judged against). A never-run
   upstream gets `request=None`.
9. A run converted to a cache hit while an upstream is in a settled failure
   reports "served from cache"; the failure is visible on the upstream's own row.

## 2. What the code does today

All in `backend/app/core/orchestrator.py` unless noted.

- `execute_run(db, llm, run_id)` (RQ worker, via `app/worker.py`; one worker in
  `docker-compose.yml`): marks the run `running` and commits, resolves
  resources, calls `resolve_upstream_outputs(db, manifest)`, computes
  `input_fingerprint = compute_fingerprint(manifest, resolved,
  upstream_run_ids, run.request_payload)` (not committed until later), runs the
  agent, validates, verifies, stores, and on success calls
  `propagate_upstream_update(db, run.agent_id)`. Any exception triggers
  `db.rollback()` and marks the run `failed` with `error=str(exc)`.
  `execute_run` never re-checks the cache.
- `resolve_upstream_outputs(db, manifest)` is a stub that raises
  `NotImplementedError` when `manifest.optional_upstream_agents` is non-empty.
- `propagate_upstream_update(db, agent_id)` is a stub that raises
  `NotImplementedError` when any registered agent has
  `trigger == "on_upstream_update"` and lists `agent_id` as an upstream.
- `compute_fingerprint(manifest, resolved, upstream_run_ids, request)` hashes
  agent id, sorted `(item.id, content_hash, meta json)`, sorted upstream run
  ids and the request. It already accepts upstream run ids. (Metadata was added
  on `main` by Hriday in commit `239d203`.)
- `is_stale(db, agent_id)` and the cache check in `request_run` call
  `compute_fingerprint(..., {}, ...)`, so they **ignore upstreams**.
- `_latest_materialized_run(db, agent_id)` is the latest `succeeded`,
  non-`from_cache` run. `latest_output_run(db, agent_id)` is the latest
  `succeeded` run with cache hits resolved to the run they reused.
- `request_run(db, agent_id, trigger, request=None, force=False)` returns a
  `from_cache` `AgentRun` on a fingerprint match, otherwise inserts a `queued`
  run and enqueues `worker.run_agent_job`. `routers/agents.py` calls it with
  `trigger="on_demand"` and `force=body.force`.
- `resource_change_event(db, changed_tags)` calls `request_run(...,
  trigger="resource_change")` for every `on_resource_change` agent whose
  **own** `required_resource_tags` intersect `changed_tags`. It is called from
  ingestion and from `routers/resources.py` on add, edit, re-tag and removal.
- `backend/app/core/registry.py`: `get_registry()` returns a singleton
  `AgentRegistry`; an unknown upstream id only logs a warning;
  `optional_upstream_agents` is a plain list with no de-duplication.
  `RegisteredAgent` is `(manifest, module)`.
- `backend/app/core/queue.py`: `enqueue` builds `Queue(name, connection=...)`
  with no timeout, so RQ's default of 180 seconds applies to a job. It already
  imports `rq`. In the installed RQ 3.0.0, `JobTimeoutException` derives from
  `BaseTimeoutException`, which derives from `Exception`.
- `GET /api/agents` (`routers/agents.py`) calls `is_stale` for every agent;
  `GET /api/dashboard` only for `dashboard_widget=True` agents. `is_stale` must
  never raise or loop, even on a cycle or a very deep chain.
- `GET /api/costs/summary` (`routers/costs.py`): `runs_requested` is the count
  of all `AgentRun` rows, `runs_from_cache` those with `from_cache=True`.
- `AgentRun.trigger` is a free `String(24)`; its comment lists
  `resource_change | on_demand | upstream_update | manual`. The frontend does
  not switch on it.
- `backend/app/core/verifier.py`: a citation to a nonexistent resource item id
  is dropped deterministically; otherwise a missing excerpt only appears in the
  judge prompt, and the `_JudgeResponse` decides. In `FakeLlm`, a list of
  responses is consumed one per call and the last entry repeats. The mock LLM
  service consumes scripted responses in call order, so surplus LLM calls can
  desync a scripted grading run.
- Tests: `tests/conftest.py` gives `db` (in-memory SQLite), `FakeLlm`, `enqueued`
  (records enqueues), `registry` (fresh registry per test) and `make_resource`.
  `tests/unit/test_registry.py` shows the drop-in pattern (write a module into
  `backend/app/agents/`, `reset_registry()`, delete it in `finally`).
  `tests/integration/test_api.py` has the API `client` fixture.

## 3. Design

### 3.1 New module `backend/app/core/dependency_graph.py` (pure, no DB)

```python
class DependencyCycleError(ValueError): ...

def dependency_closure(root: str, upstreams_of: Mapping[str, Sequence[str]],
                       installed: Container[str]) -> list[str]:
    """Installed upstreams reachable from `root` (excluding root), leaf-first,
    each exactly once. Raises DependencyCycleError."""
```

- Iterative (no recursion), so depth is not limited by the interpreter.
- Edge lists are de-duplicated with `dict.fromkeys` before counting in-degrees,
  so a **duplicated** upstream id cannot skew the counts and cause a false cycle
  or a stall. A **self-edge** (an agent listing itself) is not removed: it is a
  cycle and is reported.
- Order: Kahn's algorithm over the subgraph reachable from `root`; an agent
  appears after all its installed upstreams. A diamond lists the shared upstream
  once. Between independent agents the order is unspecified but deterministic
  (sorted ids).
- Uninstalled ids are skipped. Self-dependency, 2-cycles, longer cycles and an
  agent that merely depends on a cycle (`a -> b -> c -> b`) all raise.
- The error carries only the cycle itself: when Kahn's algorithm leaves
  unorderable nodes, a DFS (sorted iteration) extracts the actual cycle from its
  path, so `a -> b -> c -> b` reports `dependency cycle: b -> c -> b`.
- The root counts as a node, so `a -> b -> a` rooted at `a` is reported.

The orchestrator builds `upstreams_of` from `get_registry().all()` and
**overlays the manifest it was given** for the root. `installed` is the set of
registered ids **plus the root**, so an `x -> root` edge from a registered agent
is not dropped when the root is unregistered (as in the old stub test).

### 3.2 `orchestrator.py`

#### One memoized pass computes freshness

All staleness logic comes from a single non-recursive, leaf-first pass over the
cycle-checked closure, so every caller agrees by construction and depth or
diamond shape cannot blow the stack or the time budget.

```python
def _closure(manifest) -> list[str]      # 3.1 + registry + overlay; raises on cycle

_UNSET = object()    # "use the last run's request_payload"; None is a real request

@dataclass
class _NodeState:
    status: str                  # "fresh" | "settled_failed" | "stale"
    direct_ids: dict[str, int]   # direct upstream run ids used for its fingerprint
    fingerprint: str             # the fingerprint computed for it now

@dataclass
class _Resolution:               # internal result of resolving a root's upstreams
    outputs: dict[str, list[dict]]
    run_ids: dict[str, int]
    updated: list[str]           # upstreams that ran inline and succeeded
    closure: list[str]

def _evaluate(db, manifest, states, request=_UNSET) -> _NodeState
def _walk(db, manifest, *, llm=None, run_stale=False, request=_UNSET, memo=None)
    -> (closure, states, updated)
```

- For a node, `direct_ids[u]` is included for each installed direct upstream `u`
  whose status is `fresh` **and that has a succeeded output run** (even one with
  zero verified items), using `latest_output_run(db, u).id` (so a cache-hit row
  resolves to the run it reused and does not invalidate dependents).
- The node's latest *terminal* run is the highest-id row among its materialized
  succeeded runs and its `failed` runs (cache-hit rows are ignored). With the
  fingerprint `fp = compute_fingerprint(manifest, resolve_resources(...),
  direct_ids, request)`:
  - latest terminal run is a materialized success and its `input_fingerprint ==
    fp` -> `fresh`;
  - latest terminal run is `failed` and its `input_fingerprint == fp` ->
    `settled_failed` (decision 6; not stale, no output);
  - anything else, including no terminal run at all -> `stale`.
- **Request sentinel.** `request` defaults to `_UNSET`, meaning "use that run's
  own `request_payload`" (what `is_stale` and the walk want). `request_run`
  passes the real value **including `None`**, so a payload-less request after a
  payload-bearing run does not match it (a quiz re-request with different text,
  or none, never hits the old quiz). Only the root uses the argument; closure
  nodes always use their own last payload.
- `_walk` visits `closure` leaf-first, then the root, evaluating each node once.
  With `run_stale=True` it runs a `stale` closure node inline before moving on
  and re-evaluates it (see below); `settled_failed` and `fresh` nodes are not
  run. It never calls itself and never recurses.
- `memo` is an optional `dict[str, _NodeState]`. A closure node's state does not
  depend on which root asked (it uses its own last payload), so a caller may
  share one memo across many agents in a single request.
- `is_stale(db, agent_id, memo=None)`: true if any node in closure+root is
  `stale`; `fresh` and `settled_failed` do not count. A `DependencyCycleError`
  returns `True`. `routers/agents.py` and `routers/dashboard.py` create one
  `memo = {}` per request and pass it, so listing every agent is linear in the
  number of agents, not agents x closure.
- `request_run` cache check: hit only when no closure node is `stale` **and** the
  root's fingerprint (with the new `request`) equals the last materialized run's.
- `resolve_upstream_outputs` and the payload collection use the same states.

**Upstream states** (what a direct upstream looks like to its consumer):

| State | In `ctx.upstream` | In fingerprint run ids |
|---|---|---|
| `fresh`, succeeded run with verified items | `{id: [payloads]}` | yes |
| `fresh`, succeeded run with zero verified items | `{id: []}` | yes |
| Never ran, `settled_failed`, or still `stale` after the attempt (even if an old output exists) | key omitted | no |
| Not installed | key omitted | no |

An upstream is never fed an old output once its re-run has failed. Payloads are
`[i.payload for i in run.items if i.verification_status == "verified"]` from
`latest_output_run`.

#### `resolve_upstream_outputs(db, manifest, llm=None)`

Keeps the old call shape and the **2-tuple return**
`({id: payloads}, {id: run_id})` for the direct upstreams that qualify above. It
is a thin wrapper: it calls the internal `_resolve(db, manifest, llm)` (which
returns a `_Resolution`), propagates for `resolution.updated` (so a direct caller
still notifies dependents; `execute_run` does its own propagation instead, see
below), and returns the two dicts. `execute_run` calls `_resolve` directly and
uses `.updated` and `.closure`.

`_resolve`:

1. `_walk(db, manifest, llm=llm, run_stale=True)`.
2. For each closure node, leaf-first, whose status is `stale`: if `llm is None`
   raise a clear `RuntimeError` ("cannot run stale upstream X without an LLM
   client"); otherwise insert `AgentRun(agent_id=node, status="queued",
   trigger="upstream_update", request_payload=<its last materialized
   request_payload or None>)`, mark it `running`, commit, and run
   `_execute_inline(...)`; then re-evaluate the node.
3. Record each upstream that ended `succeeded` in `updated` (in run order).

There are **no nested `execute_run` calls**; the walk visits each closure node
exactly once, so even an all-failing chain makes one attempt per agent per job.
Across jobs, a failed node becomes `settled_failed` (decision 6) and is not
attempted again until its inputs change or it is forced.

`_execute_inline` resolves that upstream's resources, takes its direct upstream
ids/payloads from the states already computed, computes and commits the
fingerprint, and calls `_materialize(...)`. It catches `Exception` to record the
failure on **that** run (`db.rollback()`, status `failed`, `error`, commit) and
continues the walk, **except** that it first checks for
`rq.timeouts.BaseTimeoutException`: that is recorded as failed and then
**re-raised**, so the job really stops. (RQ's signal-based timeout is raised in
the executing thread and is an `Exception` subclass.)

#### `_materialize(db, llm, run, manifest, agent, resolved, upstream_outputs, upstream_run_ids)`

The existing back half of `execute_run`: build `AgentContext`, `agent.run`,
`validate_payload`, verify each item, store `OutputItem`s, set
`verification_summary`, `status="succeeded"`, commit. **It does not propagate**;
it returns normally and the caller records the agent in `updated`.

#### `execute_run(db, llm, run_id)` (same public signature)

Shape (pseudocode):

```python
updated: list[str] = []          # initialised BEFORE the try
closure: list[str] = []
try:
    1. mark running, commit (as today)
    2. res = _resolve(db, manifest, llm); updated = list(res.updated); closure = res.closure
    3. resolve resources, compute fingerprint, assign it and COMMIT
       (so a failed run keeps its fingerprint; settled_failed relies on it)
    4. execute-time cache re-check (below) -> maybe convert and return path
    5. _materialize(...); on success: updated.append(root)
except BaseTimeoutException:
    rollback; mark this run failed; commit; re-raise      # no propagation
except Exception as exc:
    rollback; mark failed with error=str(exc); commit; log
# propagation is OUTSIDE the try and has its own guard:
_propagate_many(db, updated, skip=frozenset({root, *closure}))
return run
```

- **Execute-time cache re-check (step 4).** If `manifest.cacheable` and
  `run.trigger != "manual"` and the fingerprint equals the latest materialized
  run's, convert this run into a cache hit (`from_cache=True`,
  `reused_run_id=last.id`, copy `verification_summary`, `status="succeeded"`,
  `finished_at`), commit, and skip the agent entirely (no LLM call, root not
  added to `updated`). `manual` (forced) runs are never converted, so "run" and
  "check now" stay forced; `on_demand` runs that were queued only because an
  upstream needed attention are converted when the inputs turn out identical.
- **Propagation sits outside the try.** In the starter it is inside, so anything
  it raised flipped an already-succeeded run to `failed`. Now `_propagate_many`
  never raises into `execute_run` (its own `try/except` and `db.rollback()`), and
  it still runs for upstreams that succeeded even when the root failed, was
  converted, or hit a cycle error.
- The "running" status was committed in step 1, so the rollback is safe; a cycle
  or missing-`llm` error raised by `_resolve` lands in the generic handler with
  `updated == []`.

This removes the deterministic duplicates the earlier review found: a
dependent that runs an upstream inline before that upstream's own queued job
executes, and a fan-in agent queued by two upstreams. The second job becomes a
cache hit, and deferred propagation queues each dependent once.

#### `request_run`

- The **stored** trigger is `"manual"` whenever `force=True`, whatever trigger
  was passed (including the API's `on_demand`) (decision 5). Whatever sits in the
  `trigger` argument is otherwise kept.
- Compute the closure first. On `DependencyCycleError`:
  - for `trigger in {"resource_change", "upstream_update"}`, reuse the agent's
    latest run if it is `failed` with the identical `error` (no new row, so
    resource events cannot spam failed rows or inflate `runs_requested`);
  - otherwise insert a `failed` `AgentRun` with `error=str(exc)`, `trigger`,
    `request_payload` and `finished_at`, and return it. Nothing is enqueued.
- The cache check as described under "One memoized pass" above, passing the real
  `request` (including `None`).
- Otherwise insert a `queued` row and enqueue, exactly as today. There is no
  queued-row reuse (dropped in revision 4).

#### `resource_change_event` (decision 3)

For each agent with trigger `on_resource_change` or `on_upstream_update`, the
tags to match are its own required tags plus those of every agent in its
closure. If the closure raises a cycle, match on its own tags only (so
`request_run` still records the cycle failure once). `on_demand` agents are
untouched. `trigger="resource_change"` is passed for both types.

### 3.3 `backend/app/core/queue.py`

For the `"agents"` queue only, build `Queue(name, connection=...,
default_timeout=AGENT_JOB_TIMEOUT)` with a constant of 1800 seconds (a whole
upstream chain runs inline inside one job, each agent with its own generation and
verification calls) and a comment saying so. The `"ingestion"` queue keeps RQ's
default. The `enqueue` signature does not change, so test fakes are unaffected;
a per-request `job_timeout=` scaled by closure size was considered and rejected
because it would put a keyword argument on every call a test fake must accept.
`BaseTimeoutException` is imported from `rq.timeouts`; it is in the installed
RQ 3.0.0 (`requirements.txt` allows `rq>=1.16`, which I did not check).
A timeout now stops the job, and `execute_run` has already marked the current
run `failed`; a hard kill (for example a container restart) can still leave a
`running` row. Document this, do not solve it.

### 3.4 Propagation

`propagate_upstream_update(db, agent_id, skip=frozenset())` keeps its starter
shape and delegates to `_propagate_many(db, [agent_id], skip)`.

`_propagate_many(db, updated_ids, skip)`: take the union of registered agents
with `trigger == "on_upstream_update"` that list **any** id in `updated_ids` as
an upstream and are not in `skip`; for each, in sorted order, call
`request_run(db, dependent_id, trigger="upstream_update")` inside its own
`try/except` that logs and calls `db.rollback()`. One call per dependent, no
matter how many of its upstreams updated. `request_run` does the rest: the
dependent's fingerprint now contains the new upstream run ids so it misses the
cache and is queued; with nothing relevant changed it records a cache hit. A chain `A <- B <- C` with B and C both `on_upstream_update`
propagates because each completed run calls `_propagate_many` again. A
propagation failure never turns an already-succeeded run into `failed`.

**Interim hazard:** until `propagate_upstream_update` has real behavior, the
stub raises whenever an upstream has an `on_upstream_update` dependent.
Implement it in the same MR (two commits, one MR).

## 4. Order of work

Each step ends green on `pytest tests/ -q`, `ruff check`, `ruff format --check`.

1. `dependency_graph.py` and its unit tests.
2. `_closure` (with overlay and installed-root rule), `_evaluate`, `_walk`
   (check-only, with the `_UNSET` sentinel and the per-request memo),
   upstream-aware `is_stale` (plus the memo in the two routers), and the
   upstream-aware cache check plus cycle handling and `manual` recording in
   `request_run`.
3. Split `execute_run` into the top-level function, `_materialize` and
   `_execute_inline`; implement `_resolve` and the 2-tuple
   `resolve_upstream_outputs` wrapper (`run_stale=True`); add the fingerprint
   commit, the execute-time re-check and the timeout re-raise. **Replace the stub
   test in place** in the same commit (section 6).
4. Commit boundary. `_propagate_many`, `propagate_upstream_update`, the
   propagation call after the `try` in `execute_run`, the `resource_change_event`
   extension, and their tests.
5. `queue.py` timeout (agents queue only).
6. Update `docs/harness.md`: section 1 (`ctx.upstream` is no longer "empty until
   you implement upstream resolution"), section 3 (staleness and caching now
   include upstreams; execute-time re-check; `manual` forced runs; settled
   failures; the deliberate cost-report counting below), section 4 (what was
   implemented, failed-run cycle behavior, propagation rule, decisions 3 to 6).
   Refresh the module docstring at the top of `orchestrator.py`.

## 5. Risks

1. **Replacing the stub test.** Rubric R5 says starter tests stay intact. This is
   the one intended exception because it asserts the missing feature. Say so in
   the MR description.
2. **Hidden callers of old signatures.** `resolve_upstream_outputs(db, manifest)`,
   `execute_run(db, llm, run_id)`, `propagate_upstream_update(db, agent_id)` and
   `request_run(...)` keep working unchanged; new parameters are optional. A
   stale upstream with no `llm` now raises `RuntimeError` where the old stub
   raised `NotImplementedError`.
3. **Settled failures need a forced retry.** A transient LLM error leaves the
   upstream `settled_failed` until its inputs change or it is forced. The
   dependents are served degraded (the failed upstream is omitted) and are not
   shown stale. The first failing attempt per distinct input state can still cost
   several tries if several jobs start before the first failed run is committed
   (the fingerprint is committed right after it is computed, so the window is
   small). Accepted.
4. **Cost report counts** (`routers/costs.py`): `runs_requested` counts every
   `AgentRun` row, so inline upstream rows, cycle-failed rows and propagation
   rows all feed it, and a converted duplicate counts as a cache hit although
   nobody requested it. A deliberate choice: the report reflects every row the
   harness created and every LLM call it avoided. Tests pin the exact numbers and
   `docs/harness.md` says so.
5. **Residual duplicates.** `manual` runs are never converted, and a
   non-cacheable agent still regenerates on every queued run. Accepted.
6. **Job timeout.** 1800 seconds covers a normal chain. A timeout is re-raised
   and the current run is marked `failed`; a hard kill can still leave a
   `running` row (nothing reaps them).
7. **Windows host.** `tests/unit/test_directory_ingestion.py` fails on the
   Windows host (path separators); it passes in Linux/CI and is unrelated.
8. **Ingestion-time work.** Decision 3 means an automatic agent whose own tags
   did not change can now run (and pull its upstream) when a closure tag
   changes. Order stays right because the execute-time re-check turns duplicate
   jobs into cache hits; a test pins the exact `FakeLlm.calls` sequence.
9. **Database sessions.** The API and the worker use separate sessions with
   `expire_on_commit=False` and `autoflush=False` (`app/database.py`). The new
   code must not rely on identity-map freshness; a two-session test covers the
   queued -> converted path.

## 6. Tests

New file `tests/unit/test_upstream_dependencies.py` plus additions elsewhere.
Synthetic agents are injected by building an `AgentRegistry`, setting
`registry._agents = {id: RegisteredAgent(manifest, SimpleNamespace(run=fn))}`
and `monkeypatch.setattr("app.core.registry._registry", registry)` (works
because `get_registry()` reads the module global at call time). Each `run`
function appends its id to a shared list and returns `text_block` items citing a
`make_resource` item with a real excerpt. To get a dropped item, script
`_JudgeResponse` as `[supported True, supported False, ...]` (the last entry
repeats) or cite a nonexistent item id.

Graph unit tests (`tests/unit/test_dependency_graph.py`): chain, diamond (assert
partial order only; `b`/`c` order is unspecified), 300-deep chain, uninstalled
upstream skipped, a **duplicated** upstream id does not cause a false cycle, a
**self-edge** is reported as a cycle, an unregistered root whose edge from a
registered agent is kept, self/2-cycle/3-cycle messages, `a -> b -> c -> b`
reports only `b -> c -> b`, deterministic message.

| Test | Asserts |
|---|---|
| chain order | `a -> b -> c`: running `c` executes `a`, `b`, `c` in that order, once each |
| diamond | shared upstream runs once, before both of its dependents |
| deep chain through the harness | 300+ agents: `is_stale`, `request_run` and `GET /api/agents` (shared per-request memo) return without `RecursionError`; a diamond ladder finishes in bounded time |
| request sentinel | after a run with a request payload, `request_run(request=None)` is **not** a cache hit on it; `is_stale` (sentinel) and an identical repeat request are |
| upstream payloads | `ctx.upstream[id]` holds verified payloads only (a dropped item is absent) |
| zero-item upstream | succeeded with nothing: `ctx.upstream[id] == []` and its run id is in the fingerprint |
| multi-source assembly | two upstreams present in `ctx.upstream`, one with zero items and one with a dropped item; the dependent produces one coherent verified output |
| cache-hit upstream row | upstream's latest row is `from_cache`: payloads and fingerprint ids come from the reused run, and the dependent is not invalidated |
| uninstalled upstream | no error; absent from `ctx.upstream` and the fingerprint |
| failed upstream | an upstream whose `run` raises: downstream still succeeds, key absent |
| stale after failed re-run | upstream had output, inputs change, re-run fails: downstream does **not** receive the old output |
| failed upstream recovers | after its inputs change, or a forced run of the upstream succeeds, a new run id makes the dependent stale and it re-runs |
| failing chain | ~12 agents, every `run` raises: each agent is attempted at most once per job, no hang; a second request attempts none of them (`settled_failed`) |
| settled failure | failing upstream, repeated unforced requests for the root: the first attempts the upstream once, later ones do not; `is_stale(root)` is false once the root has been served; changing the upstream's inputs makes it stale and re-attempted |
| persistent failure is cached | with the upstream settled-failed, an unforced `on_demand` request for the root is a cache hit or is converted at execution; no LLM call |
| unregistered manifest | `resolve_upstream_outputs(db, manifest)` with an unregistered manifest still sees its edges |
| missing llm | stale upstream and `llm=None` raises `RuntimeError` with the clear message (the replaced stub test asserts this message) |
| resolve contract | `resolve_upstream_outputs(db, manifest)` still returns a 2-tuple; a cycle or missing-`llm` error inside `execute_run` fails the run cleanly (`updated` initialised) |
| decision 4 | a `cacheable=False` upstream re-runs only when stale, not on every request for its dependent |
| cycles | self, 2-cycle, 3-cycle, and an agent depending on a cycle: `request_run` returns a `failed` run whose `error` contains the cycle, nothing enqueued; `execute_run` on a hand-made queued run fails cleanly; `is_stale` is `True`; `GET /api/agents` and `GET /api/dashboard` with a cycle in the registry return 200 |
| cycle spam | repeated `resource_change` requests for a cyclic agent do not add failed rows; `on_demand` requests do |
| staleness through a chain | after a full run nothing is stale; editing the root's resource makes root and dependents stale; an unrelated agent stays fresh and does not re-run |
| R5 "exactly" | change a tag only the leaf uses: the upstream is not re-run, not queued, gets no new row. Change a tag only a sibling branch uses: the other branch gets nothing |
| cache with upstream | unchanged chain: second `request_run` is `from_cache`, zero new LLM calls |
| rerun after root change | editing the root then running the leaf re-executes the chain and stores new upstream run ids |
| retag and removal | re-tagging or deleting a root resource invalidates and re-runs the chain exactly like an edit |
| forced run in a chain | `force=True` re-runs only the requested agent and is recorded `manual`; fresh upstreams are not re-run |
| forced non-`on_demand` | `request_run(..., trigger="resource_change", force=True)` is stored `manual` and is not converted at execution |
| execute-time re-check | queued dependent runs the upstream inline, then the upstream's own queued job becomes a cache hit with no LLM call and no new output run |
| duplicate queued runs | two automatic requests for the same cacheable agent before it runs create two rows; executing both makes exactly one materialized run and one cache hit |
| exact LLM call order | chain `U -> R`, `R` on_resource_change; after a tag edit, `FakeLlm.calls` is exactly U generate, U verify, R generate, R verify, with nothing extra |
| two roots, one upstream | after root 1 ran the shared upstream, running root 2 does not re-run it |
| diamond base change | only the shared base's tag changes: the apex re-runs once, each middle node once |
| fan-in | `D` is `on_upstream_update` on two upstreams both run inline under a root: `D` is queued exactly once, after the root settles |
| `resource_change_event` chain | a dependent that does **not** share the changed tag is queued when its upstream's tag changes; an unrelated agent is not; an `on_demand` dependent is not |
| `on_upstream_update` own tags | an `on_upstream_update` agent whose own tag changes is queued |
| mixed-trigger chain | `C(on_upstream_update) <- M(on_demand) <- A`: an edit to `A`'s tag queues `C`, which runs `M` and `A` inline before itself |
| propagation | finishing `a` enqueues an `on_upstream_update` dependent `b`; unchanged inputs give a cache hit; the agent currently running is not re-queued; a sibling is |
| propagation chain | `a <- b <- c`, both dependents `on_upstream_update`: `a` completing leads to `b`, then `c` |
| propagation failure contained | a dependent whose `request_run` raises: the root's `AgentRun` stays `succeeded`, the other dependents are still requested, and the session stays usable |
| timeout re-raise | an agent raising `rq.timeouts.JobTimeoutException` marks that run `failed` and the exception propagates out of `execute_run` / the walk; later chain members do not run |
| cost report counts | after a converted duplicate, inline upstream rows and a cycle failure, `GET /api/costs/summary` shows exact `runs_requested` / `runs_from_cache`; an unchanged repeat adds exactly one `from_cache` row |
| end-to-end API flow | `POST /api/agents/{id}/runs` for a dependent; execute the queued jobs in enqueue order; `GET /api/agents/{id}/output` and the inline upstream row (trigger `upstream_update`) |
| R5 through the real routes | on a chain, `PUT /resource-items/{id}/tags` (re-tag) and `DELETE /resources/{id}` (removal) enqueue exactly the dependents; running the enqueued jobs in order refreshes them; unrelated agents get nothing |
| ingestion-driven trigger | `ingest_resource` -> `resource_change_event` -> the chain runs (with `FakeLlm`) |
| drop-in with real agent | use the `test_registry.py` pattern: write a temporary module declaring `optional_upstream_agents=["deadline_agent"]` into `backend/app/agents/`, run it, assert `ctx.upstream["deadline_agent"]` holds the real agent's verified output; remove the module in `finally` |
| drop-in, two real upstreams | the same pattern with a dependent on **both** `deadline_agent` and `concept_coverage_agent` (the instructions' staff-agent shape) |
| two sessions | API session and a separate worker session on the same in-memory engine: queued row -> executed/converted by the worker is visible to the API session |
| queue | the `"agents"` queue is built with the timeout, `"ingestion"` is not (monkeypatch `Queue`) |
| stub test replaced | see below |

**Stub test.** `test_upstream_resolution_is_explicit_student_work` in
`tests/unit/test_orchestrator.py` asserts the stub raises
`NotImplementedError`. Edit it **in place** (same test slot, renamed to describe
the new behavior) so the diff shows an intended replacement, not a deletion. No
other starter test is deleted or weakened.

## 7. Out of scope

Queued-row reuse, locking beyond the execute-time re-check, output-digest
fingerprints, reaping stuck `running` runs, any change to `backend/app/agents/`
(other than the temporary drop-in test file), the frontend, the manifest
contract, the registry's loading behavior, an `AgentRun` schema change, and
auto-running `on_demand` dependents.

## 8. How to verify

```bash
.venv/Scripts/python -m pytest tests/ -q            # all green except the known Windows test
.venv/Scripts/ruff check backend/ tests/ mock_llm/
.venv/Scripts/ruff format --check backend/ tests/ mock_llm/
```

Optional manual check in mock mode: `docker compose --profile mock up -d`, drop a
temporary two-agent chain into `backend/app/agents/` (delete it afterwards),
`POST /api/agents/<downstream>/runs`, and confirm via `GET /api/runs/{id}` that
the upstream ran first and that a repeat request is a cache hit.

## 9. Implementation notes (where the code differs from this plan)

- **`is_stale` and a root in `settled_failed`.** The plan said a settled failure
  never counts as stale. In the code it does not hold a *dependent* stale, but
  an agent whose own latest run failed on its current inputs still reports
  `stale=True` for itself: it has no output to show, and that is what the UI
  showed before this change.
- **Order of commits.** Propagation (`_propagate_many`) landed with the
  `execute_run` rewrite rather than as a separate later commit, because the
  deferred call sits in `execute_run`. The `resource_change_event` extension and
  the queue timeout are separate commits.
- **Inline runs reuse the state's request.** `_NodeState` carries the request
  payload its fingerprint was computed with, and an inline upstream run uses it,
  so the run's stored fingerprint always equals what the staleness check
  computed.
- **Queue test.** It lives in `tests/unit/test_queue.py`, not in
  `test_upstream_dependencies.py`.
- **Tests not written as separate cases.** The "multi-source assembly" row is
  covered by the real-agent drop-in test (both shipped agents upstream, one
  dependent), and the exact `runs_requested` / `runs_from_cache` numbers are
  pinned by the API-flow test (2/0 after the first run, 3/1 after a repeat).
