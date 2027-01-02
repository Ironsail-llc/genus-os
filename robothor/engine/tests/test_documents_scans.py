"""Scanned pages are read by the instance's own vision model, and by nothing else."""

from __future__ import annotations

import asyncio
import io
import json
from typing import Any

import pytest
from PIL import Image

from bench.documents.corpus import CASES, SCAN_LINES, _canvas, _draw_scan, _page_image
from robothor.engine.documents import DocumentError, read_document

BY_ID = {c.id: c for c in CASES}
WORDS = "\n".join(SCAN_LINES)


def scans() -> Any:
    from robothor.engine.documents import scans

    return scans


class FakeModel:
    """Stands where the local vision model is dialled; keeps what it was sent."""

    def __init__(self, answer: Any = None) -> None:
        self.answer = answer
        self.images: list[Image.Image] = []
        self.max_tokens: list[int] = []

    async def __call__(self, data: bytes, prompt: str, *, timeout: float, max_tokens: int) -> str:
        self.images.append(Image.open(io.BytesIO(data)))
        self.max_tokens.append(max_tokens)
        answer = self.answer(len(self.images)) if callable(self.answer) else self.answer
        if isinstance(answer, Exception):
            raise answer
        return answer if answer is not None else f"{WORDS}\n{scans().END_MARK}"


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> FakeModel:
    from robothor.engine.tools.handlers import images

    fake = FakeModel()
    monkeypatch.setattr(images, "describe_image_bytes", fake)
    return fake


@pytest.fixture(autouse=True)
def instance(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """An instance with a vision model of its own."""
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "example-vision:8b")
    for name in (
        "ROBOTHOR_VISION_REMOTE_MODEL",
        "ROBOTHOR_VISION_URL",
        "ROBOTHOR_INFERENCE_ENDPOINTS",
        "ROBOTHOR_INFERENCE_PROFILE",
        "ROBOTHOR_OLLAMA_URL",
        "OLLAMA_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def endpoint(
    monkeypatch: pytest.MonkeyPatch,
    locality: str | None,
    base_url: str = "https://models.example.com/v1",
) -> None:
    spec = {"id": "box", "base_url": base_url, "models": ["seer"], "supports_images": True}
    if locality is not None:
        spec["locality"] = locality
    monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps([spec]))
    monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "endpoint/box/seer")


