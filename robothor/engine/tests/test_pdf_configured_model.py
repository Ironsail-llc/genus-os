"""``analyze_pdf`` asks the instance's configured models, never one named in code.

A PDF is often the most sensitive thing an agent reads, so which provider sees
it is the operator's decision. The text question goes to the fleet's own chain
and a scanned page to the instance's vision backend; with neither, the tool
says so and sends the document nowhere.
"""

from __future__ import annotations

import asyncio
import base64
import io
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from PIL import Image

from robothor.engine import vision_fallback
from robothor.engine.tests.test_file_extract import make_pdf_bytes
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers import images, pdf

if TYPE_CHECKING:
    from pathlib import Path

#: A model the registry declares ``accepts_images``.
VISION_MODEL = "openrouter/z-ai/glm-5.3-flash"


def _response(text: str) -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=800, completion_tokens=12),
    )


class FakeProvider:
    """Answers every model except those in ``answers`` mapped to something else."""

    def __init__(self, **answers: Any) -> None:
        self.calls: list[dict[str, Any]] = []
        self.answers: dict[str, Any] = answers

    async def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        answer = self.answers.get(kwargs["model"], "an answer")
        if isinstance(answer, Exception):
            raise answer
        return _response(answer)

    @property
    def models(self) -> list[str]:
        return [c["model"] for c in self.calls]


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    """Every road out of the tool to a model provider, recorded."""
    fake = FakeProvider()
    monkeypatch.setattr(pdf, "pooled_acompletion", fake)
    monkeypatch.setattr(vision_fallback, "pooled_acompletion", fake)
    return fake


