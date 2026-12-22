"""Upstream dependencies: freshness through a chain, caching, and cycles.

Synthetic agents are installed straight into the registry, so nothing here
touches backend/app/agents/. A run is "materialized" by inserting the
AgentRun a real execution would leave behind, which keeps these tests about
the orchestrator's bookkeeping (staleness, cache decisions, cycle handling).
"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core import orchestrator
from app.core.ingestion.extract import content_hash
from app.core.manifest import AgentManifest
from app.core.registry import AgentRegistry, RegisteredAgent
from app.database import get_db
from app.main import app
from app.models import AgentRun
from tests.conftest import FakeLlm, make_resource


@pytest.fixture
def client(db, enqueued):
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def manifest(
    agent_id,
    upstreams=(),
    tag="schedule",
    trigger="on_demand",
    cacheable=True,
):
    return AgentManifest(
        agent_id=agent_id,
        display_name=agent_id,
        description=f"test agent {agent_id}",
        required_resource_tags=[tag],
        optional_upstream_agents=list(upstreams),
        output_archetype="text_block",
        trigger=trigger,
        cacheable=cacheable,
        dashboard_widget=False,
    )


@pytest.fixture
def install(monkeypatch):
    """install(*agents) replaces the registry with exactly these agents. Each is
    a manifest (an agent that returns nothing) or a (manifest, run_fn) pair."""

    def _install(*agents):
        reg = AgentRegistry.__new__(AgentRegistry)  # skip scanning app/agents/
        reg.package = "tests"
        reg._agents = {}
        for agent in agents:
            m, fn = agent if isinstance(agent, tuple) else (agent, lambda ctx: [])
            reg._agents[m.agent_id] = RegisteredAgent(m, SimpleNamespace(run=fn))
        monkeypatch.setattr("app.core.registry._registry", reg)
        return reg

    return _install


def add_item(db, tag, name=None, content="some course text"):
    name = name or tag
    return make_resource(
        db,
        locator=f"https://example.edu/{name}",
        items=[{"title": name, "content": content, "tags": [tag]}],
    ).items[0]


def edit(db, item, content):
    item.content_text = content
    item.content_hash = content_hash(content)
    db.commit()


def materialize(db, m, states=None, request=None, status="succeeded"):
    """Insert the run a real execution would leave behind for the current inputs."""
    states = {} if states is None else states
    state = orchestrator._evaluate(db, m, states, request)
    run = AgentRun(
        agent_id=m.agent_id,
        status=status,
        trigger="on_demand",
        input_fingerprint=state.fingerprint,
        request_payload=request,
        error="boom" if status == "failed" else None,
    )
    db.add(run)
    db.commit()
    states[m.agent_id] = orchestrator._evaluate(db, m, states)
    return run


def materialize_chain(db, *ms):
    """Materialize agents leaf-first so each sees its upstreams as fresh."""
    states: dict = {}
    return [materialize(db, m, states) for m in ms]


# ── freshness ────────────────────────────────────────────────────────────────


def test_leaf_agent_is_stale_until_a_run_matches_its_inputs(db, install, enqueued):
    a = manifest("a")
    install(a)
    item = add_item(db, "schedule")
    assert orchestrator.is_stale(db, "a") is True  # never ran

    materialize(db, a)
    assert orchestrator.is_stale(db, "a") is False

    edit(db, item, "changed text")
    assert orchestrator.is_stale(db, "a") is True


def test_a_chain_is_stale_when_anything_upstream_of_it_is(db, install, enqueued):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    c = manifest("c", ["b"], tag="reading")
    d = manifest("d", tag="slides")  # unrelated
    install(a, b, c, d)
    root_item = add_item(db, "schedule")
    for tag in ("syllabus", "reading", "slides"):
        add_item(db, tag)
    materialize_chain(db, a, b, c)
    materialize(db, d)
    assert [orchestrator.is_stale(db, x) for x in "abcd"] == [False] * 4

    edit(db, root_item, "the root changed")

    assert orchestrator.is_stale(db, "a") is True
    assert orchestrator.is_stale(db, "b") is True  # one hop
    assert orchestrator.is_stale(db, "c") is True  # two hops
    assert orchestrator.is_stale(db, "d") is False  # unrelated agent untouched


def test_dependent_goes_stale_when_its_upstream_gets_a_new_run(db, install, enqueued):
    """Run ids are in the fingerprint: a rerun upstream invalidates dependents."""
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    install(a, b)
    add_item(db, "schedule")
    add_item(db, "syllabus")
    materialize_chain(db, a, b)
    assert orchestrator.is_stale(db, "b") is False

    materialize(db, a)  # a forced rerun with identical inputs: new run id

    assert orchestrator.is_stale(db, "a") is False
    assert orchestrator.is_stale(db, "b") is True


def test_cache_hit_rows_do_not_invalidate_dependents(db, install, enqueued):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    install(a, b)
    add_item(db, "schedule")
    add_item(db, "syllabus")
    run_a, _ = materialize_chain(db, a, b)

    hit = orchestrator.request_run(db, "a", trigger="on_demand")
    assert hit.from_cache is True and hit.reused_run_id == run_a.id

    assert orchestrator.is_stale(db, "b") is False  # output still resolves to run_a


def test_upstream_that_is_not_installed_is_ignored(db, install, enqueued):
    b = manifest("b", ["ghost"], tag="syllabus")
    install(b)
    add_item(db, "syllabus")
    materialize(db, b)
    assert orchestrator.is_stale(db, "b") is False


def test_settled_failure_is_not_retried_and_does_not_hold_dependents_stale(
    db, install, enqueued
):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    install(a, b)
    item = add_item(db, "schedule")
    add_item(db, "syllabus")
    materialize(db, a, status="failed")  # a failed on exactly these inputs
    materialize(db, b)  # b was served without a's output

    states = orchestrator._walk(db, b)[1]
    assert states["a"].status == "settled_failed"
    assert orchestrator.is_stale(db, "b") is False  # a's settled failure doesn't count
    assert orchestrator.is_stale(db, "a") is True  # but a itself has no output

    edit(db, item, "inputs changed")  # new inputs: a is worth another try
    assert orchestrator._walk(db, b)[1]["a"].status == "stale"
    assert orchestrator.is_stale(db, "b") is True


def test_old_output_is_not_fed_to_dependents_after_a_failed_rerun(
    db, install, enqueued
):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    install(a, b)
    item = add_item(db, "schedule")
    add_item(db, "syllabus")
    materialize_chain(db, a, b)
    edit(db, item, "new inputs")
    materialize(db, a, status="failed")  # the rerun failed; old output still exists

    _, states, root = orchestrator._walk(db, b)
    assert states["a"].status == "settled_failed"
    assert root.direct_ids == {}  # a's old output is not an input to b any more


def test_output_for_identical_inputs_survives_a_failed_forced_rerun(
    db, install, enqueued
):
    a = manifest("a", tag="schedule")
    install(a)
    add_item(db, "schedule")
    materialize(db, a)
    materialize(db, a, status="failed")  # forced rerun failed on the same inputs

    assert orchestrator._walk(db, a)[2].status == "fresh"


def test_a_failure_from_old_inputs_does_not_settle_new_ones(db, install, enqueued):
    a = manifest("a", tag="schedule")
    install(a)
    item = add_item(db, "schedule")
    materialize(db, a, status="failed")
    edit(db, item, "different")
    assert orchestrator._walk(db, a)[2].status == "stale"


# ── the request payload ──────────────────────────────────────────────────────


def test_a_payloadless_request_is_not_a_cache_hit_on_a_payload_run(
    db, install, enqueued
):
    a = manifest("a")
    install(a)
    add_item(db, "schedule")
    materialize(db, a, request={"text": "quiz me on unit 1"})

    same = orchestrator.request_run(
        db, "a", trigger="on_demand", request={"text": "quiz me on unit 1"}
    )
    assert same.from_cache is True
    other = orchestrator.request_run(db, "a", trigger="on_demand", request=None)
    assert other.from_cache is False and other.status == "queued"
    # while is_stale compares against the run's own payload
    assert orchestrator.is_stale(db, "a") is False


# ── request_run: caching with upstreams, forcing, cycles ─────────────────────


def test_request_run_misses_the_cache_when_an_upstream_is_stale(db, install, enqueued):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    install(a, b)
    root_item = add_item(db, "schedule")
    add_item(db, "syllabus")
    materialize_chain(db, a, b)

    assert orchestrator.request_run(db, "b", trigger="on_demand").from_cache is True

    edit(db, root_item, "the root changed")
    run = orchestrator.request_run(db, "b", trigger="on_demand")
    assert run.from_cache is False and run.status == "queued"
    assert [(q, f) for q, f, _ in enqueued] == [("agents", "run_agent_job")]


def test_forced_requests_are_recorded_as_manual(db, install, enqueued):
    a = manifest("a")
    install(a)
    add_item(db, "schedule")
    materialize(db, a)

    forced = orchestrator.request_run(db, "a", trigger="on_demand", force=True)
    assert forced.trigger == "manual" and forced.from_cache is False

    other = orchestrator.request_run(db, "a", trigger="resource_change", force=True)
    assert other.trigger == "manual"

    plain = orchestrator.request_run(db, "a", trigger="on_demand")
    assert plain.trigger == "on_demand"  # unforced keeps what it was given


@pytest.mark.parametrize(
    "edges",
    [
        {"a": ["a"]},  # self
        {"a": ["b"], "b": ["a"]},  # two agents
        {"a": ["b"], "b": ["c"], "c": ["a"]},  # three
        {"a": ["b"], "b": ["c"], "c": ["b"]},  # a only depends on a cycle
    ],
    ids=["self", "pair", "triple", "depends-on-cycle"],
)
def test_cycle_is_a_failed_run_with_the_cycle_named_and_nothing_queued(
    db, install, enqueued, edges
):
    install(*[manifest(name, ups) for name, ups in edges.items()])
    run = orchestrator.request_run(db, "a", trigger="on_demand")

    assert run.status == "failed"
    assert run.error.startswith("dependency cycle: ")
    assert enqueued == []
    assert orchestrator.is_stale(db, "a") is True  # reads as stale, doesn't raise


def test_repeated_automatic_cycle_failures_are_one_row_but_people_get_new_ones(
    db, install, enqueued
):
    install(manifest("a", ["b"]), manifest("b", ["a"]))

    first = orchestrator.request_run(db, "a", trigger="resource_change")
    second = orchestrator.request_run(db, "a", trigger="resource_change")
    third = orchestrator.request_run(db, "a", trigger="upstream_update")
    assert first.id == second.id == third.id

    asked = orchestrator.request_run(db, "a", trigger="on_demand")
    assert asked.id != first.id and asked.status == "failed"
    forced = orchestrator.request_run(db, "a", trigger="resource_change", force=True)
    assert forced.id not in (first.id, asked.id) and forced.trigger == "manual"


def test_listing_agents_and_the_dashboard_survive_a_cycle(db, install, client):
    install(manifest("a", ["b"]), manifest("b", ["a"]), manifest("ok"))
    agents = client.get("/api/agents")
    assert agents.status_code == 200
    stale = {a["manifest"]["agent_id"]: a["stale"] for a in agents.json()}
    assert stale["a"] is True and stale["b"] is True
    assert client.get("/api/dashboard").status_code == 200


def test_unregistered_manifest_still_has_its_edges(db, install, enqueued):
    install(manifest("a"))
    ghost = manifest("ghost", ["a"])  # not registered
    assert orchestrator._closure(ghost) == ["a"]


# ── depth ────────────────────────────────────────────────────────────────────


def test_a_very_deep_chain_is_evaluated_without_recursion(db, install, enqueued):
    depth = 300
    ms = [manifest("n0", tag="schedule")] + [
        manifest(f"n{i}", [f"n{i - 1}"], tag="schedule") for i in range(1, depth)
    ]
    install(*ms)
    item = add_item(db, "schedule")
    materialize_chain(db, *ms)

    assert orchestrator.is_stale(db, f"n{depth - 1}") is False
    edit(db, item, "root changed")
    assert orchestrator.is_stale(db, f"n{depth - 1}") is True


def test_listing_a_deep_chain_shares_work_across_agents(db, install, client):
    depth = 300
    ms = [manifest("n0")] + [manifest(f"n{i}", [f"n{i - 1}"]) for i in range(1, depth)]
    install(*ms)
    response = client.get("/api/agents")
    assert response.status_code == 200
    assert len(response.json()) == depth


# ── running chains ───────────────────────────────────────────────────────────

JUDGE_OK = {"_JudgeResponse": {"supported": True, "reason": "ok"}}
EXCERPT = "some course text"


class Recorder:
    """Builds run functions that log their calls and what upstream they saw."""

    def __init__(self):
        self.calls: list[str] = []
        self.seen: dict[str, dict] = {}

    def agent(self, m, items=1, raises=None):
        def run(ctx):
            self.calls.append(m.agent_id)
            self.seen[m.agent_id] = {k: list(v) for k, v in ctx.upstream.items()}
            if raises is not None:
                raise raises
            item_id = ctx.all_items()[0].id
            return [
                {
                    "heading": f"{m.agent_id} {n}",
                    "body": "body",
                    "source_refs": [{"resource_item_id": item_id, "excerpt": EXCERPT}],
                }
                for n in range(items)
            ]

        return m, run

    def count(self, agent_id):
        return self.calls.count(agent_id)


@pytest.fixture
def rec():
    return Recorder()


def run_now(db, llm, agent_id, **kwargs):
    """Request a run and execute the job the way the worker would."""
    run = orchestrator.request_run(db, agent_id, **{"trigger": "on_demand", **kwargs})
    if run.status == "queued":
        run = orchestrator.execute_run(db, llm, run.id)
    return run


@pytest.fixture
def chain(db, install, rec):
    """a <- b <- c, each citing its own resource; returns ((a, b, c), items)."""
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    c = manifest("c", ["b"], tag="reading")
    install(rec.agent(a), rec.agent(b), rec.agent(c))
    items = {t: add_item(db, t) for t in ("schedule", "syllabus", "reading")}
    return (a, b, c), items


def test_running_a_dependent_runs_its_stale_upstreams_first_in_order(
    db, chain, rec, enqueued
):
    llm = FakeLlm(JUDGE_OK)
    run = run_now(db, llm, "c")

    assert run.status == "succeeded"
    assert rec.calls == ["a", "b", "c"]  # leaf-first, once each
    rows = db.query(AgentRun).order_by(AgentRun.id).all()
    inline = [r for r in rows if r.trigger == "upstream_update"]
    assert [r.agent_id for r in inline] == ["a", "b"]
    assert all(r.status == "succeeded" for r in rows)
    # each agent saw only its direct upstream, with verified payloads
    assert rec.seen["a"] == {}
    assert list(rec.seen["b"]) == ["a"] and rec.seen["b"]["a"][0]["heading"] == "a 0"
    assert list(rec.seen["c"]) == ["b"]


def test_diamond_runs_the_shared_upstream_once_before_both_branches(
    db, install, rec, enqueued
):
    base = manifest("base", tag="schedule")
    left = manifest("left", ["base"], tag="syllabus")
    right = manifest("right", ["base"], tag="reading")
    top = manifest("top", ["left", "right"], tag="slides")
    install(*[rec.agent(m) for m in (base, left, right, top)])
    for tag in ("schedule", "syllabus", "reading", "slides"):
        add_item(db, tag)

    run_now(db, FakeLlm(JUDGE_OK), "top")

    assert rec.count("base") == 1 and rec.count("top") == 1
    assert rec.calls[0] == "base" and rec.calls[-1] == "top"
    assert sorted(rec.seen["top"]) == ["left", "right"]


def test_only_verified_items_reach_a_dependent(db, install, rec, enqueued):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    install(rec.agent(a, items=3), rec.agent(b))
    add_item(db, "schedule")
    add_item(db, "syllabus")
    # the verifier retries a rejection once, so the middle item needs two "no"s
    judge = [{"supported": ok, "reason": "x"} for ok in (True, False, False, True)]
    judge += [{"supported": True, "reason": "x"}] * 5
    llm = FakeLlm({"_JudgeResponse": judge})

    run_now(db, llm, "b")

    assert [p["heading"] for p in rec.seen["b"]["a"]] == ["a 0", "a 2"]


def test_upstream_with_no_items_is_present_but_empty(db, install, rec, enqueued):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    install(rec.agent(a, items=0), rec.agent(b))
    add_item(db, "schedule")
    add_item(db, "syllabus")

    run_now(db, FakeLlm(JUDGE_OK), "b")

    assert rec.seen["b"] == {"a": []}  # it ran and produced nothing: not "missing"
    assert "a" in orchestrator._walk(db, b)[2].direct_ids


def test_uninstalled_upstream_is_simply_absent(db, install, rec, enqueued):
    b = manifest("b", ["ghost"], tag="syllabus")
    install(rec.agent(b))
    add_item(db, "syllabus")

    run = run_now(db, FakeLlm(JUDGE_OK), "b")

    assert run.status == "succeeded" and rec.seen["b"] == {}


def test_failed_upstream_leaves_a_failed_row_and_the_dependent_still_runs(
    db, install, rec, enqueued
):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    install(rec.agent(a, raises=RuntimeError("upstream exploded")), rec.agent(b))
    add_item(db, "schedule")
    add_item(db, "syllabus")

    run = run_now(db, FakeLlm(JUDGE_OK), "b")

    assert run.status == "succeeded" and rec.seen["b"] == {}
    failed = db.query(AgentRun).filter_by(agent_id="a").one()
    assert failed.status == "failed" and "upstream exploded" in failed.error
    assert failed.input_fingerprint  # kept, so the failure can be recognised later


def test_old_output_is_not_handed_down_after_the_upstream_fails_to_rerun(
    db, install, rec, enqueued
):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    state = {"fail": False}
    _, run_a = rec.agent(a)

    def flaky_a(ctx):
        if state["fail"]:
            rec.calls.append("a")
            raise RuntimeError("down")
        return run_a(ctx)

    install((a, flaky_a), rec.agent(b))
    item = add_item(db, "schedule")
    add_item(db, "syllabus")
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "b")
    assert rec.seen["b"]["a"]

    state["fail"] = True
    edit(db, item, "schedule changed")
    run_now(db, llm, "b")

    assert rec.seen["b"] == {}  # a's old output is not fed to b any more


def test_a_chain_where_everything_fails_is_attempted_once_per_agent_and_then_settles(
    db, install, rec, enqueued
):
    depth = 12
    ms = [manifest("n0")] + [manifest(f"n{i}", [f"n{i - 1}"]) for i in range(1, depth)]
    install(*[rec.agent(m, raises=RuntimeError("down")) for m in ms])
    add_item(db, "schedule")
    llm = FakeLlm(JUDGE_OK)

    first = run_now(db, llm, f"n{depth - 1}")

    assert first.status == "failed"
    assert [rec.count(m.agent_id) for m in ms] == [1] * depth  # no exponential retries

    run_now(db, llm, f"n{depth - 1}")  # asking again re-attempts only the one asked for
    assert [rec.count(m.agent_id) for m in ms[:-1]] == [1] * (depth - 1)
    assert rec.count(f"n{depth - 1}") == 2


def test_unchanged_chain_is_served_from_cache_with_no_llm_calls(
    db, chain, rec, enqueued
):
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "c")
    calls = len(llm.calls)

    again = orchestrator.request_run(db, "c", trigger="on_demand")

    assert again.from_cache is True and len(llm.calls) == calls
    assert rec.calls == ["a", "b", "c"]


def test_editing_the_root_reruns_the_whole_chain_and_nothing_else(
    db, install, rec, enqueued
):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    c = manifest("c", ["b"], tag="reading")
    other = manifest("other", tag="slides")
    install(*[rec.agent(m) for m in (a, b, c, other)])
    root_item = add_item(db, "schedule")
    for tag in ("syllabus", "reading", "slides"):
        add_item(db, tag)
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "c")
    run_now(db, llm, "other")
    rec.calls.clear()

    edit(db, root_item, "the root changed")
    run = run_now(db, llm, "c")

    assert run.status == "succeeded" and rec.calls == ["a", "b", "c"]
    assert orchestrator.is_stale(db, "c") is False
    assert orchestrator.request_run(db, "other", trigger="on_demand").from_cache


def test_forcing_a_dependent_does_not_force_its_fresh_upstreams(
    db, chain, rec, enqueued
):
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "c")
    rec.calls.clear()

    forced = run_now(db, llm, "c", force=True)

    assert forced.trigger == "manual" and forced.from_cache is False
    assert rec.calls == ["c"]


def test_forced_run_is_not_converted_to_a_cache_hit_at_execution(
    db, install, rec, enqueued
):
    a = manifest("a")
    install(rec.agent(a))
    add_item(db, "schedule")
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "a")

    forced = orchestrator.request_run(db, "a", trigger="resource_change", force=True)
    forced = orchestrator.execute_run(db, llm, forced.id)

    assert forced.from_cache is False and rec.count("a") == 2


def test_a_queued_duplicate_becomes_a_cache_hit_when_its_work_was_already_done(
    db, install, rec, enqueued
):
    """A resource edit queues an agent and its dependent; if the dependent runs
    first it already ran the upstream inline, so the upstream's own job is free."""
    a = manifest("a", tag="schedule", trigger="on_resource_change")
    b = manifest("b", ["a"], tag="syllabus", trigger="on_resource_change")
    install(rec.agent(a), rec.agent(b))
    add_item(db, "schedule")
    add_item(db, "syllabus")
    llm = FakeLlm(JUDGE_OK)
    queued_a = orchestrator.request_run(db, "a", trigger="resource_change")
    queued_b = orchestrator.request_run(db, "b", trigger="resource_change")

    orchestrator.execute_run(db, llm, queued_b.id)  # b first: runs a inline
    calls = len(llm.calls)
    done = orchestrator.execute_run(db, llm, queued_a.id)

    assert done.status == "succeeded" and done.from_cache is True
    assert len(llm.calls) == calls and rec.count("a") == 1


