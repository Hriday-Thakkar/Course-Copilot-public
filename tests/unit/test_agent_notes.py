"""ctx.notes / ctx.details: an agent's own disclosures reach the run summary."""

from datetime import date
from types import SimpleNamespace

import pytest

from app.core import orchestrator
from app.core.manifest import AgentManifest
from app.core.registry import AgentRegistry, RegisteredAgent
from tests.conftest import FakeLlm, make_resource

M = AgentManifest(
    agent_id="noter",
    display_name="noter",
    description="test agent",
    required_resource_tags=["schedule"],
    output_archetype="text_block",
    trigger="on_demand",
    cacheable=True,
    dashboard_widget=False,
)


@pytest.fixture
def install(monkeypatch):
    def _install(run_fn):
        reg = AgentRegistry.__new__(AgentRegistry)  # skip scanning app/agents/
        reg.package = "tests"
        reg._agents = {"noter": RegisteredAgent(M, SimpleNamespace(run=run_fn))}
        monkeypatch.setattr("app.core.registry._registry", reg)

    return _install


@pytest.fixture
def item(db):
    return make_resource(
        db,
        locator="https://example.edu/s",
        items=[{"title": "S", "content": "Exam on Friday.", "tags": ["schedule"]}],
    ).items[0]


def _block(item):
    return {
        "heading": "h",
        "body": "b",
        "source_refs": [{"resource_item_id": item.id, "excerpt": "Exam on Friday."}],
    }


def _run(db, enqueued):
    queued = orchestrator.request_run(db, "noter", trigger="on_demand")
    return orchestrator.execute_run(
        db, FakeLlm({"_JudgeResponse": {"supported": True, "reason": "ok"}}), queued.id
    )


def test_notes_and_details_are_stored_beside_the_verifiers_own_summary(
    db, install, item, enqueued
):
    def run(ctx):
        ctx.notes.append("asked for 3, found 1")
        ctx.details["requested"] = 3
        ctx.details["when"] = date(
            2026, 10, 1
        )  # not JSON-native: must not fail the run
        return [_block(item)]

    install(run)
    result = _run(db, enqueued)

    assert result.status == "succeeded", result.error
    assert result.verification_summary == {
        "items_total": 1,
        "items_dropped": 0,
        "notes": ["asked for 3, found 1"],
        "agent_details": {"requested": 3, "when": "2026-10-01"},
    }


def test_an_agent_that_ignores_them_gets_the_summary_it_always_got(
    db, install, item, enqueued
):
    install(lambda ctx: [_block(item)])
    result = _run(db, enqueued)
    assert result.verification_summary == {
        "items_total": 1,
        "items_dropped": 0,
        "notes": [],
    }


def test_a_cache_hit_carries_the_disclosure_with_it(db, install, item, enqueued):
    def run(ctx):
        ctx.notes.append("1 of 3 verified")
        return [_block(item)]

    install(run)
    first = _run(db, enqueued)
    again = orchestrator.request_run(db, "noter", trigger="on_demand")
    assert again.from_cache is True and again.reused_run_id == first.id
    assert again.verification_summary["notes"] == ["1 of 3 verified"]
