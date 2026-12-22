"""Catch-Up Summarizer (team agent, T8) — "what happened while I was away".

The student picks a date window; the agent explains what was taught in it,
one cited section per lecture, in lecture order. Design note:
docs/custom-agent.md.

How it stays grounded and checkable:

- WHICH lectures are in the window is decided here, deterministically, from
  item metadata (`meta.date`, `meta.lecture_number`) — never by the model —
  so the scope can be inspected, and corrected by editing the metadata.
  Items with no usable date are left out, not guessed at.
- The model is asked only to summarize ONE lecture's text at a time, citing
  verbatim excerpts. Headings come from metadata, not from the model.
- Resource text reaches the prompt only through `wrap_untrusted`, with
  `UNTRUSTED_NOTICE`.
- Citations naming an item outside the lecture being summarized are dropped,
  and a section left with no citation is not emitted. The harness verifier
  then checks every remaining section as it does for any agent.
- Deadlines: when `deadline_agent` output is available in `ctx.upstream`, a
  final block lists the deadlines in or just after the window, reusing that
  agent's own citations. With no upstream the block is simply absent.
"""

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta

from pydantic import BaseModel

from app.agents._meta import as_date as _as_date
from app.agents._meta import item_days
from app.agents._meta import lecture_number as _lecture_number
from app.core.manifest import AgentContext, AgentManifest, ResourceItemView
from app.core.untrusted import UNTRUSTED_NOTICE, wrap_untrusted

logger = logging.getLogger(__name__)

DEADLINE_AGENT_ID = "deadline_agent"

# `deadline_agent` is an optional upstream: the orchestrator runs it first if it
# is stale, and the Deadlines block below reads it from `ctx.upstream`.
MANIFEST = AgentManifest(
    agent_id="catch_up_summarizer",
    display_name="Catch-Up Summarizer",
    description=(
        "Summarizes what was taught in a chosen date window, one cited "
        "section per lecture, plus deadlines that fall in it."
    ),
    required_resource_tags=["slides", "reading", "activity", "personal-notes"],
    optional_upstream_agents=[DEADLINE_AGENT_ID],
    output_archetype="text_block",
    trigger="on_demand",
    cacheable=True,
    dashboard_widget=False,
)

# Per-item and per-lecture caps keep one prompt (and its cost) bounded.
MAX_ITEM_CHARS = 6_000
MAX_LECTURE_CHARS = 20_000
# Deadlines this many days past the window's end still count as "just after".
JUST_AFTER_DAYS = 7
EXCERPT_LIMIT = 200
# How many undated items a run lists by name (the count is always exact).
MAX_LISTED = 50


# ── Request and window ──────────────────────────────────────────────────────


def _parse_window(request: dict | None) -> tuple[date, date | None]:
    """(since, until). `until` is optional: omitted means "from `since` on".

    A malformed request is a caller bug, so it fails the run with a clear
    message rather than guessing a window.
    """
    request = request or {}
    since = _as_date(request.get("since"))
    if since is None:
        raise ValueError(
            'catch_up_summarizer needs a request like {"since": "YYYY-MM-DD", '
            '"until": "YYYY-MM-DD"} ("until" is optional)'
        )
    until = None
    if request.get("until") not in (None, ""):
        until = _as_date(request["until"])
        if until is None:
            raise ValueError('"until" must be a date like YYYY-MM-DD')
        if until < since:
            raise ValueError('"until" must not be before "since"')
    return since, until


# ── Choosing the lectures in the window (deterministic) ─────────────────────


@dataclass
class _Lecture:
    number: int | None
    day: date
    items: list[ResourceItemView] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"Lecture {self.number}" if self.number is not None else "Class"

    @property
    def heading(self) -> str:
        """What the prompt calls the session. The date comes from metadata, not
        from anything the cited text says, so it is not part of an item's
        payload: the verifier's judge reads the whole payload and drops a
        section whose heading states a date its excerpts do not contain. The
        page adds the date back from `details["sections"]`."""
        return f"{self.label} · {self.day.isoformat()}"


def select_lectures(
    items: list[ResourceItemView], since: date, until: date | None
) -> list[_Lecture]:
    """Group the items that fall in the window into lectures, in date order.

    An item's day is its own `meta.date`; failing that, the date of another
    item with the same `meta.lecture_number` (the earliest, if they differ).
    No usable day means the item is left out. Items sharing a lecture number
    form one lecture; dated items with no number group by date.
    """
    days = item_days(items)
    lectures: dict[tuple, _Lecture] = {}
    for item in items:
        number = _lecture_number(item.meta)
        day = days.get(item.id)
        if day is None or day < since or (until is not None and day > until):
            continue
        key = ("lecture", number) if number is not None else ("date", day)
        lecture = lectures.setdefault(key, _Lecture(number=number, day=day))
        lecture.day = min(lecture.day, day)
        lecture.items.append(item)
    return sorted(lectures.values(), key=lambda lec: (lec.day, lec.number or 0))


