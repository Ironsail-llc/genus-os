"""Turn a checked request into the bytes of a real file."""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any

from robothor.engine.documents.package import DocumentError
from robothor.engine.documents.request import bad_request, parse_request, safe_file_name

__all__ = ["CreatedDocument", "create_document"]

MIME_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}

#: When the file was saved. Left out, so that the same request gives the same file.
_SAVED_AT = re.compile(rb"<dcterms:(created|modified)\b.*?</dcterms:\1>", re.DOTALL)


@dataclass(frozen=True)
class CreatedDocument:
    file_name: str
    mime_type: str
    data: bytes
    #: What the person opening the file should know.
    notes: list[str] = field(default_factory=list)


def _repeatable(package: bytes) -> bytes:
    """An Office file with no trace of when it was written."""
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(package)) as src,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst,
    ):
        for name in src.namelist():
            data = src.read(name)
            if name == "docProps/core.xml":
                data = _SAVED_AT.sub(b"", data)
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.create_system = 0  # the same on every platform
            dst.writestr(entry, data)
    return out.getvalue()


def create_document(request: dict[str, Any], kind: str) -> CreatedDocument:
    """A ``docx``, ``xlsx`` or ``pdf`` file from a request (:class:`DocumentRequest`).

    The same request gives the same bytes. Text is always written as text: it
    cannot become a formula, a link or markup. Raises :class:`DocumentError`
    (``bad_request`` or ``too_large``). Blocking: call it from a thread.
    """
    if kind not in MIME_TYPES:
        raise bad_request(f"cannot create {kind!r} files; choose docx, xlsx or pdf")
    checked = parse_request(request, kind)
    notes: list[str] = []
    try:
        if kind == "docx":
            from robothor.engine.documents.create_word import write_docx

            data = _repeatable(write_docx(checked))
        elif kind == "xlsx":
            from robothor.engine.documents.create_excel import write_xlsx

            raw, formulas = write_xlsx(checked)
            data = _repeatable(raw)
            if formulas:
                notes.append("formulas are calculated when the file is opened in a spreadsheet")
        else:
            from robothor.engine.documents.create_pdf import write_pdf

            data = write_pdf(checked)
    except ImportError as exc:
        raise DocumentError("unsupported", f"creating {kind} files needs {exc.name}") from exc
    return CreatedDocument(safe_file_name(checked.file_name, kind), MIME_TYPES[kind], data, notes)
