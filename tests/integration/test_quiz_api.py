"""The Quiz attempt API, driven over HTTP on real quiz-agent runs.

The runs are produced by the real Quiz agent with a scripted model (FakeLlm),
so the attempt endpoints are exercised on exactly what the harness stores:
verified items, the agent's disclosure notes, a cache-hit run that points at
an earlier one.
"""

import json

import pytest
from fastapi.testclient import TestClient

from app.core import orchestrator
from app.database import get_db
from app.main import app
from app.models import QuizAttempt, QuizAttemptQuestion
from tests.conftest import FakeLlm, make_resource

REQUEST = "Quiz me on lecture 1 with 3 questions"
POOL = [
    ("Tokenizers split text into subword units", "What do tokenizers split text into?"),
    ("Embeddings are vectors", "What are embeddings?"),
    ("Attention weighs tokens against each other", "What does attention weigh?"),
]


@pytest.fixture
def client(db, enqueued, registry):
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def course(db):
    return make_resource(
        db,
        locator="https://example.edu/course",
        items=[
            {
                "title": "Slides 1",
                "content": (
                    "Tokenizers split text into subword units. Embeddings are "
                    "vectors. Attention weighs tokens against each other."
                ),
                "tags": ["slides"],
                "meta": {"lecture_number": 1},
            }
        ],
    )


def _llm(course, *, questions=3, count=3):
    ref = course.items[0].id
    return FakeLlm(
        {
            "_ParsedRequest": {
                "count": count,
                "format": "multiple choice",
                "scope": {
                    "kind": "lectures",
                    "name": None,
                    "lecture_from": 1,
                    "lecture_to": 1,
                    "date_from": None,
                    "date_to": None,
                },
            },
            "_Questions": {
                "questions": [
                    {
                        "question": question,
                        "choices": ["right", "wrong one", "wrong two", "wrong three"],
                        "correct_index": 0,
                        "source_refs": [{"resource_item_id": ref, "excerpt": excerpt}],
                    }
                    for excerpt, question in POOL[:questions]
                ]
            },
            "_JudgeResponse": {"supported": True, "reason": "ok"},
        }
    )


def make_quiz(db, course, text=REQUEST, **kwargs):
    run = orchestrator.request_run(db, "quiz_agent", "on_demand", {"text": text})
    run = orchestrator.execute_run(db, _llm(course, **kwargs), run.id)
    assert run.status == "succeeded", run.error
    return run


def start(client, run):
    response = client.post("/api/quiz/attempts", json={"run_id": run.id})
    assert response.status_code in (200, 201), response.text
    return response.json()


def correct_index_of(db, question_id):
    return db.get(QuizAttemptQuestion, question_id).question_payload["correct_index"]


def answers(db, attempt, *, wrong=()):
    """Answer every question correctly except the positions in `wrong`."""
    out = []
    for position, q in enumerate(attempt["questions"]):
        right = correct_index_of(db, q["id"])
        out.append(
            {
                "question_id": q["id"],
                "choice_index": (right + 1) % 4 if position in wrong else right,
            }
        )
    return out


# ── starting an attempt ─────────────────────────────────────────────────────


def test_starting_an_attempt_persists_the_questions_with_topic_and_scope(
    client, db, course
):
    run = make_quiz(db, course)

    attempt = start(client, run)

    assert attempt["total"] == 3 and attempt["completed_at"] is None
    assert attempt["raw_request"] == REQUEST
    assert attempt["agent_run_id"] == run.id
    row = db.get(QuizAttempt, attempt["id"])
    assert row.raw_request == REQUEST and row.agent_run_id == run.id
    assert row.score is None and row.completed_at is None
    scope = row.resolved_scope
    assert scope["requested"] == 3 and scope["format"] == "multiple_choice"
    assert scope["scope"]["label"] and scope["scope"]["item_count"] == 1
    assert scope["presented"] == 3
    assert len(row.questions) == 3
    for stored in row.questions:
        assert stored.topic == "Lecture 1"
        assert stored.student_answer_index is None and stored.is_correct is None
        # persisted as presented, with the answer key and the citations
        assert stored.question_payload["source_refs"]
        assert "correct_index" in stored.question_payload


def test_an_open_attempt_never_reveals_the_answer_or_the_excerpts(client, db, course):
    run = make_quiz(db, course)
    started = client.post("/api/quiz/attempts", json={"run_id": run.id})
    attempt_id = started.json()["id"]

    for body in (started.text, client.get(f"/api/quiz/attempts/{attempt_id}").text):
        assert "correct_index" not in body
        assert "excerpt" not in body
        for excerpt, _ in POOL:
            assert excerpt not in body
        assert all(q["review"] is None for q in json.loads(body)["questions"])
    listing = client.get("/api/quiz/attempts").text
    assert "correct_index" not in listing and "excerpt" not in listing


def test_asking_twice_for_an_open_attempt_returns_it_not_a_second_one(
    client, db, course
):
    run = make_quiz(db, course)

    first = start(client, run)
    second = start(client, run)

    assert second["id"] == first["id"]
    assert db.query(QuizAttempt).count() == 1


