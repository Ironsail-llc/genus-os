import { onScreen } from "./on-screen";
import { refKey } from "./record";
import type { RecordRef, UiContext } from "./types";

/**
 * What is on screen, for the next chat message. Each mounted view reports
 * itself and takes itself away when it leaves; the last one to report is the
 * one the person is working in. Ids only: the server reads them again.
 */
const MAX_SELECTION = 50;
const reports = new Map<string, { viewId?: string; selection: RecordRef[] }>();

export function reportScreen(key: string, report: { viewId?: string; selection: RecordRef[] }): void {
  reports.delete(key);
  reports.set(key, report);
  onScreen.read = screenContext;
}

export function leaveScreen(key: string): void {
  reports.delete(key);
}

/** The `ui_context` of a message, or undefined when nothing is on screen. */
export function screenContext(roomId?: string): UiContext | undefined {
  const last = [...reports.values()].at(-1);
  if (!last || (!last.viewId && last.selection.length === 0)) return undefined;
  const place = new URLSearchParams(window.location.search).get("v") ?? "chat";
  const selection = [...new Map(last.selection.map((ref) => [refKey(ref), { type: ref.type, id: ref.id }])).values()];
  return {
    place,
    ...(roomId ? { roomId } : {}),
    ...(last.viewId ? { viewId: last.viewId } : {}),
    selection: selection.slice(0, MAX_SELECTION),
  };
}
