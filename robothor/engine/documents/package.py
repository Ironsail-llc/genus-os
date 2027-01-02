"""What a file is, and whether it is safe to open.

Everything here runs before any parser sees the file. The checks read headers
and a zip's own table of contents, never the unpacked content, so refusing a
hostile file costs next to nothing.
"""

from __future__ import annotations

import io
import re
import zipfile

from robothor.engine.file_extract import ExtractionError

__all__ = ["DocumentError", "detect_format", "has_macros", "open_package", "relabel_as_plain"]

#: The largest file accepted, the limit ``analyze_pdf`` already has.
MAX_FILE_BYTES = 50 * 1024 * 1024
#: Parts in one Office file. Real decks have a few thousand.
MAX_PARTS = 20_000
#: Unpacked size of one XML part that is loaded whole.
MAX_XML_PART_BYTES = 64 * 1024 * 1024
#: Unpacked size of one worksheet, which is streamed row by row.
MAX_SHEET_BYTES = 400 * 1024 * 1024
#: Unpacked size of everything in the file.
MAX_UNPACKED_BYTES = 512 * 1024 * 1024

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_IMAGE_MAGIC = (b"\x89PNG", b"\xff\xd8\xff", b"II*\x00", b"MM\x00*", b"GIF8")

_MAIN_TYPES = (
    (
        "docx",
        re.compile(rb"wordprocessingml\.(document|template)\.main|ms-word\.\w+\.macroEnabled"),
    ),
    ("xlsx", re.compile(rb"spreadsheetml\.(sheet|template)\.main|ms-excel\.\w+\.macroEnabled")),
    (
        "pptx",
        re.compile(
            rb"presentationml\.(presentation|slideshow|template)\.main"
            rb"|ms-powerpoint\.\w+\.macroEnabled"
        ),
    ),
)

#: Templates, slide shows and macro-enabled files hold the same markup as the
#: plain format, but python-docx and python-pptx open only the plain type.
_RELABEL = {
    "docx": (
        re.compile(
            rb"application/vnd\.(?:openxmlformats-officedocument\.wordprocessingml\.template"
            rb"|ms-word\.(?:document|template)\.macroEnabled(?:Template)?)\.main\+xml"
        ),
        b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    ),
    "pptx": (
        re.compile(
            rb"application/vnd\.(?:openxmlformats-officedocument\.presentationml"
            rb"\.(?:slideshow|template)"
            rb"|ms-powerpoint\.(?:presentation|slideshow|template)\.macroEnabled)\.main\+xml"
        ),
        b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    ),
}


