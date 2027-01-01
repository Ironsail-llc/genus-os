"use client";

/** The Assistant's reads, through the dashboard's one cache, and the writes that change them. */
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { useAppQueryClient } from "@/lib/query/query-client";
import { fetchChat, fetchChats, fetchProjects, patchChat, patchProject } from "./api";
import type { Chat, ChatDetail, Project } from "./types";

const CHATS = ["assistant", "chats"] as const;
const PROJECTS = ["assistant", "projects"] as const;
export const chatKey = (id: string) => ["assistant", "chat", id] as const;

/** One chat's read. Always fresh when its screen opens. */
export const chatQuery = (id: string, enabled: boolean) => ({
  queryKey: chatKey(id),
  queryFn: ({ signal }: { signal: AbortSignal }): Promise<ChatDetail> => fetchChat(id, signal),
  enabled,
  staleTime: 0,
});

const STALE_MS = 30_000;

export function useChats(active: boolean, of: { projectId?: string; archived?: boolean } = {}) {
  const key = of.projectId ?? (of.archived ? "archived" : "mine");
  return useQuery<Chat[]>(
    { queryKey: [...CHATS, key], queryFn: ({ signal }) => fetchChats(of, signal), enabled: active, staleTime: STALE_MS },
    useAppQueryClient(),
  );
}

export function useProjects(active: boolean) {
  return useQuery<Project[]>(
    { queryKey: PROJECTS, queryFn: ({ signal }) => fetchProjects(signal), enabled: active, staleTime: STALE_MS },
    useAppQueryClient(),
  );
}

/** The project the open chat is in, from the chat as the screen already holds it. */
export function useOpenProject(chatId: string | undefined): string | null {
  const held = useQuery(chatQuery(chatId ?? "", false), useAppQueryClient());
  return (chatId && held.data?.chat.project_id) || null;
}

/** What the open chat is called, from whichever read has it first; null while neither does. */
export function useOpenTitle(chatId: string | undefined): string | null {
  const client = useAppQueryClient();
  const held = useQuery(chatQuery(chatId ?? "", false), client);
  const mine = useChats(false);
  if (!chatId) return null;
  return (mine.data?.find((c) => c.id === chatId) ?? held.data?.chat)?.title ?? null;
}

/** Every list of chats is read again; resolves when the ones on screen have been. */
export const refreshChats = (client: QueryClient) => client.invalidateQueries({ queryKey: CHATS });

export const refreshProjects = (client: QueryClient) => client.invalidateQueries({ queryKey: PROJECTS });

export async function changeChat(client: QueryClient, id: string, changes: { title?: string; archived?: boolean }) {
  const chat = await patchChat(id, changes);
  client.setQueryData<ChatDetail>(chatKey(id), (held) => held && { ...held, chat: { ...held.chat, ...chat } });
  await refreshChats(client);
}

export async function changeProject(client: QueryClient, id: string, changes: { name?: string; instructions?: string }) {
  await patchProject(id, changes);
  await refreshProjects(client);
}
