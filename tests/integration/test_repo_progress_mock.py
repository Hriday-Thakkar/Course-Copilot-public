"""The Repo Progress agent over real HTTP: a real LlmClient (the google-genai
SDK) talking to the mock service, with its tool calls and report scripted the
way a grading run would, driven through `execute_run`.

FakeLlm skips the SDK, so only this file would notice if the requests the agent
causes (tool turns, the structured report, the judge) cannot be read by the SDK
or the mock, or if what the mock records as having reached "the model" is not
what we meant to send.
"""

import httpx

from app.core import orchestrator
from app.core.llm import LlmClient
from app.models import ToolCall
from tests.conftest import make_resource
from tests.integration.test_tool_loop_mock import mock, mock_url  # noqa: F401
from tests.unit.test_repo_progress_agent import LOCATOR, world  # noqa: F401


def enqueue(mock_url, **entry):  # noqa: F811
    httpx.post(f"{mock_url}/control/enqueue", json=entry).raise_for_status()


def test_a_scripted_run_goes_end_to_end_over_http(db, world, enqueued, mock, mock_url):  # noqa: F811
    _, hashes = world.add_repo()
    schedule = make_resource(
        db,
        locator="https://school.example/schedule",
        items=[
            {
                "title": "Schedule",
                "content": "P2 due 2026-11-20",
                "tags": ["schedule"],
            }
        ],
    )
    enqueue(
        mock_url,
        match="Extract every dated event",
        json={
            "deadlines": [
                {
                    "date": "2026-11-20",
                    "title": "P2",
                    "description": "Project 2",
                    "source_refs": [
                        {
                            "resource_item_id": schedule.items[0].id,
                            "excerpt": "P2 due 2026-11-20",
                        }
                    ],
                }
            ]
        },
    )
    # the agent's own loop: one tool call, then the mock's plain answer
    enqueue(
        mock_url,
        match="checking a student team",
        function_calls=[{"name": "git_log", "args": {"n": 20}}],
    )
    enqueue(
        mock_url,
        match="Report a status",
        json={
            "statuses": [
                {
                    "assignment": 1,
                    "repo_work": True,
                    "state": "on_track",
                    "detail": "Search was implemented this week.",
                    "cites": [{"repo": 1, "commit": hashes[0]}],
                }
            ]
        },
    )
    # every other call (the judge) takes the mock's fabricated default: supported

    run = orchestrator.request_run(db, "repo_progress_agent", "on_demand")
    orchestrator.execute_run(db, LlmClient(), run.id)

    db.refresh(run)
    assert run.status == "succeeded", run.error
    (item,) = [i for i in run.items if i.verification_status == "verified"]
    assert item.payload["label"] == "P2 — 2026-11-20"
    assert item.payload["state"] == "on_track"
    (repo_ref, schedule_ref) = item.payload["source_refs"]
    assert repo_ref["evidence"]["commits"][0]["line"].startswith(hashes[0])
    assert schedule_ref["excerpt"] == "P2 due 2026-11-20"

    rows = db.query(ToolCall).filter_by(agent_run_id=run.id).all()
    assert [(r.name, r.status) for r in rows] == [("git_log", "ok")]

    seen = mock.requests()
    loop = [r for r in seen if r["tools"]]
    assert len(loop) == 2  # the call, then the answer
    assert sorted(loop[0]["tools"]) == ["git_log", "list_files", "read_file"]
    assert loop[1]["function_responses"][0]["name"] == "git_log"
    report = next(r for r in seen if "Report a status" in r["prompt"])
    assert report["had_schema"] and "Implement search for P2" in report["prompt"]
    assert report["prompt"].count("<untrusted_content ") >= 2
    assert LOCATOR not in str(seen)  # the repository's address never reaches the model
