"""The MCP server as a client really starts it: `python -m app.mcp_server`.

In production the command is `docker compose exec -T backend python -m
app.mcp_server`; here it is the same module in a child process, against a
SQLite file whose schema a separate engine created.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters
from sqlalchemy import create_engine

import app.models  # noqa: F401  (registers the tables on Base.metadata)
from app.database import Base

BACKEND = Path(__file__).resolve().parents[2] / "backend"


@pytest.fixture
def child_env(tmp_path):
    url = f"sqlite:///{tmp_path / 'mcp.db'}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    engine.dispose()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(BACKEND),
        "APP_ENV": "test",
        "DATABASE_URL": url,
        "GOOGLE_CLOUD_PROJECT": "test-project-not-used",
    }
    if "SystemRoot" in os.environ:  # Windows needs it to start Python at all
        env["SystemRoot"] = os.environ["SystemRoot"]
    return env


def test_a_client_can_start_the_server_and_use_it(child_env):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server"],
        env=child_env,
        cwd=BACKEND,
    )

    async def go():
        async with Client(params) as client:
            tools = sorted(t.name for t in (await client.list_tools()).tools)
            deadlines = await client.call_tool("list_deadlines", {})
            unknown = await client.call_tool("get_agent_output", {"agent_id": "nope"})
            return tools, deadlines, unknown

    tools, deadlines, unknown = asyncio.run(go())

    assert tools == ["get_agent_output", "list_deadlines", "request_quiz"]
    assert not deadlines.is_error  # the child reached its database
    assert "not run yet" in json.loads(deadlines.content[0].text)["note"]
    assert unknown.is_error and "known agents" in unknown.content[0].text


def test_stdout_carries_only_protocol_messages(child_env):
    """Every line, not the first: a stray print() at import time would come
    after the first response and a first-line check would miss it."""
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "stdout-check", "version": "0"},
        },
    }
    proc = subprocess.run(
        [sys.executable, "-m", "app.mcp_server"],
        input=json.dumps(initialize) + "\n",
        capture_output=True,
        text=True,
        env=child_env,
        cwd=BACKEND,
        timeout=60,
    )

    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert lines, proc.stderr  # the server answered
    for line in lines:
        message = json.loads(line)  # a stray print would not parse
        assert message.get("jsonrpc") == "2.0", line
    assert json.loads(lines[0])["id"] == 1
