# Course Copilot

A local, single-user, single-course study assistant. You point it at your
own course's resources — local notes, the course's public schedule/syllabus
pages, your GitLab lecture and project repos — and a society of AI agents,
coordinated by a harness, turns them into always-current views: what's due,
what's been covered, on-demand quizzes, and whether your project repo is on
track.

Everything runs on your machine. Nothing is deployed.

## Features

- **Agents** coordinated by a harness that orders dependencies, caches results and checks every claim against its source: deadlines, concept coverage, quiz, repo progress and a catch-up summarizer
- **Catch-up summarizer** ([docs/custom-agent.md](docs/custom-agent.md)): pick the days you were away and get a short, cited summary of each missed lecture
- **Encrypted token storage** for private repositories ([docs/secret-store.md](docs/secret-store.md))
- **Tool loop** and an **MCP server**, with untrusted course content marked as data
- React and TypeScript front end: resources, weekly dashboard, quiz, catch-up and assignment tracker

Built by Hriday Thakkar and Brady Melott for CS 639 (University of Wisconsin-Madison, Fall 2026), on top of an instructor-provided starter. The harness contract is in [docs/harness.md](docs/harness.md).

## Getting started

```bash
cp .env.template .env
# edit .env: set MySQL passwords, GOOGLE_CLOUD_PROJECT and GCLOUD_CONFIG_DIR
docker compose up --build
```

- Frontend: http://localhost:5173
- API: http://localhost:8000/docs

The LLM is Google Cloud Vertex AI through the `google-genai` SDK. Real calls are billed to your Google Cloud project. The default model in `.env.template` is `gemini-3.5-flash-lite`; the optional `LLM_MODEL_*` settings choose other models per task.

### Signing in to Google Cloud (no API key)

Sign in once with Application Default Credentials:

```bash
gcloud auth application-default login
```

Then add to `.env`:

```bash
GOOGLE_CLOUD_PROJECT=your-project-id
GCLOUD_CONFIG_DIR=~/.config/gcloud        # Windows: ~/AppData/Roaming/gcloud
```

Docker Compose mounts that folder read-only into the backend and worker containers. The sign-in file is a secret: never copy it into the repository.

### Keyless mode: the mock LLM

You can run the entire stack without a Google sign-in by routing LLM
traffic to the local mock service instead:

```bash
# in .env:  LLM_BASE_URL=http://mock-llm:9000  (no Google sign-in needed)
docker compose --profile mock up --build
```

The mock (`mock_llm/main.py`) speaks the Vertex `generateContent` shape.
By default it fabricates minimal valid JSON for whatever response schema a
call declares — so expect placeholder output, not intelligence: every
classified resource gets the first vocabulary tag (`schedule`) as its
suggestion, and generation calls return empty item lists. Fix tags up with
each item's "edit tags" button (which is the point — classifier output is
only ever a suggestion), or script exact responses through the `/control`
API, which is also how deterministic end-to-end tests
control the model. For example, to make the next classification call tag a
resource as lecture-5 notes:

```bash
curl -X POST http://localhost:9000/control/enqueue \
  -H 'Content-Type: application/json' \
  -d '{"match": "You classify one resource",
       "json": {"tags": ["personal-notes"], "lecture_number": 5,
                "date": null, "reasoning": "scripted"}}'
```

Scripted responses are consumed one per matching request
(`GET /control/requests` shows what the app asked).

Agent generation calls fabricate **empty item lists** by default (a
fabricated item would cite a nonexistent resource and be dropped by the
verifier), so dashboard cards in mock mode show "No items" until you
script output. To see a real timeline item appear end-to-end: grab one of
your ingested resource item ids, queue a deadline response citing it, then
press the card's **run** button (which always forces a fresh run — a
repeat run with unchanged inputs would otherwise be served from cache):

```bash
ITEM=$(curl -s http://localhost:8000/api/resources | jq '.[0].items[0].id')
curl -X POST http://localhost:9000/control/enqueue \
  -H 'Content-Type: application/json' \
  -d "{\"match\": \"Extract every dated event\",
       \"json\": {\"deadlines\": [{\"date\": \"2026-11-17\", \"title\": \"P4 due\",
                  \"description\": \"Course Copilot due at 11:59 PM\",
                  \"source_refs\": [{\"resource_item_id\": $ITEM,
                                     \"excerpt\": \"scripted excerpt\"}]}]}}"
```

The mock's default verifier verdict is `supported: true`, so the item
passes grounding verification and renders with a clickable citation. The
same pattern works for any agent — match on a stable phrase from its
prompt (concept coverage: `"list the main topics"`).

**Try it:** open Resources, add your course's schedule URL
(e.g. `https://aicoding.cs.wisc.edu/fa26/schedule.html`), and watch the
crawler register the readings/specs it links to; then add notes with the
file picker — a single file or a whole folder (a folder becomes one
resource with a taggable item per file; each readable file gets its own
classification call, so mind the size of what you point it at). GitLab repos can be added as `repo` resources; private ones use a token kept in the encrypted secret store. The Dashboard's cards
populate as the agents run — every item cites its source; click a citation
chip to see the excerpt in context.

File-picker uploads are copied into the `uploads` Docker volume
(`/data/uploads`) so the worker can ingest them. Advanced: files already
mounted into the containers (like `/data/sample_resources/…`) can still be
registered by path via `POST /api/resources` with `kind: "file"` — a
directory path works too.

## Development

The app itself runs in Docker (above), where compose loads `.env` into the
containers. For running tests and linters on your host, set up a Python
virtual environment once:

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r backend/requirements.txt
```

then (with the venv active):

```bash
# backend tests + lint (same as CI)
pytest tests/ -q
ruff check backend/ tests/ mock_llm/
ruff format --check backend/ tests/ mock_llm/

# frontend typecheck
cd frontend && npm install && npx tsc --noEmit
```

Note that activating the venv only selects the interpreter and packages —
it does **not** load `.env`. You don't need it to: the test suite
configures itself (in-memory SQLite, a fake LLM, recorded job queue — see
`tests/conftest.py`), so `pytest` works on a fresh clone with no `.env`,
no MySQL/Redis, no Google sign-in, and no tokens spent. `.env` is only read when
the app actually runs: by docker compose (`env_file`) and by
pydantic-settings in `backend/app/config.py`. If you ever run the backend
directly on your host instead of in compose, run it from the repo root so
pydantic-settings finds `.env`, and point `DATABASE_URL`/`REDIS_URL` at
localhost instead of the compose hostnames.

## Repository layout

```
backend/
  app/core/          the harness: orchestrator, verifier, LLM layer,
                     manifest contract, registry, encrypted SecretStore
  app/core/ingestion classifier, schedule/syllabus crawler, repo fetch
  app/agents/        agent plug-in directory (drop a module in = registered)
  app/routers/       HTTP API
  app/migrations/    Alembic schema (including quiz attempts and
                     encrypted credentials)
frontend/
  src/archetypes/    the generic output renderer registry (extension point)
  src/pages/         Dashboard, Resources, Quiz, CatchUp, AssignmentTracker
mock_llm/            controllable Vertex stand-in (compose profile "mock")
tests/
  fixtures/          snapshots of the real course schedule/syllabus pages
sample_resources/    demo notes files (mounted at /data/sample_resources)
docs/harness.md      the contract + extension-point reference — read first
```