@pytest.fixture(autouse=True)
def instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An instance that configures nothing; a test adds what it needs."""
    manifests = tmp_path / "manifests"
    manifests.mkdir()
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ROBOTHOR_MANIFEST_DIR", str(manifests))
    monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "")
    monkeypatch.delenv("ROBOTHOR_VISION_REMOTE_MODEL", raising=False)
    monkeypatch.delenv("ROBOTHOR_LAST_RESORT_MODEL", raising=False)
    return manifests


def _text_pdf(tmp_path: Path) -> None:
    (tmp_path / "doc.pdf").write_bytes(make_pdf_bytes("Total due is 42"))


def _scanned_pdf(tmp_path: Path, pages: int = 1) -> None:
    scans = [Image.new("RGB", (400, 500), (200, 40 * i, 90)) for i in range(pages)]
    scans[0].save(tmp_path / "doc.pdf", save_all=True, append_images=scans[1:])


def _spoil_scans(tmp_path: Path, *numbers: int) -> None:
    """Overwrite the image stream on the given pages with bytes no decoder reads."""
    import pypdf
    from pypdf.generic import NameObject

    writer = pypdf.PdfWriter(clone_from=str(tmp_path / "doc.pdf"))
    for number in numbers:
        xobjects = writer.pages[number - 1]["/Resources"]["/XObject"]
        for ref in xobjects.values():
            scan = ref.get_object()
            scan[NameObject("/Filter")] = NameObject("/DCTDecode")
            scan._data = b"not a jpeg " * 40
    writer.write(str(tmp_path / "doc.pdf"))


async def _analyze(tmp_path: Path, **args: Any) -> dict[str, Any]:
    ctx = ToolContext(workspace=str(tmp_path))
    return await pdf.HANDLERS["analyze_pdf"]({"path": "doc.pdf", **args}, ctx)


class TestAQuestionOverExtractedText:
    async def test_goes_to_the_fleet_primary(self, tmp_path, instance, provider):
        (instance / "_defaults.yaml").write_text("model:\n  primary: endpoint/box/alpha\n")
        _text_pdf(tmp_path)

        out = await _analyze(tmp_path, query="What is due?")

        assert provider.models == ["endpoint/box/alpha"]
        assert out["ai_analysis"] == "an answer"
        assert "Total due is 42" in out["text_content"]

    async def test_the_last_resort_model_alone_is_enough(self, tmp_path, provider, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_LAST_RESORT_MODEL", "ollama_chat/example:8b")
        _text_pdf(tmp_path)

        out = await _analyze(tmp_path, query="What is due?")

        assert provider.models == ["ollama_chat/example:8b"]
        assert out["ai_analysis"] == "an answer"

    @pytest.mark.parametrize("first", [RuntimeError("down"), ""])
    async def test_walks_past_a_model_that_fails_or_says_nothing(
        self, tmp_path, instance, provider, first
    ):
        (instance / "_defaults.yaml").write_text(
            "model:\n  primary: endpoint/box/alpha\n  fallbacks: [endpoint/box/beta]\n"
        )
        provider.answers["endpoint/box/alpha"] = first
        _text_pdf(tmp_path)

        out = await _analyze(tmp_path, query="What is due?")

        assert provider.models == ["endpoint/box/alpha", "endpoint/box/beta"]
        assert out["ai_analysis"] == "an answer"

    async def test_a_hung_model_leaves_time_for_the_next(
        self, tmp_path, instance, monkeypatch, provider
    ):
        (instance / "_defaults.yaml").write_text(
            "model:\n  primary: endpoint/box/alpha\n  fallbacks: [endpoint/box/beta]\n"
        )

        async def hangs_on_alpha(**kwargs: Any) -> Any:
            if kwargs["model"].endswith("alpha"):
                await asyncio.sleep(10)
            return await provider(**kwargs)

        monkeypatch.setattr(pdf, "pooled_acompletion", hangs_on_alpha)
        monkeypatch.setattr(pdf, "MODEL_BUDGET_SECONDS", 1.0)
        _text_pdf(tmp_path)

        # No clock around the whole call: whichever test runs first also pays for
        # importing the model client. Without a budget, alpha answers and this fails.
        out = await _analyze(tmp_path, query="What is due?")

        assert out["ai_analysis"] == "an answer"
        assert provider.models == ["endpoint/box/beta"]

    async def test_with_no_model_the_text_comes_back_and_nothing_is_dialed(
        self, tmp_path, provider
    ):
        _text_pdf(tmp_path)

        out = await _analyze(tmp_path, query="What is due?")

        assert provider.calls == []
        assert "Total due is 42" in out["text_content"]
        assert "no model is configured" in out["ai_analysis_error"]
        assert "ai_analysis" not in out


class TestAScannedPdf:
    async def test_goes_to_the_configured_remote_vision_model(
        self, tmp_path, provider, monkeypatch
    ):
        monkeypatch.setenv("ROBOTHOR_VISION_REMOTE_MODEL", VISION_MODEL)
        _scanned_pdf(tmp_path, pages=2)

        out = await _analyze(tmp_path, query="What does it say?")

        assert provider.models == [VISION_MODEL, VISION_MODEL]
        assert "[Page 1]" in out["ai_analysis"] and "[Page 2]" in out["ai_analysis"]
        assert out["model"] == VISION_MODEL
        assert out["cost_usd"] > 0

    async def test_the_page_is_sent_as_the_image_type_it_is_labeled(
        self, tmp_path, provider, monkeypatch
    ):
        """A strict provider refuses bytes whose type is not the declared one."""
        monkeypatch.setenv("ROBOTHOR_VISION_REMOTE_MODEL", VISION_MODEL)
        _scanned_pdf(tmp_path)

        await _analyze(tmp_path)

        content = provider.calls[0]["messages"][-1]["content"]
        url = next(b for b in content if b["type"] == "image_url")["image_url"]["url"]
        header, _, payload = url.partition(",")
        with Image.open(io.BytesIO(base64.b64decode(payload))) as sent:
            assert header == f"data:image/{(sent.format or '').lower()};base64"

    async def test_one_unreadable_page_does_not_lose_the_others(
        self, tmp_path, provider, monkeypatch
    ):
        monkeypatch.setenv("ROBOTHOR_VISION_REMOTE_MODEL", VISION_MODEL)
        _scanned_pdf(tmp_path, pages=2)
        replies = iter([RuntimeError("provider hiccup"), _response("second page")])

        async def flaky(**_kwargs: Any) -> Any:
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(vision_fallback, "pooled_acompletion", flaky)

        out = await _analyze(tmp_path)

        assert "second page" in out["ai_analysis"]
        assert "provider hiccup" in out["ai_analysis"]

    async def test_a_page_that_cannot_be_decoded_does_not_lose_the_others(
        self, tmp_path, provider, monkeypatch
    ):
        monkeypatch.setenv("ROBOTHOR_VISION_REMOTE_MODEL", VISION_MODEL)
        _scanned_pdf(tmp_path, pages=3)
        _spoil_scans(tmp_path, 2)

        out = await _analyze(tmp_path)

        assert "error" not in out
        assert len(provider.calls) == 2
        assert "[Page 1]\nan answer" in out["ai_analysis"]
        assert "[Page 2]\n(not read: " in out["ai_analysis"]
        assert "[Page 3]\nan answer" in out["ai_analysis"]

    async def test_when_no_page_can_be_decoded_the_error_blames_the_file_not_the_model(
        self, tmp_path, provider, monkeypatch
    ):
        monkeypatch.setenv("ROBOTHOR_VISION_REMOTE_MODEL", VISION_MODEL)
        _scanned_pdf(tmp_path, pages=2)
        _spoil_scans(tmp_path, 1, 2)

        out = await _analyze(tmp_path)

        assert provider.calls == []
        assert out["pages_analyzed"] == 0
        assert "could not be decoded" in out["error"]

    async def test_uses_the_local_vision_model_when_that_is_what_is_configured(
        self, tmp_path, provider, monkeypatch
    ):
        monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "example-vlm:7b")

        async def local(_data: bytes, _prompt: str = "", *, timeout: float = 0) -> str:
            return "read locally"

        monkeypatch.setattr(images, "describe_image_bytes", local)
        _scanned_pdf(tmp_path)

        out = await _analyze(tmp_path)

        assert "read locally" in out["ai_analysis"]
        assert out["model"] == "example-vlm:7b"
        assert provider.calls == []

    async def test_with_no_vision_model_it_refuses_and_names_the_setting(self, tmp_path, provider):
        _scanned_pdf(tmp_path)

        out = await _analyze(tmp_path)

        assert provider.calls == []
        assert "ROBOTHOR_VISION_REMOTE_MODEL" in out["error"]
        assert "ai_analysis" not in out

    async def test_a_local_model_that_is_not_there_names_the_remote_setting(
        self, tmp_path, provider, monkeypatch
    ):
        """The local setting has a default, so "configured nothing" fails here."""
        monkeypatch.delenv("ROBOTHOR_VISION_MODEL")

        async def absent(_data: bytes, _prompt: str = "", *, timeout: float = 0) -> str:
            raise ConnectionError("connection refused")

        monkeypatch.setattr(images, "describe_image_bytes", absent)
        _scanned_pdf(tmp_path)

        out = await _analyze(tmp_path)

        assert provider.calls == []
        assert "connection refused" in out["error"]
        assert "ROBOTHOR_VISION_REMOTE_MODEL" in out["error"]

    async def test_a_model_not_declared_to_see_is_refused(self, tmp_path, provider, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_VISION_REMOTE_MODEL", "openrouter/example/undeclared")
        _scanned_pdf(tmp_path)

        out = await _analyze(tmp_path)

        assert provider.calls == []
        assert "openrouter/example/undeclared" in out["error"]
        assert "accepts_images" in out["error"]
