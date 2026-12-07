import time
from uuid import uuid4

from backend import conversation_store, retention
from backend.config import config


USER = "33333333-3333-3333-3333-333333333333"


def test_retention_deletes_only_expired_conversations(clean_history_tables):
    expired = conversation_store.create_conversation(USER, "過期問題")
    current = conversation_store.create_conversation(USER, "目前問題")
    cur = clean_history_tables.cursor()
    cur.execute(
        "UPDATE assistant_test.conversations SET updated_at=now()-interval '91 days' WHERE id=%s",
        (expired,),
    )
    old_days = config.retention_days
    config.retention_days = 90
    try:
        assert retention.run_once() == 1
    finally:
        config.retention_days = old_days
    assert conversation_store.get_conversation(expired, USER) is None
    assert conversation_store.get_conversation(current, USER) is not None


def test_retention_skips_when_another_process_holds_the_lock(clean_history_tables):
    cur = clean_history_tables.cursor()
    cur.execute("BEGIN")
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("assistant.retention",))
    try:
        assert conversation_store.purge_expired_conversations(90) is None
    finally:
        cur.execute("ROLLBACK")


def test_scheduler_runs_on_start_and_stops(monkeypatch):
    calls = []
    monkeypatch.setattr(retention, "run_once", lambda: calls.append(time.monotonic()))
    scheduler = retention.Scheduler(initial_delay=0.01, interval=60)
    scheduler.start()
    deadline = time.monotonic() + 1
    while not calls and time.monotonic() < deadline:
        time.sleep(0.01)
    scheduler.stop()
    assert len(calls) == 1
