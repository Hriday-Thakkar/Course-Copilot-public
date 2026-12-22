"""The tool loop: let the model call tools, under the harness's rules.

    result = run_tool_loop(ctx, prompt, repo_tools(root), max_steps=6)

The model proposes; the harness disposes. Assume the model can be talked
into asking for anything — by a prompt-injected resource, or by its own
mistakes — and make the loop safe anyway: it runs only the tools this
agent's manifest allows, every tool confines its own arguments
(app/core/tools.py), the number of calls is capped, and every call is
recorded where a person can see it.
"""

import copy
import dataclasses
import json
import logging
import math
from dataclasses import dataclass, field
from typing import Any

from rq.timeouts import BaseTimeoutException
from sqlalchemy import func, select

from app.core.manifest import AgentContext
from app.core.tools import ToolRefused, ToolSpec
from app.core.untrusted import wrap_untrusted
from app.models import ToolCall

logger = logging.getLogger(__name__)

DEFAULT_MAX_STEPS = 8

# Everything that goes back to the model, or into the trace table, is bounded:
# the model controls what it asks for, and a hijacked one asks for large things.
MAX_REPLY_ERROR_CHARS = 500  # an error/refusal text sent to the model
MAX_RESULT_CHARS = 30_000  # a successful result sent to the model
MAX_PREVIEW_CHARS = 500  # result_preview in the trace
MAX_ARG_STRING_CHARS = 1_000  # any string inside stored/echoed args
MAX_NAME_CHARS = 128  # the ToolCall.name column
MAX_JSON_DEPTH = 5
MAX_JSON_NODES = 200  # total values kept when clipping one args structure
MAX_JSON_SCALAR_INT = 2**63  # larger integers are stored as text
TIMEOUT_PREVIEW = "job timed out during this call"


@dataclass
class ToolCallRecord:
    # 1-based, in call order, within this one run_tool_loop call. The stored
    # ToolCall.step continues from the run's existing rows, so the two differ
    # when an agent runs the loop more than once in a run.
    step: int
    name: str
    args: dict
    # ok | not_allowed | refused | error
    status: str
    result: dict | None = None
    error: str | None = None


@dataclass
class ToolLoopResult:
    # The model's final answer; empty if the loop stopped at the limit.
    text: str
    calls: list[ToolCallRecord] = field(default_factory=list)
    # answered | step_limit
    stopped: str = "answered"


@dataclass
class _Outcome:
    record: ToolCallRecord
    reply: dict  # what goes back to the model
    preview: str  # what the trace shows


