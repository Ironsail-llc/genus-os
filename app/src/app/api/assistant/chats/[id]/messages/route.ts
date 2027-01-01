/** A message to one Assistant chat. Its answer comes back as a stream. */
import { relayChatStream } from "@/lib/assistant/relay";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(req: Request, context: { params: Promise<{ id: string }> }) {
  return relayChatStream(req, (await context.params).id, "messages");
}
