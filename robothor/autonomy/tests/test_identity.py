"""How ``scope_for_actor`` resolves an actor to exactly one owning person.

The availability check treats "no linked person" as a quiet no and "more than
one linked person" as an enrolment fault worth a warning. That split is only
as good as the exception ``scope_for_actor`` raises, so it is pinned here
against the real function with the store stubbed out.
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from robothor.autonomy import identity
from robothor.autonomy.identity import UnlinkedActorError, scope_for_actor
from robothor.autonomy.models import Scope


class _Cursor:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, *_args, **_kwargs):
        return None

    def fetchall(self):
        return self._rows


def _store_returning(rows):
    class _Store:
        @contextmanager
        def transaction(self, _scope=None):
            yield _Cursor(rows)

    return _Store


def test_an_actor_with_no_linked_person_is_unlinked(monkeypatch):
    monkeypatch.setattr(identity, "AutonomyStore", _store_returning([]))
    with pytest.raises(UnlinkedActorError):
        scope_for_actor("test-tenant", "actor")


def test_a_null_person_id_counts_as_unlinked(monkeypatch):
    monkeypatch.setattr(identity, "AutonomyStore", _store_returning([{"person_id": None}]))
    with pytest.raises(UnlinkedActorError):
        scope_for_actor("test-tenant", "actor")


def test_an_unlinked_actor_is_still_a_permission_error(monkeypatch):
    """Existing callers that catch ``PermissionError`` keep working."""
    monkeypatch.setattr(identity, "AutonomyStore", _store_returning([]))
    with pytest.raises(PermissionError):
        scope_for_actor("test-tenant", "actor")


def test_an_actor_linked_to_two_people_is_ambiguous_not_unlinked(monkeypatch):
    rows = [{"person_id": "p-alice"}, {"person_id": "p-bob"}]
    monkeypatch.setattr(identity, "AutonomyStore", _store_returning(rows))
    with pytest.raises(PermissionError) as raised:
        scope_for_actor("test-tenant", "actor")
    assert not isinstance(raised.value, UnlinkedActorError)
    assert str(raised.value) == "link_account_identity_before_enrollment"


def test_an_actor_linked_to_one_person_resolves_to_that_owner(monkeypatch):
    rows = [{"person_id": "p-alice"}, {"person_id": "p-alice"}]
    monkeypatch.setattr(identity, "AutonomyStore", _store_returning(rows))
    assert scope_for_actor("test-tenant", "actor") == Scope(
        tenant_id="test-tenant", owner_id="person:p-alice"
    )
