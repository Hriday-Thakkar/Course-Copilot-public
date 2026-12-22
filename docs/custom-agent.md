# Custom Agent: Catch-Up Summarizer

**Team:** Hriday Thakkar, Brady Melott

## What it does and for whom

A student who missed a few lectures (illness, travel, a job interview) picks
the dates they were away and gets a short, cited catch-up: one section per
lecture they missed, covering what was taught, what they should read or
watch, and any deadlines that fell in or just after that window. Every
sentence is tied to a passage in the student's own slides, readings, notes or
activity pages, so the student can click through and check it.

It answers a different question from the shipped agents. Concept Coverage
says whether a syllabus topic has been covered, with no dates and no
narrative. Deadlines lists dates. Quiz tests recall. Catch-Up explains what
happened in a specific window, in lecture order.

## Manifest

```python
MANIFEST = AgentManifest(
    agent_id="catch_up_summarizer",
    display_name="Catch-Up Summarizer",
    description="Summarizes what was taught in a chosen date window, one cited section per lecture, plus deadlines that fall in it.",
    required_resource_tags=["slides", "reading", "activity", "personal-notes"],
    optional_upstream_agents=["deadline_agent"],
    output_archetype="text_block",
    trigger="on_demand",
    cacheable=True,
    dashboard_widget=False,
)
```

No `tools`, no new tag, no new archetype. The manifest has been checked
against the real `AgentManifest` validator.

**Upstream.** `deadline_agent` is an optional upstream. The orchestrator
runs it first when it is stale and passes its verified output in
`ctx.upstream["deadline_agent"]`; if it failed or is not installed, the agent
still runs and simply has no Deadlines block. The upstream run is part of the
cache fingerprint, so new deadlines make a cached catch-up stale.
`concept_coverage_agent` was dropped as an upstream: its output has no dates
to place in a window.

**Request payload:** `{"since": "YYYY-MM-DD", "until": "YYYY-MM-DD" (optional)}`,
sent from the UI date pickers. Omitting `until` means "from `since` on".
A malformed request fails the run with a clear message instead of guessing. It is part of the cache fingerprint, so a
different window is a different run, and an unchanged window is served from
cache.

## How it works

1. **Select the window deterministically.** Keep resource items whose
   `meta.date` (or `meta.lecture_number` mapped to a date) falls in the
   window. This metadata comes from the classifier and is user-editable.
   Items with no usable date are not guessed at and are left out of the
   run; the page lists them as "skipped: no date" so the student knows what
   was missed and can fix the metadata.
2. **One generation call per lecture.** Resource text goes into the prompt
   only through `wrap_untrusted`, with `UNTRUSTED_NOTICE`. The model returns
   a short body and verbatim excerpts with the item ids they came from. The
   heading ("Lecture 2") is built from the metadata, not the model. The
   date is left out of the item on purpose: the verifier's judge reads the
   whole item, and with the real model it dropped good sections whose heading
   stated a date that came from metadata and so appeared in no cited excerpt
   (3 of 4 runs). The agent records each section's day in
   `agent_details.section_days` and the page prints "Lecture 2 · 2026-10-12"
   from it. A citation to an item outside the lecture being summarized is
   discarded, and a section left with no citation is not emitted.
3. **Deadlines section from upstream.** If `deadline_agent` output is
   available, one extra block lists deadlines dated in or just after the
   window. It reuses that upstream item's own `source_refs`. If upstream is
   unavailable, the section is omitted and the agent still works.
4. **Degrade, never fabricate.** No resources in the window means an empty
   list and a clear message ("No dated class material falls in the window
   ..."), not invented content. A lecture that could not be summarized with a
   valid citation is left out and disclosed, never filled in.

Output is `text_block` items (`heading`, `body`, `source_refs`).

## Why the output is groundable

Every section is a summary of specific, retrievable text, so each one carries
excerpts copied from the cited resource items. The generic verifier checks
that each excerpt appears verbatim in the item and that an LLM judge agrees
the excerpt supports the claim. A section that fails is dropped and
disclosed ("5 of 6 sections verified"), never padded. The Deadlines block is
grounded through the upstream agent's own citations.

## Interface

A dedicated **Catch-Up** page (`/catch-up`, `frontend/src/pages/CatchUp.tsx`):

- **Input.** Two date pickers (From, and an optional To) with "Last 7 days" /
  "Last 14 days" shortcuts, and a Generate button. A To before the From is
  refused on the page before anything is queued.
- **Result.** The sections in lecture order, rendered by the shared
  `text_block` renderer, so each shows citation chips that open the cited
  excerpt in context (the existing `SourceRefs` component). The page opens on
  the last window used.
- **Coverage.** "2 of 3 lecture(s) in the window summarized", plus the
  agent's own disclosure when a lecture could not be written with a valid
  citation or the window holds no dated material, and a count of sections the
  verifier dropped. The agent records this through `ctx.notes` /
  `ctx.details` (docs/harness.md); the notes also reach MCP clients.
- **Skipped: no date.** The study items that no date can be found for, each
  with a date field. Setting one writes `meta.date` on that item (the rest of
  its metadata is kept), which changes the fingerprint, so the next request is
  a fresh run rather than a stale cache hit. Dating one item also dates the
  other items with the same lecture number.
- **Stale badge.** When the material or its dates changed since the summary
  was written, the page says "out of date" and offers Regenerate (a forced
  run). The same window over unchanged material is served from the cache with
  no model calls, and the page says so.

## Alternatives considered and rejected

We weighed other agent ideas first, then other designs for this agent. Each
entry says why it was a candidate and why we dropped it.

### Other agent ideas

| Idea | Why we considered it | Why we rejected it |
|---|---|---|
| **Flashcard deck** | Every card is one fact from one passage, so it grounds easily. | It answers the same need as the Quiz agent (testing recall) and would add little beside it. |
| **Study plan / study tips** | Students asked for "what should I do this week". | Advice like "review RAG for 2 hours" cannot be traced to a passage, so the verifier would drop it. An agent whose output fails verification is worse than none. |
| **Glossary of course terms** | Definitions are short and quotable, so they verify well. | It has no time dimension and overlaps Concept Coverage. It does not help the student who missed class, the case we cared most about. |
| **Reading-list builder** | The `reading` tag gives clean inputs. | It is mostly a filtered list of resources the Resources page already shows, so there is little for an agent to add. |

### Other designs for the Catch-Up agent

| Alternative | Why we considered it | Why we rejected it |
|---|---|---|
| **The model picks which lectures fall in the window** | Less code, and it could read dates written in prose. | The scope would be unverifiable and could change between runs. Dates come from item metadata instead, which is deterministic and fixable by the student. |
| **One LLM call for the whole window** | Fewer calls and cheaper. | Long windows overflow the prompt, and one bad citation could sink everything. One call per lecture keeps each section independently verifiable and droppable. |
| **`concept_coverage_agent` as an upstream** | It knows which topics were covered. | Its output has no dates, so nothing in it can be placed in a window. |
| **A new `catch_up` archetype** | It would allow a custom layout per lecture. | `text_block` already fits, and touching the five shipped archetypes is a graded invariant we did not want to risk. |
| **The date in the section heading** | It reads naturally ("Lecture 2 · 2026-10-12"). | The judge saw a date no excerpt supports and dropped good sections on real Gemini. The date moved to `ctx.details` and the page shows it. |
| **A new tag such as `attendance`** | It would let students mark missed classes directly. | The 11-tag vocabulary is fixed, and the date window already expresses "what I missed".|
