"""Text out of the document formats an operator actually sends.

One answer for both readers: ``read_file`` (a path the agent was pointed at)
and the Telegram intake (bytes the operator attached). Before this module,
``read_file`` died with a UTF-8 decode error on any binary file and the intake
extracted PDF and nothing else, so a Word document, a spreadsheet or a deck
reached the agent as a path it could not open.

Every parsing library is imported lazily, inside the function that needs it.
An install without one gets :class:`ExtractorUnavailableError` naming the package
to install — never an ImportError at module import, which would take
``read_file`` down for plain text too.

The formats themselves are read in :mod:`robothor.engine.documents`, whose
``read_document`` also returns a long file part by part. This module is the
one-shot entry: one text, cut at a budget.

**Extraction has a budget.** Callers pass the number of characters they will
actually show (``max_chars``), and every extractor stops walking the document
— pages, paragraphs, slides, sheets, rows — once that much text is in hand.
The work runs on a worker thread that a tool timeout cannot cancel, so a
1,000-page PDF must not be parsed whole to return its first twenty pages.
Text cut by the budget ends with :data:`STOPPED_EARLY`.
"""

from __future__ import annotations

import mimetypes
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from robothor.engine.documents.blocks import Block

__all__ = [
    "STOPPED_EARLY",
    "XLSX_MAX_ROWS_PER_SHEET",
    "ExtractionError",
    "ExtractorUnavailableError",
    "binary_summary",
    "describe_bytes",
    "document_kind",
    "extract_bytes",
    "extract_path",
    "looks_binary",
]

#: Rows quoted per worksheet. A spreadsheet with a million rows would
#: otherwise be rendered whole only to be cut at the caller's character cap.
XLSX_MAX_ROWS_PER_SHEET = 2_000

#: Start of the note that ends a text cut by the caller's ``max_chars``.
STOPPED_EARLY = "[... extraction stopped at"

#: How long the ``pdftotext`` fallback may run on one file.
_PDFTOTEXT_TIMEOUT_S = 60

_PDF_NO_TEXT = "[PDF: no extractable text (may be image-based)]"

_SUFFIX_KIND = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".docm": "docx",
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".pptx": "pptx",
    ".pptm": "pptx",
}

_MIME_KIND = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-word.document.macroenabled.12": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-excel.sheet.macroenabled.12": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.ms-powerpoint.presentation.macroenabled.12": "pptx",
}

_PACKAGE = {"docx": "python-docx", "xlsx": "openpyxl", "pptx": "python-pptx"}


class ExtractionError(Exception):
    """The file could not be turned into text (corrupt, encrypted, ...)."""


class ExtractorUnavailableError(ExtractionError):
    """The library this format needs is not installed."""


def document_kind(suffix: str, mime: str = "") -> str | None:
    """``"pdf"``, ``"docx"``, ``"xlsx"``, ``"pptx"`` or None.

    Suffix first — it is the sender's own label — then MIME, for the
    platforms that report a type and a name without an extension.
    """
    kind = _SUFFIX_KIND.get((suffix or "").lower())
    if kind:
        return kind
    return _MIME_KIND.get((mime or "").strip().lower())


def extract_bytes(raw: bytes, kind: str, *, max_chars: int | None = None) -> str:
    """The text of a document of ``kind``. Raises :class:`ExtractionError`.

    With ``max_chars``, reading stops once that many characters are in hand;
    the text is cut there and ends with a :data:`STOPPED_EARLY` note.
    """
    extractor = _EXTRACTORS.get(kind)
    if extractor is None:
        raise ExtractionError(f"no text extractor for {kind!r} files")
    try:
        return extractor(raw, max_chars)
    except ExtractionError:
        raise
    except Exception as exc:  # noqa: BLE001 - every parser has its own error zoo
        raise ExtractionError(f"could not read this {kind} file: {exc}") from exc


def extract_path(path: Path, kind: str, *, max_chars: int | None = None) -> str:
    """:func:`extract_bytes` on a file on disk."""
    return extract_bytes(Path(path).read_bytes(), kind, max_chars=max_chars)


def describe_bytes(raw: bytes, kind: str, *, max_chars: int | None = None) -> str:
    """:func:`extract_bytes` that never raises: a failure becomes a note.

    For the channel layer, where the file is already saved and the worst case
    is an agent told why it got no text.
    """
    try:
        return extract_bytes(raw, kind, max_chars=max_chars)
    except ExtractionError as exc:
        return f"[{kind.upper()} text extraction failed: {exc}]"


def looks_binary(sample: bytes) -> bool:
    """A NUL byte in the first block is the cheap, reliable binary tell."""
    return b"\x00" in sample


def binary_summary(path: Path) -> dict[str, Any]:
    """What can honestly be said about a file there is no reader for."""
    path = Path(path)
    mime, _ = mimetypes.guess_type(path.name)
    size = path.stat().st_size
    return {
        "path": str(path),
        "binary": True,
        "size": size,
        "mime": mime or "application/octet-stream",
        "message": (
            f"Binary file ({size} bytes, {mime or 'unknown type'}); there is no text "
            "reader for this format, so its contents were not returned."
        ),
    }


# ── The budget ───────────────────────────────────────────────────────


