/**
 * The Assistant's routes, and the only place in the dashboard that names them.
 *
 * Everything goes through the bridge proxy, which attaches the signed-in
 * person's own credentials. The answer's stream has its own route: the proxy
 * reads a reply whole before passing it on.
 */
import { readChatStream, type ChatStreamEvent } from "@/lib/chat/read-chat-stream";
import { FetchRefused } from "@/lib/query/fetch-refused";
import type { Chat, ChatDetail, Message, Project, Prompt, SearchResult } from "./types";

export const ASSISTANT_API = "/api/bridge/api/assistant";

/** A refusal, or no answer at all (status 0), with what the server said about it. */
export class AssistantError extends FetchRefused {
  constructor(
    endpoint: string,
    status: number,
    readonly said: string | null = null,
    /** The server's own name for it, such as `not_connected`. */
    readonly code: string | null = null,
  ) {
    super(endpoint, status);
  }
}

async function refusalOf(res: Response): Promise<[said: string | null, code: string | null]> {
  const body = (await res.json().catch(() => null)) as { detail?: { message?: unknown; error?: unknown } } | null;
  const words = body?.detail?.message;
  const code = typeof body?.detail?.error === "string" ? body.detail.error : null;
  if (typeof words === "string" && words.trim()) return [words.trim(), code];
  // Refused for the role before it reached a route: that reply has no words for a person.
  return [res.status === 403 ? "Your role does not allow this. An administrator can change that." : null, code];
}

export async function ask(endpoint: string, init?: RequestInit): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(endpoint, { cache: "no-store", ...init });
  } catch (err) {
    if (init?.signal?.aborted) throw err;
    throw new AssistantError(endpoint, 0);
  }
  if (!res.ok) throw new AssistantError(endpoint, res.status, ...(await refusalOf(res)));
  return res;
}

