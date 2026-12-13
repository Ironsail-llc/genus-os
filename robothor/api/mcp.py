"""
MCP Server for Genus OS Memory System.

Provides a Model Context Protocol (MCP) interface so external models
(Claude Code, Cursor, etc.) can access the memory system. Runs locally
with stdio transport.

Architecture:
    MCP Client -> stdio -> this server -> robothor.* modules -> PostgreSQL

Tools (44):
    - Memory: search_memory, store_memory, get_stats, get_entity
    - Vision: look, who_is_here, enroll_face, set_vision_mode
    - Memory blocks: memory_block_read, memory_block_write, memory_block_list, append_to_block
    - CRM interaction: log_interaction
    - CRM People: create_person, get_person, update_person, list_people, delete_person
    - CRM Companies: create_company, get_company, update_company, list_companies, delete_company
    - CRM Notes: create_note, get_note, list_notes, update_note, delete_note
    - CRM Tasks: create_task, get_task, list_tasks, update_task, delete_task,
      resolve_task, list_agent_tasks, approve_task, reject_task
    - CRM Notifications: send_notification, get_inbox, ack_notification
    - CRM Metadata: get_metadata_objects, get_object_metadata, search_records
    - CRM Conversations: list_conversations, get_conversation,
      list_messages, create_message, toggle_conversation_status

    Business-specific tools (healthcare, ERP, etc.) are loaded dynamically
    via adapters in ~/.config/robothor/adapters/. See engine/adapters.py.

Start:
    python -m robothor.api.mcp
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from typing import Any, cast

import httpx

from robothor.crm.tool_ids import CRM_TOOLS, id_argument_error

_MCPDecoratorFactory = Callable[
    [],
    Callable[[Callable[..., Any]], Callable[..., Any]],
]

# ─── Service URL Resolution ──────────────────────────────────────────


def _default_bridge_url() -> str:
    try:
        from robothor.config import get_config

        return get_config().bridge_url
    except Exception:
        return "http://127.0.0.1:9100"


def _default_vision_url() -> str:
    try:
        from robothor.config import get_config

        return get_config().vision_url
    except Exception:
        return "http://127.0.0.1:8600"


BRIDGE_URL = os.environ.get("BRIDGE_URL") or _default_bridge_url()
VISION_URL = os.environ.get("VISION_SERVICE_URL") or _default_vision_url()


def _svc_url(service: str, path: str = "") -> str:
    """Resolve a service URL with optional service registry fallback."""
    try:
        from robothor.services.registry import get_service_url

        url = get_service_url(service, path)
        if url:
            return url
    except ImportError:
        pass
    fallback = {"bridge": BRIDGE_URL, "vision": VISION_URL}
    return f"{fallback.get(service, 'http://localhost')}{path}"


# ─── Tool Definitions ────────────────────────────────────────────────


def get_tool_definitions() -> list[dict[str, Any]]:
    """Return the list of MCP tool definitions."""
    return [
        # Memory tools
        {
            "name": "search_memory",
            "description": "Search memory for facts semantically related to a query.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The search query"},
                    "limit": {
                        "type": "integer",
                        "description": (
                            "Maximum number of results; omit it to get as much as the "
                            "recall context cap holds"
                        ),
                    },
                },
                "required": ["query"],
            },
        },
        {
            "name": "store_memory",
            "description": "Store new content in memory. Extracts facts automatically.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "The content to store"},
                    "content_type": {
                        "type": "string",
                        "description": "Type of content: conversation, email, decision, preference, technical",
                    },
                },
                "required": ["content", "content_type"],
            },
        },
        {
            "name": "record_resolution",
            "description": (
                "Record that an open item, alert, or decision has been resolved or closed. "
                "Writes a discrete, high-importance resolution fact and (when enabled) retires "
                "the matching open fact(s), so later recall returns the CURRENT state instead "
                "of the stale 'open / needs review' framing. Call this whenever the operator "
                "confirms, closes, or resolves something."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "open_item": {
                        "type": "string",
                        "description": "The item that was open, e.g. 'the OpenRouter Inwood login alert'",
                    },
                    "outcome": {
                        "type": "string",
                        "description": "How it resolved, e.g. 'confirmed legitimate — it was the operator's own device'",
                    },
                    "confirmed_by": {
                        "type": "string",
                        "description": "Who confirmed it (optional), e.g. 'the operator'",
                    },
                },
                "required": ["open_item", "outcome"],
            },
        },
        {
            "name": "get_stats",
            "description": "Get memory system statistics.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "get_entity",
            "description": "Look up an entity and its relationships in the knowledge graph.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "The entity name to look up"}
                },
                "required": ["name"],
            },
        },
        {
            "name": "get_knowledge_gaps",
            "description": "Analyze the knowledge graph for gaps: orphaned entities, low-confidence facts, type imbalances, thin clusters, and uncertainty signals.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        # Vision tools
        {
            "name": "look",
            "description": "Look through the webcam — capture a snapshot and analyze it with vision AI.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "What to look for or analyze (default: general scene description)",
                    }
                },
            },
        },
        {
            "name": "who_is_here",
            "description": "Check who is currently visible or detected by the vision system.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "enroll_face",
            "description": "Enroll a person's face for future recognition. Person must be visible to the camera. Optionally link the enrolled label to a person in the CRM identity graph (person_id, or a free-text person_name if no CRM record exists yet).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Name of the person to enroll"},
                    "person_id": {
                        "type": "string",
                        "description": "Optional crm_people id to link this face label to (takes precedence over person_name for display_name)",
                    },
                    "person_name": {
                        "type": "string",
                        "description": "Optional free-text display name for this face label, used when no person_id is given or resolvable",
                    },
                },
                "required": ["name"],
            },
        },
        {
            "name": "set_vision_mode",
            "description": "Switch the vision service mode. Modes: disarmed (no processing), basic (motion only), armed (full YOLO + face ID + escalation), disabled (service deliberately off, persists across restarts).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "description": "Vision mode: disarmed, basic, armed, or disabled",
                        "enum": ["disarmed", "basic", "armed", "disabled"],
                    }
                },
                "required": ["mode"],
            },
        },
        {
            "name": "enroll_face_from_image",
            "description": "Enroll a person's face from saved image files (snapshots, photos). Does not require the person to be in front of the camera. Optionally link the enrolled label to a person in the CRM identity graph (person_id, or a free-text person_name if no CRM record exists yet).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Name of the person to enroll"},
                    "image_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of absolute file paths to images containing the person's face",
                    },
                    "person_id": {
                        "type": "string",
                        "description": "Optional crm_people id to link this face label to (takes precedence over person_name for display_name)",
                    },
                    "person_name": {
                        "type": "string",
                        "description": "Optional free-text display name for this face label, used when no person_id is given or resolvable",
                    },
                },
                "required": ["name", "image_paths"],
            },
        },
        {
            "name": "list_enrolled_faces",
            "description": "List all enrolled faces in the vision system.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "unenroll_face",
            "description": "Remove a person from face enrollment.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Name of the person to unenroll"}
                },
                "required": ["name"],
            },
        },
        # Memory block tools
        {
            "name": "memory_block_read",
            "description": "Read a named memory block. Blocks are persistent, structured working memory.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "block_name": {
                        "type": "string",
                        "description": "Name of the memory block to read",
                    }
                },
                "required": ["block_name"],
            },
        },
        {
            "name": "memory_block_write",
            "description": "Write/replace the content of a named memory block. Content is truncated to the block's max_chars limit.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "block_name": {
                        "type": "string",
                        "description": "Name of the memory block to write",
                    },
                    "content": {
                        "type": "string",
                        "description": "New content for the block (replaces existing)",
                    },
                },
                "required": ["block_name", "content"],
            },
        },
        {
            "name": "memory_block_list",
            "description": "List all memory blocks with their sizes, types, and last-updated timestamps.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        # CRM interaction
        {
            "name": "log_interaction",
            "description": "Log an interaction to the CRM. Creates conversation records and resolves contacts.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "contact_name": {"type": "string", "description": "Name of the contact"},
                    "channel": {
                        "type": "string",
                        "description": "Channel: email, telegram, voice, web, gchat, api",
                    },
                    "direction": {
                        "type": "string",
                        "description": "Direction: incoming or outgoing",
                        "enum": ["incoming", "outgoing"],
                    },
                    "content_summary": {
                        "type": "string",
                        "description": "Brief summary of the interaction",
                    },
                    "channel_identifier": {
                        "type": "string",
                        "description": "Channel-specific identifier (email address, phone number, etc.)",
                    },
                },
                "required": ["contact_name", "channel", "direction", "content_summary"],
            },
        },
        # CRM People
        {
            "name": "create_person",
            "description": "Create a person in the CRM. Returns the new person's ID.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "firstName": {"type": "string", "description": "First name"},
                    "lastName": {"type": "string", "description": "Last name"},
                    "email": {"type": "string", "description": "Email address"},
                    "phone": {"type": "string", "description": "Phone number"},
                },
                "required": ["firstName"],
            },
        },
        {
            "name": "get_person",
            "description": "Get a person's full profile by ID, including company info.",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "Person UUID"}},
                "required": ["id"],
            },
        },
        {
            "name": "update_person",
            "description": "Update a person's fields. Only provided fields are changed.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Person UUID"},
                    "firstName": {"type": "string"},
                    "lastName": {"type": "string"},
                    "email": {"type": "string"},
                    "phone": {"type": "string"},
                    "jobTitle": {"type": "string"},
                    "city": {"type": "string"},
                    "companyId": {"type": "string", "description": "Company UUID to link"},
                    "linkedinUrl": {"type": "string"},
                    "avatarUrl": {"type": "string"},
                    "doNotContact": {
                        "type": "boolean",
                        "description": (
                            "Outreach opt-out. True refuses every outbound email to this "
                            "person; false lifts it. Set true when they ask to be removed."
                        ),
                    },
                },
                "required": ["id"],
            },
        },
        {
            "name": "list_people",
            "description": "List people in the CRM, optionally filtered by search term.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "search": {"type": "string", "description": "Search by name"},
                    "limit": {
                        "type": "integer",
                        "description": "Max results (default 20)",
                        "default": 20,
                    },
                },
            },
        },
        {
            "name": "delete_person",
            "description": "Delete a person from the CRM (soft delete).",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "Person UUID"}},
                "required": ["id"],
            },
        },
        # CRM Companies
        {
            "name": "create_company",
            "description": "Create a company in the CRM. Returns the new company's ID.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Company name"},
                    "domainName": {"type": "string", "description": "Website domain"},
                    "employees": {"type": "integer", "description": "Number of employees"},
                    "address": {"type": "string", "description": "Street address"},
                    "linkedinUrl": {"type": "string"},
                    "idealCustomerProfile": {"type": "boolean", "default": False},
                },
                "required": ["name"],
            },
        },
        {
            "name": "get_company",
            "description": "Get a company's profile by ID.",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "Company UUID"}},
                "required": ["id"],
            },
        },
        {
            "name": "update_company",
            "description": "Update a company's fields. Only provided fields are changed.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Company UUID"},
                    "name": {"type": "string"},
                    "domainName": {"type": "string"},
                    "employees": {"type": "integer"},
                    "address": {"type": "string"},
                    "linkedinUrl": {"type": "string"},
                    "idealCustomerProfile": {"type": "boolean"},
                },
                "required": ["id"],
            },
        },
        {
            "name": "list_companies",
            "description": "List companies in the CRM, optionally filtered by name.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "search": {"type": "string", "description": "Search by company name"},
                    "limit": {
                        "type": "integer",
                        "description": "Max results (default 50)",
                        "default": 50,
                    },
                },
            },
        },
        {
            "name": "delete_company",
            "description": "Delete a company from the CRM (soft delete).",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "Company UUID"}},
                "required": ["id"],
            },
        },
        # CRM Notes
        {
            "name": "create_note",
            "description": "Create a note in the CRM, optionally linked to a person or company.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Note title"},
                    "body": {"type": "string", "description": "Note body"},
                    "personId": {"type": "string", "description": "Person UUID to link"},
                    "companyId": {"type": "string", "description": "Company UUID to link"},
                },
                "required": ["title", "body"],
            },
        },
        {
            "name": "get_note",
            "description": "Get a note by ID.",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "Note UUID"}},
                "required": ["id"],
            },
        },
        {
            "name": "list_notes",
            "description": "List notes, optionally filtered by person or company.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "personId": {"type": "string", "description": "Filter by person UUID"},
                    "companyId": {"type": "string", "description": "Filter by company UUID"},
                    "limit": {
                        "type": "integer",
                        "description": "Max results (default 50)",
                        "default": 50,
                    },
                },
            },
        },
        {
            "name": "update_note",
            "description": "Update a note's fields.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Note UUID"},
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    "personId": {"type": "string"},
                    "companyId": {"type": "string"},
                },
                "required": ["id"],
            },
        },
        {
            "name": "delete_note",
            "description": "Delete a note from the CRM (soft delete).",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "Note UUID"}},
                "required": ["id"],
            },
        },
        # CRM Tasks
        {
            "name": "create_task",
            "description": "Create a task in the CRM, optionally linked to a person or company. Use assignedToAgent for agent-to-agent coordination.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Task title"},
                    "body": {"type": "string", "description": "Task description"},
                    "status": {
                        "type": "string",
                        "description": "Status: TODO, IN_PROGRESS, REVIEW, DONE",
                        "default": "TODO",
                    },
                    "dueAt": {"type": "string", "description": "Due date (ISO 8601)"},
                    "personId": {"type": "string", "description": "Person UUID to link"},
                    "companyId": {"type": "string", "description": "Company UUID to link"},
                    "assignedToAgent": {
                        "type": "string",
                        "description": "Agent ID to assign (e.g. email-responder, supervisor)",
                    },
                    "createdByAgent": {
                        "type": "string",
                        "description": "Agent ID that created this task",
                    },
                    "priority": {
                        "type": "string",
                        "description": "Priority: low, normal, high, urgent",
                        "default": "normal",
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Tags for categorization",
                    },
                    "parentTaskId": {
                        "type": "string",
                        "description": "Parent task UUID for subtask chains",
                    },
                    "requiresHuman": {
                        "type": "boolean",
                        "description": "If true, no automated process can resolve this task — only the operator/Helm can",
                        "default": False,
                    },
                    "objective": {
                        "type": "string",
                        "description": (
                            "Goal this task drives — shown to spawned children as the "
                            "objective to pursue"
                        ),
                    },
                    "nextAction": {
                        "type": "string",
                        "description": (
                            "The single next step a future beat should take. Written by "
                            "the forward planner or by a run that is handing off."
                        ),
                    },
                    "nextActionAgent": {
                        "type": "string",
                        "description": "Agent expected to take `nextAction`",
                    },
                    "questionForOperator": {
                        "type": "string",
                        "description": (
                            "Concrete question blocking progress — surfaced to the operator"
                        ),
                    },
                    "followUpAt": {
                        "type": "string",
                        "description": (
                            "ISO 8601 time to snooze until; the task stays hidden from the "
                            "pool/queue until it passes"
                        ),
                    },
                },
                "required": ["title"],
            },
        },
        {
            "name": "get_task",
            "description": "Get a task by ID.",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "Task UUID"}},
                "required": ["id"],
            },
        },
        {
            "name": "list_tasks",
            "description": "List tasks, optionally filtered by status, person, agent, tags, or priority.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "description": "Filter by status"},
                    "personId": {"type": "string", "description": "Filter by person UUID"},
                    "assignedToAgent": {
                        "type": "string",
                        "description": "Filter by assigned agent",
                    },
                    "createdByAgent": {"type": "string", "description": "Filter by creating agent"},
                    "priority": {"type": "string", "description": "Filter by priority"},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Filter by tags (containment)",
                    },
                    "excludeResolved": {"type": "boolean", "description": "Exclude resolved tasks"},
                    "requiresHuman": {
                        "type": "boolean",
                        "description": "Filter by requires_human flag (true/false)",
                    },
                    "overdue": {
                        "type": "boolean",
                        "description": "Only open tasks past their due time",
                    },
                    "unowned": {
                        "type": "boolean",
                        "description": (
                            "Only open tasks no agent owns, or that wait on a person "
                            "(requires_human)"
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max results (default 50)",
                        "default": 50,
                    },
                },
            },
        },
        {
            "name": "update_task",
            "description": "Update a task's fields.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Task UUID"},
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    "status": {"type": "string"},
                    "dueAt": {"type": "string"},
                    "personId": {"type": "string"},
                    "companyId": {"type": "string"},
                    "assignedToAgent": {"type": "string", "description": "Reassign to agent"},
                    "priority": {"type": "string", "description": "New priority"},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "New tags",
                    },
                    "resolution": {"type": "string", "description": "Resolution summary"},
                    "requiresHuman": {
                        "type": "boolean",
                        "description": "If true, no automated process can resolve this task",
                    },
                    "objective": {
                        "type": "string",
                        "description": (
                            "Goal this task drives — shown to spawned children as the "
                            "objective to pursue"
                        ),
                    },
                    "nextAction": {
                        "type": "string",
                        "description": (
                            "The single next step a future beat should take. Written by "
                            "the forward planner or by a run that is handing off."
                        ),
                    },
                    "nextActionAgent": {
                        "type": "string",
                        "description": "Agent expected to take `nextAction`",
                    },
                    "questionForOperator": {
                        "type": "string",
                        "description": (
                            "Concrete question blocking progress — surfaced to the operator"
                        ),
                    },
                    "followUpAt": {
                        "type": "string",
                        "description": (
                            "ISO 8601 time to snooze until; the task stays hidden from the "
                            "pool/queue until it passes"
                        ),
                    },
                },
                "required": ["id"],
            },
        },
        {
            "name": "delete_task",
            "description": "Delete a task from the CRM (soft delete).",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "Task UUID"}},
                "required": ["id"],
            },
        },
        # CRM Task Coordination
        {
            "name": "resolve_task",
            "description": "Mark a task as DONE with a resolution summary.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Task UUID"},
                    "resolution": {
                        "type": "string",
                        "description": "What was done to complete the task",
                    },
                },
                "required": ["id", "resolution"],
            },
        },
        {
            "name": "list_agent_tasks",
            "description": "List tasks assigned to a specific agent, ordered by priority.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agentId": {
                        "type": "string",
                        "description": "Agent ID to get tasks for",
                    },
                    "includeUnassigned": {
                        "type": "boolean",
                        "description": "Include unassigned tasks",
                        "default": False,
                    },
                    "status": {"type": "string", "description": "Filter by status"},
                    "excludeResolved": {
                        "type": "boolean",
                        "description": "Exclude DONE tasks (default true)",
                        "default": True,
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max results (default 50)",
                        "default": 50,
                    },
                },
                "required": ["agentId"],
            },
        },
        # CRM Task Review Workflow
        {
            "name": "approve_task",
            "description": "Approve a task in REVIEW status. Sends review_approved notification to assignee.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Task UUID"},
                    "resolution": {
                        "type": "string",
                        "description": "Approval resolution (e.g. 'Approved: reply looks good')",
                    },
                },
                "required": ["id", "resolution"],
            },
        },
        {
            "name": "reject_task",
            "description": "Reject a task in REVIEW status. Reverts to IN_PROGRESS, sends review_rejected notification.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Task UUID"},
                    "reason": {
                        "type": "string",
                        "description": "Why the task was rejected",
                    },
                    "changeRequests": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Specific changes requested (creates subtasks)",
                    },
                },
                "required": ["id", "reason"],
            },
        },
        # CRM Notifications
        {
            "name": "send_notification",
            "description": "Send a notification to another agent.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "fromAgent": {"type": "string", "description": "Sending agent ID"},
                    "toAgent": {"type": "string", "description": "Receiving agent ID"},
                    "notificationType": {
                        "type": "string",
                        "description": "Type: task_assigned, review_requested, review_approved, review_rejected, blocked, unblocked, agent_error, info, custom",
                    },
                    "subject": {"type": "string", "description": "Notification subject"},
                    "body": {"type": "string", "description": "Notification body"},
                    "metadata": {"type": "object", "description": "Additional metadata"},
                    "taskId": {"type": "string", "description": "Linked task UUID"},
                },
                "required": ["fromAgent", "toAgent", "notificationType", "subject"],
            },
        },
        {
            "name": "get_inbox",
            "description": (
                "Use this for the agent's own notification queue, which is not email; "
                "for the operator's mailbox use gws_gmail_search. Returns the notifications "
                "other agents and the engine have raised for this agent, newest first."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agentId": {"type": "string", "description": "Agent ID"},
                    "unreadOnly": {
                        "type": "boolean",
                        "description": "Only unread notifications (default: true)",
                        "default": True,
                    },
                    "typeFilter": {
                        "type": "string",
                        "description": "Filter by notification type",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max results (default 50)",
                        "default": 50,
                    },
                },
                "required": ["agentId"],
            },
        },
        {
            "name": "ack_notification",
            "description": "Acknowledge a notification (mark as read + acknowledged).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "notificationId": {"type": "string", "description": "Notification UUID"},
                },
                "required": ["notificationId"],
            },
        },
        # Memory Block Append
        {
            "name": "append_to_block",
            "description": "Append a line to a memory block (atomic, auto-trims oldest entries). Used for shared working state.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "block_name": {
                        "type": "string",
                        "description": "Name of the memory block",
                    },
                    "entry": {
                        "type": "string",
                        "description": "Line to append (auto-prepends timestamp)",
                    },
                    "maxEntries": {
                        "type": "integer",
                        "description": "Max entries to keep (default 20)",
                        "default": 20,
                    },
                },
                "required": ["block_name", "entry"],
            },
        },
        # CRM Metadata
        {
            "name": "get_metadata_objects",
            "description": "List available CRM object types (tables) and their labels.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "get_object_metadata",
            "description": "Get column definitions for a CRM object type.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "objectName": {
                        "type": "string",
                        "description": "Table name: crm_people, crm_companies, crm_notes, crm_tasks, crm_conversations, crm_messages",
                    }
                },
                "required": ["objectName"],
            },
        },
        {
            "name": "search_records",
            "description": "Search across CRM tables by keyword.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search keyword"},
                    "objectName": {"type": "string", "description": "Limit to specific table"},
                    "limit": {
                        "type": "integer",
                        "description": "Max results (default 20)",
                        "default": 20,
                    },
                },
                "required": ["query"],
            },
        },
        # CRM Conversations
        {
            "name": "list_conversations",
            "description": "List CRM conversations filtered by status (open, resolved, pending, snoozed).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "description": "Filter by status (default: open)",
                        "default": "open",
                    },
                    "page": {
                        "type": "integer",
                        "description": "Page number (default: 1)",
                        "default": 1,
                    },
                },
            },
        },
        {
            "name": "get_conversation",
            "description": (
                "Use this for one stored CRM conversation thread; for a live Gmail thread "
                "use gws_gmail_get. Returns the CRM's ingested record of the conversation plus "
                "the contact it belongs to — it can be stale and it is never the mailbox."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "conversationId": {"type": "integer", "description": "Conversation ID"}
                },
                "required": ["conversationId"],
            },
        },
        {
            "name": "list_messages",
            "description": (
                "Use this for the CRM's stored record of past correspondence with a contact; "
                "for live email use gws_gmail_search. Returns every ingested message in one "
                "CRM conversation — not a mailbox, and never an unread count."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "conversationId": {"type": "integer", "description": "Conversation ID"}
                },
                "required": ["conversationId"],
            },
        },
        {
            "name": "create_message",
            "description": "Create a message in a conversation.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "conversationId": {"type": "integer", "description": "Conversation ID"},
                    "content": {"type": "string", "description": "Message content"},
                    "messageType": {
                        "type": "string",
                        "description": "incoming or outgoing (default: outgoing)",
                        "default": "outgoing",
                    },
                    "private": {
                        "type": "boolean",
                        "description": "Private note (default: false)",
                        "default": False,
                    },
                },
                "required": ["conversationId", "content"],
            },
        },
        {
            "name": "toggle_conversation_status",
            "description": "Change a conversation's status (open, resolved, pending, snoozed).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "conversationId": {"type": "integer", "description": "Conversation ID"},
                    "status": {
                        "type": "string",
                        "description": "New status: open, resolved, pending, snoozed",
                    },
                },
                "required": ["conversationId", "status"],
            },
        },
    ]


# ─── Tool Handlers ───────────────────────────────────────────────────

#: The tools that read or write memory. Each acts as the session's tenant.
_MEMORY_TOOLS = frozenset(
    {
        "search_memory",
        "store_memory",
        "get_stats",
        "get_entity",
        "get_knowledge_gaps",
        "memory_block_read",
        "memory_block_write",
        "memory_block_list",
        "append_to_block",
    }
)


async def _session_tenant(arguments: dict[str, Any]) -> str:
    """The tenant this MCP session acts as. Raises ``TenantRequiredError``.

    An MCP server is one stdio process per client, so its tenant is the one the
    process runs as: ``ROBOTHOR_TENANT_ID``, then ``ROBOTHOR_DEFAULT_TENANT`` --
    the same binding its database connections use for row-level security. A
    process with neither falls to the single-tenant rule in
    :mod:`robothor.tenancy.acting`. A ``tenant_id`` argument may restate that
    tenant but never redirect it: the model writes the arguments.
    """
    from robothor.db.connection import process_tenant
    from robothor.tenancy.acting import TenantRequiredError, resolve_acting_tenant

    bound = process_tenant()
    tenant = bound or await asyncio.to_thread(resolve_acting_tenant, "", surface="mcp")
    asked = str(arguments.get("tenant_id") or "").strip()
    if asked and asked != tenant:
        raise TenantRequiredError(
            f"mcp: this session acts as tenant {tenant!r}; a tenant_id argument cannot "
            "redirect it to another tenant."
        )
    return tenant


async def handle_tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Handle an MCP tool call and return result."""

    # Id shape first, for the CRM tools. This dispatcher hands arguments
    # straight to the DAL, so an LLM-invented id ("bob.quill@example.com",
    # "85105") reached the uuid-typed SQL parameter verbatim and raised
    # psycopg2 InvalidTextRepresentation — the same crash the engine's
    # handler path fixed on 2026-09-13, one file over. Same validator, so
    # both surfaces refuse the same values with the same message.
    if name in CRM_TOOLS:
        bad_id = id_argument_error(name, arguments)
        if bad_id is not None:
            return bad_id

    # ── Memory tools ── each acts as the session's tenant (``_session_tenant``).
    tenant = ""
    if name in _MEMORY_TOOLS:
        from robothor.tenancy.acting import TenantRequiredError

        try:
            tenant = await _session_tenant(arguments)
        except TenantRequiredError as refused:
            return {"error": str(refused)}

    if name == "search_memory":
        from robothor.memory.facts import search_facts
        from robothor.memory.recall import (
            recall_limit,
            row_text,
            superseded_fields,
            within_context_cap,
        )

        # The tool's rule (recall.py): fill the recall context cap unless the
        # client names a limit.
        results = within_context_cap(
            await search_facts(
                arguments.get("query", ""),
                limit=recall_limit(arguments.get("limit")),
                tenant_id=tenant,
            )
        )
        return {
            "results": [
                {
                    "fact": row_text(r),
                    "category": r["category"],
                    "confidence": r["confidence"],
                    "similarity": round(r.get("similarity") or 0, 4),
                    **superseded_fields(r),
                }
                for r in results
            ]
        }

    if name == "store_memory":
        # Delegates to the single shared implementation. This used to be its own
        # copy of the extract-and-store logic, and it had drifted: it passed no
        # tenant, so every write through the MCP surface landed in
        # DEFAULT_TENANT, and it never got the batch/timeout fixes applied to
        # the engine handler.
        from robothor.engine.tools.handlers.memory import store_memory_content

        return await store_memory_content(
            arguments.get("content", ""),
            arguments.get("content_type", "conversation"),
            tenant_id=tenant,
        )

    if name == "get_stats":
        from robothor.memory.facts import get_memory_stats

        return get_memory_stats(tenant_id=tenant)

    if name == "get_entity":
        from robothor.memory.entities import get_entity

        try:
            result = await get_entity(arguments.get("name", ""), tenant_id=tenant)
            return result or {"name": arguments.get("name", ""), "found": False}
        except Exception:
            return {"name": arguments.get("name", ""), "found": False}

    if name == "get_knowledge_gaps":
        from robothor.db.connection import tenant_scope
        from robothor.memory.gap_analysis import analyze_knowledge_gaps

        with tenant_scope(tenant):
            return await analyze_knowledge_gaps(tenant_id=tenant)

    # ── Vision proxy tools ──

    elif name == "look":
        prompt = arguments.get("prompt", "Describe what you see in this image in detail.")
        try:
            async with httpx.AsyncClient(timeout=300.0) as client:
                resp = await client.post(_svc_url("vision", "/look"), json={"prompt": prompt})
                resp.raise_for_status()
                data = resp.json()
                return {
                    "description": data.get("description", ""),
                    "snapshot_path": data.get("snapshot_path", ""),
                }
        except Exception as e:
            return {"error": f"Vision look failed: {e}"}

    elif name == "who_is_here":
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(_svc_url("vision", "/health"))
                resp.raise_for_status()
                data = resp.json()
                return {
                    "people_present": data.get("people_present", []),
                    "running": data.get("running", False),
                    "mode": data.get("mode"),
                    "last_detection": data.get("last_detection"),
                }
        except Exception as e:
            return {"error": f"Vision status check failed: {e}"}

    elif name == "enroll_face":
        face_name = arguments.get("name", "")
        if not face_name:
            return {"error": "Name is required for face enrollment"}
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(_svc_url("vision", "/enroll"), json={"name": face_name})
                resp.raise_for_status()
                return resp.json()  # type: ignore[no-any-return]
        except Exception as e:
            return {"error": f"Face enrollment failed: {e}"}

    elif name == "set_vision_mode":
        mode = arguments.get("mode", "")
        if mode not in ("disarmed", "basic", "armed", "disabled"):
            return {"error": f"Invalid mode: {mode}. Valid: disarmed, basic, armed, disabled"}
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(_svc_url("vision", "/mode"), json={"mode": mode})
                resp.raise_for_status()
                return resp.json()  # type: ignore[no-any-return]
        except Exception as e:
            return {"error": f"Mode switch failed: {e}"}

    elif name == "enroll_face_from_image":
        face_name = arguments.get("name", "")
        image_paths = arguments.get("image_paths", [])
        if not face_name:
            return {"error": "Name is required"}
        if not image_paths:
            return {"error": "image_paths is required"}
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(
                    _svc_url("vision", "/enroll-from-image"),
                    json={"name": face_name, "image_paths": image_paths},
                )
                resp.raise_for_status()
                return resp.json()  # type: ignore[no-any-return]
        except Exception as e:
            return {"error": f"Image-based enrollment failed: {e}"}

    elif name == "list_enrolled_faces":
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(_svc_url("vision", "/enrolled"))
                resp.raise_for_status()
                return resp.json()  # type: ignore[no-any-return]
        except Exception as e:
            return {"error": f"Failed to list enrolled faces: {e}"}

    elif name == "unenroll_face":
        face_name = arguments.get("name", "")
        if not face_name:
            return {"error": "Name is required"}
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(_svc_url("vision", "/unenroll"), json={"name": face_name})
                resp.raise_for_status()
                return resp.json()  # type: ignore[no-any-return]
        except Exception as e:
            return {"error": f"Unenrollment failed: {e}"}

    # ── Memory block tools ──

    elif name == "memory_block_read":
        from robothor.memory.blocks import read_block

        return read_block(arguments.get("block_name", ""), tenant_id=tenant)

    elif name == "memory_block_write":
        from robothor.memory.blocks import write_block

        return write_block(
            arguments.get("block_name", ""), arguments.get("content", ""), tenant_id=tenant
        )

    elif name == "memory_block_list":
        from robothor.memory.blocks import list_blocks

        return list_blocks(tenant_id=tenant)

    # ── CRM interaction ──

    elif name == "log_interaction":
        try:
            # The bridge is fail-closed (PR #176): every call must carry a
            # verifiable service token or it 401s.
            from robothor.constants import DEFAULT_TENANT
            from robothor.engine.tools.service_client import bridge_headers

            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    _svc_url("bridge", "/log-interaction"),
                    json={
                        k: arguments.get(k, "")
                        for k in [
                            "contact_name",
                            "channel",
                            "direction",
                            "content_summary",
                            "channel_identifier",
                        ]
                    },
                    headers=bridge_headers("engine:mcp", DEFAULT_TENANT),
                )
                resp.raise_for_status()
                return resp.json()  # type: ignore[no-any-return]
        except Exception as e:
            return {"error": f"Failed to log interaction: {e}"}

    # ── CRM People ──

    elif name == "create_person":
        from robothor.crm.dal import create_person

        person_id = create_person(
            arguments.get("firstName", ""),
            arguments.get("lastName", ""),
            arguments.get("email"),
            arguments.get("phone"),
        )
        return (
            {"id": person_id, "firstName": arguments.get("firstName", "")}
            if person_id
            else {"error": "Failed to create person"}
        )

    elif name == "get_person":
        from robothor.crm.dal import get_person

        return get_person(arguments["id"]) or {"error": "Person not found"}

    elif name == "update_person":
        from robothor.crm.dal import update_person

        pid = arguments.pop("id")
        field_map = {
            "firstName": "first_name",
            "lastName": "last_name",
            "email": "email",
            "phone": "phone",
            "jobTitle": "job_title",
            "city": "city",
            "companyId": "company_id",
            "linkedinUrl": "linkedin_url",
            "avatarUrl": "avatar_url",
            "doNotContact": "do_not_contact",
        }
        kwargs = {
            dal_key: arguments[arg_key]
            for arg_key, dal_key in field_map.items()
            if arg_key in arguments
        }
        return {"success": update_person(pid, **kwargs), "id": pid}

    elif name == "list_people":
        from robothor.crm.dal import list_people

        results = list_people(search=arguments.get("search"), limit=arguments.get("limit", 20))
        return {"people": results, "count": len(results)}

    elif name == "delete_person":
        from robothor.crm.dal import delete_person

        return {"success": delete_person(arguments["id"]), "id": arguments["id"]}

    # ── CRM Companies ──

    elif name == "create_company":
        from robothor.crm.dal import create_company

        company_id = create_company(
            name=arguments.get("name", ""),
            domain_name=arguments.get("domainName"),
            employees=arguments.get("employees"),
            address=arguments.get("address"),
            linkedin_url=arguments.get("linkedinUrl"),
            ideal_customer_profile=arguments.get("idealCustomerProfile", False),
        )
        return (
            {"id": company_id, "name": arguments.get("name", "")}
            if company_id
            else {"error": "Failed to create company"}
        )

    elif name == "get_company":
        from robothor.crm.dal import get_company

        return get_company(arguments["id"]) or {"error": "Company not found"}

    elif name == "update_company":
        from robothor.crm.dal import update_company

        cid = arguments.pop("id")
        field_map = {
            "name": "name",
            "domainName": "domain_name",
            "employees": "employees",
            "address": "address",
            "linkedinUrl": "linkedin_url",
            "idealCustomerProfile": "ideal_customer_profile",
        }
        kwargs = {
            dal_key: arguments[arg_key]
            for arg_key, dal_key in field_map.items()
            if arg_key in arguments
        }
        return {"success": update_company(cid, **kwargs), "id": cid}

    elif name == "list_companies":
        from robothor.crm.dal import list_companies

        results = list_companies(search=arguments.get("search"), limit=arguments.get("limit", 50))
        return {"companies": results, "count": len(results)}

    elif name == "delete_company":
        from robothor.crm.dal import delete_company

        return {"success": delete_company(arguments["id"]), "id": arguments["id"]}

    # ── CRM Notes ──

    elif name == "create_note":
        from robothor.crm.dal import create_note

        note_id = create_note(
            title=arguments.get("title", ""),
            body=arguments.get("body", ""),
            person_id=arguments.get("personId"),
            company_id=arguments.get("companyId"),
        )
        return (
            {"id": note_id, "title": arguments.get("title", "")}
            if note_id
            else {"error": "Failed to create note"}
        )

    elif name == "get_note":
        from robothor.crm.dal import get_note

        return get_note(arguments["id"]) or {"error": "Note not found"}

    elif name == "list_notes":
        from robothor.crm.dal import list_notes

        results = list_notes(
            person_id=arguments.get("personId"),
            company_id=arguments.get("companyId"),
            limit=arguments.get("limit", 50),
        )
        return {"notes": results, "count": len(results)}

    elif name == "update_note":
        from robothor.crm.dal import update_note

        nid = arguments.pop("id")
        field_map = {
            "title": "title",
            "body": "body",
            "personId": "person_id",
            "companyId": "company_id",
        }
        kwargs = {
            dal_key: arguments[arg_key]
            for arg_key, dal_key in field_map.items()
            if arg_key in arguments
        }
        return {"success": update_note(nid, **kwargs), "id": nid}

    elif name == "delete_note":
        from robothor.crm.dal import delete_note

        return {"success": delete_note(arguments["id"]), "id": arguments["id"]}

    # ── CRM Tasks ──

    elif name == "create_task":
        from robothor.crm.dal import create_task

        task_id = create_task(
            title=arguments.get("title", ""),
            body=arguments.get("body"),
            status=arguments.get("status", "TODO"),
            due_at=arguments.get("dueAt"),
            person_id=arguments.get("personId"),
            company_id=arguments.get("companyId"),
            assigned_to_agent=arguments.get("assignedToAgent"),
            created_by_agent=arguments.get("createdByAgent"),
            priority=arguments.get("priority", "normal"),
            tags=arguments.get("tags"),
            parent_task_id=arguments.get("parentTaskId"),
            requires_human=arguments.get("requiresHuman", False),
            objective=arguments.get("objective"),
            next_action=arguments.get("nextAction"),
            next_action_agent=arguments.get("nextActionAgent"),
            question_for_operator=arguments.get("questionForOperator"),
            follow_up_at=arguments.get("followUpAt"),
        )
        # Phase-1 contract: create_task returns {"error": reason} on
        # validation failure (e.g. malformed autonomy_budget). The dict is
        # truthy, so a bare `if task_id:` would wrap it as a success
        # response: {"id": {"error": ...}, "title": "..."}. The MCP tool
        # doesn't pass autonomy_budget today, so this branch is currently
        # unreachable — fix proactively so the next contributor who wires
        # the param doesn't walk into the bridge POST bug we just fixed
        # (mirror of crm/bridge/routers/notes_tasks.py).
        if isinstance(task_id, dict) and "error" in task_id:
            return task_id
        return (
            {"id": task_id, "title": arguments.get("title", "")}
            if task_id
            else {"error": "Failed to create task"}
        )

    elif name == "get_task":
        from robothor.crm.dal import get_task

        return get_task(arguments["id"]) or {"error": "Task not found"}

    elif name == "list_tasks":
        from robothor.crm.dal import list_tasks

        results = list_tasks(
            status=arguments.get("status"),
            person_id=arguments.get("personId"),
            assigned_to_agent=arguments.get("assignedToAgent"),
            created_by_agent=arguments.get("createdByAgent"),
            priority=arguments.get("priority"),
            tags=arguments.get("tags"),
            exclude_resolved=arguments.get("excludeResolved", False),
            requires_human=arguments.get("requiresHuman"),
            limit=arguments.get("limit", 50),
            overdue=bool(arguments.get("overdue", False)),
            unowned=bool(arguments.get("unowned", False)),
        )
        return {"tasks": results, "count": len(results)}

    elif name == "update_task":
        from robothor.crm.dal import update_task

        tid = arguments.pop("id")
        field_map = {
            "title": "title",
            "body": "body",
            "status": "status",
            "dueAt": "due_at",
            "personId": "person_id",
            "companyId": "company_id",
            "assignedToAgent": "assigned_to_agent",
            "priority": "priority",
            "tags": "tags",
            "resolution": "resolution",
            "requiresHuman": "requires_human",
            # Planner-loop fields. These were absent from the schema and this map,
            # so a caller writing nextAction got success:true and the step was
            # dropped — the forward planner lost the handoff it had just written.
            "objective": "objective",
            "nextAction": "next_action",
            "nextActionAgent": "next_action_agent",
            "questionForOperator": "question_for_operator",
            "followUpAt": "follow_up_at",
        }
        kwargs = {
            dal_key: arguments[arg_key]
            for arg_key, dal_key in field_map.items()
            if arg_key in arguments
        }
        result = {"success": update_task(tid, **kwargs), "id": tid}
        # Never accept a field and quietly not apply it: an unrecognised argument
        # is the exact shape of the bug above, so name it in the response.
        ignored = sorted(k for k in arguments if k not in field_map)
        if ignored:
            result["ignored_args"] = ignored
            result["warning"] = (
                "These arguments are not writable by update_task and were not "
                "applied: " + ", ".join(ignored)
            )
        return result

    elif name == "delete_task":
        from robothor.crm.dal import delete_task

        return {"success": delete_task(arguments["id"]), "id": arguments["id"]}

    # ── Task Coordination ──

    elif name == "resolve_task":
        from robothor.crm.dal import resolve_task

        ok = resolve_task(
            task_id=arguments["id"],
            resolution=arguments.get("resolution", ""),
        )
        return {"success": ok, "id": arguments["id"]}

    elif name == "list_agent_tasks":
        from robothor.crm.dal import list_agent_tasks

        results = list_agent_tasks(
            agent_id=arguments.get("agentId", ""),
            include_unassigned=arguments.get("includeUnassigned", False),
            status=arguments.get("status"),
            exclude_resolved=arguments.get("excludeResolved", True),
            limit=arguments.get("limit", 50),
        )
        return {"tasks": results, "count": len(results)}

    # ── Task Review Workflow ──

    elif name == "approve_task":
        from robothor.crm.dal import approve_task

        approve_result: bool | dict[str, Any] = approve_task(
            task_id=arguments["id"],
            resolution=arguments.get("resolution", "Approved"),
            reviewer="mcp-user",
        )
        if isinstance(approve_result, dict) and "error" in approve_result:
            return approve_result
        return {"success": True, "id": arguments["id"]}

    elif name == "reject_task":
        from robothor.crm.dal import reject_task

        reject_result: bool | dict[str, Any] = reject_task(
            task_id=arguments["id"],
            reason=arguments.get("reason", ""),
            reviewer="mcp-user",
            change_requests=arguments.get("changeRequests"),
        )
        if isinstance(reject_result, dict) and "error" in reject_result:
            return reject_result
        return {"success": True, "id": arguments["id"]}

    # ── Notifications ──

    elif name == "send_notification":
        from robothor.crm.dal import send_notification

        nid = send_notification(
            from_agent=arguments.get("fromAgent", ""),
            to_agent=arguments.get("toAgent", ""),
            notification_type=arguments.get("notificationType", ""),
            subject=arguments.get("subject", ""),
            body=arguments.get("body"),
            metadata=arguments.get("metadata"),
            task_id=arguments.get("taskId"),
        )
        return (
            {"id": nid, "subject": arguments.get("subject", "")}
            if nid
            else {"error": "Failed to send notification"}
        )

    elif name == "get_inbox":
        from robothor.crm.dal import get_agent_inbox

        results = get_agent_inbox(
            agent_id=arguments.get("agentId", ""),
            unread_only=arguments.get("unreadOnly", True),
            type_filter=arguments.get("typeFilter"),
            limit=arguments.get("limit", 50),
        )
        return {"notifications": results, "count": len(results)}

    elif name == "ack_notification":
        from robothor.crm.dal import acknowledge_notification

        ok = acknowledge_notification(arguments.get("notificationId", ""))
        return {"success": ok, "id": arguments.get("notificationId", "")}

    # ── Memory Block Append ──

    elif name == "append_to_block":
        from robothor.crm.dal import append_to_block

        ok = append_to_block(
            block_name=arguments.get("block_name", ""),
            entry=arguments.get("entry", ""),
            max_entries=arguments.get("maxEntries", 20),
            tenant_id=tenant,
        )
        return {"success": ok, "block_name": arguments.get("block_name", "")}

    # ── CRM Metadata ──

    elif name == "get_metadata_objects":
        from robothor.crm.dal import get_metadata_objects

        return {"objects": get_metadata_objects()}

    elif name == "get_object_metadata":
        from robothor.crm.dal import get_object_metadata

        return get_object_metadata(arguments.get("objectName", "")) or {"error": "Object not found"}

    elif name == "search_records":
        from robothor.crm.dal import search_records

        results = search_records(
            query=arguments.get("query", ""),
            object_name=arguments.get("objectName"),
            limit=arguments.get("limit", 20),
        )
        return {"results": results, "count": len(results)}

    # ── CRM Conversations ──

    elif name == "list_conversations":
        from robothor.crm.dal import list_conversations

        convos = list_conversations(
            status=arguments.get("status", "open"), page=arguments.get("page", 1)
        )
        return {"conversations": convos, "count": len(convos)}

    elif name == "get_conversation":
        from robothor.crm.dal import get_conversation

        return get_conversation(arguments["conversationId"]) or {"error": "Conversation not found"}

    elif name == "list_messages":
        from robothor.crm.dal import list_messages

        return {"payload": list_messages(arguments["conversationId"])}

    elif name == "create_message":
        from robothor.crm.dal import send_message

        result = send_message(
            conversation_id=arguments["conversationId"],
            content=arguments.get("content", ""),
            message_type=arguments.get("messageType", "outgoing"),
            private=arguments.get("private", False),
        )
        return dict(result) if result else {"error": "Failed to create message"}

    elif name == "toggle_conversation_status":
        from robothor.crm.dal import toggle_conversation_status

        ok = toggle_conversation_status(
            conversation_id=arguments["conversationId"], status=arguments.get("status", "resolved")
        )
        return {"success": ok, "conversationId": arguments["conversationId"]}

    return {"error": f"Unknown tool: {name}"}


