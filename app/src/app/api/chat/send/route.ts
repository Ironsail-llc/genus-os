import { getEngineClient } from "@/lib/engine/server-client";
import { ensureCanvasPromptInjected } from "@/lib/engine/session-state";
import { resolveChatTarget } from "@/lib/chat/chat-target";
// The room id check is a UUID check; a client id is a UUID too.
import { isRoomId } from "@/lib/rooms/room-id";
import { MAX_SEND_BODY_BYTES, checkAttachments, type AttachmentPayload } from "@/lib/chat/attachments";
import { EngineRefusal, REFUSAL_STATUSES, RoomBusy } from "@/lib/engine/engine-refusal";
import { ROOM_ANSWER_NOT_CONFIRMED, ROOM_NOT_CONFIRMED, confirmRoom, confirmRoomStream } from "@/lib/chat/room-echo";

function json(status: number, body: Record<string, unknown>): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

/**
 * The request's JSON, or the refusal to answer instead. A body shorter than
 * its Content-Length arrived truncated (a proxy that buffered only part of
 * it): 413. One that does not parse: 400. Either way no turn starts, and the
 * browser is told so rather than handed a bare 500 and a recovery card.
 */
/** What the browser may send. Shapes, not guarantees: every field is checked below. */
interface SendBody {
  message?: string;
  request_id?: string;
  agent?: string;
  /** A room, by id: the engine resolves its session key. */
  room?: string;
  /** A room message's outbox entry (a UUID), for the stored row to name. */
  client_id?: string;
  join_running?: boolean;
  /** What the sender has on screen, as ids. The engine checks each one. */
  ui_context?: unknown;
  attachments?: AttachmentPayload[];
}

/**
 * The body as text, or null once it passes `MAX_SEND_BODY_BYTES`. Counted
 * while it streams, because a chunked body carries no Content-Length for the
 * check at the door to read.
 */
async function readBounded(req: Request): Promise<string | null> {
  if (!req.body) return req.text();
  const reader = req.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > MAX_SEND_BODY_BYTES) {
      await reader.cancel().catch(() => {});
      return null;
    }
    chunks.push(value);
  }
  const all = new Uint8Array(total);
  let at = 0;
  for (const c of chunks) { all.set(c, at); at += c.byteLength; }
  return new TextDecoder().decode(all);
}

async function readBody(req: Request): Promise<SendBody | Response> {
  let raw: string;
  try {
    const bounded = await readBounded(req);
    if (bounded === null) {
      return json(413, { error: "the message and its files are too large", request_admitted: false });
    }
    raw = bounded;
  } catch {
    return json(400, { error: "the request body could not be read", request_admitted: false });
  }
  const declared = Number(req.headers.get("content-length") ?? NaN);
  if (Number.isFinite(declared) && new TextEncoder().encode(raw).length < declared) {
    return json(413, { error: "the message and its files arrived incomplete; they are too large", request_admitted: false });
  }
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed as SendBody;
  } catch {
    // fall through to the refusal
  }
  return json(400, { error: "the request body is not valid JSON", request_admitted: false });
}

/** A small object, or nothing: a message is never refused for its context. */
const MAX_SCREEN_CHARS = 16_000;

function screenOf(raw: unknown): Record<string, unknown> | undefined {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined;
  return JSON.stringify(raw).length <= MAX_SCREEN_CHARS ? (raw as Record<string, unknown>) : undefined;
}