def test_a_retake_after_submitting_is_a_new_attempt(client, db, course):
    run = make_quiz(db, course)
    first = start(client, run)
    client.post(
        f"/api/quiz/attempts/{first['id']}/submit",
        json={"answers": answers(db, first)},
    )

    again = start(client, run)

    assert again["id"] != first["id"]
    assert again["completed_at"] is None and again["score"] is None
    assert db.query(QuizAttempt).count() == 2


def test_a_cache_hit_run_is_taken_from_the_run_that_produced_it(client, db, course):
    first = make_quiz(db, course)
    again = orchestrator.request_run(db, "quiz_agent", "on_demand", {"text": REQUEST})
    assert again.from_cache and again.reused_run_id == first.id

    attempt = start(client, again)

    assert attempt["total"] == 3
    assert attempt["agent_run_id"] == again.id
    assert attempt["scope_label"]  # the summary was carried by the cache hit


def test_a_shortfall_is_shown_to_the_student(client, db, course):
    run = make_quiz(db, course, questions=2, count=3)

    attempt = start(client, run)

    assert attempt["total"] == 2 and attempt["requested"] == 3
    assert any("2 of 3 requested" in note for note in attempt["notes"])


def test_the_verifiers_notes_are_not_mistaken_for_the_agents(client, db, course):
    """A drop the harness made on final verification must not appear among the
    agent's disclosure notes (the verifier's note can quote item text)."""
    reason = "VERIFIER-REASON-SENTINEL"
    approve = {"supported": True, "reason": "ok"}
    reject = {"supported": False, "reason": reason}
    llm = _llm(course, questions=2, count=3)
    llm.responses["_JudgeResponse"] = [approve, approve, approve, reject, reject]
    run = orchestrator.request_run(db, "quiz_agent", "on_demand", {"text": REQUEST})
    run = orchestrator.execute_run(db, llm, run.id)
    assert run.verification_summary["items_dropped"] == 1

    attempt = start(client, run)

    assert attempt["total"] == 1
    assert reason not in json.dumps(attempt)
    assert any("2 of 3 requested" in note for note in attempt["notes"])


def test_a_quiz_with_no_verified_questions_says_why_and_starts_nothing(
    client, db, course
):
    llm = _llm(course, count=5)
    llm.responses["_ParsedRequest"]["scope"].update(lecture_from=9, lecture_to=9)
    run = orchestrator.request_run(
        db, "quiz_agent", "on_demand", {"text": "Quiz me on lecture 9"}
    )
    run = orchestrator.execute_run(db, llm, run.id)
    assert run.status == "succeeded", run.error

    response = client.post("/api/quiz/attempts", json={"run_id": run.id})

    assert response.status_code == 409
    assert "No course material matched" in response.json()["detail"]
    assert db.query(QuizAttempt).count() == 0


def test_only_a_finished_quiz_run_can_be_started(client, db, course):
    queued = orchestrator.request_run(db, "quiz_agent", "on_demand", {"text": REQUEST})
    assert queued.status == "queued"
    other = orchestrator.request_run(db, "deadline_agent", "on_demand")

    unfinished = client.post("/api/quiz/attempts", json={"run_id": queued.id})
    assert unfinished.status_code == 409
    assert "queued" in unfinished.json()["detail"]  # says why, not "no questions"
    assert (
        client.post("/api/quiz/attempts", json={"run_id": other.id}).status_code == 404
    )
    assert client.post("/api/quiz/attempts", json={"run_id": 9999}).status_code == 404
    assert client.post("/api/quiz/attempts", json={}).status_code == 422
    assert db.query(QuizAttempt).count() == 0


# ── submitting ──────────────────────────────────────────────────────────────


