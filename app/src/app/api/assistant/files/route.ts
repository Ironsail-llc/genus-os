/** A file for the Assistant, passed on as the bytes it came in. `/api/bridge` would read it as text. */
import { bridgeAuthHeaders } from "@/lib/bridge-auth";
import { bridgeUrl, refusal, refuse } from "@/lib/assistant/relay";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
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
