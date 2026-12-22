"""The MCP server, called in-process through the SDK's own Client.

Design and reasons: docs/plan-mcp-server.md. Every call goes through a real
`Client` on the real `MCPServer`, so tool errors, annotations and resource
errors are seen as a client sees them.
"""

import asyncio
import json
import time
from datetime import date, datetime, timedelta

import pytest
from mcp import Client
from mcp.shared.exceptions import MCPError
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from app import mcp_server
from app.core import orchestrator
from app.database import Base
from app.models import AgentRun, OutputItem, ToolCall
from app.routers.agents import agent_output
from tests.conftest import FakeLlm, make_resource

TODAY = date(2026, 11, 5)
NOW = datetime(2026, 11, 5, 12, 0, 0)


# ── helpers ─────────────────────────────────────────────────────────────────


@pytest.fixture
def server(db, registry, enqueued, monkeypatch):
    """The real server, reading the test database, with the clock fixed."""
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(mcp_server, "SessionLocal", factory)
    monkeypatch.setattr(mcp_server, "_today", lambda: TODAY)
    monkeypatch.setattr(mcp_server, "_utcnow", lambda: NOW)
    return mcp_server.mcp


def call(server, tool, args=None, *, expect_error=False):
    """Call a tool. Client.call_tool does not raise on a tool error; it returns
    is_error, so this asserts which one was expected before returning."""

    async def go():
        async with Client(server) as client:
            return await client.call_tool(tool, args or {})

    result = asyncio.run(go())
    assert result.is_error is expect_error, result.content
    text = result.content[0].text
    return text if expect_error else json.loads(text)


def read(server, uri):
    async def go():
        async with Client(server) as client:
            return await client.read_resource(uri)

    return json.loads(asyncio.run(go()).contents[0].text)


def add_run(db, agent_id, *, status="succeeded", items=(), **fields):
    """A run row, committed, with output items. Each item is a payload (verified)
    or a (payload, verification_status) pair."""
    fields.setdefault("finished_at", NOW)
    fields.setdefault("created_at", NOW)
    run = AgentRun(agent_id=agent_id, status=status, trigger="on_demand", **fields)
    db.add(run)
    db.flush()
    for position, entry in enumerate(items):
        payload, verdict = entry if isinstance(entry, tuple) else (entry, "verified")
        db.add(
            OutputItem(
                agent_run_id=run.id,
                archetype="timeline_item",
                position=position,
                payload=payload,
                verification_status=verdict,
            )
        )
    db.commit()
    return run


def deadline(day, title, ref_id, **extra):
    return {
        "date": day,
        "title": title,
        "description": f"{title} details",
        "source_refs": [{"resource_item_id": ref_id, "excerpt": f"{title} excerpt"}],
        **extra,
    }


@pytest.fixture
def public(db):
    """A public resource with one item."""
    return make_resource(
        db,
        locator="https://example.edu/schedule",
        items=[
            {"title": "Schedule", "content": "P1 due 2026-11-10", "tags": ["schedule"]}
        ],
    )


def private_repo(
    db, content="PRIVATE-FILE-TEXT", title="notes.md", path="private/notes.md"
):
    resource = make_resource(
        db,
        kind="repo",
        locator="https://gitlab.example.edu/course/lectures.git",
        title="PRIVATE-RESOURCE-TITLE",
        items=[
            {
                "title": title,
                "path": path,
                "content": content,
                "tags": ["personal-notes"],
            }
        ],
    )
    resource.credential_ref = "gitlab-pat"
    db.commit()
    return resource


def dump(db):
    """Every row of every table, all columns."""
    db.rollback()
    out = {}
    for table in Base.metadata.sorted_tables:
        rows = db.execute(table.select().order_by(*table.primary_key.columns)).all()
        out[table.name] = [tuple(r) for r in rows]
    return out


# ── what the server offers ──────────────────────────────────────────────────


def test_exactly_the_three_tools_and_the_resource_are_offered(server):
    async def go():
        async with Client(server) as client:
            tools = (await client.list_tools()).tools
            templates = (await client.list_resource_templates()).resource_templates
            return tools, templates

    tools, templates = asyncio.run(go())
    assert sorted(t.name for t in tools) == [
        "get_agent_output",
        "list_deadlines",
        "request_quiz",
    ]
    assert [t.uri_template for t in templates] == ["copilot://agents/{agent_id}/output"]
    hints = {t.name: t.annotations for t in tools}
    assert hints["list_deadlines"].read_only_hint is True
    assert hints["get_agent_output"].read_only_hint is True
    assert hints["request_quiz"].read_only_hint is False
    assert hints["request_quiz"].destructive_hint is False
    for tool in tools:
        assert (
            tool.description and "private repositories are withheld" in tool.description
        )


