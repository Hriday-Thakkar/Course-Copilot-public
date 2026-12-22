# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Course Copilot** is a local-only, single-user, single-course study
assistant: a harness of AI agents turns course resources (notes, the public
schedule/syllabus pages, GitLab repos) into grounded, always-current views.
The **harness is the point** — agents plug in via a declarative manifest
contract, and a staff-authored "mystery agent" must work in this codebase at
grading time with zero changes to core harness code. Read `docs/harness.md`
before touching agents or the orchestrator.

Key invariants (grading infrastructure — do not change):
- The fixed 11-tag resource vocabulary in `backend/app/config.py`.
- The `AgentManifest` contract shape and `agents/` directory discovery.
- The five shipped output archetypes' rendering/verification behavior.
- Every output item carries at least one `source_ref`; nothing unverified
  reaches the UI.

Student work, now implemented: upstream-dependency resolution (topo order,
cycles, staleness propagation), `SecretStore` encryption,
`resolve_inside`/`wrap_untrusted` (core/tools.py, core/untrusted.py), the
tool loop (core/tool_loop.py) and the MCP server (app/mcp_server.py).

Also implemented: the Quiz agent and its page/attempt API
(routers/quiz.py, pages/Quiz.tsx), the student-designed Catch-Up Summarizer
agent, the Repo Progress agent (agents/repo_progress_agent.py, see
docs/repo-progress-agent.md) and its Assignment Tracker page
(pages/AssignmentTracker.tsx, lib/tracker.ts, docs/plan-assignment-tracker.md),
and the Catch-Up page.

Nothing is left unimplemented; what remains is review, the individual
documents and the whole-stack pass.

## Development Commands

### Docker Environment
```bash
docker compose up --build      # backend :8000, worker, frontend :5173, mysql, redis
docker compose logs -f [service_name]
docker compose exec backend [command]
```

### Backend (FastAPI / Python, sync SQLAlchemy)
```bash
# host tooling runs in a venv (python3 -m venv .venv && source .venv/bin/activate,
# then pip install -r backend/requirements.txt); venv activation does NOT load
# .env — compose and pydantic-settings do that, and tests need no .env at all
pytest tests/ -q               # SQLite + FakeLlm — no services or Google sign-in needed
ruff check backend/ tests/ mock_llm/
ruff format backend/ tests/ mock_llm/
alembic upgrade head           # run inside backend/ (auto-runs on startup)
```

### Frontend (React + TS + Vite + Tailwind)
```bash
cd frontend
npm run dev                    # BACKEND_ORIGIN=http://localhost:8000 outside compose
npx tsc --noEmit
```

## Architecture Notes

- LLM calls go through `app/core/llm.py` only (google-genai → Vertex AI,
  signed in with ADC; project + model from `.env`); every call is cost-logged to `llm_calls`.
  Purposes: classification | generation | verification. Setting
  `LLM_BASE_URL` reroutes all traffic to the mock service (`mock_llm/`,
  compose profile `mock`) — a graded contract; never hardcode models or
  bypass this module.
- Redis/RQ is the **agent job queue** ("agents" + "ingestion" queues, jobs
  in `app/worker.py`) — not a cache or session store.
- Caching = fingerprint of resolved input state on `AgentRun`; cache hits
  are `from_cache` runs pointing at the reused run. This is the required
  §13 cost optimization.
- The verifier's failure policy (retry judgment once, then drop-and-
  disclose) is a documented default students may replace.
- `quiz_attempts` / `credentials` tables ship empty on purpose — schema for
  student-built features.
- Tests fake the LLM by schema name (`tests/conftest.py::FakeLlm`) and
  record queue enqueues instead of running Redis.
