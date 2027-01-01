/** A file for the Assistant, passed on as the bytes it came in. `/api/bridge` would read it as text. */
import { bridgeAuthHeaders } from "@/lib/bridge-auth";
import { FILE_TOO_LARGE, MAX_FILE_BODY_BYTES } from "@/lib/assistant/file-limit";
import { bridgeUrl, refusal, refuse } from "@/lib/assistant/relay";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  // Refused before it is read: past the ceiling the body would arrive cut short.
  if (Number(req.headers.get("content-length") ?? 0) > MAX_FILE_BODY_BYTES) {
    return Response.json({ detail: { error: "too_large", message: FILE_TOO_LARGE, field: null } }, { status: 413 });
  }
  let res: Response;
  try {
    res = await fetch(bridgeUrl("/api/assistant/files"), {
      method: "POST",
      headers: {
        "Content-Type": req.headers.get("content-type") ?? "application/octet-stream",
        ...(await bridgeAuthHeaders()),
      },
      body: req.body,
      // A body that is still arriving can only be sent this way; the type does not know it yet.
      ...{ duplex: "half" },
      signal: req.signal,
      cache: "no-store",
    });
  } catch {
    return refuse(502, "Bridge service unavailable");
  }
  if (!res.ok) return refusal(res, "The file could not be added");
  return Response.json(await res.json(), { status: res.status });
}