def test_an_unforced_request_for_identical_inputs_is_not_regenerated_in_the_worker(
    db, install, rec, enqueued
):
    a = manifest("a")
    install(rec.agent(a))
    add_item(db, "schedule")
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "a")
    duplicate = AgentRun(agent_id="a", status="queued", trigger="on_demand")
    db.add(duplicate)
    db.commit()

    done = orchestrator.execute_run(db, llm, duplicate.id)

    assert done.from_cache is True and rec.count("a") == 1


def test_a_non_cacheable_upstream_reruns_only_when_stale(db, install, rec, enqueued):
    a = manifest("a", tag="schedule", cacheable=False)
    b = manifest("b", ["a"], tag="syllabus")
    install(rec.agent(a), rec.agent(b))
    add_item(db, "schedule")
    add_item(db, "syllabus")
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "b")

    again = orchestrator.request_run(db, "b", trigger="on_demand")

    assert again.from_cache is True and rec.count("a") == 1


def test_two_roots_sharing_an_upstream_run_it_once(db, install, rec, enqueued):
    u = manifest("u", tag="schedule")
    r1 = manifest("r1", ["u"], tag="syllabus")
    r2 = manifest("r2", ["u"], tag="reading")
    install(*[rec.agent(m) for m in (u, r1, r2)])
    for tag in ("schedule", "syllabus", "reading"):
        add_item(db, tag)
    llm = FakeLlm(JUDGE_OK)

    run_now(db, llm, "r1")
    run_now(db, llm, "r2")

    assert rec.count("u") == 1