def test_the_read_only_hints_are_true_to_what_the_calls_do(db, server, public):
    add_run(db, "deadline_agent", items=[deadline("2026-11-10", "P1", 1)])

    before = dump(db)
    call(server, "list_deadlines")
    call(server, "get_agent_output", {"agent_id": "deadline_agent"})
    read(server, "copilot://agents/deadline_agent/output")
    call(server, "get_agent_output", {"agent_id": "nope"}, expect_error=True)
    assert dump(db) == before  # not one column of one row changed

    call(server, "request_quiz", {"text": "Quiz me on lecture 1"})
    after = dump(db)
    for table, rows in before.items():
        assert all(row in after[table] for row in rows), (
            table
        )  # nothing updated or deleted
    assert len(after["agent_runs"]) == len(before["agent_runs"]) + 1  # one insert


# ── get_agent_output and the resource ───────────────────────────────────────


def test_only_verified_items_are_returned_in_position_order(db, server, public):
    add_run(
        db,
        "deadline_agent",
        items=[
            deadline("2026-11-20", "second", 1),
            (deadline("2026-11-21", "DROPPED-ITEM", 1), "dropped"),
            deadline("2026-11-10", "third", 1),
        ],
    )

    out = call(server, "get_agent_output", {"agent_id": "deadline_agent"})

    assert [i["title"] for i in out["items"]] == ["second", "third"]
    assert "DROPPED-ITEM" not in json.dumps(out)
    assert out["note"] is None and out["agent_id"] == "deadline_agent"


def test_a_cache_hit_resolves_to_the_run_that_holds_the_items(db, server, public):
    source = add_run(db, "deadline_agent", items=[deadline("2026-11-10", "P1", 1)])
    hit = add_run(
        db,
        "deadline_agent",
        from_cache=True,
        reused_run_id=source.id,
        created_at=NOW + timedelta(minutes=1),
    )

    out = call(server, "get_agent_output", {"agent_id": "deadline_agent"})

    assert [i["title"] for i in out["items"]] == ["P1"]
    assert out["run"]["id"] == source.id and out["latest_run"] == {
        "id": hit.id,
        "status": "succeeded",
    }
    assert out["items_from_latest_run"] is True  # the cache hit IS current


@pytest.mark.parametrize("newer", ["queued", "running", "failed"])
def test_a_newer_unfinished_run_is_visible_and_the_items_are_marked_old(
    db, server, public, newer
):
    old = add_run(db, "deadline_agent", items=[deadline("2026-11-10", "OLD", 1)])
    add_run(db, "deadline_agent", status=newer, items=[], finished_at=None)

    out = call(server, "get_agent_output", {"agent_id": "deadline_agent"})

    assert [i["title"] for i in out["items"]] == ["OLD"]
    assert out["run"]["id"] == old.id and out["latest_run"]["status"] == newer
    assert out["items_from_latest_run"] is False


def test_an_unknown_agent_is_a_clear_tool_error_naming_it_and_the_known_ones(server):
    text = call(
        server, "get_agent_output", {"agent_id": "no_such_agent"}, expect_error=True
    )
    assert "no_such_agent" in text
    assert "deadline_agent" in text and "quiz_agent" in text

    long = call(server, "get_agent_output", {"agent_id": "x" * 5000}, expect_error=True)
    assert len(long) < 1000  # an echoed id is bounded


def test_each_empty_case_says_why(db, server, public):
    never = call(server, "get_agent_output", {"agent_id": "deadline_agent"})
    assert never["items"] == [] and never["run"] is None and never["latest_run"] is None
    assert "not run yet" in never["note"]

    add_run(db, "deadline_agent", status="failed", error="SECRET-ERROR-TEXT")
    failed = call(server, "get_agent_output", {"agent_id": "deadline_agent"})
    assert "failed" in failed["note"] and "SECRET-ERROR-TEXT" not in json.dumps(failed)

    add_run(db, "deadline_agent", from_cache=True, reused_run_id=None)
    orphan = call(server, "get_agent_output", {"agent_id": "deadline_agent"})
    assert "no longer stored" in orphan["note"]

    add_run(db, "deadline_agent", items=[(deadline("2026-11-10", "x", 1), "dropped")])
    nothing = call(server, "get_agent_output", {"agent_id": "deadline_agent"})
    assert "no verified items" in nothing["note"]
    assert len({never["note"], failed["note"], orphan["note"], nothing["note"]}) == 4


def test_the_resource_unknown_agent_raises_an_mcp_error(server):
    async def go():
        async with Client(server) as client:
            with pytest.raises(MCPError) as caught:
                await client.read_resource("copilot://agents/no_such_agent/output")
            return str(caught.value)

    assert "no_such_agent" in asyncio.run(go())


def test_the_resource_is_the_same_output_the_api_serves(db, server, public):
    add_run(
        db,
        "deadline_agent",
        items=[deadline("2026-11-10", "P1", 1), deadline("2026-12-01", "Final", 1)],
    )

    resource = read(server, "copilot://agents/deadline_agent/output")
    via_tool = call(server, "get_agent_output", {"agent_id": "deadline_agent"})
    api = agent_output("deadline_agent", db)["items"]  # the UI's own oracle

    assert len(api) == 2  # two empty lists could not fail this test
    assert [i["payload"] for i in api] == resource["items"]
    assert resource == via_tool


