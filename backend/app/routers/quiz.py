"""Quiz attempts: take a generated quiz, score it, review it.

Generating a quiz is the Quiz agent's job and goes through the ordinary
agent API (`POST /api/agents/quiz_agent/runs` with `{"text": ...}`). This
router starts from a *finished* run: it copies that run's verified questions
into the shipped `quiz_attempts` / `quiz_attempt_questions` tables, takes the
student's answers, scores them, and serves the review.

The correct answer and the cited excerpts are held back until the attempt is
submitted (an excerpt usually spells the answer out), and no endpoint here
returns them for an open attempt.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import AgentRun, QuizAttempt, QuizAttemptQuestion
from app.schemas.quiz import (
    AttemptOut,
    AttemptStart,
    AttemptSubmit,
    AttemptSummary,
    Citation,
    QuestionOut,
    QuestionReview,
    TopicScore,
)

QUIZ_AGENT_ID = "quiz_agent"
FALLBACK_TOPIC = "General"
TOPIC_COLUMN_CHARS = 255
HISTORY_LIMIT = 50

router = APIRouter(prefix="/api/quiz", tags=["quiz"])


def _utcnow() -> datetime:
    # Naive UTC, like every other timestamp the harness writes.
    return datetime.utcnow()


def _agent_notes(summary: dict | None) -> list[str]:
    """The agent's own disclosure notes. The stored list is the verifier's
    dropped-item notes first, then the agent's (see orchestrator._materialize),
    so the agent's start after `items_dropped`."""
    if not isinstance(summary, dict):
        return []
    notes, dropped = summary.get("notes"), summary.get("items_dropped")
    if not isinstance(notes, list) or not isinstance(dropped, int):
        return []
    return [str(n) for n in notes[dropped:]]


def _topic(payload: dict, fallback: str) -> str:
    topic = payload.get("topic")
    text = topic.strip() if isinstance(topic, str) else ""
    return (text or fallback)[:TOPIC_COLUMN_CHARS]


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _citations(payload: dict) -> list[Citation]:
    out = []
    for ref in payload.get("source_refs") or []:
        if isinstance(ref, dict) and _is_int(ref.get("resource_item_id")):
            excerpt = ref.get("excerpt")
            out.append(
                Citation(
                    resource_item_id=ref["resource_item_id"],
                    excerpt=excerpt if isinstance(excerpt, str) else None,
                )
            )
    return out


def _question_out(q: QuizAttemptQuestion, completed: bool) -> QuestionOut:
    payload = q.question_payload
    review = None
    if completed:
        review = QuestionReview(
            correct_index=payload["correct_index"],
            student_answer_index=q.student_answer_index,
            is_correct=bool(q.is_correct),
            source_refs=_citations(payload),
        )
    return QuestionOut(
        id=q.id,
        question=str(payload.get("question", "")),
        choices=[str(c) for c in payload.get("choices", [])],
        topic=q.topic,
        review=review,
    )


def _topic_scores(questions: list[QuizAttemptQuestion]) -> list[TopicScore]:
    totals: dict[str, list[int]] = {}
    for q in questions:
        row = totals.setdefault(q.topic, [0, 0])
        row[0] += 1 if q.is_correct else 0
        row[1] += 1
    scores = [TopicScore(topic=t, correct=c, total=n) for t, (c, n) in totals.items()]
    # Weakest first; ties keep a stable, readable order.
    return sorted(scores, key=lambda s: (s.correct / s.total, s.topic))


def _attempt_out(attempt: QuizAttempt) -> AttemptOut:
    completed = attempt.completed_at is not None
    questions = sorted(attempt.questions, key=lambda q: q.id)
    scope = attempt.resolved_scope if isinstance(attempt.resolved_scope, dict) else {}
    label = (scope.get("scope") or {}).get("label")
    requested = scope.get("requested")
    return AttemptOut(
        id=attempt.id,
        raw_request=attempt.raw_request,
        created_at=attempt.created_at,
        completed_at=attempt.completed_at,
        score=attempt.score,
        total=len(questions),
        requested=requested if _is_int(requested) else None,
        notes=[str(n) for n in scope.get("notes") or []],
        scope_label=label if isinstance(label, str) else None,
        agent_run_id=attempt.agent_run_id,
        questions=[_question_out(q, completed) for q in questions],
        topics=_topic_scores(questions) if completed else [],
    )


def _get_attempt(db: Session, attempt_id: int, lock: bool = False) -> QuizAttempt:
    query = select(QuizAttempt).where(QuizAttempt.id == attempt_id)
    if lock:
        query = query.with_for_update()
    attempt = db.scalars(query).first()
    if attempt is None:
        raise HTTPException(404, "attempt not found")
    return attempt