def test_the_only_llm_calls_are_the_ones_the_chain_needs(db, install, rec, enqueued):
    u = manifest("u", tag="schedule", trigger="on_resource_change")
    r = manifest("r", ["u"], tag="syllabus", trigger="on_resource_change")
    install(rec.agent(u), rec.agent(r))
    item = add_item(db, "schedule")
    add_item(db, "syllabus")
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "r")
    llm.calls.clear()
    rec.calls.clear()

    edit(db, item, "edited")
    run_now(db, llm, "r")

    assert rec.calls == ["u", "r"]
    assert [c["schema"] for c in llm.calls] == ["_JudgeResponse", "_JudgeResponse"]


def test_job_timeout_stops_the_job_and_marks_the_run_failed(db, install, rec, enqueued):
    from rq.timeouts import JobTimeoutException

    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    c = manifest("c", ["b"], tag="reading")
    install(
        rec.agent(a),
        rec.agent(b, raises=JobTimeoutException("too slow")),
        rec.agent(c),
    )
    for tag in ("schedule", "syllabus", "reading"):
        add_item(db, tag)
    queued = orchestrator.request_run(db, "c", trigger="on_demand")

    with pytest.raises(JobTimeoutException):
        orchestrator.execute_run(db, FakeLlm(JUDGE_OK), queued.id)

    assert rec.calls == ["a", "b"]  # c never started
    assert db.get(AgentRun, queued.id).status == "failed"
    assert db.query(AgentRun).filter_by(agent_id="b").one().status == "failed"


