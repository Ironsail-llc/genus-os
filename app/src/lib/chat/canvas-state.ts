/**
 * Whether the canvas is open beside the chat, remembered per person in this
 * browser: two people who share one do not share the choice.
 *
 * Open is the default, as for the chat dock (`dock-state.ts`): only an explicit
 * stored collapse closes it, and storage that refuses to answer shows it.
 */

const PREFIX = "genus.canvasOpen";

/** The storage key for one person; without a known person, the browser's own. */
export function canvasStorageKey(person: string | null | undefined): string {
  return person ? `${PREFIX}:${person}` : PREFIX;
}

export function readCanvasOpen(key: string): boolean {
  try {
    return window.localStorage.getItem(key) !== "false";
  } catch {
    return true;
  }
}

export function writeCanvasOpen(key: string, open: boolean): void {
  try {
    window.localStorage.setItem(key, String(open));
  } catch {
    // Not remembered: it opens next time. The choice still holds for this page.
  }
}