class TestReading:
    async def test_the_words_come_back_under_their_page(self, model) -> None:
        raw = BY_ID["scan_between_typed_pages"].build()
        page = read_document(raw, "a.pdf").scanned_pages
        out = await scans().read_scanned_pages(raw, "a.pdf", pages=page)
        assert [(p.page, p.text, p.error, p.complete) for p in out.pages] == [(2, WORDS, "", True)]
        assert out.text == f"[Page 2]\n{WORDS}"
        assert out.model == "example-vision:8b"
        assert out.remaining == []

    async def test_a_picture_file_and_every_sheet_of_a_fax(self, model) -> None:
        out = await scans().read_scanned_pages(BY_ID["picture_png"].build(), "a.png", pages=[1])
        assert out.pages[0].text == WORDS
        raw = BY_ID["picture_multi_page_tiff"].build()
        out = await scans().read_scanned_pages(raw, "a.tiff", pages=[1, 2])
        assert [p.page for p in out.pages] == [1, 2]

    async def test_pages_over_the_limit_are_handed_back(self, model) -> None:
        def draw(c: Any) -> None:
            for _ in range(5):
                _draw_scan(c, SCAN_LINES)
                c.showPage()

        out = await scans().read_scanned_pages(_canvas(draw), "a.pdf", pages=[1, 2, 3, 4, 5])
        assert [p.page for p in out.pages] == [1, 2, 3]
        assert out.remaining == [4, 5]

    async def test_an_answer_cut_short_is_marked(self, model) -> None:
        model.answer = "Cover letter\nName: Al"
        out = await scans().read_scanned_pages(BY_ID["scan_one_page"].build(), "a.pdf", pages=[1])
        assert out.pages[0].complete is False
        assert "may be incomplete" in out.text
        assert model.max_tokens[0] >= 4096

    async def test_one_failed_page_does_not_lose_the_others(self, model) -> None:
        model.answer = lambda n: RuntimeError("busy") if n == 1 else None
        raw = BY_ID["picture_multi_page_tiff"].build()
        out = await scans().read_scanned_pages(raw, "a.tiff", pages=[1, 2])
        assert sorted(bool(p.error) for p in out.pages) == [False, True]
        assert "busy" in out.text

    async def test_a_page_scanned_on_its_side_is_turned(self, model) -> None:
        def draw(c: Any) -> None:
            c.setPageRotation(90)
            _draw_scan(c, SCAN_LINES)

        await scans().read_scanned_pages(_canvas(draw), "a.pdf", pages=[1])
        width, height = model.images[0].size
        assert width > height

    async def test_the_scan_is_sent_not_the_small_logo_before_it(self, model) -> None:
        from reportlab.lib.utils import ImageReader

        def draw(c: Any) -> None:
            c.drawImage(ImageReader(_page_image(["x"], 120, 60)), 10, 10, 60, 30)
            _draw_scan(c, SCAN_LINES)

        await scans().read_scanned_pages(_canvas(draw), "a.pdf", pages=[1])
        assert len(model.images) == 1
        assert model.images[0].size[1] > 500

    async def test_pictures_too_large_to_open_are_not_opened(self, model) -> None:
        out = io.BytesIO()
        Image.new("1", (10_001, 10_001), 1).save(out, format="PDF")
        read = await scans().read_scanned_pages(out.getvalue(), "a.pdf", pages=[1])
        assert "too large to open" in read.pages[0].error
        assert model.images == []

    async def test_pictures_are_never_opened_in_this_process(self, model, monkeypatch) -> None:
        """One page can take over a gigabyte, and the engine serves everybody."""

        def opened(*_a: Any, **_k: Any) -> Any:
            raise AssertionError("decoded in the engine")

        cases = (BY_ID["picture_png"].build(), "a.png"), (BY_ID["scan_one_page"].build(), "a.pdf")
        monkeypatch.setattr(Image.Image, "convert", opened)
        monkeypatch.setattr(Image.Image, "save", opened)
        for raw, name in cases:
            out = await scans().read_scanned_pages(raw, name, pages=[1])
            assert out.pages[0].text == WORDS

    async def test_a_picture_that_never_opens_is_stopped(self, model, monkeypatch) -> None:
        monkeypatch.setattr(scans(), "PICTURE_SECONDS", 0.01)
        with pytest.raises(DocumentError) as err:
            await scans().read_scanned_pages(BY_ID["scan_one_page"].build(), "a.pdf", pages=[1])
        assert err.value.code == "timeout"
        assert model.images == []

    @pytest.mark.parametrize("mode", ["1", "L", "P", "RGB", "RGBA"])
    def test_a_picture_is_made_small_before_anything_else(self, monkeypatch, mode) -> None:
        picture = Image.new("RGB", (6000, 4000), "black")
        picture.paste("white", (0, 0, 3000, 4000))  # the left half
        picture = picture.convert(mode)
        if mode == "RGBA":
            picture.putalpha(Image.new("L", picture.size, 0))  # its colours still count
        picture.getexif()[0x0112] = 6  # lies on its side
        largest = 0
        convert, transpose = Image.Image.convert, Image.Image.transpose

        def watched(real: Any) -> Any:
            def call(image: Image.Image, *args: Any, **kwargs: Any) -> Image.Image:
                nonlocal largest
                largest = max(largest, image.width * image.height)
                return real(image, *args, **kwargs)

            return call

        monkeypatch.setattr(Image.Image, "convert", watched(convert))
        monkeypatch.setattr(Image.Image, "transpose", watched(transpose))
        small = Image.open(io.BytesIO(scans()._jpeg(picture)))
        assert small.size == (1045, 1568)
        light, dark = (convert(small, "L").getpixel((500, y)) for y in (300, 1200))
        assert light > 250 and dark < 5
        assert largest < 6000 * 4000 / 4

    async def test_a_page_stored_in_strips_is_read_whole(self, model) -> None:
        from reportlab.lib.utils import ImageReader

        def draw(c: Any) -> None:
            for i in range(3):
                strip = _page_image([f"strip {i}"], 850, 360)
                c.drawImage(ImageReader(strip), 0, 528 - 264 * i, 612, 264)

        await scans().read_scanned_pages(_canvas(draw), "a.pdf", pages=[1])
        assert len(model.images) == 3

    async def test_a_slow_model_is_stopped(self, model, monkeypatch) -> None:
        from robothor.engine.tools.handlers import images

        async def slow(*_a: Any, **_k: Any) -> str:
            await asyncio.sleep(30)
            return ""

        monkeypatch.setattr(images, "describe_image_bytes", slow)
        raw = BY_ID["scan_one_page"].build()
        out = await scans().read_scanned_pages(raw, "a.pdf", pages=[1], max_seconds=0.05)
        assert "Timeout" in out.pages[0].error

    async def test_a_page_that_is_not_there(self, model) -> None:
        with pytest.raises(DocumentError, match="1 page"):
            await scans().read_scanned_pages(BY_ID["scan_one_page"].build(), "a.pdf", pages=[7])

    async def test_a_format_without_pages(self, model) -> None:
        with pytest.raises(DocumentError, match="PDF"):
            await scans().read_scanned_pages(BY_ID["word_table"].build(), "a.docx", pages=[1])


