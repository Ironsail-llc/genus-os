"""Read a document in a child process that can be stopped.

The reader checks its deadline between blocks, but a hostile page can keep a
parser busy inside one, and a thread cannot be cancelled. A process can. It
also gets a memory limit of its own (on Linux) and none of the engine's
environment, where the secrets are.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from robothor.engine.documents.package import MAX_FILE_BYTES, DocumentError
from robothor.engine.documents.reader import (
    DEFAULT_MAX_SECONDS,
    DEFAULT_PART_CHARS,
    DocumentPart,
    read_document,
)

__all__ = ["read_document_isolated"]

#: Address space of the child. A Word file with 300 MB of text in it takes 420 MB,
#: a 25 MB spreadsheet 150 MB. The bridge has 2 GB for itself and two of these.
MAX_MEMORY_BYTES = 640 * 1024 * 1024


def child_env() -> dict[str, str]:
    """What the child needs to start, and nothing else."""
    return {
        "PATH": os.defpath,
        "PYTHONPATH": str(Path(__file__).resolve().parents[3]),
        "PYTHONIOENCODING": "utf-8",
        # Else numpy, which openpyxl imports, takes address space for each processor.
        "OPENBLAS_NUM_THREADS": "1",
    }


def read_document_isolated(
    raw: bytes,
    name: str = "",
    *,
    cursor: str | None = None,
    max_chars: int = DEFAULT_PART_CHARS,
    allow_macros: bool = False,
    max_seconds: float = DEFAULT_MAX_SECONDS,
) -> DocumentPart:
    """:func:`read_document`, stopped for certain after ``max_seconds``."""
    if len(raw) > MAX_FILE_BYTES:  # do not hand it to a child only to hear that
        return read_document(raw, name)
    request = {
        "name": name,
        "cursor": cursor,
        "max_chars": max_chars,
        "allow_macros": allow_macros,
        "max_seconds": max_seconds,
    }
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, the document on stdin
            [sys.executable, "-m", "robothor.engine.documents.isolated"],
            input=json.dumps(request).encode() + b"\n" + raw,
            capture_output=True,
            timeout=max_seconds,
            env=child_env(),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DocumentError(
            "timeout", f"reading took longer than {max_seconds:g} seconds and was stopped"
        ) from exc
    try:
        answer = json.loads(done.stdout)
    except ValueError as exc:
        raise DocumentError(
            "corrupt", "the reader stopped on this file; it may be damaged or too large"
        ) from exc
    if "code" in answer:
        raise DocumentError(answer["code"], answer["message"])
    return DocumentPart(**answer)


def _limit_memory(most: int) -> None:
    if sys.platform != "linux":  # macOS accepts the call and ignores it
        return
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (most, most))


def main() -> None:
    _limit_memory(MAX_MEMORY_BYTES)
    request: dict[str, Any] = json.loads(sys.stdin.buffer.readline())
    raw = sys.stdin.buffer.read()
    try:
        answer = dataclasses.asdict(read_document(raw, request.pop("name"), **request))
    except DocumentError as exc:
        answer = {"code": exc.code, "message": str(exc)}
    sys.stdout.write(json.dumps(answer))


if __name__ == "__main__":
    main()
