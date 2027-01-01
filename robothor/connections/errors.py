"""What can go wrong with a person's connection.

``message`` is written for the person. No error ever carries a token, a code or
anything the other app wrote.
"""

from __future__ import annotations


class ConnectionsError(Exception):
    code = "connection_problem"
    message = "This connection cannot be used."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.message)
        self.message = message or self.message


class AccountInactive(ConnectionsError):  # noqa: N818 - says what is so
    code = "account_inactive"
    message = "This account cannot use connections here."


class CannotOpen(ConnectionsError):  # noqa: N818 - says what is so
    code = "sign_in_required"
    message = "This connection cannot be opened. Sign in to the app again."


class UnknownConnector(ConnectionsError):  # noqa: N818 - says what is so
    code = "unknown_connector"
    message = "That app is not offered here."
