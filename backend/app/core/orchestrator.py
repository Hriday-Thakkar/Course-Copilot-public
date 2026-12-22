"""The generic orchestrator (spec §7) — the harness's execution engine.

Multi-tag resolution, triggering, verification, caching/staleness, and
assembly work end to end, including agents that declare
`optional_upstream_agents`:

  * stale or missing upstreams run first, inline, in topological order, each
    at most once per job (`_resolve`, `app/core/dependency_graph.py`)
  * freshness is computed in one leaf-first pass over an agent's upstream
    closure (`_walk`), so staleness and the cache check follow dependencies
  * a dependency cycle is recorded as a failed run naming the cycle
  * `on_upstream_update` dependents are notified once a job has settled
    (`_propagate_many`), and resource events reach dependents through their
    upstreams' tags

Staff-authored mystery agents with real dependencies are dropped into
`app/agents/` at grading time and must work with ZERO changes required of
them — only the harness generalizes. docs/harness.md §3 describes the rules.
"""

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from rq.timeouts import BaseTimeoutException
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.archetypes import validate_payload
from app.core.dependency_graph import DependencyCycleError, dependency_closure
from app.core.llm import BoundLlm, LlmClient
from app.core.manifest import AgentContext, AgentManifest, ResourceItemView
from app.core.registry import get_registry
from app.core.verifier import DEFAULT_POLICY, verify_item
from app.models import AgentRun, OutputItem, ResourceItem, ResourceItemTag

logger = logging.getLogger(__name__)


# ── Resource resolution ──────────────────────────────────────────────────────


def resolve_resources(
    db: Session, manifest: AgentManifest
) -> dict[str, list[ResourceItem]]:
    """Map each required tag to the resource items CURRENTLY carrying it.

    Resolution always runs against live tag state — user tag edits and
    classifier output are indistinguishable here, by design. A tag nobody
    carries maps to an empty list; agents must degrade gracefully.
    """
    resolved: dict[str, list[ResourceItem]] = {}
    for tag in manifest.required_resource_tags:
        rows = db.scalars(
            select(ResourceItem)
            .join(ResourceItemTag)
            .where(ResourceItemTag.tag == tag)
            .order_by(ResourceItem.id)
        ).all()
        resolved[tag] = list(rows)
    return resolved


def _to_view(item: ResourceItem) -> ResourceItemView:
    return ResourceItemView(
        id=item.id,
        resource_id=item.resource_id,
        kind=item.resource.kind,
        locator=item.resource.locator,
        path=item.path,
        title=item.title,
        content=item.content_text,
        tags=item.tags,
        meta=item.meta or {},
    )


# ── Caching / staleness ──────────────────────────────────────────────────────


