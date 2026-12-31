/**
 * HTTP client for the Agent Engine chat endpoints.
 * Server-side only — used by Next.js API routes.
 */
import type { ChatMessage } from "./types";
import { bridgeAuthHeaders } from "@/lib/bridge-auth";
import { engineUrlForAuthorization } from "@/lib/services/registry";
import type { AttachmentPayload } from "@/lib/chat/attachments";
import { EngineRefusal, REFUSAL_STATUSES, RoomBusy } from "./engine-refusal";

/**
 * The engine for the tenant this caller's bearer acts in. A session switched
 * into a child tenant talks to that tenant's engine; the root tenant, and a
 * caller with no bearer, talk to `ROBOTHOR_ENGINE_URL`.
 */
function engineBase(headers: Record<string, string>): string {
  return engineUrlForAuthorization(headers.Authorization);
}

/**
 * A `session_key` field, or no field at all.
 *
 * The distinction is the whole feature. `chat.py::_effective_session_key`
 * resolves an absent OR empty key to `EngineConfig.main_session_key` — the
 * session the operator's webchat and Telegram share on purpose — but a
 * present, non-empty one is the caller naming a conversation. Spreading this
 * helper keeps "no agent chosen" byte-identical to every request the Helm has
 * sent since B1, instead of quietly adding `session_key: ""` to all of them.
 */
function keyed(sessionKey: string): { session_key?: string } {
  return sessionKey ? { session_key: sessionKey } : {};
}

/** The same choice, appended to a query string that already has a parameter. */
function keyedQuery(sessionKey: string): string {
  return sessionKey ? `&session_key=${encodeURIComponent(sessionKey)}` : "";
}

/**
 * A room, named by id: the engine resolves its session key and the caller's
 * access from it. Never sent alongside a key, and absent when no room is named,
 * so every other request is byte-identical to before.
 */
function roomed(roomId?: string): { room_id?: string } {
  return roomId ? { room_id: roomId } : {};
}

function roomedQuery(roomId?: string): string {
  return roomId ? `&room_id=${encodeURIComponent(roomId)}` : "";
}

/** The engine's refusals of a room itself: no access is a 404, an action it may not take a 403. */
const ROOM_REFUSAL_STATUSES = new Set([403, 404]);

/** The same choice, as a whole query string. */
function keyedOnlyQuery(sessionKey: string): string {
  return sessionKey ? `?session_key=${encodeURIComponent(sessionKey)}` : "";
}

async function engineHeaders(json = false): Promise<Record<string, string>> {
  return {
    ...(await bridgeAuthHeaders()),
    ...(json ? { "Content-Type": "application/json" } : {}),
  };
}

async function verifiedDashboardHeaders(): Promise<Record<string, string>> {
  const headers = await engineHeaders(true);
  if (!headers.Authorization?.startsWith("Bearer ")) {
    throw new Error("Dashboard authentication required");
  }
  return headers;
}

/**
 * Fetch an SSE endpoint with a bound on CONNECT (time to response headers),
 * not on duration. A turn may stream for many minutes; AbortSignal.timeout on
 * the whole fetch cut every turn longer than its budget mid-reply.
 */
async function fetchStream(url: string, init: RequestInit, connectMs = 120_000): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(
    () => controller.abort(new DOMException("Engine did not answer in time", "TimeoutError")),
    connectMs,
  );
  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

class EngineClient {
  /**
   * Run a provider-neutral dashboard completion inside the authenticated
   * Engine. Model routing and provider credentials never enter Next.js.
   */
  async dashboardCompletion(
    purpose: "triage" | "render",
    systemPrompt: string,
    userPrompt: string,
  ): Promise<string> {
    const headers = await verifiedDashboardHeaders();
    const res = await fetch(`${engineBase(headers)}/api/dashboard/completions`, {
      method: "POST",
      headers,
      body: JSON.stringify({
        purpose,
        system_prompt: systemPrompt,
        user_prompt: userPrompt,
      }),
      signal: AbortSignal.timeout(purpose === "triage" ? 20_000 : 130_000),
    });
    if (!res.ok) {
      // Never copy provider/Engine response text into a dashboard exception.
      throw new Error("Dashboard completion unavailable");
    }
    const payload: unknown = await res.json();
    if (
      !payload ||
      typeof payload !== "object" ||
      !("content" in payload) ||
      typeof payload.content !== "string" ||
      payload.content.length === 0
    ) {
      throw new Error("Dashboard completion unavailable");
    }
    return payload.content;
  }

