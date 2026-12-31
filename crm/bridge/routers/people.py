"""People & Companies CRUD routes."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime
from typing import Any, Literal

from deps import get_tenant_id
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

# FastAPI resolves request-body models at route registration time. Keeping
# these imports behind TYPE_CHECKING makes the body look like an unresolved
# string annotation and FastAPI incorrectly treats it as a required query
# parameter.
from models import (  # noqa: TC002
    CloseAffiliationRequest,
    CreateCompanyRequest,
    CreatePersonRequest,
    MergeRequest,
    SetAffiliationRequest,
    UpdateCompanyRequest,
    UpdatePersonRequest,
)

from robothor.crm.dal import (
    close_affiliation,
    create_company,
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
from robothor.crm.records import (
    MAX_PAGE,
    find_possible_duplicates,
    get_company_tasks,
    get_company_timeline,
    list_affiliation_roles,
    list_companies_page,
    list_people_page,
)
from robothor.crm.validation import validate_company_input, validate_person_input
from robothor.sanitize import sanitize_log
from robothor.tenancy import records as across
from routers._audit import audited
from routers._operator import OPERATOR_ROLES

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


# ─── What a role may read ────────────────────────────────────────────────
#
# Agent runs, remembered facts and a person's private chats with the assistant
# are operator reads on their own routes (``/api/runs``, ``/api/memory/facts``).
# The CRM mirrors all three onto a person, so a human who is not an owner or
# admin gets the CRM without them (``contact_only`` in the DAL, which names what
# may be shown, so a new channel starts out hidden). Agents keep what their
# tools already read.


def _limited(request: Request) -> bool:
    auth = getattr(request.state, "auth", None)
    return auth is not None and not auth.is_service and auth.role not in OPERATOR_ROLES


def _history(request: Request, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The rows, and ``limited`` when this role is not shown all there is."""
    return {"activities": rows, **({"limited": True} if _limited(request) else {})}


def _operator_only() -> JSONResponse:
    return JSONResponse({"error": "only an owner or admin can read this"}, status_code=403)


# ─── Which organizations a list covers ───────────────────────────────────
#
# A parent organization (tenant) holds few records itself. Its owner or admin may
# ask a list for the organizations below it too; everything about ONE record is
# still read and changed in that record's own organization, with a token acting
# there (``POST /api/auth/switch-tenant``), so no route below takes a tenant.


def _reach(request: Request, tenant_id: str) -> list[str]:
    """The caller's acting tenant and, for a human owner or admin, those below it.

    Rooted at the ACTING tenant: someone who switched into a child gets that
    child's part of the tree and not the parent's. A service token gets its own
    tenant, as everywhere. Raises when the tree cannot be read: a shorter list
    would look complete."""
    from robothor.engine.permissions import resolve_accessible_tenants

    auth = getattr(request.state, "auth", None)
    if auth is None or auth.is_service:
        return [tenant_id]
    return list(resolve_accessible_tenants(tenant_id, auth.role, strict=True))


def _across(
    request: Request,
    tenant_id: str,
    organization: str | None,
    what: str,
    read: Any,
) -> Any:
    """``read(tenants, only)`` for a caller who asked beyond their own tenant.

    Every other organization read is audited, filed under that organization, as
    the command centre's reads are."""
    try:
        tenants = _reach(request, tenant_id)
    except Exception as exc:  # noqa: BLE001 - whatever failed, the list would be incomplete
        logger.warning("organizations below not read: %s", type(exc).__name__)
        return JSONResponse(
            {"error": "The organizations below yours could not be read. Try again."},
            status_code=503,
        )
    if organization and organization not in tenants:
        return JSONResponse({"error": "organization not found"}, status_code=404)
    try:
        result = read(tenants, organization or None)
    except across.TooFarError:
        return JSONResponse(
            {"error": "This list cannot be paged that far. Search or filter to see the rest."},
            status_code=422,
        )
    missing = {o["id"] for o in result["unreadable"]}
    auth = getattr(request.state, "auth", None)
    for target in [organization] if organization else tenants:
        if target != tenant_id:
            audited(
                request,
                "records.list",
                action=target,
                status="error" if target in missing else "ok",
                audit_tenant_id=target,
                user_id=getattr(auth, "user_id", None),
                home_tenant_id=getattr(auth, "home_tenant_id", None),
                target_tenant_id=target,
                records=what,
            )
    return result


