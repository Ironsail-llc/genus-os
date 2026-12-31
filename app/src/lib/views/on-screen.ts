import type { ShownView } from "@/components/canvas/view-pane";
import type { UiContext } from "./types";

/**
 * All the chat loads up front: the full account of the screen
 * (`screen.ts`) comes with the first view that is drawn, and plugs in here.
 */
/** The `toolName` of a canvas entry that shows a stored view: `{viewId, rev}`. */
export const STORED_VIEW = "view";

export const onScreen: {
  read: ((roomId?: string) => UiContext | undefined) | null;
  /** The view somebody went back to the workspace's conversation from. */
  behind: string | null;
} = { read: null, behind: null };

/**
 * The `ui_context` of a message. Where the chat and a view take turns, the view
 * is off the screen while they write about it: `behind` is still the one meant.
 */
export function messageContext(roomId?: string, behind: string | null = onScreen.behind): UiContext | undefined {
  const here = onScreen.read?.(roomId);
  if (here || !behind) return here;
  return { place: roomId ? "work" : "chat", ...(roomId ? { roomId } : {}), viewId: behind, selection: [] };
}

const VIEW_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The view a link names (`?v=chat&view=<id>`). Taken out of the address, so it opens once. */
export function takeLinkedView(): ShownView | null {
  const params = new URLSearchParams(window.location.search);
  const viewId = params.get("view");
  if (!viewId) return null;
  params.delete("view");
  const rest = params.toString();
  window.history.replaceState(window.history.state, "", `${window.location.pathname}${rest ? `?${rest}` : ""}`);
  return VIEW_ID.test(viewId) ? { viewId, rev: 0, title: "View" } : null;
}
