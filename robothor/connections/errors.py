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


class UnknownConnector(ConnectionsError):  # noqa: N818 - says what is so
    code = "unknown_connector"
    message = "That app is not offered here."


class Blocked(ConnectionsError):  # noqa: N818 - says what is so
    code = "blocked"
    message = "An administrator has blocked this."


class UnknownTool(ConnectionsError):  # noqa: N818 - says what is so
    code = "unknown_tool"
    message = "The app has no tool of that name for this person."


class NotConnected(ConnectionsError):  # noqa: N818 - says what is so
    code = "not_connected"
    message = "You have not connected this app."


class SignInRequired(ConnectionsError):  # noqa: N818 - says what is so
    code = "sign_in_required"
    message = "Your sign-in to this app has ended. Sign in to it again."


class TemporarilyUnavailable(ConnectionsError):  # noqa: N818 - says what is so
    code = "temporarily_unavailable"
    message = "That app's sign-in service did not answer as expected. Try again in a minute."


class DidNotAnswer(TemporarilyUnavailable):
    message = "That app did not answer. Try again in a minute."


class AnswerTooLong(TemporarilyUnavailable):
    message = "That app's answer was too long to read. Ask for less at once."


class OtherAccount(ConnectionsError):  # noqa: N818 - says what is so
    """Signed in to another account than a change was shown for."""

    code = "other_account"
    message = "This was prepared for a different account. It was not done. Ask for it again."


class CannotOpen(SignInRequired):
    """The stored bytes were not sealed for this row, or are damaged."""


class NotSetUp(ConnectionsError):  # noqa: N818 - says what is so
    code = "not_set_up"
    message = "Connecting apps is not set up on this instance. Ask an admin."


class AppSetupProblem(ConnectionsError):  # noqa: N818 - says what is so
    """The app refuses Genus itself, or cannot be asked: nobody's sign-in is at fault."""

    code = "app_setup_problem"
    message = "This app is not set up correctly here. Ask your administrator."


class SignInRefused(ConnectionsError):  # noqa: N818 - says what is so
    code = "sign_in_refused"
    message = "This sign-in could not be finished. Start it again."
