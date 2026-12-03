"""The benchmark's extract ingest carries its own transcript shape.

It must keep working when conversation ingest changes how it reads a
conversation: nothing here may be borrowed from that module.
"""

from __future__ import annotations

from datetime import UTC, datetime

from robothor.memory import conversation_ingest
from robothor.memory import eval_bench as eb
from robothor.memory import eval_bench_data as bd


def _turns(n: int) -> tuple[bd.BenchTurn, ...]:
    t = datetime(2023, 1, 1, tzinfo=UTC)
    return tuple(bd.BenchTurn("user" if i % 2 == 0 else "assistant", f"m{i}", t) for i in range(n))


def test_extract_windows_and_roles_need_nothing_from_conversation_ingest(monkeypatch) -> None:
    monkeypatch.delattr(conversation_ingest, "MAX_TRANSCRIPT_MESSAGES", raising=False)
    monkeypatch.delattr(conversation_ingest, "role_transcripts", raising=False)
    windows = eb.transcript_windows(_turns(45))
    assert [len(w) for w in windows] == [eb.TRANSCRIPT_WINDOW, eb.TRANSCRIPT_WINDOW, 5]
    roles = eb.role_transcripts(windows[2])
    assert roles == {
        "user": "User: m40\nUser: m42\nUser: m44",
        "assistant": "Assistant: m41\nAssistant: m43",
    }


def test_an_empty_turn_is_left_out_of_a_role_transcript() -> None:
    window = [{"role": "user", "content": ""}, {"role": "user", "content": "hi"}]
    assert eb.role_transcripts(window) == {"user": "User: hi", "assistant": ""}
