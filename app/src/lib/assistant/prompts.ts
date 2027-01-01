"use client";

/** Words the person keeps to use again. */
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { useAppQueryClient } from "@/lib/query/query-client";
import { ASSISTANT_API, AssistantError, call, fetchPrompts } from "./api";
import { whyNot } from "./queries";
import type { Prompt } from "./types";

const PROMPTS = ["assistant", "prompts"] as const;
const PROMPTS_API = `${ASSISTANT_API}/prompts`;
const promptUrl = (id: string) => `${PROMPTS_API}/${encodeURIComponent(id)}`;

export const usePrompts = (active: boolean) =>
  useQuery(
    { queryKey: PROMPTS, queryFn: ({ signal }) => fetchPrompts(signal), enabled: active, staleTime: 300_000 },
    useAppQueryClient(),
  );
const refresh = (client: QueryClient) => client.invalidateQueries({ queryKey: PROMPTS });

/** Makes a prompt, or changes the one with this id. */
export async function keepPrompt(client: QueryClient, { id, title, body }: { id?: string; title: string; body: string }) {
  await call<Prompt>(id ? promptUrl(id) : PROMPTS_API, { method: id ? "PATCH" : "POST", body: { title, body } });
  await refresh(client);
}

export async function removePrompt(client: QueryClient, id: string) {
  await call(promptUrl(id), { method: "DELETE" });
  await refresh(client);
}

/** Why a prompt was not kept, for the person. */
export function notKept(client: QueryClient, error: unknown): string {
  const said = error instanceof AssistantError && error.status < 500 ? error.said : null;
  return whyNot(client, error, `The prompt was not saved.${said ? ` ${said}` : ""}`);
}
