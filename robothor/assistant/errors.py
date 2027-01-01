"""Errors the Assistant layer raises. The bridge maps them to HTTP statuses."""

from __future__ import annotations


class AssistantError(Exception):
    """Base class. ``message`` is what the person is told."""

    code = "assistant_error"

    def __init__(self, message: str = "") -> None:
        self.message = message
        super().__init__(message)


class AssistantNotFound(AssistantError):  # noqa: N818 - reads as the refusal it is
    """Not there, or not the caller's (404). The two are never told apart."""

    code = "not_found"

    def __init__(self) -> None:
        super().__init__("That is not here, or you don't have access to it.")


class AssistantInvalid(AssistantError, ValueError):  # noqa: N818 - reads as the refusal it is
    """Something outside the contract (422)."""

    code = "invalid_request"


class AssistantTooLarge(AssistantInvalid):
    """A file over the size limit (413)."""

    code = "too_large"


class AssistantUnavailable(AssistantError):  # noqa: N818 - reads as the refusal it is
    """Something it needs did not answer (503). Nothing was done."""

    code = "unavailable"