def run_tool_loop(
    ctx: AgentContext,
    prompt: str,
    tools: list[ToolSpec],
    max_steps: int = DEFAULT_MAX_STEPS,
) -> ToolLoopResult:
    """Run a tool-calling conversation for the agent that owns `ctx`.

    - Allowlist. Only tools in BOTH `tools` and `ctx.allowed_tools` (the
      agent's manifest `tools` field) are declared to the model or run. A
      call to any other name is not run: it is recorded as `not_allowed` and
      the model is told it was refused. A tool marked `changes_state` is never
      declared and never run (there is no approval step), so a call to one is
      recorded as `refused`.
    - Execution. An allowed call's handler runs with a copy of the args. A
      ToolRefused becomes a `refused` record, any other exception an `error`
      record (the model is told only the exception's type). Either way the loop
      continues and the model gets the reason back as the tool's response.
      Successful results are rendered as text and wrapped as untrusted content.
    - Budget. Every requested call counts as one step, run or not. When
      `max_steps` calls have been made the loop stops without another model
      call and returns `stopped="step_limit"` with empty text. If one model turn
      asks for more calls than the budget has left, only the ones that fit are
      handled. The loop makes at most `max_steps` model calls.
    - Trace. Every call is committed as a `ToolCall` row before the next model
      call, so GET /api/runs/{run_id}/tool-calls shows the trace even if the run
      fails later. The stored step continues from the run's existing rows
      (ToolCallRecord.step is 1-based within this call). A job timeout during a
      call's handler records that call as an `error` row before it is re-raised.
    - Ending. When the model answers without function calls, its text is
      returned with `stopped="answered"`.

    Uses `ctx.llm.generate_with_tools(messages, declarations)`; the message
    format is documented in app/core/llm.py.
    """
    if ctx.llm is None:
        raise ValueError("run_tool_loop needs ctx.llm to talk to the model")

    by_name: dict[str, ToolSpec] = {}
    for tool in tools:
        by_name.setdefault(tool.name, tool)
    permitted = set(ctx.allowed_tools)
    allowed = {n: t for n, t in by_name.items() if n in permitted}
    declared = [t.declaration() for t in allowed.values() if not t.changes_state]
    available = ", ".join(t.name for t in allowed.values() if not t.changes_state)

    calls: list[ToolCallRecord] = []
    if max_steps <= 0:
        return ToolLoopResult("", calls, "step_limit")

    db = ctx.llm.db
    run_id = ctx.llm.agent_run_id
    offset = (
        db.scalar(
            select(func.max(ToolCall.step)).where(ToolCall.agent_run_id == run_id)
        )
        or 0
    )

    messages: list[dict] = [{"role": "user", "text": prompt}]
    step = 0
    while True:
        turn = ctx.llm.generate_with_tools(messages, declared)
        if not turn.function_calls:
            return ToolLoopResult(turn.text, calls, "answered")

        handled = turn.function_calls[: max_steps - step]
        shown = [(_shown_name(c), _stored_args(c.args)) for c in handled]
        messages.append(
            {
                "role": "model",
                "text": turn.text,
                "function_calls": [
                    dataclasses.replace(c, name=name, args=args)
                    for c, (name, args) in zip(handled, shown, strict=True)
                ],
            }
        )
        for call, (name, args) in zip(handled, shown, strict=True):
            step += 1
            try:
                outcome = _handle_call(call, name, args, step, allowed, available)
            except BaseTimeoutException:
                _record_timeout(db, run_id, offset + step, name, args)
                raise
            calls.append(outcome.record)
            _persist(db, run_id, offset + step, outcome)
            messages.append({"role": "tool", "name": name, "response": outcome.reply})
        if step >= max_steps:
            return ToolLoopResult("", calls, "step_limit")


# ── handling one call ────────────────────────────────────────────────────────


def _handle_call(
    call,
    name: str,
    args: dict,
    step: int,
    allowed: dict[str, ToolSpec],
    available: str,
) -> _Outcome:
    """Decide whether to run one requested call, run it, and describe what
    happened. Never raises, except for a job timeout, which must stop the job.

    `name` and `args` are the clipped forms that are stored and echoed; the
    allowlist check uses the call's own, unclipped name.
    """
    requested = _name_of(call)
    spec = allowed.get(requested)

    if spec is None:
        reason = f"tool {name!r} is not available to this agent; available tools: {available}"
        return _failure(step, name, args, "not_allowed", reason)
    if spec.changes_state:
        reason = f"tool {name!r} needs an approval step this harness does not provide"
        return _failure(step, name, args, "refused", reason)

    try:
        raw_args = call.args if isinstance(call.args, dict) else {}
        result = spec.handler(copy.deepcopy(raw_args))
        if not isinstance(result, dict):
            result = {"value": result}
        json.dumps(result, ensure_ascii=False)  # must be serializable
        rendered = _render(result)
        reply = {
            **_scalars(result),
            "result": wrap_untrusted(_bound_result(rendered), source=f"tool:{name}"),
        }
    except BaseTimeoutException:
        raise
    except ToolRefused as exc:
        return _failure(step, name, args, "refused", str(exc))
    except Exception as exc:
        logger.exception("tool %s failed", name)
        return _failure(
            step, name, args, "error", f"tool {name!r} failed: {type(exc).__name__}"
        )

    record = ToolCallRecord(step, name, args, "ok", result=result)
    return _Outcome(record, reply, _preview(rendered))


def _preview(rendered: str) -> str:
    """What the trace shows of a result: the start of it, within the limit, with a
    marker when the rest was left out (so a cut is not mistaken for the end)."""
    text = _clean(rendered)
    if len(text) <= MAX_PREVIEW_CHARS:
        return text
    return text[: MAX_PREVIEW_CHARS - 1] + "…"


def _failure(step: int, name: str, args: dict, status: str, reason: str) -> _Outcome:
    """A call that did not produce a result. The reason goes to the model
    escaped (so nothing in it can pose as a marker) and to the trace as plain
    text (the UI escapes it); both are bounded."""
    plain = _clean(reason)[:MAX_REPLY_ERROR_CHARS]
    sent = _clean(reason).replace("<", "&lt;")[:MAX_REPLY_ERROR_CHARS]
    record = ToolCallRecord(step, name, args, status, error=plain)
    return _Outcome(record, {"error": sent}, plain)