  /**
   * Send a chat message. Returns the raw Response with SSE body.
   * Caller is responsible for reading the SSE stream.
   */
  async chatSend(
    message: string,
    sessionKey = "",
    requestId?: string,
    joinRunning = false,
    attachments?: AttachmentPayload[],
    roomId?: string,
    clientId?: string,
    uiContext?: Record<string, unknown>,
  ): Promise<Response> {
    // `join_running`: sent while this session's turn works, so offer it to that
    // turn instead of starting another (robothor/engine/chat_live.py).
    const headers = await engineHeaders(true);
    const res = await fetchStream(`${engineBase(headers)}/chat/send`, {
      method: "POST",
      headers,
      body: JSON.stringify({
        message,
        ...keyed(sessionKey),
        ...roomed(roomId),
        // A room message's outbox entry, for the stored row to name.
        ...(roomId && clientId ? { client_id: clientId } : {}),
        ...(requestId ? { request_id: requestId } : {}),
        // What the sender has on screen: ids, which the engine reads again as them.
        ...(uiContext ? { ui_context: uiContext } : {}),
        ...(joinRunning ? { join_running: true } : {}),
        // Files attached to the turn ({name, mime, size, data}), checked by the
        // route and again by the engine (robothor/engine/chat_attachments.py).
        ...(attachments?.length ? { attachments } : {}),
      }),
    });
    // The engine checked the request and said no (an attachment the route let
    // through, say), or failed before it admitted a turn and said so
    // (`request_admitted: false`, e.g. a file it could not keep): its words,
    // not "Engine error", and never a turn to recover.
    // The body is read only on failure, where nothing else will read it.
    const payload = res.ok ? {} : await Promise.resolve().then(() => res.json()).catch(() => ({}));
    if (roomId && res.status === 409 && payload?.error === "room_busy") {
      throw new RoomBusy(typeof payload.answering === "string" ? payload.answering : "");
    }
    if (REFUSAL_STATUSES.has(res.status) || (roomId && ROOM_REFUSAL_STATUSES.has(res.status)) || (!res.ok && payload?.request_admitted === false)) {
      const error = typeof payload?.error === "string" ? payload.error
        : typeof payload?.detail === "string" ? payload.detail : `Engine refused the request (${res.status})`;
      throw new EngineRefusal(res.status, error);
    }
    if (!res.ok) {
      throw new Error(`Engine error: ${res.status} ${res.statusText}`);
    }
    return res;
  }

  /** Get conversation history for a session. */
  async chatHistory(
    limit = 50,
    sessionKey = "",
    page: { before?: number; offset?: number } = {},
    roomId?: string,
  ): Promise<{ sessionKey: string; messages: ChatMessage[]; recoveryScope?: string; hasMore?: boolean; roomId?: string }> {
    const paging =
      (page.before !== undefined ? `&before=${page.before}` : "") +
      (page.offset !== undefined ? `&offset=${page.offset}` : "");
    const headers = await engineHeaders();
    const res = await fetch(
      `${engineBase(headers)}/chat/history?limit=${limit}${paging}${keyedQuery(sessionKey)}${roomedQuery(roomId)}`,
      { headers, signal: AbortSignal.timeout(30_000) },
    );
    // A workspace the caller cannot see (404) or may not read (403) is the
    // engine's refusal, with its status: the route answers it as such, not as
    // a broken engine.
    if (roomId && ROOM_REFUSAL_STATUSES.has(res.status)) {
      const payload = await Promise.resolve().then(() => res.json()).catch(() => ({}));
      throw new EngineRefusal(res.status, typeof payload?.error === "string" ? payload.error : `Engine refused the request (${res.status})`);
    }
    if (!res.ok) {
      throw new Error(`Engine error: ${res.status} ${res.statusText}`);
    }
    return res.json();
  }

  /** Read the original run after a delivery failure; never resubmit it. */
  async chatOutcome(requestId: string, sessionKey = "", roomId?: string): Promise<unknown> {
    const headers = await engineHeaders();
    const res = await fetch(
      `${engineBase(headers)}/chat/outcome?request_id=${encodeURIComponent(requestId)}${keyedQuery(sessionKey)}${roomedQuery(roomId)}`,
      { headers, signal: AbortSignal.timeout(10_000), cache: "no-store" },
    );
    if (!res.ok) throw new Error("Recorded chat outcome unavailable");
    return res.json();
  }

  /** Inject a system message into a session. */
  async chatInject(message: string, label?: string): Promise<{ ok: boolean }> {
    const headers = await engineHeaders(true);
    const res = await fetch(`${engineBase(headers)}/chat/inject`, {
      method: "POST",
      headers,
      body: JSON.stringify({ message, label }),
      signal: AbortSignal.timeout(30_000),
    });
    if (!res.ok) {
      throw new Error(`Engine error: ${res.status} ${res.statusText}`);
    }
    return res.json();
  }

  /** Cancel the running response for a session. */
  async chatAbort(sessionKey = "", requestId?: string, roomId?: string): Promise<{ ok: boolean; aborted: boolean; durable_stopped?: boolean }> {
    const headers = await engineHeaders(true);
    const res = await fetch(`${engineBase(headers)}/chat/abort`, {
      method: "POST",
      headers,
      body: JSON.stringify({ ...keyed(sessionKey), ...(requestId ? { request_id: requestId } : {}), ...roomed(roomId) }),
      signal: AbortSignal.timeout(30_000),
    });
    if (!res.ok) {
      throw new Error(`Engine error: ${res.status} ${res.statusText}`);
    }
    return res.json();
  }

