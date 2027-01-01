"""What a person reads while the Assistant works with their files."""

from __future__ import annotations

import pytest

from robothor.engine.assistant_steps import step


@pytest.mark.parametrize(
    ("tool", "labels"),
    [
        (
            "list_chat_files",
            ["Looking at your files", "Looked at your files", "Could not look at your files"],
        ),
        ("get_chat_file", ["Reading a file", "Read a file", "Could not read a file"]),
        ("create_chat_document", ["Making a file", "Made a file", "Could not make a file"]),
    ],
)
def test_a_step_says_what_happens_to_a_file(tool, labels) -> None:
    ends = (None, {"result_preview": "{}"}, {"error": "the file costs.xlsx is damaged"})
    assert [step("1", tool, "", end)["label"] for end in ends] == labels