# ─── MCP Server ──────────────────────────────────────────────────────


def create_server() -> Any:
    """Create and configure the MCP server."""
    import mcp.types as types
    from mcp.server import Server

    server = Server("robothor-memory")
    list_tools_decorator = cast("_MCPDecoratorFactory", server.list_tools)
    call_tool_decorator = cast("_MCPDecoratorFactory", server.call_tool)

    @list_tools_decorator()
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(name=d["name"], description=d["description"], inputSchema=d["inputSchema"])
            for d in get_tool_definitions()
        ]

    @call_tool_decorator()
    async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
        result = await handle_tool_call(name, arguments or {})
        return [types.TextContent(type="text", text=json.dumps(result, default=str))]

    return server


async def run_server() -> None:
    """Run the MCP server with stdio transport.

    Hardened HERE rather than in the ``__main__`` block, because that block is
    dead code on the path the box actually uses: ``robothor mcp`` goes through
    ``cli/admin.py:cmd_mcp``, which calls this function directly. A probe found
    both live MCP processes dumpable for exactly that reason — the round-2 test
    parsed the file, saw the call in ``__main__``, and passed. Every way of
    starting an MCP server ends up here.
    """
    from mcp.server.stdio import stdio_server

    from robothor.engine.process_hardening import harden_process

    harden_process()

    server = create_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    # `run_server` hardens; see its docstring for why it lives there and not
    # here.
    asyncio.run(run_server())