def test_staleness_is_reported_both_ways(db, server):
    course = make_resource(
        db,
        locator="https://example.edu/schedule",
        items=[
            {
                "title": "Schedule",
                "content": "P1 is due 2026-11-10.",
                "tags": ["schedule"],
            }
        ],
    )
    ref = course.items[0].id
    llm = FakeLlm(
        {
            "_Deadlines": {
                "deadlines": [
                    {
                        "date": "2026-11-10",
                        "title": "P1 due",
                        "description": "Project 1",
                        "source_refs": [
                            {"resource_item_id": ref, "excerpt": "P1 is due 2026-11-10"}
                        ],
                    }
                ]
            },
            "_JudgeResponse": {"supported": True, "reason": "ok"},
        }
    )
    run = orchestrator.request_run(db, "deadline_agent", trigger="on_demand")
    orchestrator.execute_run(db, llm, run.id)

    fresh = call(server, "get_agent_output", {"agent_id": "deadline_agent"})
    assert fresh["stale"] is False and len(fresh["items"]) == 1

    course.items[0].content_text = "P1 is now due 2026-11-12."
    course.items[0].content_hash = "changed"
    db.commit()
    stale = call(server, "get_agent_output", {"agent_id": "deadline_agent"})
    assert stale["stale"] is True
    assert call(server, "list_deadlines")["stale"] is True


# ── the disclosure of a shortfall ───────────────────────────────────────────


def _quiz_course(db):
    return make_resource(
        db,
        locator="https://example.edu/course",
        items=[
            {
                "title": "Slides 1",
                "content": "Tokenizers split text into subword units. Embeddings are vectors.",
                "tags": ["slides"],
                "meta": {"lecture_number": 1},
            }
        ],
    )


def _quiz_llm(course, questions=2, count=3):
    ref = course.items[0].id
    pool = [
        ("Tokenizers split text into subword units", "Q one?"),
        ("Embeddings are vectors", "Q two?"),
    ][:questions]
    return FakeLlm(
        {
            "_ParsedRequest": {
                "count": count,
                "format": "multiple choice",
                "scope": {
                    "kind": "lectures",
                    "name": None,
                    "lecture_from": 1,
                    "lecture_to": 1,
                    "date_from": None,
                    "date_to": None,
                },
            },
            "_Questions": {
                "questions": [
                    {
                        "question": question,
                        "choices": ["right", "wrong one", "wrong two", "wrong three"],
                        "correct_index": 0,
                        "source_refs": [{"resource_item_id": ref, "excerpt": excerpt}],
                    }
                    for excerpt, question in pool
                ]
            },
            "_JudgeResponse": {"supported": True, "reason": "ok"},
        }
    )


def _make_quiz(db, course, llm, text="Quiz me on lecture 1 with 3 questions"):
    run = orchestrator.request_run(db, "quiz_agent", "on_demand", {"text": text})
    return orchestrator.execute_run(db, llm, run.id)


def test_a_shortfall_is_disclosed_and_the_internals_are_not(db, server):
    course = _quiz_course(db)
    run = _make_quiz(db, course, _quiz_llm(course, questions=2, count=3))
    assert run.status == "succeeded", run.error
    stored = run.verification_summary
    assert stored["items_total"] == 2 and stored["items_dropped"] == 0  # looks complete
    assert "2 of 3 requested" in stored["notes"][-1]

    out = call(server, "get_agent_output", {"agent_id": "quiz_agent"})

    assert len(out["items"]) == 2
    assert out["verification"]["items_total"] == 2
    assert any("2 of 3 requested" in d for d in out["verification"]["disclosures"])
    assert "agent_details" not in json.dumps(out)
    assert "Quiz me on lecture 1" not in json.dumps(out)  # the request stays out


def test_the_agents_notes_follow_the_verifiers_in_a_real_run(db, server):
    """The server reads the agent's notes as notes[items_dropped:], which holds
    only while the orchestrator writes the verifier's dropped-item notes first.
    A hand-built summary cannot notice that layout changing; a real run with a
    drop can. The judge approves both candidates when the quiz agent checks
    them, then rejects the second when the harness verifies the final set
    (twice: a rejection is retried once)."""
    reason = "VERIFIER-REASON-SENTINEL"
    approve = {"supported": True, "reason": "ok"}
    reject = {"supported": False, "reason": reason}
    course = _quiz_course(db)
    llm = _quiz_llm(course, questions=2, count=3)
    llm.responses["_JudgeResponse"] = [approve, approve, approve, reject, reject]

    run = _make_quiz(db, course, llm)

    assert run.status == "succeeded", run.error
    stored = run.verification_summary
    assert (stored["items_total"], stored["items_dropped"]) == (2, 1)
    assert reason in stored["notes"][0]  # the premise: the verifier's note is first
    assert "2 of 3 requested" in stored["notes"][1]  # and the agent's follows

    out = call(server, "get_agent_output", {"agent_id": "quiz_agent"})

    assert len(out["items"]) == 1
    assert out["verification"]["items_dropped"] == 1
    disclosures = out["verification"]["disclosures"]
    assert len(disclosures) == 1 and "2 of 3 requested" in disclosures[0]
    assert reason not in json.dumps(out)


