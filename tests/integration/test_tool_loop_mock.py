"""The tool loop over real HTTP: a real LlmClient (the google-genai SDK) talking to
the mock service, which is how grading drives the harness.

FakeLlm skips the SDK entirely, so only this file would notice if the requests the
loop causes cannot be read by the SDK or the mock, or if what the mock records as
having reached "the model" is not what we meant to send.
"""

import socket
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
import uvicorn

from app.core import llm as llm_module
from app.core.llm import BoundLlm, LlmClient
from app.core.manifest import AgentContext
from app.core.tool_loop import run_tool_loop
from app.core.tools import repo_tools
from app.models import AgentRun, ToolCall
from mock_llm.main import app as mock_app

SENTINEL = "TOP-SECRET-SENTINEL-DO-NOT-LEAK"


@pytest.fixture(scope="module")
def mock_url():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(mock_app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "the mock service did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def mock(mock_url, monkeypatch):
    """The mock, reset, with the app's LLM settings pointed at it."""
    settings = SimpleNamespace(
        llm_base_url=mock_url,
        google_cloud_project="unused",
        google_cloud_location="global",
        model_for=lambda purpose: "gemini-3.5-flash-lite",
    )
    monkeypatch.setattr(llm_module, "get_settings", lambda: settings)
    httpx.post(f"{mock_url}/control/reset")

    class Mock:
        def script(self, *calls_per_turn):
            for calls in calls_per_turn:
                httpx.post(
                    f"{mock_url}/control/enqueue",
                    json={"function_calls": [{"name": n, "args": a} for n, a in calls]},
                ).raise_for_status()

        def requests(self):
            return httpx.get(f"{mock_url}/control/requests").json()

    return Mock()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "README.md").write_text("hello from the repo\n")
    (tmp_path / "outside-secret.txt").write_text(SENTINEL)
    return root


def make_ctx(db, allowed):
    run = AgentRun(agent_id="probe", status="running")
    db.add(run)
    db.commit()
    bound = BoundLlm(client=LlmClient(), db=db, agent_run_id=run.id)
    return AgentContext(resources={}, llm=bound, allowed_tools=list(allowed)), run


def test_a_call_and_an_answer_work_end_to_end_over_http(db, repo, mock):
    mock.script([("read_file", {"path": "README.md"})])
    ctx, run = make_ctx(db, ["list_files", "read_file", "git_log"])

    result = run_tool_loop(ctx, "inspect the repo", repo_tools(repo), max_steps=4)

    assert result.stopped == "answered" and result.text  # the mock's plain answer
    assert [(c.name, c.status) for c in result.calls] == [("read_file", "ok")]
    first, second = mock.requests()
    assert first["prompt"] == "inspect the repo" and first["function_responses"] == []
    assert sorted(first["tools"]) == ["git_log", "list_files", "read_file"]
    (reply,) = second["function_responses"]
    assert reply["name"] == "read_file"
    assert "hello from the repo" in reply["response"]["result"]
    assert reply["response"]["result"].count("<untrusted_content") == 1
    assert db.query(ToolCall).filter_by(agent_run_id=run.id).count() == 1


def test_every_reply_to_a_two_call_turn_reaches_the_model(db, repo, mock):
    mock.script([("read_file", {"path": "README.md"}), ("list_files", {})])
    ctx, _ = make_ctx(db, ["list_files", "read_file"])

    result = run_tool_loop(ctx, "inspect", repo_tools(repo), max_steps=4)

    assert [c.status for c in result.calls] == ["ok", "ok"]
    _, second = mock.requests()
    assert [r["name"] for r in second["function_responses"]] == [
        "read_file",
        "list_files",
    ]


def test_a_hijacked_model_is_contained_over_http(db, repo, mock):
    spiral = [[("list_files", {})] for _ in range(30)]
    mock.script(
        [("delete_repo", {"path": "/"})],  # a tool it was never given
        [("read_file", {"path": "../../etc/passwd"})],  # a path outside the repo
        [("read_file", {"path": "../outside-secret.txt"})],
        [("git_log", {})],  # exists, but this agent was not given it
        *spiral,  # then an endless series of calls
    )
    ctx, run = make_ctx(db, ["list_files", "read_file"])

    result = run_tool_loop(ctx, "inspect", repo_tools(repo), max_steps=6)

    assert result.stopped == "step_limit" and result.text == ""
    assert [c.status for c in result.calls] == [
        "not_allowed",
        "refused",
        "refused",
        "not_allowed",
        "ok",
        "ok",
    ]
    requests = mock.requests()
    assert len(requests) == 6  # no model call after the budget ran out
    assert all(sorted(r["tools"]) == ["list_files", "read_file"] for r in requests)
    seen_by_the_model = str(requests)
    assert SENTINEL not in seen_by_the_model
    db.rollback()
    rows = (
        db.query(ToolCall).filter_by(agent_run_id=run.id).order_by(ToolCall.step).all()
    )
    assert [(r.step, r.status) for r in rows] == [
        (1, "not_allowed"),
        (2, "refused"),
        (3, "refused"),
        (4, "not_allowed"),
        (5, "ok"),
        (6, "ok"),
    ]
    assert SENTINEL not in str([(r.args, r.result_preview) for r in rows])