def _collect(chunks: Iterable[tuple[str, str]], max_chars: int | None) -> str:
    """Join ``(separator, text)`` chunks, pulling no more of them than the budget needs.

    ``chunks`` is consumed lazily, so a generator that parses one page (or
    paragraph, slide, row) per item stops parsing when this stops pulling.
    """
    parts: list[str] = []
    used = 0
    for sep, chunk in chunks:
        text = sep + chunk if parts else chunk
        used += len(text)
        parts.append(text)
        if max_chars is not None and used > max_chars:
            return _stopped("".join(parts), max_chars)
    return "".join(parts)


def _stopped(text: str, max_chars: int | None) -> str:
    """``text`` cut to ``max_chars`` with the stopped-early note, if it is over."""
    if max_chars is None or len(text) <= max_chars:
        return text
    return (
        f"{text[:max_chars]}\n\n{STOPPED_EARLY} {max_chars} characters; "
        "the rest of the document was not read]"
    )


# ── Per-format extractors ────────────────────────────────────────────


def _need(kind: str) -> Any:
    module = {"docx": "docx", "xlsx": "openpyxl", "pptx": "pptx"}[kind]
    try:
        return __import__(module)
    except ImportError as exc:
        raise ExtractorUnavailableError(
            f"reading {kind} files needs the {_PACKAGE[kind]} package "
            f"(pip install {_PACKAGE[kind]})"
        ) from exc


def _pdf(raw: bytes, max_chars: int | None) -> str:
    """pypdf, then ``pdftotext`` when pypdf is missing, fails or finds no text."""
    try:
        import pypdf  # noqa: F401 - only whether it is installed
    except ImportError:
        return _pdf_via_pdftotext(raw, max_chars)

    from robothor.engine.documents.package import DocumentError
    from robothor.engine.documents.pdf import open_pdf

    typed = damaged = False

    def pages() -> Iterator[Block]:
        nonlocal typed, damaged
        for section in open_pdf(raw).sections:
            for block in section.blocks():
                # A stamp or a fax header over a scan is text too: a third line in its block.
                typed = typed or block.kind == "text" or block.text.count("\n") > 1
                damaged = damaged or block.kind == "damaged"
                yield block

    has_poppler = shutil.which("pdftotext") is not None
    try:
        text = _render(pages(), max_chars)
    except DocumentError:
        raise  # encrypted or too large: another tool would only repeat it
    except Exception as exc:  # noqa: BLE001 - malformed PDFs raise anything
        if not has_poppler:
            raise ExtractionError(f"could not read this pdf file: {exc}") from exc
        try:
            return _pdf_via_pdftotext(raw, max_chars)
        except ExtractionError as alt:
            raise ExtractionError(f"pypdf: {exc}; {alt}") from exc
    if typed:
        return text
    if has_poppler:
        try:
            return _pdf_via_pdftotext(raw, max_chars)
        except ExtractionError:
            pass
    return text if damaged else _PDF_NO_TEXT


def _pdf_via_pdftotext(raw: bytes, max_chars: int | None) -> str:
    exe = shutil.which("pdftotext")
    if not exe:
        raise ExtractorUnavailableError(
            "reading pdf files needs the pypdf package (pip install pypdf) "
            "or the pdftotext command (poppler-utils)"
        )
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, bytes on stdin
            [exe, "-layout", "-", "-"],
            input=raw,
            capture_output=True,
            timeout=_PDFTOTEXT_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ExtractionError("pdftotext timed out") from exc
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", errors="replace").strip()
        raise ExtractionError(f"pdftotext failed: {detail or done.returncode}")
    text = done.stdout.decode("utf-8", errors="replace")
    return _stopped(text, max_chars) if text.strip() else _PDF_NO_TEXT


def _render(blocks: Iterator[Block], max_chars: int | None) -> str:
    """The blocks of an opened document as one text, read only as far as the budget."""
    return _collect(((block.sep, block.text) for block in blocks), max_chars)


def _office(kind: str) -> Callable[[bytes, int | None], str]:
    def extract(raw: bytes, max_chars: int | None) -> str:
        _need(kind)
        from robothor.engine.documents.excel import open_xlsx
        from robothor.engine.documents.package import detect_format
        from robothor.engine.documents.powerpoint import open_pptx
        from robothor.engine.documents.reader import check_package
        from robothor.engine.documents.word import open_docx

        if not raw.startswith(b"PK"):
            detect_format(raw, f"file.{kind}")  # says what it is: encrypted, or an old format
        check_package(raw)
        if kind == "docx":
            source = open_docx(raw)
        elif kind == "xlsx":
            source = open_xlsx(raw, max_rows=XLSX_MAX_ROWS_PER_SHEET)
        else:
            source = open_pptx(raw)
        text = _render((b for s in source.sections for b in s.blocks()), max_chars)
        notes = f"[Note: {'; '.join(source.notes)}]" if source.notes else ""
        return "\n\n".join(filter(None, (text, notes)))

    return extract


_EXTRACTORS: dict[str, Callable[[bytes, int | None], str]] = {
    "pdf": _pdf,
    "docx": _office("docx"),
    "xlsx": _office("xlsx"),
    "pptx": _office("pptx"),
}
