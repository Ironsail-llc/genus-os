import { recordLink } from "@/lib/records/ref";

/**
 * What a room id looks like, and where a room's link goes.
 *
 * The browser names a room by its id and nothing else: never a session key.
 * The shape check is the only judgement the dashboard makes about it; whether
 * the caller may see the room is the engine's and the bridge's to decide.
 */

const ROOM_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function isRoomId(value: unknown): value is string {
  return typeof value === "string" && ROOM_ID.test(value);
}

/** A workspace's link. Links made before Work existed say `v=chat`, and still open it. */
export function roomLink(roomId: string): string {
  return recordLink({ type: "workspace", id: roomId })!;
}

/** The main conversation's link. */
export const MAIN_CONVERSATION_LINK = "/?v=chat";
