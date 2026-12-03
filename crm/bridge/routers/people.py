"""People & Companies CRUD routes."""

from __future__ import annotations

import logging
import uuid

from deps import get_tenant_id
from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

# FastAPI resolves request-body models at route registration time. Keeping
# these imports behind TYPE_CHECKING makes the body look like an unresolved
# string annotation and FastAPI incorrectly treats it as a required query
# parameter.
from models import (  # noqa: TC002
    CloseAffiliationRequest,
    CreatePersonRequest,
    MergeRequest,
    SetAffiliationRequest,
    UpdateCompanyRequest,
    UpdatePersonRequest,
)

from robothor.crm.dal import (
    close_affiliation,
    create_person,
    delete_company,
    delete_person,
    get_company,
    get_company_by_identifier,
    get_company_view,
    get_contact_360,
    get_person,
    get_person_by_identifier,
    get_person_calls,
    get_person_events,
    get_person_memory,
    get_person_messages,
    get_person_notes,
    get_person_runs,
    get_person_summary,
    get_person_tasks,
    get_person_timeline,
    list_affiliations_page,
    list_companies,
    list_company_children,
    list_people,
    merge_companies,
    merge_people,
    set_affiliation,
    update_company,
    update_person,
)
from robothor.sanitize import sanitize_log

router = APIRouter(prefix="/api", tags=["people", "companies"])

logger = logging.getLogger(__name__)


def _canonical_ids(*ids: tuple[str, str]) -> list[str] | JSONResponse:
    """The ids in canonical form, or a 400 for the first that is not a UUID.

    Checked here so a malformed id never reaches the database, where it would
    fail as a server error. Python accepts spellings PostgreSQL does not
    (``urn:uuid:``, braces), so the parsed form is what is passed on."""
    out: list[str] = []
    for value, what in ids:
        try:
            out.append(str(uuid.UUID(str(value))))
        except ValueError:
            return JSONResponse({"error": f"{what} id is not a valid id"}, status_code=400)
    return out


def _refused(action: str, exc: ValueError) -> JSONResponse:
    """A 400 for a refusal from the data layer. Its text can carry a database
    message, so it goes to the log and the caller gets a fixed one."""
    logger.info("affiliation %s refused: %s", action, sanitize_log(str(exc)))
    return JSONResponse(
        {"error": f"the affiliation could not be {action}: check the person, company and role"},
        status_code=400,
    )


# ─── People ──────────────────────────────────────────────────────────────


@router.get("/people")
def api_list_people(
    search: str | None = Query(None),
    limit: int = Query(20),
    tenant_id: str = Depends(get_tenant_id),
):
    result = list_people(search, limit, tenant_id=tenant_id)
    return {"people": result}


