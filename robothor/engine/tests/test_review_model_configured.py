"""The judge and the buddy critic grade on a model the instance configured.

The built-in review model is an outside one. It applies only to an instance
that configures nothing at all; a tier, a fleet default or a last-resort model
each come before it, so run traces go to no provider the operator did not name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from robothor.engine import buddy_critic, judge

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


@pytest.fixture(autouse=True)
def manifests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An instance whose manifests live outside the installed package."""
    directory = tmp_path / "manifests"
    directory.mkdir()
    packaged = tmp_path / "packaged"
    packaged.mkdir()
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ROBOTHOR_MANIFEST_DIR", str(directory))
    monkeypatch.delenv("ROBOTHOR_LAST_RESORT_MODEL", raising=False)
    monkeypatch.setattr(buddy_critic, "AGENTS_DIR", packaged)
    monkeypatch.setattr(buddy_critic, "_review_model_cache", None)
    return directory


CHAINS = pytest.mark.parametrize(
    "chain", [judge.judge_chain, buddy_critic.review_chain], ids=["judge", "buddy"]
)


@CHAINS
def test_the_last_resort_model_is_the_only_one_dialed(
    chain: Callable[[], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ROBOTHOR_LAST_RESORT_MODEL", "ollama_chat/example:8b")
    assert chain() == ["ollama_chat/example:8b"]


@CHAINS
def test_the_fleet_primary_comes_before_the_built_in(
    chain: Callable[[], list[str]], manifests: Path
) -> None:
    (manifests / "_defaults.yaml").write_text("model:\n  primary: endpoint/box/alpha\n")
    assert chain() == ["endpoint/box/alpha"]


@CHAINS
def test_a_review_tier_comes_before_the_fleet_primary(
    chain: Callable[[], list[str]], manifests: Path
) -> None:
    (manifests / "_defaults.yaml").write_text(
        "model:\n  primary: endpoint/box/alpha\n"
        "models:\n  tiers:\n    reasoning: endpoint/box/grader\n"
    )
    assert chain() == ["endpoint/box/grader"]


def test_an_instance_that_configures_nothing_keeps_the_built_in() -> None:
    assert judge.judge_chain() == [judge.JUDGE_MODEL]
    assert buddy_critic.review_chain() == [buddy_critic.DEFAULT_REVIEW_MODEL]
