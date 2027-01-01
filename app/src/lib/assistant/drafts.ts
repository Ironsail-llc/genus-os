"use client";

import { useState } from "react";

/** What is typed and not sent, by the screen it was typed on. Lives as long as the Assistant is open. */
export interface Draft {
  text: string;
  files?: Array<{ id: string; name: string }>;
  /** Names of files on their way up. They arrive whether or not this screen is open. */
  adding?: string[];
  /** Why a file was not taken. */
  filesProblem?: string | null;
  problem?: string;
}

/** Every change is told to whoever is looking. */
export class Drafts extends Map<string, Draft> {
  private readonly lookers = new Set<() => void>();

  override set(key: string, draft: Draft) {
    super.set(key, draft);
    this.tell();
    return this;
  }
  override delete(key: string) {
    const was = super.delete(key);
    this.tell();
    return was;
  }
  readonly subscribe = (looker: () => void) => {
    this.lookers.add(looker);
    return () => void this.lookers.delete(looker);
  };
  private tell() {
    for (const looker of this.lookers) looker();
  }
}

/** The screen's text. `key` must not change while it is mounted: give the screen that key. */
export function useDraftText(drafts: Drafts, key: string) {
  const [text, setText] = useState(() => drafts.get(key)?.text ?? "");
  const write = (next: string) => {
    drafts.set(key, { ...drafts.get(key), text: next });
    setText(next);
  };
  return [text, write] as const;
}
