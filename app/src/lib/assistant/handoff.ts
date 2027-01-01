"use client";

import { useQuery } from "@tanstack/react-query";
import { useAppQueryClient } from "@/lib/query/query-client";
import { ASSISTANT_API, call, chatUrl, list } from "./api";
import type { SheetItem } from "./types";

/** A job for an agent: everything it would be given. */
export interface HandOff extends SheetItem {
  kind: "handoff";
  /** Empty when the person is to choose. */
  agentId: string;
  text: string;
  files: Array<{ id: string; name: string }>;
  status: "draft" | "sent";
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

/** One the person starts themselves; the server has not seen it. */
const OWN = "own-handoff";

/** A hand-off that starts from what is on the sheet. */
export function handOffFrom(item: SheetItem): HandOff {
  const lines = (item as { items?: Array<{ title: string; detail?: string }> }).items;
  return {
    kind: "handoff",
    id: OWN,
    title: "For an agent",
    agentId: "",
    text: lines ? [item.title, ...lines.map((l) => `- ${l.title}${l.detail ? `: ${l.detail}` : ""}`)].join("\n") : "",
    files: item.kind === "file" ? [{ id: item.id, name: item.title }] : [],
    status: "draft",
  };
}

/** `POST /api/assistant/chats/{id}/handoff`. Nothing but what is given here leaves the chat. */
export const sendHandOff = (chatId: string, from: HandOff, job: { agentId: string; text: string; fileIds: string[] }) =>
  call<HandOff>(chatUrl(chatId, "/handoff"), {
    method: "POST",
    body: { ...(from.id !== OWN && { handoffId: from.id }), ...job },
  });
