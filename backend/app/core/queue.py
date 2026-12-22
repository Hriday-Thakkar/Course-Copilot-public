"""Job queue access (Redis + RQ).

Redis is used here strictly as the agent job broker — not a cache, not a
session store. Two queues:

    "agents"    — agent runs (app.worker.run_agent_job)
    "ingestion" — resource ingestion/classification (app.worker.ingest_resource_job)

Tests monkeypatch `enqueue` to run jobs inline or record them.
"""

from redis import Redis
from rq import Queue

from app.config import get_settings

# An agent job can run a whole chain of stale upstreams inline, each with its
# own generation and verification calls, so RQ's default of 180 seconds is too
# short for it. Ingestion jobs keep RQ's default.
AGENT_JOB_TIMEOUT = 1800

_connection: Redis | None = None


def _get_connection() -> Redis:
    global _connection
    if _connection is None:
        _connection = Redis.from_url(get_settings().redis_url)
    return _connection


def enqueue(queue_name: str, func, *args, **kwargs):
    timeout = AGENT_JOB_TIMEOUT if queue_name == "agents" else None
    queue = Queue(queue_name, connection=_get_connection(), default_timeout=timeout)
    return queue.enqueue(func, *args, **kwargs)
