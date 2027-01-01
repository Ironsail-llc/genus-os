"use client";

/** The Assistant's reads, through the dashboard's one cache, and the writes that change them. */
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { useAppQueryClient } from "@/lib/query/query-client";
import { FetchRefused } from "@/lib/query/fetch-refused";
import { deleteChat, deleteProject, fetchChat, fetchChats, fetchProjects, patchChat, patchProject, type ChatChanges } from "./api";
import { noAnswer } from "./look-again";
import type { Chat, ChatDetail, Project, SheetItem } from "./types";

const CHAT = ["assistant", "chat"] as const;
const CHATS = ["assistant", "chats"] as const;
const PROJECTS = ["assistant", "projects"] as const;
export const chatKey = (id: string) => [...CHAT, id] as const;

/** A set of changes once decided never waits again: a read that says so is older than the decision. */
function decided(held: SheetItem[] | undefined, latest: SheetItem): SheetItem {
  const was = held?.find((i) => i.id === latest.id);
  return was?.status && was.status !== "waiting" && latest.status === "waiting" ? was : latest;
}

/** The latest page put onto what was already read of the chat, when the two meet. */
function joined(held: ChatDetail | undefined, latest: ChatDetail): ChatDetail {
  const first = latest.messages[0]?.id;
  const meets = held?.messages.findIndex((m) => m.id === first) ?? -1;
  // What only the screen knows of an answer stays with it: its steps, and that it failed.
  const messages = latest.messages.map((m) => {
    const was = held?.messages.find((h) => h.id === m.id);
    // The server keeps an apology for an answer that broke off; the screen heard its words.
    const content = was?.failed ? was.content : m.content;
    return { ...was, ...m, content, ...(m.items && { items: m.items.map((i) => decided(was?.items, i)) }) };
  });
  if (!held || meets < 1) return { ...latest, messages };
  return { ...latest, messages: [...held.messages.slice(0, meets), ...messages], hasMore: held.hasMore };
}

/** One chat's read. Always fresh when its screen opens. */
export const chatQuery = (id: string, enabled: boolean) => ({
  queryKey: chatKey(id),
  queryFn: async ({ client, signal }: { client: QueryClient; signal: AbortSignal }): Promise<ChatDetail> => {
    const latest = await fetchChat(id, signal);
    // Looked at last: earlier messages may have been brought in meanwhile.
    return joined(client.getQueryData<ChatDetail>(chatKey(id)), latest);
  },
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
  return (chatId && held.data?.chat.projectId) || null;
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

export async function changeChat(client: QueryClient, id: string, changes: ChatChanges) {
  const chat = await patchChat(id, changes);
  client.setQueryData<ChatDetail>(chatKey(id), (held) => held && { ...held, chat: { ...held.chat, ...chat } });
  await refreshChats(client);
}

export async function changeProject(client: QueryClient, id: string, changes: { name?: string; instructions?: string }) {
  await patchProject(id, changes);
  await refreshProjects(client);
}

/**
 * Why something was not done. Without an answer nobody can say that it was
 * not: what is on screen is read again, for the person to see.
 */
export function whyNot(client: QueryClient, error: unknown, otherwise: string): string {
  if (!noAnswer(error)) return otherwise;
  void client.invalidateQueries({ queryKey: ["assistant"] });
  return "There was no answer, so this may have been done. Look before you try again.";
}

/** Deleted now or already: either way it is gone. */
async function gone(work: Promise<void>) {
  try {
    await work;
  } catch (error) {
    if (!(error instanceof FetchRefused && error.status === 404)) throw error;
  }
}

/** Deletes a chat. `leave` is called before anything is read again, so its screen does not ask for it. */
export async function removeChat(client: QueryClient, id: string, leave: () => void) {
  await gone(deleteChat(id));
  leave();
  client.removeQueries({ queryKey: chatKey(id) });
  await refreshChats(client);
}

/** Deletes a project. Its chats are listed with the others from then on. */
export async function removeProject(client: QueryClient, id: string, leave: () => void) {
  await gone(deleteProject(id));
  leave();
  void client.invalidateQueries({ queryKey: CHAT });
  await Promise.all([refreshProjects(client), refreshChats(client)]);
}
