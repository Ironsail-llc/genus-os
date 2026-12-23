"""The platform does not ship ``orjson``, and model calls do not need it.

``orjson`` was a core dependency only because an old litellm imported it on
every request without declaring it. Its four advisories (PYSEC-2026-4403 to
4406: heap overflows in ``dumps``, key substitution in ``loads``) have no fixed
release, so it must not come back through a floor or a lockfile update. The
second test is the reason it can stay out: if a litellm inside the allowed
range needs it again, a call fails here and not in a shipped image.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# The subprocess below may take up to 60 s by its own bound; pytest.ini's 30 s
# would stop the test first whenever the machine is busy (tests/test_suite_hygiene.py).
pytestmark = pytest.mark.timeout(120)


def test_orjson_is_neither_declared_nor_locked() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    declared = [*project["dependencies"]]
    for extra in project["optional-dependencies"].values():
        declared += extra
    names = {re.split(r"[^A-Za-z0-9._-]", spec, maxsplit=1)[0].lower() for spec in declared}
    locked = {p["name"] for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]}

    assert "orjson" not in names
    assert "orjson" not in locked


_CALLS = '''
import asyncio, json, sys


class Blocked:
    """An environment without orjson, whatever this one has installed."""

    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] == "orjson":
            raise ModuleNotFoundError("No module named 'orjson'", name="orjson")


sys.meta_path.insert(0, Blocked())

import robothor  # noqa: E402,F401 - pins litellm offline before it is imported
import litellm  # noqa: E402
from aiohttp import web  # noqa: E402


def chunk(delta, finish=None):
    body = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    return b"data: " + json.dumps(body).encode() + b"\\n\\n"


async def chat(request):
    if (await request.json()).get("stream"):
        response = web.StreamResponse(headers={"content-type": "text/event-stream"})
        await response.prepare(request)
        for part in (chunk({"role": "assistant", "content": "po"}), chunk({"content": "ng"}),
                     chunk({}, "stop"), b"data: [DONE]\\n\\n"):
            await response.write(part)
        return response
    return web.json_response(
        {"id": "c", "object": "chat.completion", "created": 1, "model": "m",
         "choices": [{"index": 0, "message": {"role": "assistant", "content": "pong"},
                      "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})


async def main():
    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/v1"
    for model in ("openai/m", "openrouter/vendor/m"):
        for stream in (False, True):
            reply = await litellm.acompletion(
                model=model, messages=[{"role": "user", "content": "ping"}],
                api_base=base, api_key="test", stream=stream, num_retries=0, timeout=20)
            if stream:
                text = "".join([c.choices[0].delta.content or "" async for c in reply])
            else:
                text = reply.choices[0].message.content
            print("reply", model, stream, text)
    await runner.cleanup()


asyncio.run(main())
'''


def test_model_calls_work_where_orjson_cannot_be_imported() -> None:
    done = subprocess.run(
        [sys.executable, "-c", _CALLS],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        cwd=ROOT,
    )
    assert done.returncode == 0, done.stderr[-1500:]
    replies = [line for line in done.stdout.splitlines() if line.startswith("reply ")]
    assert len(replies) == 4, done.stdout
    assert all(line.endswith(" pong") for line in replies), replies
