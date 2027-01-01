"use client";

import type { QueryClient } from "@tanstack/react-query";
import { AssistantError, call, chatUrl } from "./api";
import { chatKey } from "./queries";
import type { ChatDetail, SheetItem } from "./types";

/** One proposed change, and how it went once decided. */
export interface Change {
  id: string;
  title: string;
  /** One argument a line; a further line of the same one starts with a bar. */
  detail: string;
  /** One per column. */
  values: string[];
  /** Absent until it is decided and over. `unknown`: the app's answer was lost. */
  outcome?: "done" | "failed" | "unknown" | "skipped";
  /** Why it failed, or that nobody knows whether it did, in words for the person. */
  error?: string;
}

/** Changes that wait for the person's OK. */
export interface ChangeSet extends SheetItem {
  kind: "changes";
  /** The app they would be made in. */
  app: string;
  /** Whose account there, as the app names it; empty when it does not. */
  account: string;
  /** "Create" three "tasks". */
  verb: string;
  noun: { one: string; many: string };
  columns: string[];
  /** `running`: decided, and some have no outcome yet. */
  status: "waiting" | "running" | "done" | "cancelled";
  items: Change[];
}

const FURTHER = "│ ";

/** What `detail` holds, each argument with its further lines. */
export function argumentsIn(detail: string): string[][] {
  const found: string[][] = [];
  for (const line of detail.split("\n")) {
    if (found.length && line.startsWith(FURTHER)) found[found.length - 1].push(line.slice(FURTHER.length));
    else if (line) found.push([line]);
  }
  return found;
}

/** Whether approving makes something new. */
export const makesNew = ({ verb }: ChangeSet) => ["Create", "Add"].includes(verb);

/** A change's values, each with the name of its column, on one line: a break in one could pass for another value. Empty ones say nothing. */
export const valuesOf = (columns: string[], { values }: Pick<Change, "values">) =>
  columns.flatMap((column, n) => (values[n] ? [`${column}: ${values[n].replace(/[\s\x85]+/g, " ")}`] : []));

export type Decision = { decision: "approve"; itemIds: string[] } | { decision: "cancel" };

/**
 * `POST /api/assistant/chats/{chat}/changes/{set}`, which answers with the set
 * as decided. When the reply is lost the chat is read again: the changes may
 * have been made, and asking twice could make them twice.
 */
export async function decide(client: QueryClient, chatId: string, set: ChangeSet, decision: Decision): Promise<void> {
  const key = chatKey(chatId);
  try {
    const answer = await call<ChangeSet>(chatUrl(chatId, `/changes/${encodeURIComponent(set.id)}`), { method: "POST", body: decision });
    // Still to be made, whatever it is called.
    const decided: ChangeSet = answer.status === "waiting" ? { ...answer, status: "running" } : answer;
    await client.cancelQueries({ queryKey: key });
    client.setQueryData<ChatDetail>(
      key,
      (held) =>
        held && {
          ...held,
          messages: held.messages.map((m) =>
            m.items?.some((i) => i.id === set.id) ? { ...m, items: m.items.map((i) => (i.id === set.id ? decided : i)) } : m,
          ),
        },
    );
  } catch (error) {
    if (!(error instanceof AssistantError) || (error.status !== 0 && error.status < 500)) throw error;
    await client.refetchQueries({ queryKey: key });
    const now = client
      .getQueryData<ChatDetail>(key)
      ?.messages.flatMap((m) => m.items ?? [])
      .find((i) => i.id === set.id) as ChangeSet | undefined;
    if (!now || now.status === "waiting") throw error;
  }
}