def test_cycle_found_by_the_worker_fails_the_run_cleanly(db, install, rec, enqueued):
    install(rec.agent(manifest("a", ["b"])), rec.agent(manifest("b", ["a"])))
    queued = AgentRun(agent_id="a", status="queued", trigger="on_demand")
    db.add(queued)
    db.commit()

    run = orchestrator.execute_run(db, FakeLlm(JUDGE_OK), queued.id)

    assert run.status == "failed" and run.error.startswith("dependency cycle: ")
    assert rec.calls == []


def test_resolve_upstream_outputs_keeps_its_two_value_result(db, chain, rec, enqueued):
    (_, b, _), _ = chain
    outputs, run_ids = orchestrator.resolve_upstream_outputs(db, b, FakeLlm(JUDGE_OK))
    assert list(outputs) == ["a"] and list(run_ids) == ["a"]
    assert outputs["a"][0]["heading"] == "a 0"
    # an agent without upstreams still resolves to nothing, with no llm needed
    assert orchestrator.resolve_upstream_outputs(db, manifest("solo")) == ({}, {})


# ── notifying dependents ─────────────────────────────────────────────────────


def queued_rows(db, agent_id):
    return db.query(AgentRun).filter_by(agent_id=agent_id, status="queued").all()


def test_finishing_an_upstream_queues_its_on_upstream_update_dependents(
    db, install, rec, enqueued
):
    a = manifest("a", tag="schedule")
    d = manifest("d", ["a"], tag="syllabus", trigger="on_upstream_update")
    other = manifest("other", ["a"], tag="reading", trigger="on_demand")
    install(rec.agent(a), rec.agent(d), rec.agent(other))
    for tag in ("schedule", "syllabus", "reading"):
        add_item(db, tag)

    run_now(db, FakeLlm(JUDGE_OK), "a")

    assert [r.trigger for r in queued_rows(db, "d")] == ["upstream_update"]
    assert queued_rows(db, "other") == []  # on_demand dependents are never auto-run


