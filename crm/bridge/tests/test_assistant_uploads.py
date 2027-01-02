"""How many files the bridge takes in at once. No database: what keeps them is stood in for."""

from __future__ import annotations

import asyncio
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from starlette.requests import Request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_FORM = (
    b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.txt"\r\n'
    b"Content-Type: text/plain\r\n\r\nhello\r\n--x--\r\n"
)


class Uploads:
    """Uploads to the route, and how far each has come."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from routers import assistant

        self.route = assistant
        self.begun = self.kept = 0
        self.free = threading.Event()
        monkeypatch.setattr(assistant, "_person", lambda request: None)
        monkeypatch.setattr(assistant, "audited", lambda *a, **kw: None)
        monkeypatch.setattr(assistant.files, "add_file", self._keep)

    def _keep(self, *_: Any, **kw: Any) -> dict[str, Any]:
        assert self.free.wait(20)
        assert kw["data"] == b"hello"
        self.kept += 1
        return {"id": "1"}

    def send(self, rest: asyncio.Event | None = None) -> asyncio.Task[dict[str, Any]]:
        """One upload; with ``rest``, its second half comes only then."""
        half = iter((False, True))

        async def receive() -> dict[str, Any]:
            last = next(half)
            if last and rest is not None:
                await rest.wait()
            self.begun += not last
            body = _FORM[40:] if last else _FORM[:40]
            return {"type": "http.request", "body": body, "more_body": not last}

        headers = [(b"content-type", b"multipart/form-data; boundary=x")]
        scope = {"type": "http", "method": "POST", "path": "/", "headers": headers}
        return asyncio.create_task(self.route.add_file(Request(scope, receive)))


@pytest.fixture
def uploads(monkeypatch) -> Uploads:
    return Uploads(monkeypatch)


def test_an_upload_past_the_limit_waits_unread_and_is_then_kept(uploads) -> None:
    """Nothing is held in memory for a file that has no place yet, and none is refused."""
    places = uploads.route.UPLOADS_AT_ONCE

    async def run() -> None:
        sent = [uploads.send() for _ in range(places + 3)]
        await asyncio.sleep(0.3)
        assert (uploads.begun, uploads.kept) == (places, 0)
        uploads.free.set()
        assert await asyncio.wait_for(asyncio.gather(*sent), 20) == [{"id": "1"}] * (places + 3)

    asyncio.run(run())


def test_a_slow_sender_does_not_keep_the_others_waiting(uploads) -> None:
    uploads.free.set()

    async def run() -> None:
        rest = asyncio.Event()
        slow = [uploads.send(rest) for _ in range(uploads.route.KEPT_AT_ONCE)]
        await asyncio.sleep(0.1)
        await asyncio.wait_for(uploads.send(), 5)
        assert not any(task.done() for task in slow)
        rest.set()
        await asyncio.wait_for(asyncio.gather(*slow), 5)

    asyncio.run(run())


def test_the_files_being_kept_at_once_fit_the_memory_of_the_bridge() -> None:
    """A container out of memory is killed whole, with everybody's requests in it."""
    import yaml
    from routers import assistant

    from robothor.assistant import files
    from robothor.engine.documents import isolated

    chart = Path(__file__).resolve().parents[3] / "helm/genus-os/values.yaml"
    allowed = yaml.safe_load(chart.read_text())["bridge"]["resources"]["limits"]["memory"]
    assert allowed == "2Gi"
    itself = 400 * 1024 * 1024
    # While a file is read there are four copies of it here, and the reader.
    one = 4 * files.MAX_FILE_BYTES + isolated.MAX_MEMORY_BYTES
    # The others that were let in wait with one copy, in a buffer that grows in steps.
    waiting = (assistant.UPLOADS_AT_ONCE - assistant.KEPT_AT_ONCE) * files.MAX_FILE_BYTES * 5 // 4
    assert itself + assistant.KEPT_AT_ONCE * one + waiting <= 2 * 1024**3
    # A library that starts a thread a processor takes address space for each.
    assert isolated.child_env()["OPENBLAS_NUM_THREADS"] == "1"
