"""The value and subject patterns stay fast on long runs of whitespace.

Both read remembered text, which a caller controls. A pattern that lets two
adjacent parts both consume the same spaces backtracks quadratically on a long
run of them.
"""

from __future__ import annotations

import time

from robothor.memory import conflicts

SPACES = " " * 40_000


def _timed(fn, *args):
    start = time.perf_counter()
    out = fn(*args)
    return out, time.perf_counter() - start


def test_cutting_a_value_is_fast_on_a_long_run_of_spaces() -> None:
    out, took = _timed(conflicts._cut_value, f"Lisbon{SPACES}x")
    assert out.startswith("Lisbon") and took < 0.5


def test_a_generic_subject_is_fast_on_a_long_run_of_spaces() -> None:
    # The second line makes the match fail, which is when it backtracked.
    match, took = _timed(conflicts._GENERIC_SUBJECT.match, f"a {SPACES}\nx")
    assert match is None and took < 0.5


def test_the_value_still_stops_where_it_did() -> None:
    assert conflicts._cut_value("the Lisbon office since March") == "Lisbon office"
    assert conflicts._cut_value("Lisbon , for now") == "Lisbon"
    assert conflicts._cut_value("Lisbon. Then Porto") == "Lisbon"


def test_generic_subjects_are_still_recognised() -> None:
    assert conflicts._GENERIC_SUBJECT.match("the new manager")
    assert conflicts._GENERIC_SUBJECT.match("They")
    assert not conflicts._GENERIC_SUBJECT.match("Alice Moreno")
