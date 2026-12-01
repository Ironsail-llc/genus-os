"""Bridge routes for company hierarchy, outside ids and affiliations.

The DAL is mocked: these assert each route reaches the right DAL function with
the request's tenant, maps camelCase bodies to the DAL's arguments, and turns
the DAL's refusals (``ValueError``) into a 400 rather than a 500.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


PID = "11111111-2222-3333-4444-555555555555"
CID = "66666666-7777-8888-9999-000000000000"
AFF = {"id": "a1", "personId": PID, "companyId": CID, "role": "owner", "isActive": True}


@pytest.mark.asyncio
async def test_person_affiliations_lists_with_the_tenant(test_client):
    page = {"affiliations": [AFF], "total": 1, "offset": 0, "limit": 100, "hasMore": False}
    with patch("routers.people.list_affiliations_page", return_value=page) as mock:
        r = await test_client.get(
            f"/api/people/{PID}/affiliations?activeOnly=false",
            headers={"X-Tenant-Id": "tenant-b"},
        )
    assert r.status_code == 200
    assert r.json()["affiliations"] == [AFF]
    kw = mock.call_args.kwargs
    assert kw["person_id"] == PID
    assert kw["active_only"] is False
    assert kw["tenant_id"] == "tenant-b"


@pytest.mark.asyncio
async def test_set_affiliation_maps_the_body(test_client):
    out = {**AFF, "created": True, "changed": True}
    with patch("routers.people.set_affiliation", return_value=out) as mock:
        r = await test_client.post(
            f"/api/people/{PID}/affiliations",
            json={"companyId": CID, "role": "Owner", "attributes": {"k": 1}},
            headers={"X-Tenant-Id": "tenant-a"},
        )
    assert r.status_code == 200
    assert r.json() == out
    args, kw = mock.call_args
    assert args == (PID, CID, "Owner")
    assert kw == {"attributes": {"k": 1}, "is_active": True, "tenant_id": "tenant-a"}


@pytest.mark.asyncio
async def test_set_affiliation_refusal_is_a_400(test_client):
    with patch("routers.people.set_affiliation", side_effect=ValueError("company x not found")):
        r = await test_client.post(
            f"/api/people/{PID}/affiliations", json={"companyId": CID, "role": "owner"}
        )
    assert r.status_code == 400
    assert "error" in r.json()


# The DAL's refusal text can carry a database message; the response must not.
LEAK = "parent company 1234 is not a company of tenant secret-tenant"


@pytest.mark.asyncio
async def test_set_affiliation_refusal_does_not_echo_the_exception(test_client):
    with patch("routers.people.set_affiliation", side_effect=ValueError(LEAK)):
        r = await test_client.post(
            f"/api/people/{PID}/affiliations", json={"companyId": CID, "role": "owner"}
        )
    assert r.status_code == 400
    assert LEAK not in r.text
    assert "secret-tenant" not in r.text


@pytest.mark.asyncio
async def test_close_affiliation_refusal_does_not_echo_the_exception(test_client):
    with patch("routers.people.close_affiliation", side_effect=ValueError(LEAK)):
        r = await test_client.post(
            f"/api/people/{PID}/affiliations/close", json={"companyId": CID, "role": "owner"}
        )
    assert r.status_code == 400
    assert LEAK not in r.text
    assert "secret-tenant" not in r.text


BAD = "not-a-uuid"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "body", "dal"),
    [
        ("get", f"/api/people/{BAD}/affiliations", None, "list_affiliations_page"),
        ("get", f"/api/companies/{BAD}/children", None, "list_company_children"),
        ("get", f"/api/companies/{BAD}/affiliations", None, "list_affiliations_page"),
        ("get", f"/api/companies/{BAD}/structure", None, "get_company_view"),
        (
            "post",
            f"/api/people/{BAD}/affiliations/close",
            {"companyId": CID, "role": "owner"},
            "close_affiliation",
        ),
        (
            "post",
            f"/api/people/{PID}/affiliations/close",
            {"companyId": BAD, "role": "owner"},
            "close_affiliation",
        ),
        (
            "post",
            f"/api/people/{BAD}/affiliations",
            {"companyId": CID, "role": "owner"},
            "set_affiliation",
        ),
        (
            "post",
            f"/api/people/{PID}/affiliations",
            {"companyId": BAD, "role": "owner"},
            "set_affiliation",
        ),
    ],
)
async def test_a_malformed_id_is_a_400_not_a_500(test_client, method, path, body, dal):
    with patch(f"routers.people.{dal}") as mock:
        if method == "get":
            r = await test_client.get(path)
        else:
            r = await test_client.post(path, json=body)
    assert r.status_code == 400
    assert "error" in r.json()
    mock.assert_not_called()


@pytest.mark.asyncio
async def test_set_affiliation_requires_company_and_role(test_client):
    r = await test_client.post(f"/api/people/{PID}/affiliations", json={"role": "owner"})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_close_affiliation(test_client):
    closed = {**AFF, "isActive": False, "until": "2026-11-17T00:00:00+00:00"}
    with patch("routers.people.close_affiliation", return_value=closed) as mock:
        r = await test_client.post(
            f"/api/people/{PID}/affiliations/close", json={"companyId": CID, "role": "owner"}
        )
    assert r.status_code == 200
    assert r.json() == closed
    assert mock.call_args.args == (PID, CID, "owner")
    with patch("routers.people.close_affiliation", return_value=None):
        r = await test_client.post(
            f"/api/people/{PID}/affiliations/close", json={"companyId": CID, "role": "owner"}
        )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_company_children(test_client):
    with patch("routers.people.list_company_children", return_value=[{"id": "c2"}]) as mock:
        r = await test_client.get(
            f"/api/companies/{CID}/children", headers={"X-Tenant-Id": "tenant-b"}
        )
    assert r.status_code == 200
    assert r.json() == {"children": [{"id": "c2"}]}
    assert mock.call_args.kwargs["tenant_id"] == "tenant-b"


@pytest.mark.asyncio
async def test_company_affiliations_filters_by_role(test_client):
    page = {"affiliations": [AFF], "total": 1, "offset": 0, "limit": 100, "hasMore": False}
    with patch("routers.people.list_affiliations_page", return_value=page) as mock:
        r = await test_client.get(f"/api/companies/{CID}/affiliations?role=owner")
    assert r.status_code == 200
    kw = mock.call_args.kwargs
    assert kw["company_id"] == CID and kw["role"] == "owner" and kw["active_only"] is True


@pytest.mark.asyncio
async def test_company_structure(test_client):
    view = {
        "company": {"id": CID},
        "parent": None,
        "parentChain": [],
        "children": [],
        "affiliations": [],
        "identifiers": [],
    }
    with patch("routers.people.get_company_view", return_value=view):
        r = await test_client.get(f"/api/companies/{CID}/structure")
    assert r.status_code == 200
    assert r.json() == view
    with patch("routers.people.get_company_view", return_value=None):
        r = await test_client.get(f"/api/companies/{CID}/structure")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_find_company_by_identifier_is_not_shadowed_by_the_id_route(test_client):
    with (
        patch("routers.people.get_company_by_identifier", return_value={"id": CID}) as mock,
        patch("routers.people.get_company") as by_id,
    ):
        r = await test_client.get(
            "/api/companies/by-identifier?system=test-system&identifier=x-1",
            headers={"X-Tenant-Id": "tenant-a"},
        )
    assert r.status_code == 200
    assert r.json() == {"id": CID}
    by_id.assert_not_called()
    assert mock.call_args.args == ("test-system", "x-1")
    assert mock.call_args.kwargs == {"tenant_id": "tenant-a"}
    with patch("routers.people.get_company_by_identifier", return_value=None):
        r = await test_client.get("/api/companies/by-identifier?system=s&identifier=missing")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_find_person_by_identifier(test_client):
    with (
        patch("routers.people.get_person_by_identifier", return_value={"id": PID}) as mock,
        patch("routers.people.get_person") as by_id,
    ):
        r = await test_client.get("/api/people/by-identifier?system=test-system&identifier=u-1")
    assert r.status_code == 200
    assert r.json() == {"id": PID}
    by_id.assert_not_called()
    assert mock.call_args.args == ("test-system", "u-1")


@pytest.mark.asyncio
async def test_existing_company_and_person_routes_are_unchanged(test_client):
    with patch("routers.people.get_company", return_value={"id": CID, "name": "Acme"}):
        r = await test_client.get(f"/api/companies/{CID}")
    assert r.status_code == 200 and r.json()["name"] == "Acme"
    with patch("routers.people.list_companies", return_value=[]) as mock:
        r = await test_client.get("/api/companies?search=ac")
    assert r.json() == {"companies": []}
    assert mock.call_args.args[0] == "ac"


@pytest.mark.asyncio
async def test_company_affiliations_page_with_a_total(test_client):
    page = {"affiliations": [AFF], "total": 600, "offset": 50, "limit": 1, "hasMore": True}
    with patch("routers.people.list_affiliations_page", return_value=page) as mock:
        r = await test_client.get(f"/api/companies/{CID}/affiliations?limit=1&offset=50")
    assert r.status_code == 200
    assert r.json() == page
    kw = mock.call_args.kwargs
    assert (kw["limit"], kw["offset"], kw["company_id"]) == (1, 50, CID)


@pytest.mark.asyncio
async def test_person_affiliations_page_with_a_total(test_client):
    page = {"affiliations": [AFF], "total": 1, "offset": 0, "limit": 100, "hasMore": False}
    with patch("routers.people.list_affiliations_page", return_value=page) as mock:
        r = await test_client.get(f"/api/people/{PID}/affiliations")
    assert r.json() == page
    assert mock.call_args.kwargs["person_id"] == PID


@pytest.mark.asyncio
@pytest.mark.parametrize("spelling", [f"urn:uuid:{CID}", "{" + CID + "}", CID.upper()])
async def test_an_id_reaches_the_data_layer_in_its_canonical_form(test_client, spelling):
    with patch("routers.people.list_company_children", return_value=[]) as mock:
        r = await test_client.get(f"/api/companies/{spelling}/children")
    assert r.status_code == 200
    assert mock.call_args.args[0] == CID


@pytest.mark.asyncio
async def test_set_affiliation_passes_canonical_ids(test_client):
    with patch("routers.people.set_affiliation", return_value=AFF) as mock:
        r = await test_client.post(
            f"/api/people/{PID.upper()}/affiliations",
            json={"companyId": f"urn:uuid:{CID}", "role": "owner"},
        )
    assert r.status_code == 200
    assert mock.call_args.args[:2] == (PID, CID)


@pytest.mark.asyncio
@pytest.mark.parametrize("blank", ["", "%20%20"])
async def test_a_blank_role_filter_lists_every_role(test_client, blank):
    page = {"affiliations": [], "total": 0, "offset": 0, "limit": 100, "hasMore": False}
    with patch("routers.people.list_affiliations_page", return_value=page) as mock:
        r = await test_client.get(f"/api/companies/{CID}/affiliations?role={blank}")
    assert r.status_code == 200
    assert mock.call_args.kwargs["role"] is None
