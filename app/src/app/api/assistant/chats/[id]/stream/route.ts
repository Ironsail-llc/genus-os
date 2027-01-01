/**
 * The answer being written in one Assistant chat, passed on as it arrives.
 *
 * `/api/bridge/[...path]` reads a reply whole and gives up after 30 seconds, so
 * a stream needs its own route. The bridge decides whose chat it is; closing
 * this stream stops the reading, never the answer.
 */
import { bridgeAuthHeaders } from "@/lib/bridge-auth";
import { isRoomId } from "@/lib/rooms/room-id";
import { getServiceUrl } from "@/lib/services/registry";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const refuse = (status: number, error: string) => Response.json({ error }, { status });

export async function GET(req: Request, context: { params: Promise<{ id: string }> }) {
  const { id } = await context.params;
  // A chat's id is a UUID, as a room's is.
  if (!isRoomId(id)) return refuse(404, "Not found");
  const bridge = (getServiceUrl("bridge") || "http://localhost:9100").replace(/\/$/, "");

  let res: Response;
  try {
    res = await fetch(`${bridge}/api/assistant/chats/${id}/stream`, {
      headers: { Accept: "text/event-stream", ...(await bridgeAuthHeaders()) },
      signal: req.signal,
      cache: "no-store",
    });
  } catch {
    return refuse(502, "Bridge service unavailable");
  }
  if (!res.ok) return refuse(res.status, res.status === 404 ? "Not found" : "The answer could not be read");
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
