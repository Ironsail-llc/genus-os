"""Read the pages that are pictures, on the operator's own servers only.

The vision model is the one ``view_image`` asks first: ``ROBOTHOR_VISION_MODEL``
on this instance's Ollama or on an endpoint the operator runs. The model set in
``ROBOTHOR_VISION_REMOTE_MODEL`` belongs to a provider and is never used here,
because a scanned document is often the most private thing an agent reads.
"""

from __future__ import annotations

import asyncio
import io
import re
import warnings
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from robothor.engine.documents.package import DocumentError, detect_format
from robothor.engine.documents.pictures import MAX_PIXELS, open_picture

__all__ = ["ScanReading", "ScannedPage", "read_scanned_pages"]

#: Pages read in one call, side by side, as ``analyze_pdf`` does.
MAX_PAGES_PER_CALL = 3
#: Inside the default 120 s tool timeout.
DEFAULT_MAX_SECONDS = 90.0
#: Room for a dense page of text.
PAGE_TOKENS = 4_096
#: Pictures of one page that are read: a page may be stored as strips.
MAX_STRIPS = 6

#: The model writes this last. Without it, the answer was cut short.
END_MARK = "[END OF PAGE]"

PROMPT = (
    "This is a scanned page. Write out all of its text exactly as it stands, in reading "
    "order. Keep the line breaks. Write a table one row per line with a tab between cells. "
    "Write [unreadable] for a word you cannot read; never guess a word or a number. Add no "
    f"comment of your own. When everything is written, end with the line {END_MARK}"
)


@dataclass(frozen=True)
class ScannedPage:
    page: int
    text: str = ""
    #: Why the page was not read.
    error: str = ""
    #: False when the model stopped before the end of the page.
    complete: bool = True


@dataclass(frozen=True)
class ScanReading:
    pages: list[ScannedPage]
    model: str
    #: Pages asked for and not read in this call; ask for them next.
    remaining: list[int] = field(default_factory=list)

    @property
    def text(self) -> str:
        """Every page under its number, each failure said in its place."""
        out = []
        for page in self.pages:
            body = page.text or f"(not read: {page.error})"
            if page.text and not page.complete:
                body += "\n(the end of this page may be incomplete)"
            out.append(f"[Page {page.page}]\n{body}")
        return "\n\n".join(out)


def _is_own(url: str) -> bool:
    """Whether an address is the operator's: declared so, or unable to be a provider."""
    from robothor.engine.endpoints import Locality, get_endpoints, is_local_network_url

    address = urlparse(url)
    host = (address.hostname or "").lower()
    declared = {
        e.locality
        for e in get_endpoints().values()
        if e.locality_declared and urlparse(e.base_url).netloc == address.netloc
    }
    if declared:
        return Locality.COMMERCIAL not in declared
    return bool(host) and (
        is_local_network_url(url)
        or bool(re.fullmatch(r"[a-z][a-z0-9_-]*", host))  # a number would be an address
        or host.endswith((".svc", ".cluster.local", ".internal"))
    )


def own_vision_model() -> str:
    """The configured vision model, once it is known to run on the operator's side."""
    from robothor.engine.endpoints import vision_endpoint_config
    from robothor.engine.vision_fallback import configured_local_model
    from robothor.settings import get_settings

    model = configured_local_model()
    endpoint = vision_endpoint_config(model)
    if endpoint is None and not model:
        raise DocumentError(
            "no_vision",
            "scanned pages need a vision model on your own server; set ROBOTHOR_VISION_MODEL",
        )
    url, asked = endpoint[:2] if endpoint else (get_settings().ollama.base_url, model)
    if re.search(r":(.*-)?cloud$", asked, re.IGNORECASE):
        raise DocumentError(
            "no_vision",
            f"Ollama runs {asked} on its own cloud servers, so the scanned pages were not "
            "sent to it; set ROBOTHOR_VISION_MODEL to a model that runs on yours",
        )
    if not _is_own(url):
        raise DocumentError(
            "no_vision",
            "the configured vision model is not known to be on your own servers, so the "
            "scanned pages were not sent to it; if it is yours, declare its endpoint with the "
            "locality self_hosted_cloud",
        )
    return model or asked


# ── Pictures out of the file ─────────────────────────────────────────


def _jpeg(image: Any, rotation: int = 0) -> bytes:
    """Upright, at the size the vision tools send, in a format every model reads."""
    from PIL import ImageOps

    from robothor.engine.tools.handlers.images import MAX_DIMENSION

    upright = ImageOps.exif_transpose(image).convert("RGB")
    if rotation % 360:
        upright = upright.rotate(-rotation, expand=True)
    upright.thumbnail((MAX_DIMENSION, MAX_DIMENSION))
    out = io.BytesIO()
    upright.save(out, format="JPEG", quality=90)
    return out.getvalue()