def test_a_dependent_with_unchanged_inputs_is_served_from_cache_when_notified(
    db, install, rec, enqueued
):
    a = manifest("a", tag="schedule")
    d = manifest("d", ["a"], tag="syllabus", trigger="on_upstream_update")
    install(rec.agent(a), rec.agent(d))
    add_item(db, "schedule")
    add_item(db, "syllabus")
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "d")  # runs a inline, then d
    rec.calls.clear()

    orchestrator.propagate_upstream_update(db, "a")

    assert rec.calls == []
    latest = (
        db.query(AgentRun).filter_by(agent_id="d").order_by(AgentRun.id.desc()).first()
    )
    assert latest.from_cache is True


def test_notifications_follow_a_chain_one_completed_run_at_a_time(
    db, install, rec, enqueued
):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus", trigger="on_upstream_update")
    c = manifest("c", ["b"], tag="reading", trigger="on_upstream_update")
    install(rec.agent(a), rec.agent(b), rec.agent(c))
    for tag in ("schedule", "syllabus", "reading"):
        add_item(db, tag)
    llm = FakeLlm(JUDGE_OK)

    run_now(db, llm, "a")
    assert [r.agent_id for r in queued_rows(db, "b")] == ["b"]
    assert queued_rows(db, "c") == []

    orchestrator.execute_run(db, llm, queued_rows(db, "b")[0].id)
    assert [r.agent_id for r in queued_rows(db, "c")] == ["c"]


