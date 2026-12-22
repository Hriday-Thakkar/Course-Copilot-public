"""What the MCP SDK does that app/mcp_server.py relies on.

These tests use a throwaway server, not ours. They pin the behaviours the
design in docs/plan-mcp-server.md was built on, so an SDK upgrade that changes
one of them fails here, with a clear name, instead of somewhere in the server.
"""

import asyncio
import threading

import pytest
from mcp import Client
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError
from mcp.shared.exceptions import MCPError
from mcp.types import ToolAnnotations


def _server() -> MCPServer:
    server = MCPServer("probe")

    @server.tool(annotations=ToolAnnotations(read_only_hint=True))
    def where_am_i() -> dict:
        return {"thread": threading.get_ident()}

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False)
    )
    def writer() -> str:
        raise ToolError("clear message the client can read")

    @server.tool()
    def plain_error() -> str:
        raise ValueError("internal detail that must not reach the client")

    @server.resource("probe://things/{thing_id}/output", mime_type="application/json")
    def thing(thing_id: str) -> dict:
        if thing_id != "known":
            raise ResourceNotFoundError(f"no thing {thing_id!r}")
        return {"thing": thing_id}

    return server


def _run(coro):
    return asyncio.run(coro)


def test_a_tool_error_reaches_the_client_with_its_message():
    async def go():
        async with Client(_server()) as client:
            return await client.call_tool("writer", {})

    result = _run(go())
    assert result.is_error  # Client.call_tool returns the error, it does not raise
    assert "clear message the client can read" in result.content[0].text


def test_an_unexpected_exception_is_generic_and_leaks_nothing():
    async def go():
        async with Client(_server()) as client:
            return await client.call_tool("plain_error", {})

    result = _run(go())
    assert result.is_error
    assert "internal detail" not in result.content[0].text


def test_annotations_are_listed():
    async def go():
        async with Client(_server()) as client:
            return {t.name: t.annotations for t in (await client.list_tools()).tools}

    seen = _run(go())
    assert seen["where_am_i"].read_only_hint is True
    assert seen["writer"].read_only_hint is False
    assert seen["writer"].destructive_hint is False


def test_sync_tools_run_off_the_event_loop_thread():
    async def go():
        async with Client(_server()) as client:
            result = await client.call_tool("where_am_i", {})
            return result.content[0].text, threading.get_ident()

    text, loop_thread = _run(go())
    assert str(loop_thread) not in text


def test_a_template_resource_reads_and_a_missing_one_raises_mcp_error():
    async def go():
        async with Client(_server()) as client:
            templates = (await client.list_resource_templates()).resource_templates
            ok = await client.read_resource("probe://things/known/output")
            with pytest.raises(MCPError) as caught:
                await client.read_resource("probe://things/nope/output")
            return templates, ok, caught.value

    templates, ok, error = _run(go())
    assert [t.uri_template for t in templates] == ["probe://things/{thing_id}/output"]
    assert ok.contents[0].mime_type == "application/json"
    assert '"known"' in ok.contents[0].text
    assert "nope" in str(error)