/** JSON in, JSON out. A reply that is not JSON is no answer. */
export async function call<T>(endpoint: string, init: { method?: string; body?: unknown; signal?: AbortSignal } = {}): Promise<T> {
  const { body, ...rest } = init;
  const res = await ask(endpoint, {
    ...rest,
    ...(body !== undefined && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
  if (res.status === 204) return undefined as T;
  try {
    return (await res.json()) as T;
  } catch (err) {
    if (init.signal?.aborted) throw err;
    throw new AssistantError(endpoint, 0);
  }
}

/** A named list. One that is missing is a wrong answer, never an empty list. */
export async function list<T>(endpoint: string, name: string, signal?: AbortSignal): Promise<T[]> {
  const rows = (await call<Record<string, unknown> | null>(endpoint, { signal }))?.[name];
  if (!Array.isArray(rows)) throw new AssistantError(endpoint, 0);
  return rows as T[];
}

export const chatUrl = (id: string, rest = "") => `${ASSISTANT_API}/chats/${encodeURIComponent(id)}${rest}`;
const projectUrl = (id: string) => `${ASSISTANT_API}/projects/${encodeURIComponent(id)}`;

const PAGE = 100;
/** More chats than this are found by searching. */
const MOST_PAGES = 10;

/** Every chat of the caller's, a project's, or the archived ones, newest first. */
export async function fetchChats(of: { projectId?: string; archived?: boolean } = {}, signal?: AbortSignal): Promise<Chat[]> {
  const chats: Chat[] = [];
  for (let page = 0; page < MOST_PAGES; page += 1) {
    const query = new URLSearchParams({ limit: String(PAGE), offset: String(chats.length) });
    if (of.projectId) query.set("projectId", of.projectId);
    if (of.archived) query.set("archived", "true");
    const endpoint = `${ASSISTANT_API}/chats?${query}`;
    const found = await call<{ chats?: Chat[]; hasMore?: boolean } | null>(endpoint, { signal });
    if (!Array.isArray(found?.chats)) throw new AssistantError(endpoint, 0);
    chats.push(...found.chats);
    if (!found.hasMore || found.chats.length === 0) break;
  }
  return chats;
}

export const createChat = (projectId?: string) =>
  call<Chat>(`${ASSISTANT_API}/chats`, { method: "POST", body: projectId ? { projectId } : {} });

/** The latest page of a chat's messages, oldest first, or the one before a message. */
export async function fetchMessages(id: string, before?: Message["id"], signal?: AbortSignal): Promise<Omit<ChatDetail, "chat">> {
  const endpoint = chatUrl(id, `/messages${before === undefined ? "" : `?before=${before}`}`);
  const page = await call<Omit<ChatDetail, "chat"> | null>(endpoint, { signal });
  if (!Array.isArray(page?.messages)) throw new AssistantError(endpoint, 0);
  return page;
}

/** A chat and its latest messages. 404 for a missing chat and somebody else's, alike. */
export async function fetchChat(id: string, signal?: AbortSignal): Promise<ChatDetail> {
  const [chat, page] = await Promise.all([call<Chat>(chatUrl(id), { signal }), fetchMessages(id, undefined, signal)]);
  return { chat, ...page };
}

/** `projectId` null takes a chat out of its project. */
export type ChatChanges = { title?: string; archived?: boolean; projectId?: string | null };

export const patchChat = (id: string, changes: ChatChanges) =>
  call<Chat>(chatUrl(id), { method: "PATCH", body: changes });

/** With every message and file in it. */
export const deleteChat = (id: string) => call<void>(chatUrl(id), { method: "DELETE" });

/** Stops the answer being written. What was said so far stays. */
export const stopAnswer = (id: string) => call<{ stopped: boolean }>(chatUrl(id, "/stop"), { method: "POST" });

export const searchChats = (words: string, signal?: AbortSignal) =>
  list<SearchResult>(`${ASSISTANT_API}/search?${new URLSearchParams({ q: words })}`, "results", signal);

export const fetchProjects = (signal?: AbortSignal) => list<Project>(`${ASSISTANT_API}/projects`, "projects", signal);

export const createProject = (name: string) =>
  call<Project>(`${ASSISTANT_API}/projects`, { method: "POST", body: { name } });

export const patchProject = (id: string, changes: { name?: string; instructions?: string }) =>
  call<Project>(projectUrl(id), { method: "PATCH", body: changes });

/** With its files. Its chats stay, in no project. */
export const deleteProject = (id: string) => call<void>(projectUrl(id), { method: "DELETE" });

export const fetchPrompts = (signal?: AbortSignal) => list<Prompt>(`${ASSISTANT_API}/prompts`, "prompts", signal);

const streamUrl = (id: string, rest: string) => `/api/assistant/chats/${encodeURIComponent(id)}/${rest}`;

/**
 * Sends a message; resolves when the server has kept it, with the message as
 * stored. The answer then goes on by itself and `readAnswer` follows it, so
 * there is one way to read an answer however it was come by.
 */
export const sendMessage = (chatId: string, content: string, fileIds: string[] = []): Promise<Message> =>
  begin(streamUrl(chatId, "messages"), {
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content, ...(fileIds.length && { fileIds }) }),
  });

/** Asks for the failed answer to the last question again. The new one takes its place and its id. */
export const retryAnswer = (chatId: string, messageId: number): Promise<Message> =>
  begin(streamUrl(chatId, `messages/${messageId}/retry`));

/** Starts an answer, and resolves with its question as stored. */
async function begin(endpoint: string, asked: RequestInit = {}): Promise<Message> {
  const enough = new AbortController();
  try {
    const res = await ask(endpoint, {
      ...asked,
      method: "POST",
      signal: enough.signal,
    });
    for await (const { event, data } of readChatStream(res)) {
      if (event === "turn" && data.message) return data.message as Message;
    }
  } catch (err) {
    throw err instanceof AssistantError ? err : new AssistantError(endpoint, 0);
  } finally {
    enough.abort();
  }
  throw new AssistantError(endpoint, 0);
}

/**
 * The answer being written, from its first word, however late the reader
 * comes: `turn {message, replaces}` with the question and the failed answer this
 * one takes the place of, `model_waiting` while the model refuses, `delta {text}`, `step {id, label}`,
 * then `done {text, status, messageId, failed}`. `idle` when none is being written. A
 * stream that ends without `done` or `idle` lost its connection.
 */
export async function* readAnswer(chatId: string, signal: AbortSignal): AsyncGenerator<ChatStreamEvent> {
  const res = await ask(streamUrl(chatId, "stream"), { signal });
  yield* readChatStream(res);
}