def test_the_agent_being_run_is_not_requeued_by_its_own_inline_upstreams(
    db, install, rec, enqueued
):
    u = manifest("u", tag="schedule")
    r = manifest("r", ["u"], tag="syllabus", trigger="on_upstream_update")
    sibling = manifest("sibling", ["u"], tag="reading", trigger="on_upstream_update")
    install(rec.agent(u), rec.agent(r), rec.agent(sibling))
    for tag in ("schedule", "syllabus", "reading"):
        add_item(db, tag)

    queued = orchestrator.request_run(db, "r", trigger="on_demand")
    orchestrator.execute_run(db, FakeLlm(JUDGE_OK), queued.id)  # runs u inline

    # r is not told about its own inline upstream: no extra row of any kind
    assert db.query(AgentRun).filter_by(agent_id="r").count() == 1
    assert len(queued_rows(db, "sibling")) == 1  # but others are told


def test_a_dependent_of_two_updated_upstreams_is_queued_once(
    db, install, rec, enqueued
):
    u1 = manifest("u1", tag="schedule")
    u2 = manifest("u2", tag="syllabus")
    root = manifest("root", ["u1", "u2"], tag="reading")
    fan_in = manifest("fan", ["u1", "u2"], tag="slides", trigger="on_upstream_update")
    install(*[rec.agent(m) for m in (u1, u2, root, fan_in)])
    for tag in ("schedule", "syllabus", "reading", "slides"):
        add_item(db, tag)

    run_now(db, FakeLlm(JUDGE_OK), "root")

    assert len(queued_rows(db, "fan")) == 1


def test_failure_to_notify_a_dependent_never_fails_the_run_that_finished(
    db, install, rec, enqueued, monkeypatch
):
    a = manifest("a", tag="schedule")
    d1 = manifest("d1", ["a"], tag="syllabus", trigger="on_upstream_update")
    d2 = manifest("d2", ["a"], tag="reading", trigger="on_upstream_update")
    install(rec.agent(a), rec.agent(d1), rec.agent(d2))
    for tag in ("schedule", "syllabus", "reading"):
        add_item(db, tag)
    real = orchestrator.request_run

    def broken(db_, agent_id, trigger, *args, **kwargs):
        if agent_id == "d1" and trigger == "upstream_update":
            raise RuntimeError("redis is down")
        return real(db_, agent_id, trigger, *args, **kwargs)

    monkeypatch.setattr(orchestrator, "request_run", broken)

    queued = real(db, "a", trigger="on_demand")
    run = orchestrator.execute_run(db, FakeLlm(JUDGE_OK), queued.id)

    assert run.status == "succeeded"
    assert len(queued_rows(db, "d2")) == 1  # the other dependent was still told
    assert db.query(AgentRun).count() > 0  # the session is still usable


# ── resource changes reach dependents ────────────────────────────────────────


def event_agents(db, install, rec):
    """u <- d (both automatic, d shares no tag with u), plus x (unrelated),
    m (on_demand, depends on u) and e (on_upstream_update, own tag)."""
    u = manifest("u", tag="schedule", trigger="on_resource_change")
    d = manifest("d", ["u"], tag="syllabus", trigger="on_resource_change")
    x = manifest("x", tag="slides", trigger="on_resource_change")
    m = manifest("m", ["u"], tag="activity", trigger="on_demand")
    e = manifest("e", ["u"], tag="reading", trigger="on_upstream_update")
    install(*[rec.agent(a) for a in (u, d, x, m, e)])
    for tag in ("schedule", "syllabus", "slides", "activity", "reading"):
        add_item(db, tag)


def queued_ids(runs):
    return sorted(r.agent_id for r in runs if r.status == "queued")


def test_a_change_an_upstream_reads_reaches_the_dependents_that_share_no_tag(
    db, install, rec, enqueued
):
    event_agents(db, install, rec)

    runs = orchestrator.resource_change_event(db, {"schedule"})

    # u reads it; d and e rest on u's output; x is unrelated; m is on_demand
    assert queued_ids(runs) == ["d", "e", "u"]


def test_a_change_only_a_dependent_reads_leaves_its_upstream_alone(
    db, install, rec, enqueued
):
    event_agents(db, install, rec)

    runs = orchestrator.resource_change_event(db, {"syllabus"})

    assert queued_ids(runs) == ["d"]
    assert db.query(AgentRun).filter_by(agent_id="u").count() == 0  # no row at all


def test_a_change_one_branch_reads_does_not_touch_the_other_branch(
    db, install, rec, enqueued
):
    u = manifest("u", tag="schedule", trigger="on_resource_change")
    left = manifest("left", ["u"], tag="reading", trigger="on_resource_change")
    right = manifest("right", ["u"], tag="slides", trigger="on_resource_change")
    install(*[rec.agent(a) for a in (u, left, right)])
    for tag in ("schedule", "reading", "slides"):
        add_item(db, tag)

    runs = orchestrator.resource_change_event(db, {"reading"})

    assert queued_ids(runs) == ["left"]


def test_an_on_upstream_update_agent_reacts_to_its_own_tags_too(
    db, install, rec, enqueued
):
    event_agents(db, install, rec)

    runs = orchestrator.resource_change_event(db, {"reading"})

    assert queued_ids(runs) == ["e"]


def test_an_automatic_agent_behind_an_on_demand_agent_still_hears_about_the_root(
    db, install, rec, enqueued
):
    """c(on_upstream_update) <- m(on_demand) <- a: propagation only follows
    direct edges, so the event itself has to reach c through m."""
    a = manifest("a", tag="schedule", trigger="on_resource_change")
    m = manifest("m", ["a"], tag="syllabus", trigger="on_demand")
    c = manifest("c", ["m"], tag="reading", trigger="on_upstream_update")
    install(*[rec.agent(x) for x in (a, m, c)])
    root_item = add_item(db, "schedule")
    for tag in ("syllabus", "reading"):
        add_item(db, tag)
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "c")
    rec.calls.clear()

    edit(db, root_item, "the root changed")
    runs = orchestrator.resource_change_event(db, {"schedule"})
    assert queued_ids(runs) == ["a", "c"]  # m is on_demand: stale, not queued
    c_job = next(r for r in runs if r.agent_id == "c")
    orchestrator.execute_run(db, llm, c_job.id)  # pulls m and a fresh first

    assert rec.calls == ["a", "m", "c"]
    assert orchestrator.is_stale(db, "c") is False


