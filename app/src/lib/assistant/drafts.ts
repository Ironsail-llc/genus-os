"use client";

import { useSyncExternalStore } from "react";

/** What is typed and not sent, by the screen it was typed on. Lives as long as the Assistant is open. */
export interface Draft {
  text: string;
  files?: Array<{ id: string; name: string }>;
  /** Names of files on their way up. They arrive whether or not this screen is open. */
  adding?: string[];
  /** Why a file was not taken. */
  filesProblem?: string | null;
  /** A message from here is on its way. */
  sending?: boolean;
  /** Why the last message was not sent, or that nobody knows yet. */
  problem?: string | null;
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

/** What is held for one screen. */
export function useDraft(drafts: Drafts, key: string) {
  const held = () => drafts.get(key);
  return useSyncExternalStore(drafts.subscribe, held, held);
}

export const redraft = (drafts: Drafts, key: string, changes: Partial<Draft>) =>
  void drafts.set(key, { text: "", ...drafts.get(key), ...changes });

/** The screen's text. */
export function useDraftText(drafts: Drafts, key: string) {
  return [useDraft(drafts, key)?.text ?? "", (text: string) => redraft(drafts, key, { text })] as const;
}