def test_submitting_scores_the_attempt_and_records_each_answer(client, db, course):
    attempt = start(client, make_quiz(db, course))

    response = client.post(
        f"/api/quiz/attempts/{attempt['id']}/submit",
        json={"answers": answers(db, attempt, wrong={1})},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["score"] == 2 and result["total"] == 3
    assert result["completed_at"] is not None
    row = db.get(QuizAttempt, attempt["id"])
    assert row.score == 2 and row.completed_at is not None
    stored = sorted(row.questions, key=lambda q: q.id)
    assert [q.is_correct for q in stored] == [True, False, True]
    assert (
        stored[1].student_answer_index
        == (stored[1].question_payload["correct_index"] + 1) % 4
    )
    assert [q.topic for q in stored] == ["Lecture 1"] * 3


def test_the_review_shows_the_answer_and_the_cited_excerpt(client, db, course):
    attempt = start(client, make_quiz(db, course))
    result = client.post(
        f"/api/quiz/attempts/{attempt['id']}/submit",
        json={"answers": answers(db, attempt, wrong={0})},
    ).json()

    first, second, _ = result["questions"]
    right = correct_index_of(db, first["id"])
    assert first["review"]["is_correct"] is False
    assert first["review"]["correct_index"] == right
    assert first["review"]["student_answer_index"] == (right + 1) % 4
    # the wrong answer is reviewed against the passage the question came from
    excerpt_for = {question: excerpt for excerpt, question in POOL}
    assert first["review"]["source_refs"] == [
        {
            "resource_item_id": course.items[0].id,
            "excerpt": excerpt_for[first["question"]],
        }
    ]
    assert second["review"]["is_correct"] is True
    # and a later GET serves the same review
    again = client.get(f"/api/quiz/attempts/{attempt['id']}").json()
    assert again["questions"] == result["questions"]
    assert again["score"] == 2


def test_unanswered_questions_count_as_wrong(client, db, course):
    attempt = start(client, make_quiz(db, course))
    first = attempt["questions"][0]

    result = client.post(
        f"/api/quiz/attempts/{attempt['id']}/submit",
        json={"answers": [{"question_id": first["id"], "choice_index": None}]},
    ).json()

    assert result["score"] == 0
    assert all(q["review"]["is_correct"] is False for q in result["questions"])
    assert all(q["review"]["student_answer_index"] is None for q in result["questions"])
    row = db.get(QuizAttempt, attempt["id"])
    assert all(
        q.student_answer_index is None and q.is_correct is False for q in row.questions
    )


def test_the_result_breaks_the_score_down_by_topic_weakest_first(client, db, course):
    attempt = start(client, make_quiz(db, course))
    row = db.get(QuizAttempt, attempt["id"])
    ordered = sorted(row.questions, key=lambda q: q.id)
    ordered[0].topic = "Embeddings"
    ordered[1].topic = "Attention"
    ordered[2].topic = "Attention"
    db.commit()

    result = client.post(
        f"/api/quiz/attempts/{attempt['id']}/submit",
        json={"answers": answers(db, attempt, wrong={1})},
    ).json()

    assert result["topics"] == [
        {"topic": "Attention", "correct": 1, "total": 2},
        {"topic": "Embeddings", "correct": 1, "total": 1},
    ]


def test_a_second_submit_is_refused_and_changes_nothing(client, db, course):
    attempt = start(client, make_quiz(db, course))
    url = f"/api/quiz/attempts/{attempt['id']}/submit"
    assert client.post(url, json={"answers": answers(db, attempt)}).json()["score"] == 3

    second = client.post(url, json={"answers": answers(db, attempt, wrong={0, 1, 2})})

    assert second.status_code == 409
    assert db.get(QuizAttempt, attempt["id"]).score == 3


@pytest.mark.parametrize(
    "bad",
    [
        lambda a: [{"question_id": 99999, "choice_index": 0}],  # not in this attempt
        lambda a: [{"question_id": a["questions"][0]["id"], "choice_index": 4}],
        lambda a: [{"question_id": a["questions"][0]["id"], "choice_index": -1}],
        lambda a: [
            {"question_id": a["questions"][0]["id"], "choice_index": 0},
            {"question_id": a["questions"][0]["id"], "choice_index": 1},
        ],  # answered twice
    ],
)
def test_bad_answers_are_rejected_and_the_attempt_stays_open(client, db, course, bad):
    attempt = start(client, make_quiz(db, course))

    response = client.post(
        f"/api/quiz/attempts/{attempt['id']}/submit", json={"answers": bad(attempt)}
    )

    assert response.status_code == 422
    row = db.get(QuizAttempt, attempt["id"])
    assert row.completed_at is None and row.score is None
    assert all(q.is_correct is None for q in row.questions)


def test_an_answer_from_another_attempt_cannot_be_submitted(client, db, course):
    run = make_quiz(db, course)
    first = start(client, run)
    client.post(
        f"/api/quiz/attempts/{first['id']}/submit", json={"answers": answers(db, first)}
    )
    second = start(client, run)  # a retake has its own question rows

    response = client.post(
        f"/api/quiz/attempts/{second['id']}/submit",
        json={
            "answers": [{"question_id": first["questions"][0]["id"], "choice_index": 0}]
        },
    )

    assert response.status_code == 422


def test_unknown_attempts_are_not_found(client):
    assert client.get("/api/quiz/attempts/12345").status_code == 404
    assert (
        client.post("/api/quiz/attempts/12345/submit", json={"answers": []}).status_code
        == 404
    )


# ── history ─────────────────────────────────────────────────────────────────


def test_the_history_lists_attempts_newest_first_with_their_scores(client, db, course):
    run = make_quiz(db, course)
    done = start(client, run)
    client.post(
        f"/api/quiz/attempts/{done['id']}/submit",
        json={"answers": answers(db, done, wrong={0})},
    )
    open_one = start(client, run)

    history = client.get("/api/quiz/attempts").json()

    assert [h["id"] for h in history] == [open_one["id"], done["id"]]
    assert history[0]["score"] is None and history[0]["completed_at"] is None
    assert history[1]["score"] == 2 and history[1]["total"] == 3
    assert history[1]["raw_request"] == REQUEST