def test_events_for_an_agent_in_a_cycle_do_not_raise_or_pile_up_failures(
    db, install, rec, enqueued
):
    a = manifest("a", ["b"], tag="schedule", trigger="on_resource_change")
    b = manifest("b", ["a"], tag="syllabus", trigger="on_resource_change")
    install(rec.agent(a), rec.agent(b))

    first = orchestrator.resource_change_event(db, {"schedule"})
    second = orchestrator.resource_change_event(db, {"schedule"})

    assert [r.status for r in first] == ["failed"]
    assert first[0].id == second[0].id
    assert db.query(AgentRun).filter_by(agent_id="a").count() == 1
    assert enqueued == []


# ── the same, through the real routes ────────────────────────────────────────


def chain_through_routes(db, install, rec, enqueued):
    """u (two schedule items) <- d, plus an unrelated x; everything already run."""
    u = manifest("u", tag="schedule", trigger="on_resource_change")
    d = manifest("d", ["u"], tag="syllabus", trigger="on_resource_change")
    x = manifest("x", tag="slides", trigger="on_resource_change")
    install(*[rec.agent(a) for a in (u, d, x)])
    keep = add_item(db, "schedule", name="keep")
    extra = add_item(db, "schedule", name="extra")
    add_item(db, "syllabus")
    add_item(db, "slides")
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "d")
    run_now(db, llm, "x")
    enqueued.clear()
    rec.calls.clear()
    return llm, keep, extra


def run_enqueued_jobs(db, llm, enqueued):
    for _queue, _name, (run_id,) in list(enqueued):
        orchestrator.execute_run(db, llm, run_id)
    enqueued.clear()


def test_retagging_an_item_refreshes_exactly_the_chain_that_depends_on_it(
    db, install, rec, enqueued, client
):
    llm, _keep, extra = chain_through_routes(db, install, rec, enqueued)

    response = client.put(
        f"/api/resource-items/{extra.id}/tags", json={"tags": ["reading"]}
    )
    assert response.status_code == 200
    queued = [db.get(AgentRun, run_id).agent_id for _q, _n, (run_id,) in enqueued]
    assert sorted(queued) == ["d", "u"]  # not x

    run_enqueued_jobs(db, llm, enqueued)

    assert sorted(rec.calls) == ["d", "u"]
    assert [orchestrator.is_stale(db, a) for a in ("u", "d", "x")] == [False] * 3


def test_removing_a_resource_refreshes_exactly_the_chain_that_depends_on_it(
    db, install, rec, enqueued, client
):
    llm, _keep, extra = chain_through_routes(db, install, rec, enqueued)

    assert client.delete(f"/api/resources/{extra.resource_id}").status_code == 204
    queued = [db.get(AgentRun, run_id).agent_id for _q, _n, (run_id,) in enqueued]
    assert sorted(queued) == ["d", "u"]

    run_enqueued_jobs(db, llm, enqueued)

    assert sorted(rec.calls) == ["d", "u"]
    assert [orchestrator.is_stale(db, a) for a in ("u", "d", "x")] == [False] * 3


def test_ingesting_a_resource_refreshes_the_chain_that_depends_on_its_tags(
    db, install, rec, enqueued, tmp_path
):
    from app.core.ingestion.service import ingest_resource
    from app.models import Resource

    u = manifest("u", tag="personal-notes", trigger="on_resource_change")
    d = manifest("d", ["u"], tag="reading", trigger="on_resource_change")
    install(rec.agent(u), rec.agent(d))
    note = tmp_path / "notes.md"
    note.write_text("# Week 1\nRAG basics.")
    resource = Resource(kind="file", locator=str(note), ingest_status="pending")
    db.add(resource)
    db.commit()
    llm = FakeLlm(
        {
            "Classification": {
                "tags": ["personal-notes"],
                "lecture_number": None,
                "date": None,
                "reasoning": "test",
            }
        }
    )

    ingest_resource(db, llm, resource.id)

    queued = [db.get(AgentRun, run_id).agent_id for _q, _n, (run_id,) in enqueued]
    assert sorted(queued) == ["d", "u"]  # d shares no tag with the new note


# ── end to end through the API ───────────────────────────────────────────────


def test_api_flow_a_dependent_run_pulls_its_upstream_and_the_cost_report_counts_it(
    db, install, rec, enqueued, client
):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    install(rec.agent(a), rec.agent(b))
    add_item(db, "schedule")
    add_item(db, "syllabus")
    llm = FakeLlm(JUDGE_OK)

    posted = client.post("/api/agents/b/runs", json={})
    assert posted.status_code == 202 and posted.json()["status"] == "queued"
    run_enqueued_jobs(db, llm, enqueued)

    output = client.get("/api/agents/b/output").json()
    assert [i["payload"]["heading"] for i in output["items"]] == ["b 0"]
    inline = db.query(AgentRun).filter_by(agent_id="a").one()
    assert inline.trigger == "upstream_update" and inline.status == "succeeded"
    costs = client.get("/api/costs/summary").json()
    assert (costs["runs_requested"], costs["runs_from_cache"]) == (2, 0)

    again = client.post("/api/agents/b/runs", json={})
    assert again.json()["from_cache"] is True
    costs = client.get("/api/costs/summary").json()
    assert (costs["runs_requested"], costs["runs_from_cache"]) == (3, 1)
    agents = {x["manifest"]["agent_id"]: x for x in client.get("/api/agents").json()}
    assert agents["a"]["stale"] is False and agents["b"]["stale"] is False