@router.post("/attempts", status_code=201)
def start_attempt(body: AttemptStart, db: Session = Depends(get_db)) -> AttemptOut:
    """Start taking the quiz a finished run produced.

    Asking again for a run whose attempt is still open returns that attempt
    (a double click must not create two); once it is submitted, asking again
    is a retake and creates a new one.
    """
    run = db.get(AgentRun, body.run_id)
    if run is None or run.agent_id != QUIZ_AGENT_ID:
        raise HTTPException(404, f"no quiz run {body.run_id}")
    if run.status != "succeeded":
        raise HTTPException(
            409, f"that quiz run is {run.status}; it can be taken once it succeeds"
        )

    source = db.get(AgentRun, run.reused_run_id) if run.from_cache else run
    if source is None:
        raise HTTPException(
            409,
            "the run behind that cached quiz is no longer stored; generate it again",
        )
    summary = source.verification_summary or run.verification_summary
    notes = _agent_notes(summary)
    verified = sorted(
        (i for i in source.items if i.verification_status == "verified"),
        key=lambda i: (i.position, i.id),
    )
    if not verified:
        # Say why, in the agent's own words, rather than starting an empty quiz.
        raise HTTPException(
            409, " ".join(notes) or "that run produced no verified questions"
        )

    open_attempt = db.scalars(
        select(QuizAttempt)
        .where(QuizAttempt.agent_run_id == run.id, QuizAttempt.completed_at.is_(None))
        .order_by(QuizAttempt.id)
        .limit(1)
    ).first()
    if open_attempt is not None:
        return _attempt_out(open_attempt)

    details = (summary or {}).get("agent_details")
    details = dict(details) if isinstance(details, dict) else {}
    raw_request = details.pop("request", None)
    if not isinstance(raw_request, str):
        text = (run.request_payload or {}).get("text")
        raw_request = text if isinstance(text, str) else ""
    label = (details.get("scope") or {}).get("label") or FALLBACK_TOPIC

    attempt = QuizAttempt(
        raw_request=raw_request,
        # The agent's parsed count/format and how the scope resolved, the
        # disclosure it wrote, and how many questions were actually presented.
        resolved_scope={**details, "notes": notes, "presented": len(verified)},
        agent_run_id=run.id,
    )
    for item in verified:
        attempt.questions.append(
            QuizAttemptQuestion(
                question_payload=item.payload,
                topic=_topic(item.payload, str(label)),
            )
        )
    db.add(attempt)
    db.commit()
    db.refresh(attempt)
    return _attempt_out(attempt)


@router.get("/attempts")
def list_attempts(db: Session = Depends(get_db)) -> list[AttemptSummary]:
    attempts = db.scalars(
        select(QuizAttempt).order_by(QuizAttempt.id.desc()).limit(HISTORY_LIMIT)
    ).all()
    return [
        AttemptSummary(
            id=a.id,
            raw_request=a.raw_request,
            created_at=a.created_at,
            completed_at=a.completed_at,
            score=a.score,
            total=len(a.questions),
        )
        for a in attempts
    ]


@router.get("/attempts/{attempt_id}")
def get_attempt(attempt_id: int, db: Session = Depends(get_db)) -> AttemptOut:
    return _attempt_out(_get_attempt(db, attempt_id))


@router.post("/attempts/{attempt_id}/submit")
def submit_attempt(
    attempt_id: int, body: AttemptSubmit, db: Session = Depends(get_db)
) -> AttemptOut:
    """Score the attempt. Unanswered questions count as wrong; an attempt is
    submitted once (a second submit is a conflict, not a re-score)."""
    attempt = _get_attempt(db, attempt_id, lock=True)
    if attempt.completed_at is not None:
        raise HTTPException(409, "this attempt was already submitted")

    by_id = {q.id: q for q in attempt.questions}
    chosen: dict[int, int | None] = {}
    for answer in body.answers:
        question = by_id.get(answer.question_id)
        if question is None:
            raise HTTPException(
                422, f"question {answer.question_id} is not part of this attempt"
            )
        if answer.question_id in chosen:
            raise HTTPException(
                422, f"question {answer.question_id} was answered twice"
            )
        index = answer.choice_index
        if index is not None and not 0 <= index < len(
            question.question_payload.get("choices", [])
        ):
            raise HTTPException(
                422, f"choice {index} is out of range for question {question.id}"
            )
        chosen[answer.question_id] = index

    score = 0
    for question in attempt.questions:
        index = chosen.get(question.id)
        question.student_answer_index = index
        question.is_correct = index == question.question_payload["correct_index"]
        score += 1 if question.is_correct else 0
    attempt.score = score
    attempt.completed_at = _utcnow()
    db.commit()
    db.refresh(attempt)
    return _attempt_out(attempt)
