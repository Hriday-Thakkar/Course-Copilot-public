"""Job queue settings."""


def test_only_the_agents_queue_gets_the_long_job_timeout(monkeypatch):
    import app.core.queue as queue_module

    built = {}

    class FakeQueue:
        def __init__(self, name, connection=None, default_timeout=None):
            built[name] = default_timeout

        def enqueue(self, func, *args, **kwargs):
            return "job"

    monkeypatch.setattr(queue_module, "Queue", FakeQueue)
    monkeypatch.setattr(queue_module, "_get_connection", lambda: object())

    queue_module.enqueue("agents", print)
    queue_module.enqueue("ingestion", print)

    assert built == {"agents": queue_module.AGENT_JOB_TIMEOUT, "ingestion": None}
    assert queue_module.AGENT_JOB_TIMEOUT >= 900
