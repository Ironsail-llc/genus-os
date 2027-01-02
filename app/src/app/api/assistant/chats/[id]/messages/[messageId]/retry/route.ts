/** Asks for a failed answer again. The new one comes back as a stream. */
import { refuse, relayChatStream } from "@/lib/assistant/relay";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(req: Request, context: { params: Promise<{ id: string; messageId: string }> }) {
  const { id, messageId } = await context.params;
  // The server numbers its messages.
  if (!/^\d+$/.test(messageId)) return refuse(404, "Not found");
  return relayChatStream(req, id, `messages/${messageId}/retry`);
}
