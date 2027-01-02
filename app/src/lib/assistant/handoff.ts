"use client";

import { useQuery } from "@tanstack/react-query";
import { useAppQueryClient } from "@/lib/query/query-client";
import { ASSISTANT_API, call, chatUrl, list } from "./api";
import { valuesOf, type ChangeSet } from "./changes";
import type { SheetItem } from "./types";

/** A job for an agent: everything it would be given. */
export interface HandOff extends SheetItem {
  kind: "handoff";
  /** Empty when the person is to choose. */
  agentId: string;
  text: string;
  files: Array<{ id: string; name: string }>;
  status: "draft" | "sent";
  /** The job in Work, once sent. */
  taskId?: string;
}

export interface HandOffAgent {
  id: string;
  name: string;
}

/** `GET /api/assistant/agents`: the agents this person may give a job to. */
export function useAgents() {
  return useQuery(
    { queryKey: ["assistant", "agents"], queryFn: ({ signal }) => list<HandOffAgent>(`${ASSISTANT_API}/agents`, "agents", signal), staleTime: 60_000 },
    useAppQueryClient(),
  );
}

/** A hand-off that starts from what is on the sheet. */
export function handOffFrom(item: SheetItem): HandOff {
  const { items, columns } = item as Partial<ChangeSet>;
  const line = (change: ChangeSet["items"][number]) => {
    const rest = [change.detail, ...valuesOf(columns ?? [], change)].filter(Boolean).join(", ");
    return `- ${change.title}${rest ? `: ${rest}` : ""}`;
  };
  return {
    kind: "handoff",
    id: crypto.randomUUID(),
    title: "For an agent",
    agentId: "",
    text: items ? [item.title, ...items.map(line)].join("\n") : "",
    files: item.kind === "file" ? [{ id: item.id, name: item.title }] : [],
    status: "draft",
  };
}

/**
 * `POST /api/assistant/chats/{id}/handoff`. Nothing but what is given here leaves
 * the chat. One id is sent once, however often it is asked for.
 */
export const sendHandOff = (chatId: string, from: HandOff, { fileIds, ...job }: { agentId: string; text: string; fileIds: string[] }) =>
  call<HandOff>(chatUrl(chatId, "/handoff"), {
    method: "POST",
    body: { handoffId: from.id, ...job, ...(fileIds.length && { fileIds }) },
  });