  /** Clear session history. */
  async chatClear(sessionKey = ""): Promise<{ ok: boolean }> {
    const headers = await engineHeaders(true);
    const res = await fetch(`${engineBase(headers)}/chat/clear`, {
      method: "POST",
      headers,
      body: JSON.stringify(keyed(sessionKey)),
      signal: AbortSignal.timeout(30_000),
    });
    if (!res.ok) {
      throw new Error(`Engine error: ${res.status} ${res.statusText}`);
    }
    return res.json();
  }

  // ── Plan Mode ──

  /** Start plan mode: explore with read-only tools. Returns SSE stream. */
  async planStart(message: string, deepPlan = false, sessionKey = "", requestId?: string): Promise<Response> {
    const headers = await engineHeaders(true);
    const res = await fetchStream(`${engineBase(headers)}/chat/plan/start`, {
      method: "POST",
      headers,
      body: JSON.stringify({ message, deep_plan: deepPlan, ...keyed(sessionKey), ...(requestId ? { request_id: requestId } : {}) }),
    });
    if (!res.ok) {
      throw new Error(`Engine error: ${res.status} ${res.statusText}`);
    }
    return res;
  }

  /** Approve a pending plan. Returns SSE stream of execution. */
  async planApprove(planId: string, sessionKey = "", requestId?: string): Promise<Response> {
    const headers = await engineHeaders(true);
    const res = await fetchStream(`${engineBase(headers)}/chat/plan/approve`, {
      method: "POST",
      headers,
      body: JSON.stringify({ plan_id: planId, ...keyed(sessionKey), ...(requestId ? { request_id: requestId } : {}) }),
    });
    return res;
  }

  /** Reject a pending plan with optional feedback. */
  async planReject(
    planId: string,
    feedback?: string,
    sessionKey = ""
  ): Promise<{ ok: boolean }> {
    const headers = await engineHeaders(true);
    const res = await fetch(`${engineBase(headers)}/chat/plan/reject`, {
      method: "POST",
      headers,
      body: JSON.stringify({ plan_id: planId, feedback, ...keyed(sessionKey) }),
      signal: AbortSignal.timeout(30_000),
    });
    if (!res.ok) {
      throw new Error(`Engine error: ${res.status} ${res.statusText}`);
    }
    return res.json();
  }

  /** Check plan state for a session. */
  async planStatus(sessionKey = ""): Promise<{ active: boolean; plan?: PlanState }> {
    const headers = await engineHeaders();
    const res = await fetch(
      `${engineBase(headers)}/chat/plan/status${keyedOnlyQuery(sessionKey)}`,
      { headers, signal: AbortSignal.timeout(30_000) },
    );
    if (!res.ok) {
      throw new Error(`Engine error: ${res.status} ${res.statusText}`);
    }
    return res.json();
  }

  // ── Deep Mode ──

  /** Start deep reasoning. Returns SSE stream. */
  async deepStart(query: string, sessionKey = "", requestId?: string): Promise<Response> {
    const headers = await engineHeaders(true);
    const res = await fetchStream(`${engineBase(headers)}/chat/deep/start`, {
      method: "POST",
      headers,
      body: JSON.stringify({ query, ...keyed(sessionKey), ...(requestId ? { request_id: requestId } : {}) }),
    });
    if (!res.ok) {
      throw new Error(`Engine error: ${res.status} ${res.statusText}`);
    }
    return res;
  }

  /** Check deep reasoning state for a session. */
  async deepStatus(sessionKey = ""): Promise<{ active: boolean; deep?: DeepState }> {
    const headers = await engineHeaders();
    const res = await fetch(
      `${engineBase(headers)}/chat/deep/status${keyedOnlyQuery(sessionKey)}`,
      { headers, signal: AbortSignal.timeout(30_000) },
    );
    if (!res.ok) {
      throw new Error(`Engine error: ${res.status} ${res.statusText}`);
    }
    return res.json();
  }
}

export interface PlanState {
  plan_id: string;
  plan_text: string;
  original_message: string;
  status: "pending" | "approved" | "rejected" | "expired";
  created_at: string;
  exploration_run_id: string;
  rejection_feedback: string;
}

export interface DeepState {
  deep_id: string;
  query: string;
  status: "running" | "completed" | "failed";
  started_at: string;
  completed_at: string;
  response: string;
  execution_time_s: number;
  cost_usd: number;
  error: string;
}

// Singleton instance
let instance: EngineClient | null = null;

export function getEngineClient(): EngineClient {
  if (!instance) {
    instance = new EngineClient();
  }
  return instance;
}

export { EngineClient };