# ── One lecture → one section ───────────────────────────────────────────────


class _SourceRef(BaseModel):
    resource_item_id: int
    excerpt: str


class _Section(BaseModel):
    body: str
    source_refs: list[_SourceRef]


_PROMPT = """{notice}

You are helping a student catch up on ONE class session they missed
({heading}). Using ONLY the course materials below, write a short catch-up:
2-5 sentences on what was taught, and what the student should read or watch
if the materials say so. Do not add anything the materials do not state, and
do not state a date unless the materials do.

For every claim, cite the resource item id it came from with a SHORT
VERBATIM excerpt (copied exactly, at most {limit} characters). Write the
summary so every sentence is backed by one of your excerpts.

MATERIALS:
{materials}
"""


def _materials(lecture: _Lecture) -> str:
    blocks, used = [], 0
    for item in lecture.items:
        text = item.content[: min(MAX_ITEM_CHARS, MAX_LECTURE_CHARS - used)]
        if not text:
            break
        used += len(text)
        blocks.append(
            wrap_untrusted(text, source=f"resource item {item.id}: {item.title}")
        )
    return "\n\n".join(blocks)


def _summarize(ctx: AgentContext, lecture: _Lecture) -> dict | None:
    result = ctx.llm.generate(
        _PROMPT.format(
            notice=UNTRUSTED_NOTICE,
            heading=lecture.heading,
            limit=EXCERPT_LIMIT,
            materials=_materials(lecture),
        ),
        response_schema=_Section,
    )
    section: _Section = result.parsed
    in_lecture = {item.id for item in lecture.items}
    # A citation outside this lecture's own items cannot support its summary.
    refs = [
        ref.model_dump()
        for ref in section.source_refs
        if ref.resource_item_id in in_lecture and ref.excerpt.strip()
    ]
    body = section.body.strip()
    if not body or not refs:
        logger.warning(
            "catch_up_summarizer: nothing groundable for %s", lecture.heading
        )
        return None
    return {"heading": lecture.label, "body": body, "source_refs": refs}


# ── Deadlines block (from upstream, when available) ─────────────────────────


def _deadlines_block(
    upstream: dict[str, list[dict]], since: date, until: date | None
) -> dict | None:
    """Deadlines dated in or just after the window, citing the upstream
    agent's own source_refs. None when there is no upstream or nothing in range."""
    horizon = None if until is None else until + timedelta(days=JUST_AFTER_DAYS)
    dated = []
    for payload in upstream.get(DEADLINE_AGENT_ID) or []:
        day = _as_date(payload.get("date"))
        if day is None or day < since or (horizon is not None and day > horizon):
            continue
        dated.append((day, payload))
    if not dated:
        return None

    dated.sort(key=lambda pair: pair[0])
    lines, refs, seen = [], [], set()
    for day, payload in dated:
        lines.append(f"{day.isoformat()}: {payload.get('title', '')}")
        for ref in payload.get("source_refs", []):
            key = (ref.get("resource_item_id"), ref.get("excerpt"))
            if key not in seen:
                seen.add(key)
                refs.append(ref)
    if not refs:
        return None
    return {
        "heading": "Deadlines in or just after this window",
        "body": "\n".join(lines),
        "source_refs": refs,
    }


# ── Entry point ─────────────────────────────────────────────────────────────


def _skipped_undated(items: list[ResourceItemView]) -> dict:
    """The study items with no usable date, so the page can say what a
    catch-up cannot see and let the student date them."""
    days = item_days(items)
    undated = [i for i in items if i.id not in days]
    return {
        "count": len(undated),
        "items": [
            {"id": i.id, "title": i.title or i.path} for i in undated[:MAX_LISTED]
        ],
    }


def run(ctx: AgentContext) -> list[dict]:
    since, until = _parse_window(ctx.request)
    items = ctx.all_items()
    lectures = select_lectures(items, since, until)

    output = []
    section_days = []  # the day of each section, by output position
    for lecture in lectures:
        section = _summarize(ctx, lecture)
        if section is not None:
            output.append(section)
            section_days.append(lecture.day.isoformat())
    lectures_summarized = len(output)

    deadlines = _deadlines_block(ctx.upstream, since, until)
    if deadlines is not None:
        output.append(deadlines)

    window = f"{since.isoformat()} to {until.isoformat() if until else 'today'}"
    if not lectures:
        ctx.notes.append(f"No dated class material falls in the window {window}.")
    elif lectures_summarized < len(lectures):
        ctx.notes.append(
            f"{lectures_summarized} of {len(lectures)} lecture(s) in the window "
            "could be summarized with a citation from your material; the rest "
            "are left out."
        )
    # What the page shows beside the summary; it never feeds the model.
    ctx.details.update(
        {
            "since": since.isoformat(),
            "until": until.isoformat() if until else None,
            "lectures_in_window": len(lectures),
            "lectures_summarized": lectures_summarized,
            "section_days": section_days,
            "skipped_undated": _skipped_undated(items),
        }
    )
    return output
