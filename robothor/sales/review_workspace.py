"""Generic Sales Prospect adapter for Review List workspaces.

Projects ``sales_prospects`` records (and optional contacts) into a
``rooms.kind = 'review'`` workspace without modifying existing sales pipeline
modules or persistence contracts.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import urlparse

from robothor.rooms import review

logger = logging.getLogger(__name__)

__all__ = [
    "SALES_PROSPECT_ITEM_KIND",
    "apply_sales_review_decision",
    "build_sales_review_schema",
    "default_sales_review_views",
    "project_prospect_to_review_room",
]

SALES_PROSPECT_ITEM_KIND = "sales.prospect"

_MAX_EXCERPT_LEN = 160
# Maps real ``sales_prospects.status`` values from ``robothor.sales`` into
# Review List statuses. Escalated prospects with ``owner == "human_review"``
# are routed to ``hold`` when still awaiting triage.
_STATUS_MAP: dict[str, str] = {
    "new": "new",
    "discovered": "new",
    "researched": "new",
    "qualified": "new",
    "needs_research": "new",
    "customer_review": "hold",
    "accepted": "approved",
    "promoted": "approved",
    "engaged": "approved",
    "onboarding": "approved",
    "active": "approved",
    "awaiting_outcome_evidence": "approved",
    "rejected": "rejected",
    "declined": "rejected",
    "dismissed": "rejected",
    "closed_lost": "rejected",
}


def default_sales_review_views() -> list[dict[str, Any]]:
    """Default saved views for a Sales Prospects review workspace."""
    return [
        {
            "name": "Needs decision",
            "filters": [{"field": "needs_decision", "op": "eq", "value": True}],
            "sort": [{"field": "priority_score", "dir": "desc"}],
            "columns": ["company", "industry", "fit_score", "contact_count", "stage"],
            "shared": True,
            "is_default": True,
        },
        {
            "name": "Escalated / Hold",
            "filters": [{"field": "status", "op": "eq", "value": "hold"}],
            "sort": [{"field": "priority_score", "dir": "desc"}],
            "columns": ["company", "industry", "fit_score", "contact_count", "stage"],
            "shared": True,
            "is_default": False,
        },
        {
            "name": "Approved / Active",
            "filters": [{"field": "status", "op": "eq", "value": "approved"}],
            "sort": [{"field": "priority_score", "dir": "desc"}],
            "columns": ["company", "industry", "fit_score", "contact_count", "stage"],
            "shared": True,
            "is_default": False,
        },
    ]


def _resolve_review_status(prospect: Mapping[str, Any], stage: str) -> str:
    norm = stage.strip().lower()
    owner = str(prospect.get("owner") or "").strip().lower()
    mapped = _STATUS_MAP.get(norm)
    if mapped is None:
        logger.warning(
            "unknown sales_prospects status %r for prospect %r; defaulting to 'new'",
            stage,
            prospect.get("id") or prospect.get("domain"),
        )
        mapped = "new"
    if mapped == "new" and owner == "human_review":
        return "hold"
    return mapped


def build_sales_review_schema() -> dict[str, Any]:
    """Return the validated fixed review schema for sales prospect triage."""
    return review.validate_review_schema(
        {
            "item_kind": SALES_PROSPECT_ITEM_KIND,
            "columns": [
                {
                    "key": "company",
                    "label": "Company",
                    "type": "text",
                    "sortable": True,
                    "filterable": True,
                    "default_visible": True,
                },
                {
                    "key": "industry",
                    "label": "Industry",
                    "type": "badge",
                    "sortable": True,
                    "filterable": True,
                    "default_visible": True,
                },
                {
                    "key": "fit_score",
                    "label": "Fit score",
                    "type": "number",
                    "sortable": True,
                    "filterable": True,
                    "default_visible": True,
                },
                {
                    "key": "contact_count",
                    "label": "Contacts",
                    "type": "number",
                    "sortable": True,
                    "filterable": True,
                    "default_visible": True,
                },
                {
                    "key": "stage",
                    "label": "Stage",
                    "type": "badge",
                    "sortable": True,
                    "filterable": True,
                    "default_visible": True,
                },
            ],
            "statuses": [
                {"id": "new", "label": "New", "needs_decision": True},
                {"id": "hold", "label": "Hold", "needs_decision": True},
                {"id": "approved", "label": "Approved", "needs_decision": False},
                {"id": "rejected", "label": "Rejected", "needs_decision": False},
            ],
            "editable_fields": [],
            "actions": [
                {
                    "id": "approve",
                    "label": "Approve",
                    "style": "primary",
                    "next_status": "approved",
                    "requires_reason": False,
                    "requires_fields": [],
                    "approves_action": True,
                },
                {
                    "id": "hold",
                    "label": "Hold",
                    "style": "secondary",
                    "next_status": "hold",
                    "requires_reason": True,
                    "requires_fields": [],
                },
                {
                    "id": "reject",
                    "label": "Reject",
                    "style": "destructive",
                    "next_status": "rejected",
                    "requires_reason": True,
                    "requires_fields": [],
                    "cancels_action": True,
                },
            ],
        }
    )


def _is_safe_http_url(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    parsed = urlparse(value.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname)


def _clean_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _normalize_contacts(contacts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for raw in contacts:
        if not isinstance(raw, Mapping):
            continue
        nested = raw.get("data")
        source = nested if isinstance(nested, Mapping) else raw
        name = str(source.get("name") or raw.get("name") or "").strip()
        role = str(source.get("role") or raw.get("role") or "").strip()
        email = str(raw.get("email") or source.get("email") or "").strip()
        source_url = str(source.get("source_url") or raw.get("source_url") or "").strip()
        verification = str(source.get("verification") or raw.get("verification") or "unknown")
        person_id = str(raw["person_id"]).strip() if raw.get("person_id") else None
        normalized.append(
            {
                "name": name,
                "role": role,
                "email": email,
                "source_url": source_url,
                "verification": verification,
                "person_id": person_id,
            }
        )
    return normalized


def _truncate(text: str, limit: int = _MAX_EXCERPT_LEN) -> str:
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _collect_reasons(
    prospect: Mapping[str, Any],
    dossier: Mapping[str, Any],
    qualification: Mapping[str, Any],
) -> list[str]:
    reasons: list[str] = []
    summary = str(dossier.get("summary") or "").strip()
    if summary:
        reasons.append(summary)

    supported = qualification.get("supported")
    if isinstance(supported, list) and supported:
        reasons.append("Supported criteria: " + ", ".join(str(c) for c in supported))
    missing = qualification.get("missing")
    if isinstance(missing, list) and missing:
        reasons.append("Missing criteria: " + ", ".join(str(c) for c in missing))
    disproved = qualification.get("disproved")
    if isinstance(disproved, list) and disproved:
        reasons.append("Disproved criteria: " + ", ".join(str(c) for c in disproved))

    assessment = qualification.get("assessment")
    if isinstance(assessment, Mapping):
        criteria_map = assessment.get("criteria")
        if isinstance(criteria_map, Mapping):
            for criterion, detail in criteria_map.items():
                if isinstance(detail, Mapping) and detail.get("explanation"):
                    reasons.append(f"{criterion}: {_truncate(str(detail['explanation']))}")

    explicit_reasons = prospect.get("reasons")
    if isinstance(explicit_reasons, list):
        for entry in explicit_reasons:
            text = str(entry or "").strip()
            if text:
                reasons.append(text)

    review_note = str(prospect.get("review_note") or "").strip()
    if review_note:
        reasons.append(f"Review note: {review_note}")

    if not reasons:
        reasons.append("Awaiting qualification evidence.")
    return reasons


def _collect_evidence_links(
    prospect: Mapping[str, Any],
    dossier: Mapping[str, Any],
    contacts: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    links: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    def _add(label: str, url: Any, note: str | None = None) -> None:
        if not _is_safe_http_url(url):
            return
        clean_url = str(url).strip()
        if clean_url in seen_urls:
            return
        seen_urls.add(clean_url)
        entry: dict[str, Any] = {"label": label, "url": clean_url}
        if note:
            entry["note"] = note
        links.append(entry)

    _add("Discovery source", prospect.get("source_url"))
    _add("Company website", prospect.get("website"))

    raw_evidence = dossier.get("evidence")
    if isinstance(raw_evidence, list):
        for ev in raw_evidence:
            if not isinstance(ev, Mapping):
                continue
            label = str(ev.get("field") or ev.get("id") or "Evidence").replace("_", " ").strip()
            excerpt = str(ev.get("excerpt") or "").strip()
            _add(label.title() if label else "Evidence", ev.get("url"), _truncate(excerpt) or None)

    explicit_links = prospect.get("evidence_links")
    if isinstance(explicit_links, list):
        for link in explicit_links:
            if isinstance(link, Mapping):
                _add(
                    str(link.get("label") or "Source").strip(),
                    link.get("url"),
                    str(link.get("note") or "").strip() or None,
                )

    for contact in contacts:
        who = contact.get("name") or contact.get("email") or "Contact"
        _add(f"Contact source ({who})", contact.get("source_url"))

    return links


def project_prospect_to_review_room(
    tenant_id: str,
    room_id: str,
    prospect: Mapping[str, Any],
    *,
    contacts: Sequence[Mapping[str, Any]] = (),
    upsert_fn: Callable[..., Any] | None = None,
) -> Any:
    """Project a sales prospect and its contacts into a review list workspace."""
    raw_key = str(prospect.get("id") or prospect.get("domain") or "").strip()
    if not raw_key:
        raise ValueError("prospect requires an id or domain")

    company = str(
        prospect.get("name") or prospect.get("company") or prospect.get("domain") or ""
    ).strip()
    if not company:
        raise ValueError("prospect requires a company name or domain")

    domain = str(prospect.get("domain") or "").strip()
    raw_dossier = prospect.get("dossier")
    dossier: Mapping[str, Any] = raw_dossier if isinstance(raw_dossier, Mapping) else {}
    raw_qualification = prospect.get("qualification")
    qualification: Mapping[str, Any] = (
        raw_qualification if isinstance(raw_qualification, Mapping) else {}
    )

    industry = str(
        prospect.get("industry")
        or qualification.get("buying_case")
        or dossier.get("buying_case")
        or "unspecified"
    ).strip()
    fit_score = _clean_float(
        prospect.get("fit_score")
        if prospect.get("fit_score") is not None
        else qualification.get("score")
    )
    stage = str(prospect.get("stage") or prospect.get("status") or "discovered").strip()
    review_status = _resolve_review_status(prospect, stage)

    normalized_contacts = _normalize_contacts(contacts)
    contact_count = len(normalized_contacts)
    verified_count = sum(1 for c in normalized_contacts if c["verification"] == "valid")

    metrics_items: list[dict[str, str]] = [
        {
            "label": "Fit score",
            "value": (
                str(int(fit_score))
                if fit_score is not None and fit_score.is_integer()
                else (f"{fit_score:.1f}" if fit_score is not None else "Unscored")
            ),
        },
        {
            "label": "Contacts",
            "value": str(contact_count),
            "note": f"{verified_count} verified" if contact_count else "None found",
        },
        {"label": "Stage", "value": stage},
    ]
    if qualification.get("decision"):
        metrics_items.append({"label": "Qualification", "value": str(qualification["decision"])})

    kv_rows: list[dict[str, str]] = [{"label": "Company", "value": company}]
    if domain:
        kv_rows.append({"label": "Domain", "value": domain})
    kv_rows.append({"label": "Industry", "value": industry})
    kv_rows.append({"label": "Stage", "value": stage})
    if prospect.get("owner"):
        kv_rows.append({"label": "Owner", "value": str(prospect["owner"])})
    if qualification.get("policy_version"):
        kv_rows.append({"label": "Policy version", "value": str(qualification["policy_version"])})
    services = dossier.get("services")
    if isinstance(services, list) and services:
        kv_rows.append({"label": "Services", "value": ", ".join(str(s) for s in services)})
    locations = dossier.get("locations")
    if isinstance(locations, list) and locations:
        kv_rows.append({"label": "Locations", "value": ", ".join(str(loc) for loc in locations)})
    if normalized_contacts:
        primary = normalized_contacts[0]
        parts = [p for p in (primary["name"], primary["role"], primary["email"]) if p]
        if parts:
            kv_rows.append({"label": "Primary contact", "value": " · ".join(parts)})

    sections = review.validate_sections(
        [
            {"kind": "metrics", "title": "Prospect metrics", "items": metrics_items},
            {"kind": "key_value", "title": "Account profile", "rows": kv_rows},
            {
                "kind": "reasons",
                "title": "Qualification signals",
                "items": _collect_reasons(prospect, dossier, qualification),
            },
            {
                "kind": "evidence_links",
                "title": "Evidence & sources",
                "links": _collect_evidence_links(prospect, dossier, normalized_contacts),
            },
        ]
    )

    fields: dict[str, Any] = {
        "company": company,
        "industry": industry,
        "fit_score": fit_score,
        "contact_count": contact_count,
        "stage": stage,
        "prospect_id": str(prospect["id"]).strip() if prospect.get("id") is not None else "",
        "prospect_version": prospect.get("version"),
        "policy_version": qualification.get("policy_version"),
    }
    subtitle_parts = [p for p in (domain, industry if industry != "unspecified" else "") if p]
    crm_company_id = str(prospect["company_id"]).strip() if prospect.get("company_id") else None
    crm_person_id = next((c["person_id"] for c in normalized_contacts if c.get("person_id")), None)
    operation_action_id = (
        str(prospect["operation_action_id"]).strip()
        if prospect.get("operation_action_id")
        else None
    )

    target_upsert = upsert_fn or review.upsert_item
    upsert_kwargs: dict[str, Any] = {
        "external_key": f"prospect:{raw_key}",
        "title": company,
        "subtitle": " · ".join(subtitle_parts),
        "status": review_status,
        "priority_score": fit_score,
        "fields": fields,
        "suggested_fields": {},
        "sections": sections,
        "crm_person_id": crm_person_id,
        "crm_company_id": crm_company_id,
    }
    if operation_action_id is not None:
        upsert_kwargs["operation_action_id"] = operation_action_id
    if target_upsert is review.upsert_item:
        upsert_kwargs["allow_terminal_status"] = True
    return target_upsert(tenant_id, room_id, **upsert_kwargs)


def apply_sales_review_decision(
    sales_service: Any,
    item: review.ReviewItem,
    *,
    action_id: str,
    actor: str,
    reason: str = "",
) -> dict[str, Any]:
    """Propagate a human review decision back to ``robothor.sales.service.Sales``.

    Calls ``Sales.accept`` with the projected ``prospect_version`` and
    ``policy_version`` guards for ``approve`` and ``reject`` so stale dossiers
    raise ``Conflict`` instead of silently promoting unreviewed edits. ``hold``
    keeps the prospect in human review without accepting or rejecting it.
    """
    prospect_id = str(item.fields.get("prospect_id") or "").strip()
    if not prospect_id:
        if item.external_key.startswith("prospect:"):
            prospect_id = item.external_key.removeprefix("prospect:")
        else:
            raise ValueError("review item is missing prospect_id")

    if action_id == "hold":
        return {"prospect_id": prospect_id, "applied": False, "outcome": "hold"}
    if action_id not in {"approve", "reject"}:
        raise ValueError(f"unsupported sales review action {action_id!r}")

    expected_version = item.fields.get("prospect_version")
    expected_policy_version = item.fields.get("policy_version")
    sales_service.accept(
        prospect_id,
        action_id == "approve",
        actor,
        reason,
        expected_version=expected_version,
        expected_policy_version=expected_policy_version,
    )
    return {
        "prospect_id": prospect_id,
        "applied": True,
        "outcome": "accepted" if action_id == "approve" else "rejected",
    }
