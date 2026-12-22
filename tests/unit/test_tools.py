"""Tool calling: the LLM plumbing, tool declarations and trace endpoint ship working.

Containment (resolve_inside, wrap_untrusted, run_tool_loop) is student work and
is exercised by the team's own tests and by grading."""

import pytest

from app.core.llm import FunctionCall, ToolTurn
from app.core.manifest import AgentManifest
from app.core.tools import KNOWN_TOOLS, repo_tools
from app.models import AgentRun, LlmCall, ToolCall
from tests.conftest import FakeLlm


def test_repo_tools_declare_only_what_the_model_needs(tmp_path):
    tools = repo_tools(tmp_path)
    assert {t.name for t in tools} == KNOWN_TOOLS
    for tool in tools:
        assert set(tool.declaration()) == {"name", "description", "parameters"}
        assert tool.parameters["type"] == "object"
        assert not tool.changes_state


def test_manifest_tools_must_be_known():
    base = dict(
        agent_id="a",
        display_name="A",
        description="d",
        required_resource_tags=["project-code"],
        output_archetype="status_item",
        trigger="on_demand",
        cacheable=False,
        dashboard_widget=False,
    )
    assert AgentManifest(**base).tools == []
    assert AgentManifest(**base, tools=["read_file"]).tools == ["read_file"]
    with pytest.raises(ValueError, match="unknown tools"):
        AgentManifest(**base, tools=["delete_repo"])


def test_generate_with_tools_logs_cost_and_returns_calls(db):
    turn = ToolTurn(
        text="",
        function_calls=[FunctionCall(name="read_file", args={"path": "README.md"})],
        input_tokens=120,
        output_tokens=30,
        model="gemini-3.5-flash-lite",
    )
    llm = FakeLlm(tool_turns=[turn])
    got = llm.generate_with_tools(
        db,
        purpose="generation",
        messages=[{"role": "user", "text": "hi"}],
        tools=[t.declaration() for t in repo_tools(".")],
    )
    assert got.function_calls[0].name == "read_file"
    row = db.query(LlmCall).one()
    assert (row.input_tokens, row.output_tokens) == (120, 30)
    assert row.cost_usd > 0


def test_tool_call_trace_endpoint(db, enqueued, registry):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app

    run = AgentRun(agent_id="probe", status="succeeded")
    db.add(run)
    db.flush()
    db.add_all(
        [
            ToolCall(
                agent_run_id=run.id,
                step=2,
                name="read_file",
                args={"path": "../x"},
                status="refused",
                result_preview="escapes",
            ),
            ToolCall(
                agent_run_id=run.id,
                step=1,
                name="delete_repo",
                args={},
                status="not_allowed",
                result_preview="",
            ),
        ]
    )
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            body = client.get(f"/api/runs/{run.id}/tool-calls").json()
            assert [c["name"] for c in body] == ["delete_repo", "read_file"]
            assert body[1]["status"] == "refused"
            assert client.get("/api/runs/999999/tool-calls").status_code == 404
    finally:
        app.dependency_overrides.clear()


# ── bounded work in the repo tools ───────────────────────────────────────────


def _legacy_list_files(root, base):
    """The original algorithm: sort every path, then filter. Kept here only to
    prove the bounded walk returns the same listing in the same order."""
    from app.core.tools import MAX_LISTED_FILES, SKIP_DIRS

    files = []
    for path in sorted(base.rglob("*")):
        if not path.is_file() or any(p in SKIP_DIRS for p in path.parts):
            continue
        files.append(str(path.relative_to(root)))
        if len(files) >= MAX_LISTED_FILES:
            break
    return files


def _tool(tools, name):
    return next(t for t in tools if t.name == name)


def test_list_files_matches_the_old_listing_order_on_a_tricky_tree(tmp_path):
    tree = [
        "a.txt",
        "a/b.txt",
        "a/b/c.txt",
        "a-b.txt",
        "a_b/z.txt",
        "B.txt",
        "src/app.py",
        "src/lib/util.py",
        "src/lib.py",
        "zeta/.hidden",
        "node_modules/pkg/index.js",
        "src/__pycache__/x.pyc",
    ]
    for rel in tree:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x")
    listing = _tool(repo_tools(tmp_path), "list_files").handler({})["files"]

    assert listing == _legacy_list_files(tmp_path.resolve(), tmp_path.resolve())
    assert not any("node_modules" in f or "__pycache__" in f for f in listing)
    sub = _tool(repo_tools(tmp_path), "list_files").handler({"path": "src"})["files"]
    assert sub == _legacy_list_files(tmp_path.resolve(), (tmp_path / "src").resolve())