class TestOwnServersOnly:
    async def refused(self) -> str:
        raw = BY_ID["scan_one_page"].build()
        with pytest.raises(DocumentError) as err:
            await scans().read_scanned_pages(raw, "a.pdf", pages=[1])
        assert err.value.code == "no_vision"
        return str(err.value)

    async def test_a_provider_model_is_never_used(self, model, instance) -> None:
        instance.setenv("ROBOTHOR_VISION_MODEL", "")
        instance.setenv("ROBOTHOR_VISION_REMOTE_MODEL", "openrouter/z-ai/glm-5.3-flash")
        assert "ROBOTHOR_VISION_MODEL" in await self.refused()
        assert model.images == []

    async def test_the_own_model_is_used_even_when_a_provider_one_is_set(
        self, model, instance
    ) -> None:
        instance.setenv("ROBOTHOR_VISION_REMOTE_MODEL", "openrouter/z-ai/glm-5.3-flash")
        raw = BY_ID["scan_one_page"].build()
        out = await scans().read_scanned_pages(raw, "a.pdf", pages=[1])
        assert out.model == "example-vision:8b"

    async def test_a_commercial_endpoint_is_refused(self, model, instance) -> None:
        endpoint(instance, "commercial")
        await self.refused()
        assert model.images == []

    @pytest.mark.parametrize("locality", ["local", "self_hosted_cloud"])
    async def test_the_operators_own_endpoint_is_used(self, model, instance, locality) -> None:
        endpoint(instance, locality)
        raw = BY_ID["scan_one_page"].build()
        out = await scans().read_scanned_pages(raw, "a.pdf", pages=[1])
        assert out.pages[0].text == WORDS

    @pytest.mark.parametrize(
        ("url", "used"),
        [
            ("http://127.0.0.1:8000/v1", True),
            ("http://vision:8000/v1", True),
            ("http://vision.models.svc:8000/v1", True),
            ("https://api.example.com/v1", False),
        ],
    )
    async def test_an_undeclared_address_must_be_on_the_own_network(
        self, model, instance, url, used
    ) -> None:
        instance.setenv("ROBOTHOR_VISION_URL", url)
        if used:
            raw = BY_ID["scan_one_page"].build()
            assert (await scans().read_scanned_pages(raw, "a.pdf", pages=[1])).pages[0].text
        else:
            assert "self_hosted_cloud" in await self.refused()

    @pytest.mark.parametrize("locality", [None, "", "somewhere"])
    async def test_an_outside_endpoint_that_does_not_say_whose_it_is(
        self, model, instance, locality
    ) -> None:
        """The registry guesses "self-hosted" for these; a guess is not enough here."""
        endpoint(instance, locality)
        assert "locality" in await self.refused()
        assert model.images == []

    @pytest.mark.parametrize(
        ("url", "declared", "used"),
        [
            ("http://192.168.1.20:11434", None, True),
            ("http://ollama:11434", None, True),
            ("http://134744072:11434", None, False),
            ("http://0x8080808:11434", None, False),
            ("https://ollama.example.com", None, False),
            ("http://[2001:4860:4860::8888]:11434", None, False),
            ("https://ollama.example.com", "self_hosted_cloud", True),
            ("https://ollama.example.com", "commercial", False),
        ],
    )
    async def test_ollama_must_be_the_operators_too(
        self, model, instance, url, declared, used
    ) -> None:
        if declared:
            endpoint(instance, declared, f"{url}/v1")
        instance.setenv("ROBOTHOR_VISION_MODEL", "example-vision:8b")
        instance.setenv("ROBOTHOR_OLLAMA_URL", url)
        if used:
            raw = BY_ID["scan_one_page"].build()
            assert (await scans().read_scanned_pages(raw, "a.pdf", pages=[1])).pages[0].text
        else:
            await self.refused()
            assert model.images == []

    @pytest.mark.parametrize(
        "name",
        [
            "example-vision:235b-cloud",
            "example-vision:235B-Cloud",
            "example-vision:cloud",
            "endpoint/box/seer:8b-cloud",
        ],
    )
    async def test_a_model_that_ollama_runs_elsewhere_is_refused(
        self, model, instance, name
    ) -> None:
        """Ollama on this machine hands a -cloud model's input to its own servers."""
        endpoint(instance, "local", "http://127.0.0.1:11434/v1")
        instance.setenv("ROBOTHOR_VISION_MODEL", name)
        assert "cloud" in await self.refused()
        assert model.images == []


async def test_the_local_call_can_ask_for_a_whole_page(monkeypatch) -> None:
    """A dense page does not fit in the 1,024 tokens a description gets."""
    import httpx

    from robothor.engine.tools.handlers import images

    sent: list[dict[str, Any]] = []

    async def post(self: Any, url: str, **kw: Any) -> httpx.Response:
        sent.append(kw["json"])
        return httpx.Response(
            200, json={"message": {"content": "ok"}}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    await images.describe_image_bytes(b"x", "q")
    await images.describe_image_bytes(b"x", "q", max_tokens=4096)
    assert [s["options"]["num_predict"] for s in sent] == [1024, 4096]
