"use client";

import { useState } from "react";

/** What is typed and not sent, by the screen it was typed on. Lives as long as the Assistant is open. */
export interface Draft {
  text: string;
  files?: Array<{ id: string; name: string }>;
  problem?: string;
}
export type Drafts = Map<string, Draft>;

/** The screen's text. `key` must not change while it is mounted: give the screen that key. */
export function useDraftText(drafts: Drafts, key: string) {
  const [text, setText] = useState(() => drafts.get(key)?.text ?? "");
  const write = (next: string) => {
    drafts.set(key, { ...drafts.get(key), text: next });
    setText(next);
  };
  return [text, write] as const;
}
