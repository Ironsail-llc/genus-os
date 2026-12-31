# ruff: noqa: F811 - pytest fixtures are imported and requested by name
"""``search_records`` searches the kind of record it was asked for.

``objectName: "people"`` used to match no table name and was ignored, so the
search ran over everything and answered with a company.
"""

from __future__ import annotations

import pytest

from robothor.crm.dal import search_records
from robothor.views.tests.conftest import firms, ours  # noqa: F401 - pytest fixtures
from tests.rls_app_role import app_role  # noqa: F401 - pytest fixture


@pytest.mark.integration
@pytest.mark.parametrize("name", ["people", "person", "People", "crm_people", "contacts"])
def test_people_are_people(ours, name):
    found = search_records("North", object_name=name, tenant_id=ours.tenant)
    assert {r["_table"] for r in found} == {"crm_people"}
    assert len(found) == 2


@pytest.mark.integration
@pytest.mark.parametrize(
    ("name", "table"), [("company", "crm_companies"), ("tasks", "crm_tasks"), (None, None)]
)
def test_other_kinds_and_none(ours, name, table):
    found = {r["_table"] for r in search_records("North", name, tenant_id=ours.tenant)}
    assert found == ({table} if table else {"crm_people", "crm_companies", "crm_tasks"})


@pytest.mark.integration
def test_a_person_is_found_by_their_whole_name(ours):
    [found] = search_records("alice north", "people", tenant_id=ours.tenant)
    assert str(found["id"]) == ours.alice


def test_an_unknown_kind_is_refused_by_name_and_not_ignored():
    with pytest.raises(ValueError, match="invoices.*people, companies, notes, tasks"):
        search_records("x", object_name="invoices")


def test_the_tool_says_so():
    import asyncio

    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.tools.handlers.crm import HANDLERS

    ctx = ToolContext(agent_id="main", tenant_id="acme")
    said = asyncio.run(HANDLERS["search_records"]({"query": "x", "objectName": "invoices"}, ctx))
    assert "people" in said["error"]