def test_disclosures_skip_the_verifiers_notes_and_are_clipped(db, server, public):
    notes = ["VERIFIER-NOTE-QUOTING-ITEM-TEXT"] + [
        f"agent note {i} " + "z" * 500 for i in range(12)
    ]
    add_run(
        db,
        "deadline_agent",
        items=[deadline("2026-11-10", "P1", 1)],
        verification_summary={
            "items_total": 1,
            "items_dropped": 1,
            "notes": notes,
            "agent_details": {"request": "AGENT-DETAILS-SENTINEL"},
        },
    )

    out = call(server, "get_agent_output", {"agent_id": "deadline_agent"})

    disclosures = out["verification"]["disclosures"]
    assert len(disclosures) == mcp_server.MAX_DISCLOSURES
    assert all(len(d) <= mcp_server.MAX_DISCLOSURE_CHARS for d in disclosures)
    assert disclosures[0].startswith("agent note 0")
    shown = json.dumps(out)
    assert "VERIFIER-NOTE-QUOTING-ITEM-TEXT" not in shown
    assert "AGENT-DETAILS-SENTINEL" not in shown


# ── list_deadlines ──────────────────────────────────────────────────────────


def test_list_deadlines_keeps_today_and_later_in_date_order(db, server, public):
    add_run(
        db,
        "deadline_agent",
        items=[
            deadline("2026-12-01", "Final", 1),
            deadline("2026-11-04", "yesterday", 1),
            deadline("2026-11-05", "today", 1),
            deadline("2026-11-05T09:00:00", "today with a time", 1),
            deadline("2026-11-10", "P1", 1),
            deadline("someday", "UNDATED", 1),
            deadline("", "BLANK", 1),
        ],
    )

    out = call(server, "list_deadlines")

    assert out["as_of"] == "2026-11-05"
    assert [d["title"] for d in out["deadlines"]] == [
        "today",
        "today with a time",
        "P1",
        "Final",
    ]
    assert [d["date"] for d in out["deadlines"]] == [
        "2026-11-05",
        "2026-11-05",
        "2026-11-10",
        "2026-12-01",
    ]
    assert out["skipped_unparseable"] == 2 and "2 item(s)" in out["note"]
    first = out["deadlines"][0]
    assert set(first) == {"date", "title", "description", "source_refs"}
    assert first["source_refs"][0]["excerpt"] == "today excerpt"  # cited, public


def test_list_deadlines_says_when_there_is_nothing_upcoming(db, server, public):
    empty = call(server, "list_deadlines")
    assert empty["deadlines"] == [] and "not run yet" in empty["note"]

    add_run(db, "deadline_agent", items=[deadline("2026-10-01", "old", 1)])
    past = call(server, "list_deadlines")
    assert past["deadlines"] == [] and "past" in past["note"]


# ── request_quiz ────────────────────────────────────────────────────────────


def test_request_quiz_queues_one_run_with_the_stripped_text(db, server, enqueued):
    out = call(server, "request_quiz", {"text": "  Quiz me on lecture 1  "})

    run = db.get(AgentRun, out["run_id"])
    assert (run.agent_id, run.trigger, run.status) == (
        "quiz_agent",
        "on_demand",
        "queued",
    )
    assert run.request_payload == {"text": "Quiz me on lecture 1"}
    assert out == {
        "run_id": run.id,
        "status": "queued",
        "from_cache": False,
        "output_run_id": run.id,
        "already_running": False,
    }
    assert [c[1] for c in enqueued] == ["run_agent_job"]


@pytest.mark.parametrize(
    "text, message",
    [("", "empty"), ("   \n ", "empty"), ("x" * 1001, "too long")],
)
def test_unusable_quiz_text_is_a_tool_error_and_nothing_is_created(
    db, server, enqueued, text, message
):
    error = call(server, "request_quiz", {"text": text}, expect_error=True)

    assert message in error
    assert db.query(AgentRun).count() == 0 and enqueued == []


def test_a_repeated_request_is_answered_from_cache_and_can_be_followed(db, server):
    course = _quiz_course(db)
    first = call(
        server, "request_quiz", {"text": "Quiz me on lecture 1 with 3 questions"}
    )
    orchestrator.execute_run(db, _quiz_llm(course, questions=2), first["run_id"])
    db.expire_all()

    again = call(
        server, "request_quiz", {"text": "Quiz me on lecture 1 with 3 questions"}
    )

    assert again["from_cache"] is True and again["already_running"] is False
    assert again["run_id"] != first["run_id"]
    assert again["output_run_id"] == first["run_id"]
    out = call(server, "get_agent_output", {"agent_id": "quiz_agent"})
    assert out["run"]["id"] == again["output_run_id"]  # where the items are
    assert out["latest_run"] == {
        "id": again["run_id"],
        "status": "succeeded",
    }  # the done rule
    assert out["items_from_latest_run"] is True and len(out["items"]) == 2