class DocumentError(ExtractionError):
    """Why a document was not read, as a sentence and a stable ``code``.

    Codes: ``encrypted``, ``corrupt``, ``macros``, ``too_large``, ``timeout``,
    ``unsupported``, ``empty``, ``bad_cursor``, ``no_vision``, ``bad_request``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def detect_format(raw: bytes, name: str = "") -> str:
    """``docx``, ``xlsx``, ``pptx``, ``pdf``, ``image`` or ``csv``, from the content.

    The name only decides for delimited text, which has no signature.
    """
    if len(raw) > MAX_FILE_BYTES:
        raise DocumentError(
            "too_large",
            f"the file is {len(raw) // (1024 * 1024)} MB; "
            f"the limit is {MAX_FILE_BYTES // (1024 * 1024)} MB",
        )
    if not raw.strip():
        raise DocumentError("empty", "the file is empty")
    if b"%PDF-" in raw[:1024]:
        return "pdf"
    if raw.startswith(_OLE_MAGIC):
        if "EncryptedPackage".encode("utf-16-le") in raw:
            raise DocumentError(
                "encrypted", "the file is password-protected; ask for a copy without a password"
            )
        raise DocumentError(
            "unsupported",
            "this is the old binary Office format (.doc, .xls, .ppt); "
            "save it as .docx, .xlsx or .pptx",
        )
    if raw.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        with open_package(raw) as package:
            return _office_kind(package)
    if raw.startswith(_IMAGE_MAGIC) or _is_bitmap_or_webp(raw):
        return "image"
    suffix = name.lower().rsplit(".", 1)[-1]
    if suffix in {"csv", "tsv"}:
        return "csv"
    if suffix in {"docx", "xlsx", "pptx", "pdf"}:
        raise DocumentError("corrupt", f"the file is damaged or is not a real {suffix} file")
    raise DocumentError(
        "unsupported",
        "no reader for this format; Word, Excel, PowerPoint, CSV, PDF and pictures can be read",
    )


def _is_bitmap_or_webp(raw: bytes) -> bool:
    """Formats whose first letters may begin a text as well."""
    if raw.startswith(b"RIFF"):
        return raw[8:12] == b"WEBP"
    # The size of a bitmap's header is a small number in four bytes.
    return raw.startswith(b"BM") and raw[15:18] == bytes(3)


def _office_kind(package: zipfile.ZipFile) -> str:
    try:
        types = package.read("[Content_Types].xml")
    except KeyError:
        raise DocumentError("unsupported", "this is a zip archive, not an Office file") from None
    for kind, pattern in _MAIN_TYPES:
        if pattern.search(types):
            return kind
    raise DocumentError(
        "unsupported", "this Office file is not a Word, Excel or PowerPoint document"
    )


def open_package(raw: bytes) -> zipfile.ZipFile:
    """The zip inside an Office file, once its contents are known to be bounded.

    The sizes come from the zip's directory. They can be trusted as a ceiling:
    ``zipfile`` never returns more bytes of a member than its entry declares.
    """
    try:
        package = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, ValueError, OSError) as exc:
        raise DocumentError("corrupt", "the file is damaged or was cut short") from exc
    try:
        _check_entries(package)
    except BaseException:
        package.close()
        raise
    return package


def _check_entries(package: zipfile.ZipFile) -> None:
    entries = package.infolist()
    if len(entries) > MAX_PARTS:
        raise DocumentError("too_large", f"the file has more than {MAX_PARTS} parts inside")
    if sum(e.file_size for e in entries) > MAX_UNPACKED_BYTES:
        raise DocumentError("too_large", "the file is too large once unpacked")
    for entry in entries:
        if entry.flag_bits & 0x1:
            raise DocumentError("encrypted", "the file is password-protected")
        if not entry.filename.lower().endswith((".xml", ".rels")):
            continue
        streamed = entry.filename.startswith("xl/worksheets/")
        if entry.file_size > (MAX_SHEET_BYTES if streamed else MAX_XML_PART_BYTES):
            raise DocumentError("too_large", "one part of the file is too large once unpacked")
        try:
            with package.open(entry) as part:
                head = part.read(1024)
        except (zipfile.BadZipFile, ValueError, OSError, NotImplementedError) as exc:
            raise DocumentError("corrupt", "the file is damaged") from exc
        # Office never writes a DTD. One here can only define entities, which is
        # how XML is made to read other files or grow without limit.
        if b"<!DOCTYPE" in head.replace(b"\x00", b""):
            raise DocumentError("corrupt", "the file contains XML that Office does not write")


def has_macros(package: zipfile.ZipFile) -> bool:
    """Whether the file carries macros, whatever its name or type says."""
    return any(
        name.lower().endswith("vbaproject.bin") or name.lower().startswith("xl/macrosheets/")
        for name in package.namelist()
    )


def relabel_as_plain(raw: bytes, kind: str) -> bytes:
    """A template, slide show or macro-enabled file relabelled as the plain format.

    Only the declared type changes, in memory. Macros are never run.
    """
    pattern, plain = _RELABEL[kind]
    with open_package(raw) as src:
        try:
            types = src.read("[Content_Types].xml")
        except KeyError:
            return raw
        if not pattern.search(types):
            return raw
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename == "[Content_Types].xml":
                    data = pattern.sub(plain, data)
                dst.writestr(item.filename, data)
    return out.getvalue()
