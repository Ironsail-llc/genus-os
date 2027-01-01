"""Office documents and PDFs, read as text and written as real files.

Reading: :func:`read_document` returns a document's text in parts, and
:func:`read_document_isolated` does the same in a process that can be stopped.
Pages that are pictures are listed in the result; :func:`read_scanned_pages`
has the instance's own vision model read them.
"""

from robothor.engine.documents.isolated import read_document_isolated
from robothor.engine.documents.package import DocumentError
from robothor.engine.documents.reader import DocumentPart, read_document
from robothor.engine.documents.scans import ScannedPage, ScanReading, read_scanned_pages

__all__ = [
    "DocumentError",
    "DocumentPart",
    "ScanReading",
    "ScannedPage",
    "read_document",
    "read_document_isolated",
    "read_scanned_pages",
]