def _pdf_page(page: Any) -> list[bytes]:
    """The page's scan: its largest picture, and others of a like size (strips)."""
    from robothor.engine.documents.pdf import page_pictures, picture_pixels

    resources = page.get("/Resources")
    if picture_pixels(resources) > MAX_PIXELS:
        raise ValueError("the pictures on this page are too large to open")
    opened = (p.decode_as_image() for p in page_pictures(resources))
    found = [image for image in opened if image is not None]
    if not found:
        raise ValueError("no picture on this page")
    largest = max(i.width * i.height for i in found)
    strips = [i for i in found if i.width * i.height * 4 >= largest]
    if len(strips) > MAX_STRIPS:
        raise ValueError(f"the page is stored in more than {MAX_STRIPS} pieces")
    return [_jpeg(i, page.rotation) for i in strips]


def _page_pictures(raw: bytes, name: str, pages: list[int]) -> dict[int, list[bytes] | Exception]:
    """The pictures of each page, or why there are none. Blocking: run in a thread."""
    kind = detect_format(raw, name)
    found: dict[int, list[bytes] | Exception] = {}
    if kind == "pdf":
        from robothor.engine.documents.pdf import open_reader

        reader = open_reader(raw)
        total = len(reader.pages)
    elif kind == "image":
        total = len(open_picture(raw).sections)
    else:
        raise DocumentError("unsupported", "only a PDF or a picture has scanned pages")
    if any(not 1 <= p <= total for p in pages):
        raise DocumentError("unsupported", f"the file has {total} page{'s' if total != 1 else ''}")
    for number in pages:
        try:
            if kind == "pdf":
                found[number] = _pdf_page(reader.pages[number - 1])
            else:
                found[number] = [_frame(raw, number - 1)]
        except Exception as exc:  # noqa: BLE001 - one bad page must not lose the others
            found[number] = exc
    return found


def _frame(raw: bytes, index: int) -> bytes:
    from PIL import Image

    with warnings.catch_warnings():
        # open_picture has already checked the size.
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(raw)) as image:
            image.seek(index)
            if image.width * image.height > MAX_PIXELS:
                raise ValueError("the picture has too many pixels to open")
            return _jpeg(image)


# ── Reading them ─────────────────────────────────────────────────────


async def _read_page(
    number: int, pictures: list[bytes] | Exception, max_seconds: float
) -> ScannedPage:
    from robothor.engine.tools.handlers.images import describe_image_bytes
    from robothor.engine.vision_fallback import safe_backend_message

    if isinstance(pictures, Exception):
        return ScannedPage(number, error=safe_backend_message(pictures))
    texts: list[str] = []
    complete = True
    try:
        async with asyncio.timeout(max_seconds):
            for picture in pictures:
                answer = await describe_image_bytes(
                    picture, PROMPT, timeout=max_seconds, max_tokens=PAGE_TOKENS
                )
                body, mark, _ = answer.rpartition(END_MARK)
                complete = complete and bool(mark)
                texts.append((body if mark else answer).strip())
    except Exception as exc:  # noqa: BLE001 - reported under the page's number
        why = f"{type(exc).__name__}: {safe_backend_message(exc)}".rstrip(": ")
        return ScannedPage(number, error=why)
    text = "\n".join(t for t in texts if t)
    if not text:
        return ScannedPage(number, error="the vision model found no text")
    return ScannedPage(number, text, complete=complete)


async def read_scanned_pages(
    raw: bytes,
    name: str = "",
    *,
    pages: list[int],
    max_seconds: float = DEFAULT_MAX_SECONDS,
) -> ScanReading:
    """The words on ``pages`` (1-based), as the instance's own vision model reads them.

    ``pages`` is what :func:`read_document` returned as ``scanned_pages``. At
    most three are read in one call; the rest come back as ``remaining``.
    Raises :class:`DocumentError` with the code ``no_vision`` when no model of
    the operator's own is configured.
    """
    wanted = sorted(set(pages))
    model = await asyncio.to_thread(own_vision_model)
    now, later = wanted[:MAX_PAGES_PER_CALL], wanted[MAX_PAGES_PER_CALL:]
    pictures = await asyncio.to_thread(_page_pictures, raw, name, now)
    read = await asyncio.gather(*(_read_page(n, pictures[n], max_seconds) for n in now))
    return ScanReading(list(read), model, later)
