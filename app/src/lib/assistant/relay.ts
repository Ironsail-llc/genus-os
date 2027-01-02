/**
 * Passes one of a chat's event streams on as it arrives.
 *
 * `/api/bridge/[...path]` reads a reply whole and gives up after 30 seconds, so
 * a stream needs its own route. The bridge decides whose chat it is; closing
 * the stream stops the reading, never the answer.
 */
import { bridgeAuthHeaders } from "@/lib/bridge-auth";
import { isRoomId } from "@/lib/rooms/room-id";
import { getServiceUrl } from "@/lib/services/registry";

/** A path on the bridge. */
export const bridgeUrl = (path: string) => (getServiceUrl("bridge") || "http://localhost:9100").replace(/\/$/, "") + path;

export const refuse = (status: number, error: string) => Response.json({ error }, { status });

/** Passes on a refusal written for the person; anything else is for the log. */
export async function refusal(res: Response, otherwise: string): Promise<Response> {
  const said = (await res.json().catch(() => null)) as { detail?: { error?: unknown; message?: unknown } } | null;
  const { error, message } = said?.detail ?? {};
  if (typeof message !== "string") return refuse(res.status, otherwise);
  return Response.json({ detail: { error, message, field: null } }, { status: res.status });
}

export async function relayChatStream(req: Request, id: string, rest: "stream" | "messages" | `messages/${string}/retry`): Promise<Response> {
  // A chat's id is a UUID, as a room's is.
  if (!isRoomId(id)) return refuse(404, "Not found");
  const body = req.method === "POST" ? await req.text() : "";

  let res: Response;
  try {
    res = await fetch(bridgeUrl(`/api/assistant/chats/${id}/${rest}`), {
      method: req.method,
      headers: {
        Accept: "text/event-stream",
        ...(body && { "Content-Type": "application/json" }),
        ...(await bridgeAuthHeaders()),
      },
      ...(body && { body }),
      signal: req.signal,
      cache: "no-store",
    });
  } catch {
    return refuse(502, "Bridge service unavailable");
  }
  if (!res.ok) return refusal(res, "The answer could not be read");
  if (!res.headers.get("content-type")?.includes("text/event-stream")) {
    return refuse(502, "The answer could not be read");
  }
  return new Response(res.body, {
    headers: {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache, no-transform",
      Connection: "keep-alive",
      "X-Accel-Buffering": "no",
    },
  });
}
