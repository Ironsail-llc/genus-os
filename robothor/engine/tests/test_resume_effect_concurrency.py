"""Competing continuations can have different principals, even on one checkpoint."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import current_thread
from time import monotonic, sleep
from uuid import uuid4

import pytest
from psycopg2.extras import Json

from robothor.engine.runtime import ExecutionContext, effects
from robothor.engine.runtime.resume_effects import ResumeReconciliationError, continuation
from robothor.engine.tests.test_runtime_effects import effect_db, private_database  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("same", [True, False])
def test_only_one_first_write_from_a_saved_request(effect_db, monkeypatch, same):  # noqa: F811
    tenant, source = str(uuid4()), str(uuid4())
    prior = {"runtime_context": {"request_id": str(uuid4())}}
    owners = [
        continuation(ExecutionContext(tenant, name, str(uuid4())), source, prior)
        for name in ("worker", "operator")
    ]
    runs = [str(uuid4()), str(uuid4())]
    with effect_db() as conn, conn.cursor() as cur:
        for run, owner in zip(runs, owners, strict=True):
            cur.execute(
                "INSERT INTO agent_runs(id,tenant_id,correlation_id,runtime_context) VALUES(%s,%s,%s,%s)",
                (run, tenant, owner.request_id, Json({"resume_from_run_id": source})),
            )

    def begin(i):
        body = "first" if same or not i else "new"
        return effects.begin(owners[i], runs[i], "agent", "create_note", {"body": body})

    # Hold the first transaction open after reservation. The other thread
    # has its own connection, so it cannot yet read the first row.
    original = current_thread()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with effect_db() as writing, writing.cursor() as cur:

            @contextmanager
            def connect():
                if current_thread() is original:
                    yield writing
                else:
                    with effect_db() as other:
                        yield other

            monkeypatch.setattr(effects, "get_connection", connect)
            assert begin(0)["state"] == "prepared"
            second = pool.submit(begin, 1)
            until = monotonic() + 10
            waiting = False
            while not second.done() and monotonic() < until:
                cur.execute("SELECT pg_stat_clear_snapshot()")
                cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                    "WHERE datname=current_database() AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))"
                )
                waiting = cur.fetchone()[0]
                if waiting:
                    break
                sleep(0.01)
        if same:
            with pytest.raises(ResumeReconciliationError):
                second.result(timeout=10)
            assert waiting
        else:
            assert not waiting
            assert second.result(timeout=10)["state"] == "prepared"
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))
        assert cur.fetchone()[0] == (1 if same else 2)
