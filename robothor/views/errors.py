"""Errors the views layer raises. The bridge maps them to HTTP statuses."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator


class ViewError(Exception):
    """Base class. ``code`` is what the bridge returns."""

    code = "view_error"

    def __init__(self, message: str = "") -> None:
        self.message = message  # what the person is told
        super().__init__(message)


class InvalidView(ViewError, ValueError):  # noqa: N818 - reads as the refusal it is
    """Something outside the contract (422). The message is written here, from
    registry names and the caller's own words, never from the database."""

    code = "invalid_view"

    def __init__(self, message: str = "", blocks: tuple[tuple[str, str], ...] = ()) -> None:
        #: ``(component, source)`` of the blocks refused, to show a right one of.
        self.blocks = blocks
        super().__init__(message)


class Faults:
    """Collects what is wrong, so a refusal says all of it at once."""

    def __init__(self) -> None:
        self.found: list[str] = []

    @contextmanager
    def noted(self) -> Iterator[None]:
        try:
            yield
        except InvalidView as exc:
            self.add(exc.message)

    def add(self, message: str) -> None:
        if message not in self.found:
            self.found.append(message)

    def refuse(self) -> None:
        if self.found:
            raise InvalidView("; ".join(self.found))


class ViewNotFound(ViewError):  # noqa: N818 - reads as the refusal it is
    """No such view or record for this caller (404). Another tenant's, another
    person's private one and a missing one are the same answer."""

    code = "not_found"


class ViewForbidden(ViewError):  # noqa: N818 - reads as the refusal it is
    """The caller's role does not allow this (403)."""

    code = "forbidden"


class StaleRevision(ViewError):  # noqa: N818 - reads as the refusal it is
    """The view or record changed since the caller read it (409)."""

    code = "revision_conflict"

    def __init__(self, current_rev: int) -> None:
        self.current_rev = current_rev
        super().__init__("It changed since you opened it.")
