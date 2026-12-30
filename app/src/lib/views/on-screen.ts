import type { UiContext } from "./types";

/**
 * All the chat loads up front: the full account of the screen
 * (`screen.ts`) comes with the first view that is drawn, and plugs in here.
 */
/** The `toolName` of a canvas entry that shows a stored view: `{viewId, rev}`. */
export const STORED_VIEW = "view";

export const onScreen: { read: ((roomId?: string) => UiContext | undefined) | null } = { read: null };