def _with_organization(request: Request, record: dict[str, Any], tenant_id: str) -> dict[str, Any]:
    """The record with the organization it belongs to, for a person who opened it.
    Agents read one tenant and get the record as they always did."""
    auth = getattr(request.state, "auth", None)
    if auth is None or auth.is_service:
        return record
    return {**record, "organization": across.organizations([tenant_id])[0]}


# ─── Edits ───────────────────────────────────────────────────────────────

_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def _invalid(fields: dict[str, str]) -> JSONResponse:
    """A 422 that names each field, so a form can put the reason beside it."""
    return JSONResponse({"error": " ".join(fields.values()), "fields": fields}, status_code=422)


def _email_problem(email: str | None) -> dict[str, str]:
    if email and not _EMAIL.fullmatch(email.strip()):
        return {"email": "Enter a full email address, like name@example.com."}
    return {}


def _not_updated(current: dict[str, Any] | None, body: Any, what: str) -> JSONResponse:
    """Why an update wrote nothing: gone, changed by someone else, or refused."""
    if current is None:
        return JSONResponse({"error": f"{what} not found"}, status_code=404)
    stamp = current.get("updatedAt")
    if body.expectedUpdatedAt is not None and (
        stamp is None or datetime.fromisoformat(stamp) != body.expectedUpdatedAt
    ):
        return JSONResponse(
            {
                "error": f"This {what} was changed by someone else while you were editing.",
                "current": current,
            },
            status_code=409,
        )
    return JSONResponse({"error": f"failed to update {what}"}, status_code=500)


# ─── People ──────────────────────────────────────────────────────────────


@router.get("/people")
def api_list_people(
    search: str | None = Query(None),
    limit: int = Query(20),
    tenant_id: str = Depends(get_tenant_id),
):
    result = list_people(search, limit, tenant_id=tenant_id)
    return {"people": result}


@router.get("/people/page")
def api_people_page(
    request: Request,
    search: str | None = Query(None, max_length=200),
    role: str | None = Query(None, max_length=200),
    companyId: str | None = Query(None),  # noqa: N803 - camelCase like the rest of the API
    unaffiliated: bool = Query(False),
    activeWithinDays: int | None = Query(None, ge=1, le=3650),  # noqa: N803
    doNotContact: bool | None = Query(None),  # noqa: N803
    sort: Literal["name", "company", "lastActivity", "updated", "created"] = Query("updated"),
    direction: Literal["asc", "desc"] | None = Query(None),
    limit: int = Query(50, ge=1, le=MAX_PAGE),
    offset: int = Query(0, ge=0),
    includeBelow: bool = Query(False),  # noqa: N803
    organization: str | None = Query(None, max_length=255),
    tenant_id: str = Depends(get_tenant_id),
):
    """One page of people with ``total`` and ``hasMore``; every filter is applied
    by the database. Declared before ``/people/{person_id}``, like the other
    literal paths. ``GET /people`` stays as agents know it.

    ``includeBelow`` adds the organizations below the caller's, for an owner or
    admin, and names each row's; ``organization`` picks one of them."""
    company_id = None
    if companyId:
        ids = _canonical_ids((companyId, "company"))
        if isinstance(ids, JSONResponse):
            return ids
        (company_id,) = ids
    asked: dict[str, Any] = {
        "role": role,
        "company_id": company_id,
        "unaffiliated": unaffiliated,
        "active_within_days": activeWithinDays,
        "do_not_contact": doNotContact,
        "sort": sort,
        "direction": direction,
        "limit": limit,
        "offset": offset,
        "contact_only": _limited(request),
    }
    if includeBelow or organization:
        return _across(
            request,
            tenant_id,
            organization,
            "people",
            lambda tenants, only: across.people_page(tenants, search, only=only, **asked),
        )
    return list_people_page(search, **asked, tenant_id=tenant_id)


@router.get("/affiliations/roles")
def api_affiliation_roles(
    request: Request,
    includeBelow: bool = Query(False),  # noqa: N803 - camelCase like the rest of the API
    organization: str | None = Query(None, max_length=255),
    tenant_id: str = Depends(get_tenant_id),
):
    """The roles people hold today, with how many hold each."""
    if includeBelow or organization:
        return _across(request, tenant_id, organization, "roles", across.affiliation_roles)
    return {"roles": list_affiliation_roles(tenant_id=tenant_id)}