def test_the_done_rule_distinguishes_running_succeeded_and_failed(db, server):
    course = _quiz_course(db)
    done = call(server, "request_quiz", {"text": "Quiz me on lecture 1"})
    orchestrator.execute_run(
        db, _quiz_llm(course, questions=2, count=2), done["run_id"]
    )

    nxt = call(server, "request_quiz", {"text": "Quiz me on lecture 1 again"})
    out = call(server, "get_agent_output", {"agent_id": "quiz_agent"})
    assert out["latest_run"] == {"id": nxt["run_id"], "status": "queued"}
    assert out["items_from_latest_run"] is False  # these are the previous quiz's items

    broken = orchestrator.execute_run(db, FakeLlm({}), nxt["run_id"])
    assert broken.status == "failed"
    out = call(server, "get_agent_output", {"agent_id": "quiz_agent"})
    assert out["latest_run"] == {"id": nxt["run_id"], "status": "failed"}
    assert out["items_from_latest_run"] is False and len(out["items"]) == 2


# the in-flight guard


def test_the_same_request_while_one_is_in_flight_returns_that_run(db, server, enqueued):
    first = call(server, "request_quiz", {"text": "Quiz me on lecture 1"})
    again = call(server, "request_quiz", {"text": "  Quiz me on lecture 1 "})

    assert again["already_running"] is True and again["run_id"] == first["run_id"]
    assert db.query(AgentRun).count() == 1 and len(enqueued) == 1


def test_a_different_request_while_one_is_in_flight_is_refused(db, server, enqueued):
    first = call(server, "request_quiz", {"text": "Quiz me on lecture 1"})

    error = call(
        server, "request_quiz", {"text": "Quiz me on lecture 2"}, expect_error=True
    )

    assert f"run {first['run_id']}" in error and "already being built" in error
    assert db.query(AgentRun).count() == 1 and len(enqueued) == 1


@pytest.mark.parametrize("status", ["queued", "running", "verifying"])
def test_every_in_flight_status_blocks(db, server, status):
    add_run(
        db,
        "quiz_agent",
        status=status,
        finished_at=None,
        request_payload={"text": "other"},
        created_at=NOW - timedelta(minutes=29),
    )
    call(server, "request_quiz", {"text": "Quiz me on lecture 1"}, expect_error=True)


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_finished_runs_do_not_block(db, server, status):
    add_run(db, "quiz_agent", status=status, request_payload={"text": "other"})
    out = call(server, "request_quiz", {"text": "Quiz me on lecture 1"})
    assert out["already_running"] is False


def test_an_orphaned_queued_run_stops_blocking_after_thirty_minutes(db, server):
    add_run(
        db,
        "quiz_agent",
        status="queued",
        finished_at=None,
        request_payload={"text": "other"},
        created_at=NOW - timedelta(minutes=31),
    )
    assert (
        call(server, "request_quiz", {"text": "Quiz me on lecture 1"})["status"]
        == "queued"
    )


@pytest.mark.parametrize(
    "stored",
    [None, {}, {"text": 5}, {"text": ["Quiz me on lecture 1"]}, "Quiz me on lecture 1"],
)
def test_a_stored_request_that_is_not_text_is_never_the_same_request(
    db, server, stored
):
    # blocks (it is in flight) but is not returned as "the same quiz"
    add_run(
        db,
        "quiz_agent",
        status="queued",
        finished_at=None,
        request_payload=stored,
        created_at=NOW,
    )
    error = call(
        server, "request_quiz", {"text": "Quiz me on lecture 1"}, expect_error=True
    )
    assert "already being built" in error


def test_a_stored_request_with_stray_whitespace_is_the_same_request(db, server):
    stored = add_run(
        db,
        "quiz_agent",
        status="queued",
        finished_at=None,
        request_payload={"text": "Quiz me on lecture 1 "},
        created_at=NOW,
    )
    out = call(server, "request_quiz", {"text": "Quiz me on lecture 1"})
    assert out["already_running"] is True and out["run_id"] == stored.id