# ── what the model sees ──────────────────────────────────────────────────────


def _render(result: dict) -> str:
    """Readable text for a tool result: strings verbatim (multi-line text kept),
    lists of strings one per line, anything else as JSON. Scalars that are
    not text are sent beside the wrapped text instead, see `_scalars`."""
    parts: list[str] = []
    for key, value in result.items():
        if _is_plain_scalar(value):
            continue
        if isinstance(value, str):
            parts.append(f"{key}:\n{value}")
        elif isinstance(value, list) and all(isinstance(v, str) for v in value):
            parts.append(f"{key}:\n" + "\n".join(value))
        else:
            parts.append(f"{key}: {json.dumps(value, ensure_ascii=False, default=str)}")
    return "\n".join(parts)


def _bound_result(rendered: str) -> str:
    text = _clean(rendered)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + "\n[truncated]"
    return text


def _is_plain_scalar(value: Any) -> bool:
    """A value that is not text and cannot carry any: bool, null, small int,
    finite float. These stay beside the wrapped result, as-is."""
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, int):
        return abs(value) <= 2**53
    return isinstance(value, float) and math.isfinite(value)


def _scalars(result: dict) -> dict:
    return {str(k): v for k, v in result.items() if _is_plain_scalar(v)}


# ── bounding what is stored and echoed ───────────────────────────────────────


def _clean(text: str) -> str:
    """Replace anything that cannot be encoded as UTF-8 (lone surrogates)."""
    return str(text).encode("utf-8", "replace").decode("utf-8")


def _name_of(call) -> str:
    name = getattr(call, "name", "")
    return name if isinstance(name, str) else str(name)


def _shown_name(call) -> str:
    return _clean(_name_of(call))[:MAX_NAME_CHARS]


def _stored_args(args: Any) -> dict:
    """The model's args as a bounded, JSON-safe dict (always a dict)."""
    if isinstance(args, dict):
        clipped = _clip_json(args, 0, [MAX_JSON_NODES])
        if isinstance(clipped, dict):
            return clipped
    return {"_raw": _clip_json(args, 0, [MAX_JSON_NODES])}


def _clip_json(value: Any, depth: int, budget: list[int]) -> Any:
    """Make `value` safe to store: strings clipped, containers bounded, floats
    finite, big integers as text, keys as strings, lone surrogates gone."""
    budget[0] -= 1
    if budget[0] < 0 or depth > MAX_JSON_DEPTH:
        return "..."
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if abs(value) < MAX_JSON_SCALAR_INT:
            return value
        try:
            return _clean(str(value))[:MAX_ARG_STRING_CHARS]
        except ValueError:  # Python refuses to print very long integers
            return f"<integer of {value.bit_length()} bits>"
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return _clean(value)[:MAX_ARG_STRING_CHARS]
    if isinstance(value, dict):
        return {
            _clean(str(k))[:100]: _clip_json(v, depth + 1, budget)
            for k, v in list(value.items())[:50]
        }
    if isinstance(value, (list, tuple)):
        return [_clip_json(v, depth + 1, budget) for v in list(value)[:50]]
    try:
        return _clean(str(value))[:MAX_ARG_STRING_CHARS]
    except Exception:
        return f"<{type(value).__name__}>"


# ── the trace ────────────────────────────────────────────────────────────────


def _persist(db, run_id: int, step: int, outcome: _Outcome) -> None:
    """Commit one ToolCall row now, so it survives whatever happens next."""
    record = outcome.record
    db.add(
        ToolCall(
            agent_run_id=run_id,
            step=step,
            name=record.name,
            args=record.args,
            status=record.status,
            result_preview=outcome.preview,
        )
    )
    db.commit()


def _record_timeout(db, run_id: int, step: int, name: str, args: dict) -> None:
    """A job timeout hit while a call was in flight: record it, best effort.

    The session may be mid-flush or mid-commit, so roll back first; a failure
    here must never replace the timeout that is about to be re-raised.
    """
    try:
        db.rollback()
        db.add(
            ToolCall(
                agent_run_id=run_id,
                step=step,
                name=name,
                args=args,
                status="error",
                result_preview=TIMEOUT_PREVIEW,
            )
        )
        db.commit()
    except Exception:
        logger.exception("could not record the timed-out tool call")