@router.post("/people")
def api_create_person(
    body: CreatePersonRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    if not body.firstName:
        return JSONResponse({"error": "firstName required"}, status_code=400)
    problems = _email_problem(body.email)
    if not problems:
        valid, _ = validate_person_input(body.firstName, body.lastName, body.email)
        if not valid:
            problems = {"firstName": "This name cannot be used. Enter the person's real name."}
    if problems:
        return _invalid(problems)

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
    request: Request,
    person_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    ids = _canonical_ids((person_id, "person"))
    if isinstance(ids, JSONResponse):
        return ids
    (person_id,) = ids
    result = get_person(person_id, tenant_id=tenant_id)
    if not result:
        return JSONResponse({"error": "person not found"}, status_code=404)
    return _with_organization(request, result, tenant_id)


@router.patch("/people/{person_id}")
def api_update_person(
    person_id: str,
    body: UpdatePersonRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    """Change the fields that are sent; ``""`` clears one. With
    ``expectedUpdatedAt`` a record someone else changed meanwhile is a 409
    carrying the ``current`` record, and nothing is written."""
    ids = _canonical_ids((person_id, "person"))
    if isinstance(ids, JSONResponse):
        return ids
    (person_id,) = ids
    problems = _email_problem(body.email)
    if body.firstName is not None and not body.firstName.strip():
        problems["firstName"] = "Enter a first name."
    if body.companyId:
        company = _canonical_ids((body.companyId, "company"))
        if isinstance(company, JSONResponse) or not get_company(company[0], tenant_id=tenant_id):
            problems["companyId"] = "Choose a company from the list."
    if problems:
        return _invalid(problems)
    fields: dict[str, Any] = {}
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

    if body.expectedUpdatedAt is not None:
        fields["expected_updated_at"] = body.expectedUpdatedAt

    if update_person(person_id, tenant_id=tenant_id, **fields):
        return {"success": True, "id": person_id}
    return _not_updated(get_person(person_id, tenant_id=tenant_id), body, "person")


@router.get("/people/{person_id}/duplicates")
def api_person_duplicates(
    person_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    """Records that may be the same person, each with the reasons why."""
    ids = _canonical_ids((person_id, "person"))
    if isinstance(ids, JSONResponse):
        return ids
    (person_id,) = ids
    if not get_person(person_id, tenant_id=tenant_id):
        return JSONResponse({"error": "person not found"}, status_code=404)
    return {"duplicates": find_possible_duplicates("person", person_id, tenant_id=tenant_id)}


# ── Contact 360 read endpoints ───────────────────────────────────────────
# Person-scoped views over the unified data fabric. Each endpoint is a thin
# delegator to the DAL; the DAL owns the SQL.


@router.get("/people/{person_id}/timeline")
def api_person_timeline(
    request: Request,
    person_id: str,
    limit: int = Query(50, ge=1, le=500),
    channels: list[str] | None = Query(None),
    tenant_id: str = Depends(get_tenant_id),
):
    rows = get_person_timeline(
        person_id,
        limit=limit,
        channels=channels,
        contact_only=_limited(request),
        tenant_id=tenant_id,
    )
    return _history(request, rows)


@router.get("/people/{person_id}/summary")
def api_person_summary(
    request: Request,
    person_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    return get_person_summary(person_id, tenant_id=tenant_id, contact_only=_limited(request))


@router.get("/people/{person_id}/messages")
def api_person_messages(
    request: Request,
    person_id: str,
    channel: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    rows = get_person_messages(
        person_id,
        channel=channel,
        contact_only=_limited(request),
        limit=limit,
        tenant_id=tenant_id,
    )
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
    request: Request,
    person_id: str,
    limit: int = Query(100, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    if _limited(request):
        return _operator_only()
    return {"runs": get_person_runs(person_id, limit=limit, tenant_id=tenant_id)}


@router.get("/people/{person_id}/memory")
def api_person_memory(
    request: Request,
    person_id: str,
    limit: int = Query(50, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    if _limited(request):
        return _operator_only()
    return {"memory": get_person_memory(person_id, limit=limit, tenant_id=tenant_id)}


@router.get("/people/{person_id}/contact-360")
def api_person_contact_360(
    request: Request,
    person_id: str,
    timeline_limit: int = Query(50, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    result = get_contact_360(person_id, tenant_id=tenant_id, timeline_limit=timeline_limit)
    if "error" in result:
        return JSONResponse(result, status_code=404)
    if _limited(request):
        result = {k: v for k, v in result.items() if k != "memory"}
        result["timeline"] = get_person_timeline(
            person_id, limit=timeline_limit, contact_only=True, tenant_id=tenant_id
        )
        result["summary"] = get_person_summary(person_id, tenant_id=tenant_id, contact_only=True)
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


@router.get("/companies/page")
def api_companies_page(
    request: Request,
    search: str | None = Query(None, max_length=200),
    withoutPeople: bool = Query(False),  # noqa: N803 - camelCase like the rest of the API
    sort: Literal["name", "people", "updated", "created"] = Query("updated"),
    direction: Literal["asc", "desc"] | None = Query(None),
    limit: int = Query(50, ge=1, le=MAX_PAGE),
    offset: int = Query(0, ge=0),
    includeBelow: bool = Query(False),  # noqa: N803
    organization: str | None = Query(None, max_length=255),
    tenant_id: str = Depends(get_tenant_id),
):
    """One page of companies with ``total`` and ``hasMore``; ``includeBelow`` and
    ``organization`` as on ``/people/page``."""
    asked: dict[str, Any] = {
        "without_people": withoutPeople,
        "sort": sort,
        "direction": direction,
        "limit": limit,
        "offset": offset,
    }
    if includeBelow or organization:
        return _across(
            request,
            tenant_id,
            organization,
            "companies",
            lambda tenants, only: across.companies_page(tenants, search, only=only, **asked),
        )
    return list_companies_page(search, **asked, tenant_id=tenant_id)


@router.post("/companies", status_code=201)
def api_create_company(
    body: CreateCompanyRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    name = body.name.strip()
    valid, _ = validate_company_input(name)
    if not valid:
        return _invalid({"name": "This name cannot be used. Enter the company's real name."})
    company_id = create_company(
        name,
        domain_name=(body.domainName or "").strip() or None,
        address=(body.address or "").strip() or None,
        employees=body.employees,
        tenant_id=tenant_id,
    )
    if company_id:
        return {"id": company_id, "name": name}
    return JSONResponse({"error": "failed to create company"}, status_code=500)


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
    request: Request,
    company_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    ids = _canonical_ids((company_id, "company"))
    if isinstance(ids, JSONResponse):
        return ids
    (company_id,) = ids
    result = get_company(company_id, tenant_id=tenant_id)
    if not result:
        return JSONResponse({"error": "company not found"}, status_code=404)
    return _with_organization(request, result, tenant_id)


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
    request: Request,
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
    return _with_organization(request, result, tenant_id)


def _live_company(company_id: str, tenant_id: str) -> str | JSONResponse:
    """The canonical id of a live company of this tenant, or the refusal."""
    ids = _canonical_ids((company_id, "company"))
    if isinstance(ids, JSONResponse):
        return ids
    if not get_company(ids[0], tenant_id=tenant_id):
        return JSONResponse({"error": "company not found"}, status_code=404)
    return ids[0]


@router.get("/companies/{company_id}/timeline")
def api_company_timeline(
    request: Request,
    company_id: str,
    limit: int = Query(50, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    """The history of the people linked to the company, newest first."""
    company = _live_company(company_id, tenant_id)
    if isinstance(company, JSONResponse):
        return company
    rows = get_company_timeline(
        company, limit=limit, contact_only=_limited(request), tenant_id=tenant_id
    )
    return _history(request, rows)


@router.get("/companies/{company_id}/tasks")
def api_company_tasks(
    company_id: str,
    limit: int = Query(100, ge=1, le=500),
    tenant_id: str = Depends(get_tenant_id),
):
    company = _live_company(company_id, tenant_id)
    if isinstance(company, JSONResponse):
        return company
    return {"tasks": get_company_tasks(company, limit=limit, tenant_id=tenant_id)}


@router.get("/companies/{company_id}/duplicates")
def api_company_duplicates(
    company_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    """Records that may be the same company, each with the reasons why."""
    company = _live_company(company_id, tenant_id)
    if isinstance(company, JSONResponse):
        return company
    return {"duplicates": find_possible_duplicates("company", company, tenant_id=tenant_id)}


@router.patch("/companies/{company_id}")
def api_update_company(
    company_id: str,
    body: UpdateCompanyRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    """Change the fields that are sent, as ``PATCH /people/{person_id}`` does."""
    ids = _canonical_ids((company_id, "company"))
    if isinstance(ids, JSONResponse):
        return ids
    (company_id,) = ids
    if body.name is not None and not body.name.strip():
        return _invalid({"name": "Enter a company name."})
    fields: dict[str, Any] = {}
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

    if body.expectedUpdatedAt is not None:
        fields["expected_updated_at"] = body.expectedUpdatedAt

    if update_company(company_id, tenant_id=tenant_id, **fields):
        return {"success": True, "id": company_id}
    return _not_updated(get_company(company_id, tenant_id=tenant_id), body, "company")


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
