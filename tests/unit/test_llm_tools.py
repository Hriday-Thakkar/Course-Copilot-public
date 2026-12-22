"""The tool-calling plumbing in llm.py: how messages become SDK requests.

FakeLlm replaces the SDK layer in most tests, so nothing else would notice if
`_to_sdk_contents` or `_call_api_tools` produced a request the real API (or the
mock service that stands in for it at grading) cannot read.
"""

from types import SimpleNamespace

import pytest

from app.core.llm import FunctionCall, LlmClient, _to_sdk_contents
from mock_llm.main import _function_responses, _prompt_text


def user(text):
    return {"role": "user", "text": text}


def model(*calls, text=""):
    return {"role": "model", "text": text, "function_calls": list(calls)}


def tool(name, **response):
    return {"role": "tool", "name": name, "response": response}


def wire(contents):
    """What goes over HTTP: the contents as camelCase JSON, as the SDK sends them."""
    return {
        "contents": [
            c.model_dump(mode="json", by_alias=True, exclude_none=True)
            for c in contents
        ]
    }


# ── grouping the replies to one model turn ───────────────────────────────────


def test_consecutive_tool_replies_travel_in_one_message():
    contents = _to_sdk_contents(
        [
            user("go"),
            model(FunctionCall("a", {}), FunctionCall("b", {})),
            tool("a", x=1),
            tool("b", y=2),
        ]
    )

    assert [c.role for c in contents] == ["user", "model", "user"]
    replies = contents[2].parts
    assert [p.function_response.name for p in replies] == ["a", "b"]
    assert replies[1].function_response.response == {"y": 2}


def test_a_single_tool_reply_is_unchanged():
    contents = _to_sdk_contents(
        [user("go"), model(FunctionCall("a", {})), tool("a", x=1)]
    )

    assert [c.role for c in contents] == ["user", "model", "user"]
    assert len(contents[2].parts) == 1


def test_replies_to_different_turns_are_not_merged():
    contents = _to_sdk_contents(
        [
            user("go"),
            model(FunctionCall("a", {})),
            tool("a", x=1),
            model(FunctionCall("b", {})),
            tool("b", y=2),
        ]
    )

    assert [c.role for c in contents] == ["user", "model", "user", "model", "user"]
    assert all(len(c.parts) == 1 for c in contents)


def test_user_and_model_messages_are_converted_as_before():
    contents = _to_sdk_contents(
        [user("hello"), model(FunctionCall("a", {"k": "v"}), text="thinking")]
    )

    assert contents[0].parts[0].text == "hello"
    assert contents[1].parts[0].text == "thinking"
    assert contents[1].parts[1].function_call.args == {"k": "v"}


def test_an_unknown_role_is_still_an_error():
    with pytest.raises(ValueError, match="unknown message role"):
        _to_sdk_contents([{"role": "system", "text": "x"}])


# ── the wire contract with the mock service ──────────────────────────────────


def test_the_mock_reads_prompt_text_and_function_responses_from_the_converted_request():
    body = wire(
        _to_sdk_contents(
            [
                user("the caller's exact prompt"),
                model(FunctionCall("a", {}), FunctionCall("b", {})),
                tool("a", result="<untrusted_content>wrapped</untrusted_content>"),
                tool("b", error="refused"),
            ]
        )
    )

    # replies are not prompt text, so they cannot change substring matching
    assert _prompt_text(body) == "the caller's exact prompt"
    seen = _function_responses(body)
    assert [r["name"] for r in seen] == ["a", "b"]
    assert seen[0]["response"]["result"].startswith("<untrusted_content>")
    assert seen[1]["response"] == {"error": "refused"}


# ── the request config ───────────────────────────────────────────────────────


class RecordingModels:
    def __init__(self):
        self.config = None

    def generate_content(self, model, contents, config):
        self.config = config
        part = SimpleNamespace(text="done", function_call=None)
        return SimpleNamespace(
            candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))],
            usage_metadata=SimpleNamespace(
                prompt_token_count=1, candidates_token_count=1, thoughts_token_count=0
            ),
        )


@pytest.fixture
def recording_client(monkeypatch):
    models = RecordingModels()
    monkeypatch.setattr(
        LlmClient, "_get_client", lambda self: SimpleNamespace(models=models)
    )
    return LlmClient(), models


def test_no_tools_config_is_sent_when_there_is_nothing_to_declare(recording_client):
    client, models = recording_client

    client._call_api_tools("m", [user("go")], [])

    assert models.config.tools is None
    assert models.config.automatic_function_calling.disable is True


def test_declared_tools_are_sent_and_the_sdk_is_told_not_to_run_them(recording_client):
    client, models = recording_client
    declaration = {
        "name": "read_file",
        "description": "Read one file",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
    }

    client._call_api_tools("m", [user("go")], [declaration])

    (sdk_tool,) = models.config.tools
    assert [d.name for d in sdk_tool.function_declarations] == ["read_file"]
    assert models.config.automatic_function_calling.disable is True


# ── thought signatures ───────────────────────────────────────────────────────
# Gemini 3 rejects the next request (400 INVALID_ARGUMENT) unless each function
# call comes back with the opaque signature it was given. Found by the real-model
# probe; neither FakeLlm nor the mock can show it.


class SignedModels(RecordingModels):
    def generate_content(self, model, contents, config):
        self.config = config
        calls = [
            SimpleNamespace(
                text=None,
                function_call=SimpleNamespace(name="read_file", args={"path": "a"}),
                thought_signature=b"sig-1",
            ),
            SimpleNamespace(
                text=None,
                function_call=SimpleNamespace(name="list_files", args={}),
                thought_signature=None,  # only the first parallel call is signed
            ),
        ]
        return SimpleNamespace(
            candidates=[SimpleNamespace(content=SimpleNamespace(parts=calls))],
            usage_metadata=SimpleNamespace(
                prompt_token_count=1, candidates_token_count=1, thoughts_token_count=0
            ),
        )


def test_a_signature_on_a_function_call_is_kept(monkeypatch):
    monkeypatch.setattr(
        LlmClient, "_get_client", lambda self: SimpleNamespace(models=SignedModels())
    )

    turn = LlmClient()._call_api_tools(
        "m", [user("go")], [{"name": "x", "description": "d", "parameters": {}}]
    )

    assert [c.thought_signature for c in turn.function_calls] == [b"sig-1", None]


def test_a_kept_signature_is_sent_back_on_the_function_call_part():
    contents = _to_sdk_contents(
        [
            user("go"),
            model(
                FunctionCall("read_file", {"path": "a"}, thought_signature=b"sig-1"),
                FunctionCall("list_files", {}),
            ),
        ]
    )

    first, second = contents[1].parts
    assert first.thought_signature == b"sig-1"
    assert second.thought_signature is None


def test_a_function_call_built_without_a_signature_still_works():
    call = FunctionCall("read_file", {"path": "a"})  # the original two-argument form
    assert call.thought_signature is None
    (part,) = _to_sdk_contents([model(call)])[0].parts
    assert part.function_call.name == "read_file" and part.thought_signature is None