def test_two_simultaneous_requests_start_exactly_one_run(
    tmp_path, monkeypatch, registry
):
    """A file database (the shared in-memory connection is not safe across
    threads) and a deliberately slow request_run, so without the lock both
    calls would pass the check before either inserted."""
    from sqlalchemy import create_engine

    engine = create_engine(
        f"sqlite:///{tmp_path / 'race.db'}", connect_args={"timeout": 30}
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(mcp_server, "SessionLocal", factory)
    queued = []
    import app.core.queue as queue_module

    monkeypatch.setattr(queue_module, "enqueue", lambda *a, **k: queued.append(a))
    real = mcp_server.request_run

    def slow_request_run(*args, **kwargs):
        time.sleep(0.3)
        return real(*args, **kwargs)

    monkeypatch.setattr(mcp_server, "request_run", slow_request_run)

    async def go():
        async with Client(mcp_server.mcp) as client:
            return await asyncio.gather(
                client.call_tool("request_quiz", {"text": "Quiz me on lecture 1"}),
                client.call_tool("request_quiz", {"text": "Quiz me on lecture 1"}),
            )

    first, second = asyncio.run(go())

    assert not first.is_error and not second.is_error
    bodies = [json.loads(r.content[0].text) for r in (first, second)]
    assert bodies[0]["run_id"] == bodies[1]["run_id"]
    assert sorted(b["already_running"] for b in bodies) == [False, True]
    with factory() as check:
        assert check.query(AgentRun).count() == 1
    assert len(queued) == 1


def test_the_session_is_opened_after_the_lock(server, monkeypatch):
    """On MySQL an earlier query would freeze the snapshot the guard reads."""
    seen = []
    real = mcp_server.SessionLocal

    def spy():
        seen.append(mcp_server._QUIZ_LOCK.locked())
        return real()

    monkeypatch.setattr(mcp_server, "SessionLocal", spy)
    call(server, "request_quiz", {"text": "Quiz me on lecture 1"})
    assert seen == [True]


# ── least privilege ─────────────────────────────────────────────────────────

SENTINELS = {
    "request": "SENTINEL-REQUEST-PAYLOAD",
    "error": "SENTINEL-RUN-ERROR",
    "summary_note": "SENTINEL-VERIFIER-NOTE-IN-SUMMARY",
    "details": "SENTINEL-AGENT-DETAILS",
    "verifier_note": "SENTINEL-OUTPUT-ITEM-VERIFIER-NOTE",
    "dropped": "SENTINEL-DROPPED-ITEM",
    "tool_call": "SENTINEL-TOOL-CALL-ARGS",
    "locator": "SENTINEL-RESOURCE-LOCATOR",
    "ingest_error": "SENTINEL-INGEST-ERROR",
    "resource_title": "SENTINEL-RESOURCE-TITLE",
    "path": "SENTINEL-PRIVATE-ITEM-PATH",
    "item_title": "SENTINEL-PRIVATE-ITEM-TITLE",
    "content": "SENTINEL-PRIVATE-CONTENT",
    "excerpt": "SENTINEL-PRIVATE-EXCERPT",
    "evidence": "SENTINEL-PRIVATE-EVIDENCE",
}


def _plant(db):
    """Sentinels on every row the server could read, wired so the tested calls
    reach them: the served run, the latest (queued) run, and a private item the
    served items cite."""
    s = SENTINELS
    repo = private_repo(db, content=s["content"], title=s["item_title"], path=s["path"])
    repo.title, repo.locator, repo.ingest_error = (
        s["resource_title"],
        "https://" + s["locator"],
        s["ingest_error"],
    )
    db.commit()
    private_id = repo.items[0].id
    served = add_run(
        db,
        "deadline_agent",
        error=s["error"],
        request_payload={"text": s["request"]},
        verification_summary={
            "items_total": 1,
            "items_dropped": 1,
            "notes": [s["summary_note"], "fine"],
            "agent_details": {"request": s["details"]},
        },
        items=[
            {
                "date": "2026-11-10",
                "title": "P1",
                "description": "d",
                "source_refs": [
                    {
                        "resource_item_id": private_id,
                        "excerpt": s["excerpt"],
                        "evidence": {"recent_commits": [s["evidence"]]},
                    }
                ],
            },
            (
                {"date": "2026-11-11", "title": s["dropped"], "source_refs": []},
                "dropped",
            ),
        ],
    )
    served.items[0].verifier_note = s["verifier_note"]
    db.add(
        ToolCall(
            agent_run_id=served.id,
            step=1,
            name="read_file",
            args={"path": s["tool_call"]},
            status="ok",
            result_preview=s["tool_call"],
        )
    )
    latest = add_run(
        db,
        "deadline_agent",
        status="failed",
        finished_at=None,
        error=s["error"] + "-LATEST",
        request_payload={"text": s["request"] + "-LATEST"},
        created_at=NOW + timedelta(minutes=5),
    )
    db.commit()
    return served, latest


def test_no_planted_secret_reaches_any_tool_or_the_resource(db, server):
    served, latest = _plant(db)

    outputs = {
        "agent": call(server, "get_agent_output", {"agent_id": "deadline_agent"}),
        "deadlines": call(server, "list_deadlines"),
        "resource": read(server, "copilot://agents/deadline_agent/output"),
        "unknown": call(
            server,
            "get_agent_output",
            {"agent_id": "SENTINEL-AGENT-ID"},
            expect_error=True,
        ),
        "bad_quiz": call(server, "request_quiz", {"text": " "}, expect_error=True),
    }

    # the sentinels are reachable: the planted rows are the ones served
    assert outputs["agent"]["run"]["id"] == served.id
    assert outputs["agent"]["latest_run"] == {"id": latest.id, "status": "failed"}
    assert outputs["agent"]["items"][0]["title"] == "P1"

    shown = json.dumps(outputs)
    for name, value in SENTINELS.items():
        assert value not in shown, name
    assert "LATEST" not in shown


def test_responses_have_exactly_the_documented_fields(db, server):
    _plant(db)
    out = call(server, "get_agent_output", {"agent_id": "deadline_agent"})

    assert set(out) == {
        "agent_id",
        "run",
        "latest_run",
        "items_from_latest_run",
        "stale",
        "verification",
        "items",
        "redacted_source_refs",
        "note",
    }
    assert set(out["run"]) == {"id", "finished_at"}
    assert set(out["latest_run"]) == {"id", "status"}
    assert set(out["verification"]) == {"items_total", "items_dropped", "disclosures"}
    deadlines = call(server, "list_deadlines")
    assert set(deadlines) == {
        "as_of",
        "stale",
        "run",
        "latest_run",
        "items_from_latest_run",
        "deadlines",
        "skipped_unparseable",
        "redacted_source_refs",
        "note",
    }


def test_no_read_path_touches_credentials_tool_calls_or_llm_calls(db, server):
    _plant(db)
    statements = []

    def record(conn, cursor, statement, *rest):
        statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        call(server, "get_agent_output", {"agent_id": "deadline_agent"})
        call(server, "list_deadlines")
        read(server, "copilot://agents/deadline_agent/output")
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert statements  # the tripwire did observe the calls
    touched = " ".join(statements).lower()
    for table in ("credentials", "tool_calls", "llm_calls"):
        assert table not in touched, table


def test_a_stored_token_never_appears_in_any_response(
    db, server, public, tmp_path, monkeypatch
):
    from app.config import get_settings
    from app.core.secret_store import SecretStore

    monkeypatch.setenv("SECRET_KEY", "A" * 43 + "=")
    get_settings.cache_clear()
    try:
        SecretStore(db).save("gitlab-pat", "glpat-SENTINEL-TOKEN-VALUE")
        add_run(db, "deadline_agent", items=[deadline("2026-11-10", "P1", 1)])
        shown = json.dumps(
            [
                call(server, "get_agent_output", {"agent_id": "deadline_agent"}),
                call(server, "list_deadlines"),
                read(server, "copilot://agents/deadline_agent/output"),
            ]
        )
    finally:
        get_settings.cache_clear()
    assert "glpat-SENTINEL-TOKEN-VALUE" not in shown and "SENTINEL-TOKEN" not in shown


# ── redaction ───────────────────────────────────────────────────────────────


def _redaction_run(db):
    repo = private_repo(db, content=SENTINELS["content"])
    open_ = make_resource(
        db,
        locator="https://example.edu/public",
        items=[{"title": "Public", "content": "public text", "tags": ["schedule"]}],
    )
    private_id, public_id = repo.items[0].id, open_.items[0].id
    add_run(
        db,
        "deadline_agent",
        items=[
            {
                "date": "2026-11-10",
                "title": "private only",
                "description": "d",
                "source_refs": [
                    {
                        "resource_item_id": private_id,
                        "excerpt": SENTINELS["excerpt"],
                        "evidence": {"recent_commits": [SENTINELS["evidence"]]},
                    }
                ],
            },
            {
                "date": "2026-11-11",
                "title": "mixed",
                "description": "d",
                "source_refs": [
                    {"resource_item_id": private_id, "excerpt": SENTINELS["excerpt"]},
                    {"resource_item_id": public_id, "excerpt": "public excerpt"},
                ],
            },
            {
                "date": "2026-11-12",
                "title": "public evidence only",
                "description": "d",
                "source_refs": [
                    {"resource_item_id": public_id, "evidence": {"commit": "abc123"}}
                ],
            },
            {
                "date": "2026-11-13",
                "title": "deleted item",
                "description": "d",
                "source_refs": [
                    {"resource_item_id": 9999, "excerpt": "DANGLING-EXCERPT"}
                ],
            },
        ],
    )
    return private_id, public_id


def _all_views(server):
    return [
        call(server, "get_agent_output", {"agent_id": "deadline_agent"}),
        call(server, "list_deadlines"),
        read(server, "copilot://agents/deadline_agent/output"),
    ]


def test_private_repo_citations_are_withheld_on_every_path(db, server):
    private_id, public_id = _redaction_run(db)

    for view in _all_views(server):
        shown = json.dumps(view)
        for name in ("content", "excerpt", "evidence"):
            assert SENTINELS[name] not in shown, name
        assert "DANGLING-EXCERPT" not in shown  # fail closed
        assert (
            view["redacted_source_refs"] == 3
        )  # private-only, mixed's private, deleted
        refs = {
            (d["title"], i): ref
            for d in view.get("items", view.get("deadlines", []))
            for i, ref in enumerate(d["source_refs"])
        }
        private_only = refs[("private only", 0)]
        assert private_only == {
            "resource_item_id": private_id,
            "redacted": "private repository",
        }


def test_public_citations_keep_their_excerpt_and_evidence(db, server):
    private_id, public_id = _redaction_run(db)

    items = {
        i["title"]: i
        for i in call(server, "get_agent_output", {"agent_id": "deadline_agent"})[
            "items"
        ]
    }

    mixed = items["mixed"]["source_refs"]
    assert mixed[0].get("redacted") and "excerpt" not in mixed[0]
    assert mixed[1] == {"resource_item_id": public_id, "excerpt": "public excerpt"}
    assert items["public evidence only"]["source_refs"] == [
        {"resource_item_id": public_id, "evidence": {"commit": "abc123"}}
    ]
    assert items["deleted item"]["source_refs"] == [
        {"resource_item_id": 9999, "redacted": "private repository"}
    ]


def test_other_payload_fields_are_returned_as_stored(db, server, public):
    """Option A (docs/plan-mcp-server.md section 3.5): only citations are
    redacted. This pins that choice, so changing it is a decision and not an
    accident."""
    repo = private_repo(db)
    add_run(
        db,
        "deadline_agent",
        items=[
            {
                "date": "2026-11-10",
                "title": "derived from a private file",
                "description": "paraphrase of private text",
                "extra_key": "an agent may add keys",
                "source_refs": [{"resource_item_id": repo.items[0].id, "excerpt": "x"}],
            }
        ],
    )

    item = call(server, "get_agent_output", {"agent_id": "deadline_agent"})["items"][0]

    assert item["description"] == "paraphrase of private text"
    assert item["extra_key"] == "an agent may add keys"
    assert item["source_refs"][0].get("redacted") == "private repository"


def _progress_item(ref_id, *, ref_extra, other_refs=()):
    return {
        "label": "P2 — 2026-11-20",
        "state": "on_track",
        "detail": "DETAIL-RESTATING-A-COMMIT-SUBJECT",
        "source_refs": [{"resource_item_id": ref_id, **ref_extra}, *other_refs],
    }


def test_a_claim_from_a_private_repos_evidence_loses_its_detail_too(db, server, public):
    """The Repo Progress agent's `detail` restates cited commit subjects and file
    text, so with a private repository behind it the detail is withheld along
    with the evidence. Label and state stay; a public citation beside it stays."""
    repo = private_repo(db)
    add_run(
        db,
        "repo_progress_agent",
        items=[
            _progress_item(
                repo.items[0].id,
                ref_extra={"evidence": {"commits": ["EVIDENCE-SUBJECT"]}},
                other_refs=[
                    {"resource_item_id": public.items[0].id, "excerpt": "P1 due"}
                ],
            )
        ],
    )

    for view in (
        call(server, "get_agent_output", {"agent_id": "repo_progress_agent"}),
        read(server, "copilot://agents/repo_progress_agent/output"),
    ):
        (item,) = view["items"]
        assert item["detail"] == "private repository"
        assert (item["label"], item["state"]) == ("P2 — 2026-11-20", "on_track")
        assert item["source_refs"][0] == {
            "resource_item_id": repo.items[0].id,
            "redacted": "private repository",
        }
        assert item["source_refs"][1]["excerpt"] == "P1 due"
        shown = json.dumps(view)
        for secret in (
            "DETAIL-RESTATING",
            "EVIDENCE-SUBJECT",
            "PRIVATE-RESOURCE-TITLE",
        ):
            assert secret not in shown


def test_a_public_repos_detail_is_returned(db, server):
    repo = make_resource(
        db,
        kind="repo",
        locator="https://gitlab.example.edu/team/open.git",
        items=[{"path": "a.py", "tags": ["project-code"]}],
    )
    add_run(
        db,
        "repo_progress_agent",
        items=[_progress_item(repo.items[0].id, ref_extra={"evidence": {"x": 1}})],
    )

    (item,) = call(server, "get_agent_output", {"agent_id": "repo_progress_agent"})[
        "items"
    ]

    assert item["detail"] == "DETAIL-RESTATING-A-COMMIT-SUBJECT"
    assert item["source_refs"][0]["evidence"] == {"x": 1}


def test_a_private_citation_with_only_an_excerpt_keeps_the_detail(db, server):
    """Option A stands for excerpt-cited content: only structured evidence, the
    shape of a repository-derived claim, withholds the detail."""
    repo = private_repo(db)
    add_run(
        db,
        "repo_progress_agent",
        items=[_progress_item(repo.items[0].id, ref_extra={"excerpt": "x"})],
    )

    (item,) = call(server, "get_agent_output", {"agent_id": "repo_progress_agent"})[
        "items"
    ]

    assert item["detail"] == "DETAIL-RESTATING-A-COMMIT-SUBJECT"
    assert item["source_refs"][0]["redacted"] == "private repository"


def test_a_deleted_item_with_evidence_fails_closed_for_the_detail(db, server):
    add_run(
        db,
        "repo_progress_agent",
        items=[_progress_item(9999, ref_extra={"evidence": {"x": 1}})],
    )

    (item,) = call(server, "get_agent_output", {"agent_id": "repo_progress_agent"})[
        "items"
    ]

    assert item["detail"] == "private repository"


def test_a_citation_that_is_not_an_object_or_has_a_bad_id_is_handled(
    db, server, public
):
    add_run(
        db,
        "deadline_agent",
        items=[
            {
                "date": "2026-11-10",
                "title": "odd refs",
                "description": "d",
                "source_refs": [
                    "not an object",
                    {"resource_item_id": "7", "excerpt": "STRING-ID-EXCERPT"},
                    {"resource_item_id": True, "excerpt": "BOOL-ID-EXCERPT"},
                    {"excerpt": "NO-ID-EXCERPT"},
                ],
            }
        ],
    )

    shown = json.dumps(call(server, "get_agent_output", {"agent_id": "deadline_agent"}))

    for leaked in ("STRING-ID-EXCERPT", "BOOL-ID-EXCERPT", "NO-ID-EXCERPT"):
        assert leaked not in shown
