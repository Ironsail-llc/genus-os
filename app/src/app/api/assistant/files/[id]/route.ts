/** One of the person's files, to save. Always a download: what is in it is never shown as a page of ours. */
import { bridgeAuthHeaders } from "@/lib/bridge-auth";
import { bridgeUrl, refusal, refuse } from "@/lib/assistant/relay";
import { isRoomId } from "@/lib/rooms/room-id";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(req: Request, context: { params: Promise<{ id: string }> }) {
  const { id } = await context.params;
  if (!isRoomId(id)) return refuse(404, "Not found");
  let res: Response;
  try {
    res = await fetch(bridgeUrl(`/api/assistant/files/${id}?download=1`), {
      headers: await bridgeAuthHeaders(),
      signal: req.signal,
      cache: "no-store",
    });
  } catch {
    return refuse(502, "Bridge service unavailable");
  }
  if (!res.ok) return refusal(res, "The file could not be read");
  const named = res.headers.get("content-disposition");
  return new Response(res.body, {
    headers: {
      "Content-Type": "application/octet-stream",
      "Content-Disposition": named?.startsWith("attachment") ? named : "attachment",
      "X-Content-Type-Options": "nosniff",
      "Cache-Control": "no-store",
    },
  });
}
