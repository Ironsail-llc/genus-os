"""The access log, written by the real server with its own logging set up."""

from __future__ import annotations

import http.client
import io
import logging
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def served():
    """``(port, log)`` of the bridge, served as ``python bridge_service.py`` does."""
    import bridge_service
    import uvicorn

    loggers = [logging.getLogger(n) for n in ("uvicorn", "uvicorn.access", "uvicorn.error")]
    before = [(one, one.handlers[:], one.level, one.propagate) for one in loggers]
    options = {**bridge_service.uvicorn_options(), "host": "127.0.0.1", "port": 0}
    server = uvicorn.Server(uvicorn.Config(bridge_service.app, lifespan="off", **options))
    log = io.StringIO()
    for handler in logging.getLogger("uvicorn.access").handlers:
        handler.setStream(log)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    give_up = time.monotonic() + 20
    while not server.started and time.monotonic() < give_up:
        time.sleep(0.02)
    try:
        yield server.servers[0].sockets[0].getsockname()[1], log
    finally:
        server.should_exit = True
        thread.join(20)
        for one, handlers, level, propagate in before:
            one.handlers[:], one.propagate = handlers, propagate
            one.setLevel(level)


def _get(port: int, path: str) -> None:
    caller = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    caller.request("GET", path)
    caller.getresponse().read()
    caller.close()


@pytest.mark.parametrize("path", ["/api/connections/callback", "/api/connections/callback/"])
def test_the_code_and_state_of_a_sign_in_are_not_in_the_access_log(served, path):
    port, log = served
    _get(port, f"{path}?code=one-time-code&state=the-state&error=anything")
    assert f"GET {path}" in log.getvalue()
    for secret in ("one-time-code", "the-state", "anything", "code="):
        assert secret not in log.getvalue()


def test_other_requests_are_logged_as_before(served):
    port, log = served
    _get(port, "/api/people?limit=5")
    assert "GET /api/people?limit=5" in log.getvalue()