def test_the_worker_session_and_the_api_session_agree_about_a_converted_duplicate(
    db, install, rec, enqueued
):
    from sqlalchemy.orm import sessionmaker

    a = manifest("a", tag="schedule")
    install(rec.agent(a))
    add_item(db, "schedule")
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "a")
    # the API queued a second automatic run for the same, unchanged inputs…
    queued = orchestrator.request_run(db, "a", trigger="resource_change", force=False)
    assert queued.from_cache is True  # cheap case: answered synchronously
    duplicate = AgentRun(agent_id="a", status="queued", trigger="resource_change")
    db.add(duplicate)
    db.commit()

    # …and a separate worker session executes it
    worker_db = sessionmaker(
        bind=db.get_bind(), expire_on_commit=False, autoflush=False
    )()
    try:
        done = orchestrator.execute_run(worker_db, llm, duplicate.id)
        assert done.from_cache is True
    finally:
        worker_db.close()

    db.expire_all()
    assert db.get(AgentRun, duplicate.id).from_cache is True
    assert rec.count("a") == 1


# ── agents the harness has never seen, with the real shipped agents upstream ──

AGENTS_DIR = Path(__file__).resolve().parents[2] / "backend" / "app" / "agents"

STAFF_STYLE_AGENT = """
from app.core.manifest import AgentContext, AgentManifest

MANIFEST = AgentManifest(
    agent_id="tmp_staff_dependent",
    display_name="Staff dependent",
    description="dropped in by the test, depends on both shipped agents",
    required_resource_tags=["schedule"],
    optional_upstream_agents=["deadline_agent", "concept_coverage_agent"],
    output_archetype="text_block",
    trigger="on_demand",
    cacheable=True,
    dashboard_widget=False,
)


def run(ctx: AgentContext):
    deadlines = ctx.upstream.get("deadline_agent", [])
    topics = ctx.upstream.get("concept_coverage_agent", [])
    item = ctx.all_items()[0]
    return [
        {
            "heading": "summary",
            "body": f"{len(deadlines)} deadlines, {len(topics)} topics",
            "source_refs": [
                {"resource_item_id": item.id, "excerpt": item.content[:20]}
            ],
        }
    ]
"""


def test_a_dropped_in_agent_gets_the_verified_output_of_both_real_upstreams(
    db, enqueued
):
    import sys

    from app.core.registry import reset_registry

    module_path = AGENTS_DIR / "tmp_staff_dependent.py"
    module_path.write_text(STAFF_STYLE_AGENT, encoding="utf-8")
    try:
        reset_registry()
        schedule = add_item(
            db,
            "schedule",
            content="Week 12. P4 - Course Copilot due Tuesday, November 17 at 11:59 PM.",
        )
        syllabus = add_item(
            db, "syllabus", content="Topics: retrieval augmented generation"
        )
        llm = FakeLlm(
            {
                "_Deadlines": {
                    "deadlines": [
                        {
                            "date": "2026-11-17",
                            "title": "P4 due",
                            "description": "Course Copilot due",
                            "source_refs": [
                                {
                                    "resource_item_id": schedule.id,
                                    "excerpt": "P4 - Course Copilot due",
                                }
                            ],
                        }
                    ]
                },
                "_Topics": {
                    "topics": [
                        {
                            "name": "RAG",
                            "source_ref": {
                                "resource_item_id": syllabus.id,
                                "excerpt": "retrieval augmented generation",
                            },
                        }
                    ]
                },
                **JUDGE_OK,
            }
        )

        run = run_now(db, llm, "tmp_staff_dependent")

        assert run.status == "succeeded"
        assert [i.payload["body"] for i in run.items] == ["1 deadlines, 1 topics"]
        inline = {
            r.agent_id: r
            for r in db.query(AgentRun).filter(AgentRun.trigger == "upstream_update")
        }
        assert set(inline) == {"deadline_agent", "concept_coverage_agent"}
        assert all(r.status == "succeeded" for r in inline.values())
        # and the whole thing is now cached
        assert orchestrator.request_run(
            db, "tmp_staff_dependent", trigger="on_demand"
        ).from_cache
    finally:
        module_path.unlink()
        sys.modules.pop("app.agents.tmp_staff_dependent", None)
        reset_registry()


def test_a_dependent_is_served_from_cache_while_its_upstream_stays_failed(
    db, install, rec, enqueued
):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    install(rec.agent(a, raises=RuntimeError("down")), rec.agent(b))
    add_item(db, "schedule")
    add_item(db, "syllabus")
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "b")
    calls = len(llm.calls)

    assert (
        orchestrator.is_stale(db, "b") is False
    )  # the settled failure doesn't hold it
    again = orchestrator.request_run(db, "b", trigger="on_demand")

    assert again.from_cache is True and len(llm.calls) == calls
    assert rec.count("a") == 1  # never retried while nothing changed


def test_a_failed_upstream_is_retried_when_its_inputs_change_and_then_recovers(
    db, install, rec, enqueued
):
    a = manifest("a", tag="schedule")
    b = manifest("b", ["a"], tag="syllabus")
    state = {"fail": True}
    _, run_a = rec.agent(a)

    def sometimes_down(ctx):
        if state["fail"]:
            rec.calls.append("a")
            raise RuntimeError("down")
        return run_a(ctx)

    install((a, sometimes_down), rec.agent(b))
    item = add_item(db, "schedule")
    add_item(db, "syllabus")
    llm = FakeLlm(JUDGE_OK)
    run_now(db, llm, "b")
    assert rec.seen["b"] == {}

    state["fail"] = False
    edit(db, item, "the schedule changed, so a is worth another try")
    assert orchestrator.is_stale(db, "b") is True
    run_now(db, llm, "b")

    assert rec.count("a") == 2
    assert rec.seen["b"]["a"][0]["heading"] == "a 0"  # b now gets a's output
