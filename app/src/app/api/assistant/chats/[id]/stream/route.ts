/** The answer being written in one Assistant chat, from its first word. */
import { relayChatStream } from "@/lib/assistant/relay";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(req: Request, context: { params: Promise<{ id: string }> }) {
  return relayChatStream(req, (await context.params).id, "stream");
}
