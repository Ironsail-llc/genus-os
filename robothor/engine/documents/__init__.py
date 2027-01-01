"""Office documents and PDFs, read as text and written as real files.

Reading: :func:`read_document` returns a document's text in parts, and
:func:`read_document_isolated` does the same in a process that can be stopped.
"""

from robothor.engine.documents.isolated import read_document_isolated
from robothor.engine.documents.package import DocumentError
from robothor.engine.documents.reader import DocumentPart, read_document

__all__ = [
    "DocumentError",
    "DocumentPart",
    "read_document",
    "read_document_isolated",
]