@router.post("/people")
def api_create_person(
    body: CreatePersonRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    if not body.firstName:
        return JSONResponse({"error": "firstName required"}, status_code=400)

    person_id = create_person(
        body.firstName, body.lastName, body.email, body.phone, tenant_id=tenant_id
    )
    if person_id:
        return {"id": person_id, "firstName": body.firstName, "lastName": body.lastName}
    return JSONResponse({"error": "failed to create person (may be blocked)"}, status_code=500)


@router.get("/people/by-identifier")
def api_person_by_identifier(
    system: str = Query(..., min_length=1),
    identifier: str = Query(..., min_length=1),
    tenant_id: str = Depends(get_tenant_id),
):
    """The person an outside system knows as ``identifier``. Declared before
    ``/people/{person_id}`` so the literal path is not read as an id."""
    result = get_person_by_identifier(system, identifier, tenant_id=tenant_id)
    if not result:
        return JSONResponse({"error": "person not found"}, status_code=404)
    return result


@router.get("/people/{person_id}")
def api_get_person(
    person_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    result = get_person(person_id, tenant_id=tenant_id)
    if not result:
        return JSONResponse({"error": "person not found"}, status_code=404)
    return result


@router.patch("/people/{person_id}")
def api_update_person(
    person_id: str,
    body: UpdatePersonRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    fields = {}
    if body.jobTitle is not None:
        fields["job_title"] = body.jobTitle
    if body.companyId is not None:
        fields["company_id"] = body.companyId
    if body.city is not None:
        fields["city"] = body.city
    if body.linkedinUrl is not None:
        fields["linkedin_url"] = body.linkedinUrl
    if body.phone is not None:
        fields["phone"] = body.phone
    if body.avatarUrl is not None:
        fields["avatar_url"] = body.avatarUrl
    if body.firstName is not None:
        fields["first_name"] = body.firstName
    if body.lastName is not None:
        fields["last_name"] = body.lastName
    if body.email is not None:
        fields["email"] = body.email
    if body.doNotContact is not None:
        fields["do_not_contact"] = body.doNotContact

    result = update_person(person_id, tenant_id=tenant_id, **fields)
    if result:
        return {"success": True, "id": person_id}
    return JSONResponse({"error": "failed to update person"}, status_code=500)


# ── Contact 360 read endpoints ───────────────────────────────────────────
# Person-scoped views over the unified data fabric. Each endpoint is a thin
# delegator to the DAL; the DAL owns the SQL.


@router.get("/people/{person_id}/timeline")
def api_person_timeline(
    person_id: str,
    limit: int = Query(50, ge=1, le=500),
    channels: list[str] | None = Query(None),
    tenant_id: str = Depends(get_tenant_id),
):
    rows = get_person_timeline(person_id, limit=limit, channels=channels, tenant_id=tenant_id)
    return {"activities": rows}


@router.get("/people/{person_id}/summary")
def api_person_summary(
    person_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    return get_person_summary(person_id, tenant_id=tenant_id)


@router.get("/people/{person_id}/messages")
def api_person_messages(
    person_id: str,
    channel: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    rows = get_person_messages(person_id, channel=channel, limit=limit, tenant_id=tenant_id)
    return {"messages": rows}


@router.get("/people/{person_id}/calls")
def api_person_calls(
    person_id: str,
    limit: int = Query(100, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    return {"calls": get_person_calls(person_id, limit=limit, tenant_id=tenant_id)}


@router.get("/people/{person_id}/events")
def api_person_events(
    person_id: str,
    limit: int = Query(100, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    return {"events": get_person_events(person_id, limit=limit, tenant_id=tenant_id)}


@router.get("/people/{person_id}/tasks")
def api_person_tasks(
    person_id: str,
    limit: int = Query(100, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    return {"tasks": get_person_tasks(person_id, limit=limit, tenant_id=tenant_id)}


@router.get("/people/{person_id}/notes")
def api_person_notes(
    person_id: str,
    limit: int = Query(100, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    return {"notes": get_person_notes(person_id, limit=limit, tenant_id=tenant_id)}


@router.get("/people/{person_id}/runs")
def api_person_runs(
    person_id: str,
    limit: int = Query(100, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    return {"runs": get_person_runs(person_id, limit=limit, tenant_id=tenant_id)}


@router.get("/people/{person_id}/memory")
def api_person_memory(
    person_id: str,
    limit: int = Query(50, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    return {"memory": get_person_memory(person_id, limit=limit, tenant_id=tenant_id)}


@router.get("/people/{person_id}/contact-360")
def api_person_contact_360(
    person_id: str,
    timeline_limit: int = Query(50, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    result = get_contact_360(person_id, tenant_id=tenant_id, timeline_limit=timeline_limit)
    if "error" in result:
        return JSONResponse(result, status_code=404)
    return result


# ── Affiliations: a person's roles at companies ──────────────────────────


@router.get("/people/{person_id}/affiliations")
def api_person_affiliations(
    person_id: str,
    activeOnly: bool = Query(True),  # noqa: N803 - camelCase like the rest of the API
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    tenant_id: str = Depends(get_tenant_id),
):
    """One page of the person's affiliations, with ``total`` and ``hasMore``."""
    ids = _canonical_ids((person_id, "person"))
    if isinstance(ids, JSONResponse):
        return ids
    (person_id,) = ids
    return list_affiliations_page(
        person_id=person_id,
        active_only=activeOnly,
        limit=limit,
        offset=offset,
        tenant_id=tenant_id,
    )


@router.post("/people/{person_id}/affiliations")
def api_set_affiliation(
    person_id: str,
    body: SetAffiliationRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    """Create or update one (person, company, role). Idempotent."""
    ids = _canonical_ids((person_id, "person"), (body.companyId, "company"))
    if isinstance(ids, JSONResponse):
        return ids
    person_id, company_id = ids
    try:
        return set_affiliation(
            person_id,
            company_id,
            body.role,
            attributes=body.attributes,
            is_active=body.isActive,
            tenant_id=tenant_id,
        )
    except ValueError as exc:
        return _refused("set", exc)


@router.post("/people/{person_id}/affiliations/close")
def api_close_affiliation(
    person_id: str,
    body: CloseAffiliationRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    """Close an affiliation (inactive, ``until`` set). Nothing is deleted."""
    ids = _canonical_ids((person_id, "person"), (body.companyId, "company"))
    if isinstance(ids, JSONResponse):
        return ids
    person_id, company_id = ids
    try:
        result = close_affiliation(person_id, company_id, body.role, tenant_id=tenant_id)
    except ValueError as exc:
        return _refused("closed", exc)
    if result is None:
        return JSONResponse({"error": "affiliation not found"}, status_code=404)
    return result


@router.delete("/people/{person_id}")
def api_delete_person(
    person_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    if delete_person(person_id, tenant_id=tenant_id):
        return {"success": True, "id": person_id}
    return JSONResponse({"error": "person not found"}, status_code=404)


@router.post("/people/merge")
def api_merge_people(
    body: MergeRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    keeper_id, loser_id = body.get_ids()
    if not keeper_id or not loser_id:
        return JSONResponse({"error": "primaryId and secondaryId required"}, status_code=400)
    result = merge_people(keeper_id, loser_id, tenant_id=tenant_id)
    if result:
        return {"success": True, "merged": result}
    return JSONResponse({"error": "merge failed"}, status_code=500)


# ─── Companies ───────────────────────────────────────────────────────────


@router.get("/companies")
def api_list_companies(
    search: str | None = Query(None),
    limit: int = Query(50),
    tenant_id: str = Depends(get_tenant_id),
):
    result = list_companies(search, limit, tenant_id=tenant_id)
    return {"companies": result}


@router.get("/companies/by-identifier")
def api_company_by_identifier(
    system: str = Query(..., min_length=1),
    identifier: str = Query(..., min_length=1),
    tenant_id: str = Depends(get_tenant_id),
):
    """The company an outside system knows as ``identifier``. Declared before
    ``/companies/{company_id}`` so the literal path is not read as an id."""
    result = get_company_by_identifier(system, identifier, tenant_id=tenant_id)
    if not result:
        return JSONResponse({"error": "company not found"}, status_code=404)
    return result


@router.get("/companies/{company_id}")
def api_get_company(
    company_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    result = get_company(company_id, tenant_id=tenant_id)
    if not result:
        return JSONResponse({"error": "company not found"}, status_code=404)
    return result


@router.get("/companies/{company_id}/children")
def api_company_children(
    company_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    ids = _canonical_ids((company_id, "company"))
    if isinstance(ids, JSONResponse):
        return ids
    return {"children": list_company_children(ids[0], tenant_id=tenant_id)}


@router.get("/companies/{company_id}/affiliations")
def api_company_affiliations(
    company_id: str,
    role: str | None = Query(None),
    activeOnly: bool = Query(True),  # noqa: N803 - camelCase like the rest of the API
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    tenant_id: str = Depends(get_tenant_id),
):
    """One page of the company's people by role, with ``total`` and ``hasMore``.
    A blank ``role`` lists every role."""
    ids = _canonical_ids((company_id, "company"))
    if isinstance(ids, JSONResponse):
        return ids
    return list_affiliations_page(
        company_id=ids[0],
        role=(role or "").strip() or None,
        active_only=activeOnly,
        limit=limit,
        offset=offset,
        tenant_id=tenant_id,
    )


@router.get("/companies/{company_id}/structure")
def api_company_structure(
    company_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    """Parent, parent chain, children, people by role and outside ids."""
    ids = _canonical_ids((company_id, "company"))
    if isinstance(ids, JSONResponse):
        return ids
    result = get_company_view(ids[0], tenant_id=tenant_id)
    if result is None:
        return JSONResponse({"error": "company not found"}, status_code=404)
    return result


@router.patch("/companies/{company_id}")
def api_update_company(
    company_id: str,
    body: UpdateCompanyRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    fields = {}
    if body.domainName is not None:
        fields["domain_name"] = body.domainName
    if body.employees is not None:
        fields["employees"] = body.employees
    if body.address is not None:
        fields["address"] = body.address
    if body.linkedinUrl is not None:
        fields["linkedin_url"] = body.linkedinUrl
    if body.idealCustomerProfile is not None:
        fields["ideal_customer_profile"] = body.idealCustomerProfile
    if body.name is not None:
        fields["name"] = body.name

    result = update_company(company_id, tenant_id=tenant_id, **fields)
    if result:
        return {"success": True, "id": company_id}
    return JSONResponse({"error": "failed to update company"}, status_code=500)


@router.delete("/companies/{company_id}")
def api_delete_company(
    company_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    if delete_company(company_id, tenant_id=tenant_id):
        return {"success": True, "id": company_id}
    return JSONResponse({"error": "company not found"}, status_code=404)


@router.post("/companies/merge")
def api_merge_companies(
    body: MergeRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    keeper_id, loser_id = body.get_ids()
    if not keeper_id or not loser_id:
        return JSONResponse({"error": "primaryId and secondaryId required"}, status_code=400)
    result = merge_companies(keeper_id, loser_id, tenant_id=tenant_id)
    if result:
        return {"success": True, "merged": result}
    return JSONResponse({"error": "merge failed"}, status_code=500)