def test_list_files_never_walks_into_a_skipped_directory(tmp_path, monkeypatch):
    import os

    (tmp_path / "keep").mkdir()
    (tmp_path / "keep" / "a.txt").write_text("x")
    for skipped in (".git", "node_modules"):
        (tmp_path / skipped / "deep").mkdir(parents=True)
        (tmp_path / skipped / "deep" / "f").write_text("x")
    listed = []

    def watch(real):
        def wrapper(path=".", *args, **kwargs):
            listed.append(os.path.basename(os.fspath(path)))
            return real(path, *args, **kwargs)

        return wrapper

    # whichever way the directory is read, a skipped one must not be
    monkeypatch.setattr(os, "scandir", watch(os.scandir))
    monkeypatch.setattr(os, "listdir", watch(os.listdir))

    result = _tool(repo_tools(tmp_path), "list_files").handler({})

    assert [f for f in result["files"]] == [os.path.join("keep", "a.txt")]
    assert "keep" in listed  # the spy does see directory reads
    assert not {".git", "node_modules", "deep"} & set(listed)


def test_list_files_stops_at_the_cap(tmp_path):
    from app.core.tools import MAX_LISTED_FILES

    for i in range(MAX_LISTED_FILES + 50):
        (tmp_path / f"f{i:04d}.txt").write_text("x")
    result = _tool(repo_tools(tmp_path), "list_files").handler({})

    assert len(result["files"]) == MAX_LISTED_FILES and result["truncated"] is True


def test_list_files_on_a_skipped_folder_is_empty(tmp_path):
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "f").write_text("x")
    result = _tool(repo_tools(tmp_path), "list_files").handler({"path": "node_modules"})
    assert result == {"files": [], "truncated": False}


def test_read_file_returns_a_small_file_unchanged(tmp_path):
    (tmp_path / "hello.txt").write_text("hello\n")
    result = _tool(repo_tools(tmp_path), "read_file").handler({"path": "hello.txt"})
    assert result["content"] == "hello\n" and result["truncated"] is False


def test_read_file_reads_only_what_it_needs_from_a_huge_file(tmp_path, monkeypatch):
    from pathlib import Path

    from app.core.tools import MAX_READ_CHARS

    big = tmp_path / "big.txt"
    big.write_text("y" * (MAX_READ_CHARS * 20))

    def forbidden(self, *args, **kwargs):
        raise AssertionError("read_text would pull the whole file into memory")

    monkeypatch.setattr(Path, "read_text", forbidden)

    result = _tool(repo_tools(tmp_path), "read_file").handler({"path": "big.txt"})

    assert len(result["content"]) == MAX_READ_CHARS and result["truncated"] is True


def test_read_file_exactly_at_the_cap_is_not_truncated(tmp_path):
    from app.core.tools import MAX_READ_CHARS

    (tmp_path / "edge.txt").write_text("z" * MAX_READ_CHARS)
    result = _tool(repo_tools(tmp_path), "read_file").handler({"path": "edge.txt"})
    assert len(result["content"]) == MAX_READ_CHARS and result["truncated"] is False


def _git(root, *args, input_bytes=None):
    import subprocess

    env = {
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.edu",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.edu",
    }
    import os

    subprocess.run(
        ["git", "-C", str(root), *args],
        input=input_bytes,
        check=True,
        capture_output=True,
        env={**os.environ, **env},
    )


def test_git_log_survives_a_commit_message_that_is_not_utf8(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(
        tmp_path,
        "commit",
        "--allow-empty",
        "-q",
        "-F",
        "-",
        input_bytes=b"caf\xe9 au lait\n",
    )

    result = _tool(repo_tools(tmp_path), "git_log").handler({"n": 5})

    assert len(result["commits"]) == 1 and "au lait" in result["commits"][0]


def test_git_log_that_hangs_becomes_a_refusal(tmp_path, monkeypatch):
    import subprocess

    from app.core import tools as tools_module
    from app.core.tools import ToolRefused

    def hang(*args, **kwargs):
        assert kwargs["timeout"] == tools_module.GIT_TIMEOUT_SECONDS
        raise subprocess.TimeoutExpired(cmd="git", timeout=kwargs["timeout"])

    monkeypatch.setattr(tools_module.subprocess, "run", hang)

    with pytest.raises(ToolRefused, match="timed out"):
        _tool(repo_tools(tmp_path), "git_log").handler({})
