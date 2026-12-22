"""Pydantic schemas for the Quiz page's attempt API.

A question has two shapes. While the attempt is open it carries only what the
student needs to answer it; the answer, the student's result and the cited
excerpts live in `review`, which is None until the attempt is submitted.
"""

from datetime import datetime

from pydantic import BaseModel, Field


class AttemptStart(BaseModel):
    # The quiz run to take (a cache-hit run is fine: its questions are
    # resolved to the run that produced them).
    run_id: int


class Answer(BaseModel):
    question_id: int
    # None = left blank; it is stored as unanswered and scored wrong.
    choice_index: int | None = None


class AttemptSubmit(BaseModel):
    answers: list[Answer] = Field(default_factory=list)


class Citation(BaseModel):
    resource_item_id: int
    excerpt: str | None = None


class QuestionReview(BaseModel):
    correct_index: int
    student_answer_index: int | None
    is_correct: bool
    source_refs: list[Citation]


class QuestionOut(BaseModel):
    id: int
    question: str
    choices: list[str]
    topic: str
    review: QuestionReview | None = None


class TopicScore(BaseModel):
    topic: str
    correct: int
    total: int


class AttemptOut(BaseModel):
    id: int
    raw_request: str
    created_at: datetime
    completed_at: datetime | None
    score: int | None
    total: int
    # How many questions the request asked for, when the agent recorded it.
    requested: int | None
    # The agent's own disclosure ("2 of 3 requested questions could be
    # verified ...") and what the scope resolved to.
    notes: list[str]
    scope_label: str | None
    agent_run_id: int | None
    questions: list[QuestionOut]
    # Filled once the attempt is completed, weakest topic first.
    topics: list[TopicScore]


class AttemptSummary(BaseModel):
    id: int
    raw_request: str
    created_at: datetime
    completed_at: datetime | None
    score: int | None
    total: int