export async function POST(req: Request) {
  // Refused before it is read: three files at the limit, base64'd, fit well
  // inside this, so a larger body can only be one the checks below would refuse.
  if (Number(req.headers.get("content-length") ?? 0) > MAX_SEND_BODY_BYTES) {
    return json(413, { error: "the message and its files are too large", request_admitted: false });
  }
  const body = await readBody(req);
  if (body instanceof Response) return body;
  const message = body.message;
  const attachments: AttachmentPayload[] | undefined = body.attachments;
  const hasFiles = Array.isArray(attachments) && attachments.length > 0;

  if (typeof message !== "string" || (!message && !hasFiles)) {
    return json(400, { error: "message required", request_admitted: false });
  }

  // Files ride with the turn. Checked here against the composer's own limits
  // (413 too many or too large, 422 a type off the list or bytes that are not
  // base64) and again by the engine, which keeps them.
  const refused = hasFiles && body.join_running === true
    ? { status: 422, error: "files cannot be added to a running task; send them next" }
    : checkAttachments(attachments);
  if (refused) {
    return json(refused.status, { error: refused.error, request_admitted: false });
  }

  // The browser names an AGENT, never a session key. An absent one produces no
  // key — how the engine is told "the main session", exactly as this route has
  // always told it. A NAMED one is checked against the caller's own fleet
  // listing and refused outright if they may not address it; what must never
  // happen is a dropped key falling through to "no key", because "no key" is
  // the operator's shared conversation.
  //
  // A ROOM is named by id and forwarded as one; the engine resolves its key
  // and the caller's access. Only its shape is checked here.
  const chosen = await resolveChatTarget(body.agent, body.room);
  if (!chosen.ok) {
    return json(chosen.status, { error: chosen.error, request_admitted: false });
  }
  const sessionKey = chosen.key;
  const roomId = chosen.roomId;
  const clientId = body.client_id;
  if (clientId !== undefined && !(roomId && isRoomId(clientId))) {
    return json(400, { error: "client_id must be a UUID, and only with a room", request_admitted: false });
  }

  const uiContext = screenOf(body.ui_context);

  const client = getEngineClient();

  try {
    // Fire-and-forget — cached after first success, no need to block.
    //
    // Main-only, deliberately. The canvas prompt teaches the agent about the
    // dashboard's `[RENDER:…]` markers, and injecting it is a WRITE into
    // whichever session the request names. Pushed into another agent's session
    // it would hand a worker a capability its manifest never granted and a
    // system message its instructions never mention.
    if (!sessionKey && !roomId) ensureCanvasPromptInjected().catch(() => {});

    // A room request carries no session key, which an engine that ignores
    // `room_id` would read as the caller's MAIN conversation. So the room is
    // confirmed (the engine echoes it on a history read) before anything is
    // sent, and the message never reaches an engine that would misfile it.
    if (roomId && !(await confirmRoom(roomId, () => client.chatHistory(1, "", {}, roomId)))) {
      return json(502, { error: ROOM_NOT_CONFIRMED, request_admitted: false });
    }

    // Only a literal `true`: this changes what the request does (offer the text to
    // the running turn; never start one), so nothing merely truthy may turn it on.
    const engineRes = await (roomId
      ? client.chatSend(
          message, "", body.request_id, body.join_running === true, hasFiles ? attachments : undefined, roomId,
          ...(clientId || uiContext ? [clientId] : []), ...(uiContext ? [uiContext] : []),
        )
      : body.join_running === true
      ? client.chatSend(message, sessionKey, body.request_id, true)
      : uiContext
      ? client.chatSend(
          message, sessionKey, body.request_id, false, hasFiles ? attachments : undefined, undefined, undefined, uiContext,
        )
      : hasFiles
        ? client.chatSend(message, sessionKey, body.request_id, false, attachments)
        : body.request_id === undefined
        ? client.chatSend(message, sessionKey)
        : client.chatSend(message, sessionKey, body.request_id));

    if (!engineRes.body) {
      return json(502, { error: "No response body from engine" });
    }

    // And the turn itself must open with the room's echo, or none of it is
    // shown. Not admitted as far as the browser is concerned: it keeps no
    // recovery for it and sends nothing again.
    const stream = roomId ? await confirmRoomStream(engineRes.body, roomId) : engineRes.body;
    if (!stream) {
      return json(502, { error: ROOM_ANSWER_NOT_CONFIRMED, request_admitted: false });
    }

    // Pipe engine SSE directly to browser — marker interception is client-side
    return new Response(stream, {
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        Connection: "keep-alive",
      },
    });
  } catch (err) {
    if (err instanceof RoomBusy) {
      // The room's agent is answering somebody else. Nothing was admitted; the
      // browser queues the message and says whom it is answering.
      return json(409, { error: "room_busy", answering: err.answering, request_admitted: false });
    }
    if (err instanceof EngineRefusal) {
      // A refusal keeps its status; an engine failure before admission is
      // still this route's 502, but with the engine's words and no turn.
      const status = REFUSAL_STATUSES.has(err.status) || (roomId && (err.status === 403 || err.status === 404)) ? err.status : 502;
      return json(status, { error: err.message, request_admitted: false });
    }
    return json(502, { error: `Engine error: ${String(err)}` });
  }
}