def compute_fingerprint(
    manifest: AgentManifest,
    resolved: dict[str, list[ResourceItem]],
    upstream_run_ids: dict[str, int],
    request: dict | None,
) -> str:
    """Hash of everything a run's output depends on.

    Two runs with equal fingerprints saw identical inputs, so a `cacheable`
    agent may serve the earlier verified result. Membership changes (a
    resource added, removed, or re-tagged), content changes, and metadata
    changes (lecture number, date, a repo item's git evidence) all alter
    the fingerprint; so does a different on_demand request payload.
    Metadata counts because agents select and reason over it, and users
    can edit it.
    """
    state = {
        "agent_id": manifest.agent_id,
        "items": sorted(
            (
                item.id,
                item.content_hash,
                json.dumps(item.meta or {}, sort_keys=True, default=str),
            )
            for items in resolved.values()
            for item in items
        ),
        "upstream": sorted(upstream_run_ids.items()),
        "request": request,
    }
    encoded = json.dumps(state, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _latest_materialized_run(db: Session, agent_id: str) -> AgentRun | None:
    """Latest succeeded run that actually holds output items (not a cache hit)."""
    return db.scalars(
        select(AgentRun)
        .where(
            AgentRun.agent_id == agent_id,
            AgentRun.status == "succeeded",
            AgentRun.from_cache.is_(False),
        )
        .order_by(AgentRun.id.desc())
        .limit(1)
    ).first()


def latest_output_run(db: Session, agent_id: str) -> AgentRun | None:
    """The run whose output the UI should display (resolving cache hits)."""
    latest = db.scalars(
        select(AgentRun)
        .where(AgentRun.agent_id == agent_id, AgentRun.status == "succeeded")
        .order_by(AgentRun.id.desc())
        .limit(1)
    ).first()
    if latest is None:
        return None
    if latest.from_cache and latest.reused_run_id is not None:
        return db.get(AgentRun, latest.reused_run_id)
    return latest


def _latest_terminal_run(db: Session, agent_id: str) -> AgentRun | None:
    """Latest run that settled the agent's state: a materialized success or a
    failure. Cache-hit rows and unfinished rows say nothing about it."""
    return db.scalars(
        select(AgentRun)
        .where(
            AgentRun.agent_id == agent_id,
            or_(
                and_(AgentRun.status == "succeeded", AgentRun.from_cache.is_(False)),
                AgentRun.status == "failed",
            ),
        )
        .order_by(AgentRun.id.desc())
        .limit(1)
    ).first()


# ── Dependency-aware freshness ───────────────────────────────────────────────

# "Use the request payload of the run being compared against." Distinct from
# None, which is a real request (no payload) that request_run passes through.
_UNSET: Any = object()

# Triggers that fire without a person asking, as opposed to on_demand/manual.
_AUTOMATIC_TRIGGERS = frozenset({"resource_change", "upstream_update"})


@dataclass
class _NodeState:
    """Where one agent stands relative to its current inputs.

    fresh: its latest materialized run was computed from these inputs.
    settled_failed: it has no output for these inputs, but its latest run
        already failed on exactly these inputs, so nobody retries it
        automatically; it is retried when its inputs change or it is forced.
    stale: anything else (never ran, or inputs changed since).
    """

    status: str
    direct_ids: dict[str, int]  # direct upstream run ids behind its fingerprint
    fingerprint: str  # the fingerprint of its current inputs
    request: Any = None  # the request payload that fingerprint was computed with


def _closure(manifest: AgentManifest) -> list[str]:
    """The installed upstreams `manifest` depends on, leaf-first.

    Built from the registry with the given manifest overlaid for the root, so a
    manifest that isn't registered still has its edges. Raises
    DependencyCycleError.
    """
    upstreams_of = {
        a.manifest.agent_id: a.manifest.optional_upstream_agents
        for a in get_registry().all()
    }
    upstreams_of[manifest.agent_id] = manifest.optional_upstream_agents
    return dependency_closure(manifest.agent_id, upstreams_of, set(upstreams_of))


def _direct_upstream_runs(
    db: Session, manifest: AgentManifest, states: dict[str, _NodeState]
) -> dict[str, AgentRun]:
    """The output run each direct upstream currently contributes.

    An upstream contributes only while it is fresh and has a succeeded output
    run (even one with zero verified items). A cache-hit row resolves to the
    run it reused, so it never counts as new output. An upstream that is not
    installed, never ran, failed, or is stale contributes nothing; its old
    output is not fed downstream.
    """
    runs: dict[str, AgentRun] = {}
    for up in dict.fromkeys(manifest.optional_upstream_agents):
        state = states.get(up)
        if state is None or state.status != "fresh":
            continue
        output = latest_output_run(db, up)
        if output is not None:
            runs[up] = output
    return runs


def _evaluate(
    db: Session,
    manifest: AgentManifest,
    states: dict[str, _NodeState],
    request: Any = _UNSET,
) -> _NodeState:
    """State of one agent, given the states of its upstreams (already computed).

    `request` only matters for the agent being asked about; by default the
    payload of the run being compared against is used.
    """
    direct_ids = {
        up: run.id for up, run in _direct_upstream_runs(db, manifest, states).items()
    }

    last = _latest_terminal_run(db, manifest.agent_id)
    materialized = (
        last
        if last is not None and last.status == "succeeded"
        else _latest_materialized_run(db, manifest.agent_id)
    )
    if request is _UNSET:
        basis = materialized or last
        request = basis.request_payload if basis is not None else None

    fingerprint = compute_fingerprint(
        manifest, resolve_resources(db, manifest), direct_ids, request
    )
    if materialized is not None and materialized.input_fingerprint == fingerprint:
        status = "fresh"
    elif (
        last is not None
        and last.status == "failed"
        and last.input_fingerprint == fingerprint
    ):
        status = "settled_failed"
    else:
        status = "stale"
    return _NodeState(status, direct_ids, fingerprint, request)


def _walk(
    db: Session,
    manifest: AgentManifest,
    *,
    request: Any = _UNSET,
    memo: dict[str, _NodeState] | None = None,
    closure: list[str] | None = None,
) -> tuple[list[str], dict[str, _NodeState], _NodeState]:
    """Evaluate the closure leaf-first, then the root: one pass, no recursion.

    Returns (closure, states of the closure nodes, the root's state). `memo`
    may be shared across many agents in one request: a node's state depends
    only on its own closure, never on who asked.
    """
    if closure is None:
        closure = _closure(manifest)
    states = memo if memo is not None else {}
    registry = get_registry()
    for node in closure:
        if node not in states:
            states[node] = _evaluate(db, registry.get(node).manifest, states)
    if request is _UNSET and manifest.agent_id in states:
        return closure, states, states[manifest.agent_id]
    root = _evaluate(db, manifest, states, request)
    if request is _UNSET:
        states[manifest.agent_id] = root
    return closure, states, root


def is_stale(
    db: Session, agent_id: str, memo: dict[str, _NodeState] | None = None
) -> bool:
    """True when the agent's latest output no longer matches its current inputs.

    Upstreams count: an agent is stale when anything in its dependency closure
    is. An agent with no output whose last run already failed on these inputs
    is still stale itself (it has nothing to show), while a dependent isn't
    held stale by such an upstream. A dependency cycle also reads as stale.
    `memo` lets a caller listing many agents share the work.
    """
    manifest = get_registry().get(agent_id).manifest
    try:
        closure, states, root = _walk(db, manifest, memo=memo)
    except DependencyCycleError:
        return True
    return root.status != "fresh" or any(
        states[node].status == "stale" for node in closure
    )


# ── Upstream dependencies ────────────────────────────────────────────────────


@dataclass
class _Resolution:
    """What resolving one agent's upstreams produced."""

    upstream_runs: dict[str, AgentRun]  # the output run each direct upstream gives
    updated: list[str]  # upstreams that ran inline and succeeded, in run order
    closure: list[str]  # every installed upstream, leaf-first


def _verified_payloads(run: AgentRun) -> list[dict]:
    return [i.payload for i in run.items if i.verification_status == "verified"]


def _resolve(
    db: Session, manifest: AgentManifest, llm: LlmClient | None
) -> _Resolution:
    """Bring every stale upstream up to date, then collect what they gave.

    The closure is walked once, leaf-first, so each agent runs after its own
    upstreams and at most once: an upstream that fails is recorded as failed and
    simply contributes nothing, and nothing here re-enters `execute_run`. A
    declared upstream that isn't installed is not in the closure at all.
    """
    closure = _closure(manifest)
    registry = get_registry()
    states: dict[str, _NodeState] = {}
    updated: list[str] = []
    for node in closure:
        node_manifest = registry.get(node).manifest
        state = _evaluate(db, node_manifest, states)
        if state.status == "stale":
            if llm is None:
                raise RuntimeError(
                    f"cannot run stale upstream {node!r} for agent "
                    f"{manifest.agent_id!r} without an LLM client"
                )
            if _run_upstream_inline(db, llm, node_manifest, states, state):
                updated.append(node)
            state = _evaluate(db, node_manifest, states)
        states[node] = state
    return _Resolution(_direct_upstream_runs(db, manifest, states), updated, closure)


def resolve_upstream_outputs(
    db: Session, manifest: AgentManifest, llm: LlmClient | None = None
) -> tuple[dict[str, list[dict]], dict[str, int]]:
    """Resolve the outputs this agent's `optional_upstream_agents` provide.

    Upstreams that are missing or stale are run first, in dependency order
    across the whole graph; `llm` is needed only if one has to run. Returns
    ({agent_id: [verified payloads]}, {agent_id: run_id}); the run ids go into
    the agent's fingerprint. A declared upstream that isn't installed, never
    ran, or failed gives no entry (and an upstream whose re-run failed does not
    hand over its old output). A dependency cycle raises DependencyCycleError.
    Dependents of anything that ran are notified, as after any other run.
    """
    resolution = _resolve(db, manifest, llm)
    _propagate_many(
        db,
        resolution.updated,
        skip=frozenset({manifest.agent_id, *resolution.closure}),
    )
    return (
        {up: _verified_payloads(run) for up, run in resolution.upstream_runs.items()},
        {up: run.id for up, run in resolution.upstream_runs.items()},
    )


def _run_upstream_inline(
    db: Session,
    llm: LlmClient,
    manifest: AgentManifest,
    states: dict[str, _NodeState],
    state: _NodeState,
) -> bool:
    """Run one stale upstream now, inside the current job. True if it succeeded.

    Done inline because waiting on the queue from inside a worker job could
    deadlock a single worker. Its failure is recorded on its own run and never
    raised, except a job timeout, which must stop the whole job.
    """
    run = AgentRun(
        agent_id=manifest.agent_id,
        status="running",
        trigger="upstream_update",
        request_payload=state.request,
        started_at=datetime.utcnow(),
    )
    db.add(run)
    db.commit()
    try:
        resolved, outputs, run_ids = _prepare_run(
            db, run, manifest, _direct_upstream_runs(db, manifest, states)
        )
        _materialize(
            db,
            llm,
            run,
            manifest,
            get_registry().get(manifest.agent_id),
            resolved,
            outputs,
            run_ids,
        )
        return True
    except BaseTimeoutException as exc:
        _mark_failed(db, run, exc)
        raise
    except Exception as exc:
        _mark_failed(db, run, exc)
        return False


def propagate_upstream_update(
    db: Session, agent_id: str, skip: frozenset[str] = frozenset()
) -> None:
    """Re-run dependents after this agent's output changed.

    Agents with trigger="on_upstream_update" that list `agent_id` as an
    upstream are requested; the fingerprint check decides whether anything
    actually runs. Agents named in `skip` (the ones already running or about
    to) are left alone.
    """
    _propagate_many(db, [agent_id], skip)


def _propagate_many(
    db: Session, updated_ids: list[str], skip: frozenset[str] = frozenset()
) -> None:
    """Request every on_upstream_update dependent of the agents that just
    produced new output, once each however many of its upstreams updated.

    Never raises: the runs that produced the output are already stored and
    must stay succeeded whatever happens to a dependent's request.
    """
    if not updated_ids:
        return
    changed = set(updated_ids)
    dependents = sorted(
        {
            a.manifest.agent_id
            for a in get_registry().all()
            if a.manifest.trigger == "on_upstream_update"
            and changed & set(a.manifest.optional_upstream_agents)
            and a.manifest.agent_id not in skip
        }
    )
    for dependent_id in dependents:
        try:
            request_run(db, dependent_id, trigger="upstream_update")
        except Exception:
            db.rollback()
            logger.exception(
                "Could not request %s after %s updated", dependent_id, changed
            )


# ── Triggering ───────────────────────────────────────────────────────────────


def resource_change_event(db: Session, changed_tags: set[str]) -> list[AgentRun]:
    """A resource was added, edited, re-tagged, or removed.

    Deterministic tag matching only — NO LLM call. This fires on every
    resource edit, so it has to stay cheap; the fingerprint check inside
    request_run() then decides whether anything actually needs to run.

    Agents that run by themselves (on_resource_change and on_upstream_update)
    match on their own tags and on the tags of everything upstream of them: a
    change an upstream reads is a change the dependent's output rests on.
    on_demand agents are only marked stale; a person decides when they run.
    """
    runs: list[AgentRun] = []
    registry = get_registry()
    for agent in registry.all():
        manifest = agent.manifest
        if manifest.trigger not in ("on_resource_change", "on_upstream_update"):
            continue
        tags = set(manifest.required_resource_tags)
        try:
            for upstream_id in _closure(manifest):
                tags |= set(registry.get(upstream_id).manifest.required_resource_tags)
        except DependencyCycleError:
            pass  # own tags only; request_run records the cycle once
        if changed_tags & tags:
            runs.append(request_run(db, manifest.agent_id, trigger="resource_change"))
    return runs


# ── Run lifecycle ────────────────────────────────────────────────────────────


def request_run(
    db: Session,
    agent_id: str,
    trigger: str,
    request: dict | None = None,
    force: bool = False,
) -> AgentRun:
    """Entry point for all run requests (any trigger path).

    Applies the caching policy synchronously: a `cacheable` agent whose
    current input fingerprint matches its last verified run is served from
    cache (recorded as an AgentRun with from_cache=True — the §13 report
    counts these). Otherwise the run is enqueued for the worker.

    `force=True` skips the cache check and always regenerates — the
    semantics of an explicit user "run/check now" button. Automatic
    triggers (resource-change events) never force, so caching still does
    its §13 job there. A forced run is recorded with trigger "manual"
    whatever trigger was passed, so it can never be mistaken for an
    automatic one (the worker serves automatic duplicates from cache).

    Upstreams count: the cache only answers when nothing in the agent's
    dependency closure is stale. An agent whose upstream declarations form a
    cycle is not queued: the request is recorded as a failed run naming the
    cycle.
    """
    from app import worker  # local import: worker imports this module too

    manifest = get_registry().get(agent_id).manifest
    stored_trigger = "manual" if force else trigger

    try:
        closure = _closure(manifest)
    except DependencyCycleError as exc:
        return _record_cycle_failure(db, agent_id, stored_trigger, request, exc)

    if manifest.cacheable and not force:
        last = _latest_materialized_run(db, agent_id)
        if last is not None:
            _, states, root = _walk(db, manifest, request=request, closure=closure)
            upstream_ok = all(states[node].status != "stale" for node in closure)
            if upstream_ok and root.fingerprint == last.input_fingerprint:
                hit = AgentRun(
                    agent_id=agent_id,
                    status="succeeded",
                    trigger=trigger,
                    input_fingerprint=root.fingerprint,
                    from_cache=True,
                    reused_run_id=last.id,
                    request_payload=request,
                    verification_summary=last.verification_summary,
                    finished_at=datetime.utcnow(),
                )
                db.add(hit)
                db.commit()
                return hit

    run = AgentRun(
        agent_id=agent_id,
        status="queued",
        trigger=stored_trigger,
        request_payload=request,
    )
    db.add(run)
    db.commit()

    from app.core.queue import enqueue

    enqueue("agents", worker.run_agent_job, run.id)
    return run


def _record_cycle_failure(
    db: Session,
    agent_id: str,
    trigger: str,
    request: dict | None,
    cycle: DependencyCycleError,
) -> AgentRun:
    """Record, without queueing anything, that this agent can't run: its
    upstream declarations form a cycle.

    Automatic triggers fire on every resource edit, so for those an identical
    failure already on record is returned instead of adding another row each
    time. A person asking (on_demand/manual) always gets a fresh answer.
    """
    error = str(cycle)
    if trigger in _AUTOMATIC_TRIGGERS:
        latest = db.scalars(
            select(AgentRun)
            .where(AgentRun.agent_id == agent_id)
            .order_by(AgentRun.id.desc())
            .limit(1)
        ).first()
        if latest is not None and latest.status == "failed" and latest.error == error:
            return latest
    run = AgentRun(
        agent_id=agent_id,
        status="failed",
        trigger=trigger,
        request_payload=request,
        error=error,
        finished_at=datetime.utcnow(),
    )
    db.add(run)
    db.commit()
    return run


def _prepare_run(
    db: Session,
    run: AgentRun,
    manifest: AgentManifest,
    upstream_runs: dict[str, AgentRun],
) -> tuple[dict[str, list[ResourceItem]], dict[str, list[dict]], dict[str, int]]:
    """Resolve a run's inputs and store their fingerprint on it.

    The fingerprint is committed straight away: if the run then fails, the
    failure still records which inputs it failed on, which is how a failed
    agent is recognised as settled instead of being retried forever.
    """
    resolved = resolve_resources(db, manifest)
    outputs = {up: _verified_payloads(r) for up, r in upstream_runs.items()}
    run_ids = {up: r.id for up, r in upstream_runs.items()}
    run.input_fingerprint = compute_fingerprint(
        manifest, resolved, run_ids, run.request_payload
    )
    db.commit()
    return resolved, outputs, run_ids


def _serve_from_cache(db: Session, run: AgentRun, manifest: AgentManifest) -> bool:
    """Turn a queued run into a cache hit when its inputs turn out unchanged.

    Several jobs can be queued for the same state (a resource edit queues an
    agent and its dependent, an upstream finishing queues a fan-in agent twice);
    the first does the work and the rest are free. A forced ("manual") run is a
    person asking for a fresh result and is never converted.
    """
    if not manifest.cacheable or run.trigger == "manual":
        return False
    last = _latest_materialized_run(db, manifest.agent_id)
    if last is None or last.input_fingerprint != run.input_fingerprint:
        return False
    run.from_cache = True
    run.reused_run_id = last.id
    run.verification_summary = last.verification_summary
    run.status = "succeeded"
    run.finished_at = datetime.utcnow()
    db.commit()
    return True


def _mark_failed(db: Session, run: AgentRun, exc: BaseException) -> None:
    db.rollback()
    run.status = "failed"
    run.error = str(exc)
    run.finished_at = datetime.utcnow()
    db.commit()
    logger.error(
        "Agent run %s (%s) failed: %s", run.id, run.agent_id, exc, exc_info=exc
    )


def _materialize(
    db: Session,
    llm: LlmClient,
    run: AgentRun,
    manifest: AgentManifest,
    agent,
    resolved: dict[str, list[ResourceItem]],
    upstream_outputs: dict[str, list[dict]],
    upstream_run_ids: dict[str, int],
) -> None:
    """Run the agent and store its verified output on `run` (status succeeded).

    Does not propagate: the caller does that once the whole job has settled.
    Raises on failure; the caller records it.
    """
    ctx = AgentContext(
        resources={
            tag: [_to_view(i) for i in items] for tag, items in resolved.items()
        },
        upstream=upstream_outputs,
        request=run.request_payload,
        llm=BoundLlm(client=llm, db=db, agent_run_id=run.id),
        allowed_tools=list(manifest.tools),
    )
    drafts = agent.run(ctx)

    # Structural validation: archetype conformance + source_refs present.
    # A malformed item is an agent bug, not a grounding failure — fail
    # the run loudly rather than dropping quietly.
    payloads = [validate_payload(manifest.output_archetype, d) for d in drafts]

    run.status = "verifying"
    db.commit()

    dropped_notes: list[str] = []
    for position, payload in enumerate(payloads):
        verdict = verify_item(db, llm, payload, run.id, DEFAULT_POLICY)
        db.add(
            OutputItem(
                agent_run_id=run.id,
                archetype=manifest.output_archetype,
                position=position,
                payload=payload,
                verification_status=verdict.status,
                verification_attempts=verdict.attempts,
                verifier_note=verdict.note,
            )
        )
        if verdict.status == "dropped":
            dropped_notes.append(verdict.note or "unsupported")

    # Order matters: one verifier note per dropped item first, then the agent's
    # own notes. app/mcp_server.py (_verification) reads the agent's notes as
    # notes[items_dropped:]; test_the_agents_notes_follow_the_verifiers_in_a_real_run
    # pins this. Change the layout and that reader together.
    run.verification_summary = {
        "items_total": len(payloads),
        "items_dropped": len(dropped_notes),
        "notes": dropped_notes + [str(n) for n in ctx.notes],
    }
    if ctx.details:
        # default=str: whatever the agent put there must never fail a run that
        # otherwise succeeded.
        run.verification_summary["agent_details"] = json.loads(
            json.dumps(ctx.details, default=str)
        )
    run.status = "succeeded"
    run.finished_at = datetime.utcnow()
    db.commit()


def execute_run(db: Session, llm: LlmClient, run_id: int) -> AgentRun:
    """Execute one queued agent run: resolve → run → validate → verify → store.

    Stale upstreams run first, inline (see `_resolve`). A run whose inputs are
    unchanged since the last materialized one is served from cache instead of
    regenerating (unless it was forced). Dependents are notified after the job
    has settled, once, and never at the cost of the run's own status.
    """
    run = db.get(AgentRun, run_id)
    if run is None:
        raise KeyError(f"no AgentRun with id {run_id}")
    agent = get_registry().get(run.agent_id)
    manifest = agent.manifest

    run.status = "running"
    run.started_at = datetime.utcnow()
    db.commit()

    updated: list[str] = []  # agents that produced new output during this job
    closure: list[str] = []
    try:
        resolution = _resolve(db, manifest, llm)
        updated = list(resolution.updated)
        closure = resolution.closure
        resolved, outputs, run_ids = _prepare_run(
            db, run, manifest, resolution.upstream_runs
        )
        if not _serve_from_cache(db, run, manifest):
            _materialize(db, llm, run, manifest, agent, resolved, outputs, run_ids)
            updated.append(manifest.agent_id)
    except BaseTimeoutException as exc:
        _mark_failed(db, run, exc)
        raise
    except Exception as exc:
        _mark_failed(db, run, exc)

    _propagate_many(db, updated, skip=frozenset({manifest.agent_id, *closure}))
    return run
