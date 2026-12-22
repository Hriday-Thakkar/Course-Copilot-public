# Quiz agent

`backend/app/agents/quiz_agent.py`: one free-text request in, a grounded
multiple-choice or true/false quiz out. No other core code knows about
quizzes.

    {"text": "Quiz me on all content in unit 1 with 20 multiple choice questions"}

Manifest: `qa_item`, `on_demand`, `cacheable`, upstream `deadline_agent` and
`concept_coverage_agent`, tags `slides`, `reading`, `activity`,
`personal-notes` (the quiz material) plus `syllabus` and `schedule` (read only
to work out what a named scope means). The request text is part of the cache
fingerprint, so the same request is served from cache and a different one is
a new quiz. `force=true` makes a new quiz from the same request.

## Steps

1. **Parse.** The agent's own first LLM call extracts `{scope, count,
   format}`. Code then normalizes it: no count gives 10, more than 30 is
   capped, an unsupported format (essay, short answer) becomes multiple
   choice. Each adjustment is disclosed.
2. **Resolve the scope** to resource items, always against current tags and
   metadata (both are user-editable):
   - a lecture range uses `meta.lecture_number`, a date range uses
     `meta.date` (an item with only a lecture number takes that lecture's
     date), "everything" is all quiz material;
   - a named scope ("unit 1", "before the midterm", a topic) goes to one LLM
     call that reads the syllabus and schedule, the Deadline agent's timeline
     and Concept Coverage's topics, and answers with lectures or dates. That
     answer is applied to the metadata like any other range. If the course
     structure does not say, keyword matching and the topics Concept Coverage
     cites are used;
   - a scope that matches nothing produces no questions and says so.
3. **Generate and self-check.** Questions are written from the in-scope
   material, split into prompt-sized groups, each citing a verbatim excerpt.
   A candidate is kept only if its excerpts occur in the item it cites (an
   item shown in that prompt) and the harness's own judge,
   `verifier.verify_item`, supports it. Failures are regenerated for up to
   three rounds, asking only for what is missing. The harness then verifies
   the final set again as it does for every agent.
4. **Disclose.** If fewer questions than requested survive, the agent adds
   "17 of 20 requested questions could be verified from the N course
   item(s) in scope" to the run's `verification_summary.notes`. The quiz is
   never padded.

## What the run records

`ctx.notes` and `ctx.details` (the one small addition to core; see
docs/harness.md section 1) land on the run's `verification_summary`:

- `notes`: the disclosures above, beside any question the harness dropped;
- `agent_details`: `requested`, `delivered`, `format`, the resolved `scope`
  (label, how it was resolved, the model's one-line basis, the items) and
  counts of rejected candidates by reason.

Every question carries a `topic` (the lecture, else the item's title) so the
attempt tables can aggregate by it.

## The page and the attempt API

The Quiz page (`/quiz`, `frontend/src/pages/Quiz.tsx`) is one free-text box
and a Generate button; nothing else is asked of the student.

1. **Generate.** The page sends `{"text": ...}` to the ordinary
   `POST /api/agents/quiz_agent/runs` and polls `GET /api/runs/{id}`. The
   same words over the same material are a cache hit (instant, no model
   calls); "Make a fresh one" sends `force: true`.
2. **Start.** `POST /api/quiz/attempts {run_id}` (routers/quiz.py) copies the
   run's *verified* questions into `quiz_attempts` / `quiz_attempt_questions`:
   the raw request, `resolved_scope` (the agent's `agent_details` without the
   request, plus its disclosure notes and how many questions were presented),
   and each question as presented with its `topic`. A cache-hit run is read
   from the run that produced it. A run with no verified questions is a 409
   carrying the agent's own reason ("No course material matched lecture 9...").
   Asking again for a run whose attempt is still open returns that attempt; a
   submitted one makes a retake a new attempt.
3. **Answer.** While an attempt is open the API never returns the answer key
   or the cited excerpts (an excerpt usually spells the answer out). The page
   shows the shortfall disclosure ("Showing 2 of 4 requested questions") above
   the questions.
4. **Submit.** `POST /api/quiz/attempts/{id}/submit` takes
   `{answers: [{question_id, choice_index | null}]}`, records each answer and
   `is_correct`, sets `score` and `completed_at`, and returns the review. A
   blank answer counts as wrong; an unknown question, a duplicate, or an
   out-of-range choice is a 422 and leaves the attempt open; a second submit
   is a 409.
5. **Review.** Each question now carries the correct answer, the student's
   answer, whether it was right, and its cited excerpts; the page shows the
   wrong ones first with the excerpt and a link that opens the cited item in
   context (`SourceRefs`), plus a score by topic, weakest first. Past attempts
   stay listed and can be reviewed or resumed (answers are saved on submit,
   not as the student goes).

Tests: `tests/integration/test_quiz_api.py` drives these endpoints on real
quiz-agent runs.
