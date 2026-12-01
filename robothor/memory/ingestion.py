"""
Cross-Channel Ingestion Pipeline for Genus OS Memory System.

Accepts content from multiple channels (discord, email, cli, api, telegram)
and runs it through fact extraction and conflict resolution.

Architecture:
    Content + channel -> extract_facts -> resolve_and_store (each fact) -> result
"""

from __future__ import annotations

import json
import logging
from typing import Any

from robothor.db.connection import get_connection
from robothor.engine.sanitize import sanitize_log
from robothor.memory.conflicts import resolve_and_store
from robothor.memory.entities import extract_entities_batch, store_joint_entities_and_relations
from robothor.memory.facts import extract_facts, store_fact

logger = logging.getLogger(__name__)

VALID_CHANNELS = [
    "discord",
    "email",
    "cli",
    "api",
    "telegram",
    "gchat",
    "voice",
    "mcp",
    "camera",
    "conversation",
    "crm",
]


async def ingest_content(
    content: str,
    source_channel: str,
    content_type: str,
    metadata: dict[str, Any] | None = None,
    tenant_id: str = "",
) -> dict[str, Any]:
    """Ingest content from any channel, extracting and storing facts.

    Args:
        content: The raw content to ingest.
        source_channel: Channel the content came from (discord, email, etc.).
        content_type: Type of content (conversation, email, decision, etc.).
        metadata: Optional channel-specific metadata.
        tenant_id: Tenant the content belongs to. Empty falls through to
            DEFAULT_TENANT, preserving behaviour for callers that never passed
            one. Every downstream store already accepted a tenant; this was the
            only place the value was dropped, so content from any tenant was
            written to the default one.

    Returns:
        Dict with ingestion results including facts processed.

    Raises:
        ValueError: If content is empty.
    """
    if not content or not content.strip():
        raise ValueError("Content cannot be empty")

    logger.info(
        "Extracting facts from %s content (%d chars) via %s",
        sanitize_log(content_type),
        len(content),
        sanitize_log(source_channel),
    )
    facts = await extract_facts(content)
    logger.info("Extracted %d facts", len(facts))

    stored_ids: list[int] = []
    stored_fact_pairs: list[tuple[int, dict[str, Any]]] = []
    skipped = 0
    kept_confirmed = 0

    for fact in facts:
        try:
            result = await resolve_and_store(
                fact=fact,
                source_content=content,
                source_type=content_type,
                tenant_id=tenant_id,
            )
            if result.get("action") == "kept_confirmed":
                # Overruled by an operator-confirmed fact: stored inactive for
                # the record, but its entities are the relations the operator
                # corrected, so it is not a processed fact.
                kept_confirmed += 1
                if result.get("new_id"):
                    _set_source_channel(result["new_id"], source_channel, metadata)
                logger.info("Kept operator-confirmed fact %s", result.get("existing_id"))
            elif result.get("new_id"):
                stored_ids.append(result["new_id"])
                stored_fact_pairs.append((result["new_id"], fact))
                _set_source_channel(result["new_id"], source_channel, metadata)
                logger.info("Stored fact %d: %s", result["new_id"], fact["fact_text"][:80])
            else:
                skipped += 1
                logger.info("Skipped fact (dedup): %s", fact["fact_text"][:80])
        except Exception as e:
            logger.warning("Conflict resolution failed (%s), storing directly", e)
            fact_id = await store_fact(fact, content, content_type, metadata, tenant_id=tenant_id)
            stored_ids.append(fact_id)
            stored_fact_pairs.append((fact_id, fact))
            _set_source_channel(fact_id, source_channel, metadata)

    # Persist joint entities/relations directly for facts that emitted them, and
    # run batch entity extraction only for stored facts that did not.
    entity_results: dict[str, Any] = {"entities_stored": 0, "relations_stored": 0}
    if stored_ids:
        with_joint = [
            (fid, f)
            for fid, f in stored_fact_pairs
            if f.get("entity_details") or f.get("relations")
        ]
        without_joint_ids = [
            fid
            for fid, f in stored_fact_pairs
            if not (f.get("entity_details") or f.get("relations"))
        ]
        try:
            entities_stored = 0
            relations_stored = 0
            if with_joint:
                joint_res = await store_joint_entities_and_relations(
                    with_joint, tenant_id=tenant_id
                )
                entities_stored += joint_res.get("entities_stored", 0)
                relations_stored += joint_res.get("relations_stored", 0)
            if without_joint_ids:
                batch_res = await extract_entities_batch(without_joint_ids, tenant_id=tenant_id)
                entities_stored += batch_res.get("entities_stored", 0)
                relations_stored += batch_res.get("relations_stored", 0)
            entity_results = {
                "entities_stored": entities_stored,
                "relations_stored": relations_stored,
            }
            logger.info(
                "Entity extraction: %d entities, %d relations",
                entities_stored,
                relations_stored,
            )
        except Exception as e:
            logger.warning("Entity extraction failed: %s", e)

    # Route verbatim reference values (account ids, phone numbers) to the
    # Knowledge Vault so they survive byte-for-byte. Gated, best-effort (WS-6).
    from robothor.memory.vault import _vault_populate_enabled, populate_vault_from_content

    vault_stored = 0
    if _vault_populate_enabled():
        try:
            vault_stored = len(
                await populate_vault_from_content(
                    content, source=source_channel, tenant_id=tenant_id
                )
            )
        except Exception as e:
            logger.warning("Vault auto-populate failed: %s", e)

    return {
        "source_channel": source_channel,
        "content_type": content_type,
        "facts_processed": len(stored_ids),
        "facts_skipped": skipped,
        "facts_kept_confirmed": kept_confirmed,
        "fact_ids": stored_ids,
        "entities_stored": entity_results.get("entities_stored", 0),
        "relations_stored": entity_results.get("relations_stored", 0),
        "vault_stored": vault_stored,
    }


def _set_source_channel(
    fact_id: int, source_channel: str, metadata: dict[str, Any] | None = None
) -> None:
    """Update a fact's source_channel and merge metadata."""
    with get_connection() as conn:
        cur = conn.cursor()
        if metadata:
            cur.execute(
                """
                UPDATE memory_facts
                SET source_channel = %s,
                    metadata = metadata || %s
                WHERE id = %s
                """,
                (source_channel, json.dumps(metadata), fact_id),
            )
        else:
            cur.execute(
                """
                UPDATE memory_facts
                SET source_channel = %s
                WHERE id = %s
                """,
                (source_channel, fact_id),
            )
