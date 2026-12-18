"""Tests for robothor.engine.utils.textutil.slugify."""

from __future__ import annotations

import pytest

from robothor.engine.utils.textutil import slugify


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hello World", "hello-world"),
        ("Café Déjà Vu", "cafe-deja-vu"),
        ("a---b!!!", "a-b"),
        ("", ""),
        ("   ", ""),
    ],
)
def test_slugify(text, expected):
    assert slugify(text) == expected
