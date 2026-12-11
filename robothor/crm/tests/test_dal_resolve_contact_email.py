"""``resolve_contact`` finds a person by the email address on their own record.

``search_people`` matches first and last name only. A contact created directly
(``create_person`` with an email, never an inbound message) therefore had no
``contact_identifiers`` row, and resolving its address searched names for the
address, found nobody, and stored an identifier with no person. ``get_contact_360``
then answered "no CRM person mapped to email:<address>" for a person who existed.

Mocked-connection style, like the rest of the DAL suite: the assertions are on
the SQL and parameters issued, so no database is required.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch


def _conn(fetchone_values: list[Any]):
    cur = MagicMock()
    cur.fetchone.side_effect = fetchone_values
    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    return conn, cur


def _upsert_params(cur) -> tuple[Any, ...]:
    for call in cur.execute.call_args_list:
        if "INSERT INTO contact_identifiers" in call.args[0]:
            return call.args[1]
    raise AssertionError("no contact_identifiers upsert was issued")


def test_an_email_resolves_to_the_person_whose_record_carries_it():
    from robothor.crm import dal

    mapping = {"channel": "email", "identifier": "ada@example.com", "person_id": "p-9"}
    conn, cur = _conn([None, {"id": "p-9"}, mapping])
    with (
        patch.object(dal, "get_connection", return_value=conn),
        patch.object(dal, "search_people") as search,
        patch.object(dal, "_safe_audit"),
    ):
        result = dal.resolve_contact("email", "ada@example.com", None, "acme")

    lookups = [c for c in cur.execute.call_args_list if "FROM crm_people" in c.args[0]]
    assert len(lookups) == 1
    assert "lower(email) = lower(%s)" in lookups[0].args[0]
    assert "deleted_at IS NULL" in lookups[0].args[0]
    assert lookups[0].args[1] == ("acme", "ada@example.com")
    search.assert_not_called()
    assert _upsert_params(cur)[-1] == "p-9"
    assert result["person_id"] == "p-9"


def test_an_existing_mapping_wins_and_no_email_lookup_is_made():
    from robothor.crm import dal

    existing = {"person_id": "p-1", "display_name": "Ada"}
    conn, cur = _conn([existing, {"person_id": "p-1"}])
    with (
        patch.object(dal, "get_connection", return_value=conn),
        patch.object(dal, "search_people") as search,
        patch.object(dal, "_safe_audit"),
    ):
        dal.resolve_contact("email", "ada@example.com", None, "acme")

    assert not [c for c in cur.execute.call_args_list if "FROM crm_people" in c.args[0]]
    search.assert_not_called()
    assert _upsert_params(cur)[-1] == "p-1"


def test_an_unknown_address_still_falls_back_to_the_name_search():
    from robothor.crm import dal

    conn, cur = _conn([None, None, {"person_id": None}])
    with (
        patch.object(dal, "get_connection", return_value=conn),
        patch.object(dal, "search_people", return_value=[]) as search,
        patch.object(dal, "_safe_audit"),
    ):
        dal.resolve_contact("email", "nobody@example.com", None, "acme")

    search.assert_called_once_with("nobody@example.com", tenant_id="acme")
    assert _upsert_params(cur)[-1] is None


def test_other_channels_do_not_look_at_the_email_column():
    from robothor.crm import dal

    conn, cur = _conn([None, {"person_id": None}])
    with (
        patch.object(dal, "get_connection", return_value=conn),
        patch.object(dal, "search_people", return_value=[]),
        patch.object(dal, "_safe_audit"),
    ):
        dal.resolve_contact("telegram", "12345", None, "acme")

    assert not [c for c in cur.execute.call_args_list if "FROM crm_people" in c.args[0]]


def test_the_record_s_own_address_beats_the_owner_name_heuristic():
    """A sender who shares the operator's first name is still themselves.

    The owner-priority rule goes on a display name alone. Run first, it mapped
    ``bob@example.com`` to the operator whenever Bob's display name matched the
    operator's, and the upsert made that permanent.
    """
    from robothor.crm import dal

    owner_cfg = MagicMock()
    owner_cfg.tenant_id = "acme"
    owner_cfg.matches_name.return_value = True
    conn, cur = _conn([None, {"id": "p-bob"}, {"person_id": "p-bob"}])
    with (
        patch.object(dal, "get_connection", return_value=conn),
        patch.object(dal, "search_people") as search,
        patch.object(dal, "get_owner_person", return_value={"id": "p-owner"}) as owner,
        patch("robothor.owner_config.load_owner_config", return_value=owner_cfg),
        patch.object(dal, "_safe_audit"),
    ):
        dal.resolve_contact("email", "bob@example.com", "Philip", "acme")

    owner.assert_not_called()
    search.assert_not_called()
    assert _upsert_params(cur)[-1] == "p-bob"


def test_the_owner_name_heuristic_still_applies_when_no_record_carries_the_address():
    from robothor.crm import dal

    owner_cfg = MagicMock()
    owner_cfg.tenant_id = "acme"
    owner_cfg.matches_name.return_value = True
    conn, cur = _conn([None, None, {"person_id": "p-owner"}])
    with (
        patch.object(dal, "get_connection", return_value=conn),
        patch.object(dal, "search_people") as search,
        patch.object(dal, "get_owner_person", return_value={"id": "p-owner"}),
        patch("robothor.owner_config.load_owner_config", return_value=owner_cfg),
        patch.object(dal, "_safe_audit"),
    ):
        dal.resolve_contact("email", "new-address@example.com", "Philip", "acme")

    search.assert_not_called()
    assert _upsert_params(cur)[-1] == "p-owner"
