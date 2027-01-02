"""Office documents and PDFs, read as text and written as real files.

Reading: :func:`read_document` returns a document's text in parts, and
:func:`read_document_isolated` does the same in a process that can be stopped.
Pages that are pictures are listed in the result; :func:`read_scanned_pages`
has the instance's own vision model read them.

Writing: :func:`create_document` turns a request (:class:`DocumentRequest`) into
a Word, Excel or PDF file.
"""

from robothor.engine.documents.create import CreatedDocument, create_document
from robothor.engine.documents.isolated import read_document_isolated
from robothor.engine.documents.package import DocumentError
from robothor.engine.documents.reader import DocumentPart, read_document
from robothor.engine.documents.request import DocumentRequest
from robothor.engine.documents.scans import ScannedPage, ScanReading, read_scanned_pages

__all__ = [
    "CreatedDocument",
    "DocumentError",
    "DocumentPart",
    "DocumentRequest",
    "ScanReading",
    "ScannedPage",
    "create_document",
    "read_document",
    "read_document_isolated",
    "read_scanned_pages",
]
