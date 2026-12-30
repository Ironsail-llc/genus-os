import { RoomRequestError } from "@/lib/rooms/api";

/** A refusal in words: the server's own message, or its status. */
export function refusalText(err: unknown, doing: string): string {
  if (err instanceof RoomRequestError) {
    if (err.serverMessage) return err.serverMessage;
    return err.status ? `Could not ${doing}: the server answered ${err.status}.` : `Could not ${doing}: no answer from the server.`;
  }
  return `Could not ${doing}.`;
}
