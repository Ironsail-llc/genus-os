"""A picture of a document: nothing to read here, but every page is accounted for."""

from __future__ import annotations

import io
import warnings
from functools import partial
from typing import TYPE_CHECKING

from robothor.engine.documents.blocks import Block, Section, Source, count
from robothor.engine.documents.package import DocumentError

if TYPE_CHECKING:
    from collections.abc import Iterator

#: About A4 at 1,000 dots per inch.
MAX_PIXELS = 100_000_000

SCAN_NOTICE = "(scanned page: a picture, its words are not in the file)"


def scan_block(page: int, text: str = "") -> Block:
    body = f"{text}\n{SCAN_NOTICE}" if text else SCAN_NOTICE
    return Block(f"[Page {page}]\n{body}", sep="\n\n", where=f"page {page}", kind="scan", page=page)


def open_picture(raw: bytes) -> Source:
    from PIL import Image

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                width, height = image.size
                frames = getattr(image, "n_frames", 1) if image.format == "TIFF" else 1
    except Image.DecompressionBombError as exc:
        raise DocumentError("too_large", "the picture has too many pixels to open") from exc
    except Exception as exc:  # noqa: BLE001 - decoders raise many types on a bad file
        raise DocumentError("corrupt", "the picture is damaged") from exc
    if width * height > MAX_PIXELS:
        raise DocumentError("too_large", "the picture has too many pixels to open")

    def blocks(page: int) -> Iterator[Block]:
        yield scan_block(page)

    return Source(
        [Section(partial(blocks, n)) for n in range(1, frames + 1)], count(frames, "page")
    )
