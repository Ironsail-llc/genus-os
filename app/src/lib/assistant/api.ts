/**
 * The Assistant's routes, and the only place in the dashboard that names them.
 *
 * Everything goes through the bridge proxy, which attaches the signed-in
 * person's own credentials. The answer's stream has its own route: the proxy
 * reads a reply whole before passing it on.
 */
import { readChatStream, type ChatStreamEvent } from "@/lib/chat/read-chat-stream";
import { FetchRefused } from "@/lib/query/fetch-refused";
import type { Chat, ChatDetail, NewMessage, Project, Prompt, SearchResult, SentMessage } from "./types";

export const ASSISTANT_API = "/api/bridge/api/assistant";

/** A refusal, or no answer at all (status 0), with what the server said about it. */
export class AssistantError extends FetchRefused {
  constructor(
    endpoint: string,
    status: number,
    readonly said: string | null = null,
  ) {
    super(endpoint, status);
  }
}

async function wordsOf(res: Response): Promise<string | null> {
  const body = (await res.json().catch(() => null)) as { detail?: unknown; error?: unknown } | null;
  const words = body?.detail ?? body?.error;
  return typeof words === "string" && words.trim() ? words.trim() : null;
}

async function ask(endpoint: string, init?: RequestInit): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(endpoint, { cache: "no-store", ...init });
  } catch (err) {
    if (init?.signal?.aborted) throw err;
    throw new AssistantError(endpoint, 0);
  }
  if (!res.ok) throw new AssistantError(endpoint, res.status, await wordsOf(res));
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

export function fetchChats(of: { projectId?: string; archived?: boolean } = {}, signal?: AbortSignal): Promise<Chat[]> {
  const query = new URLSearchParams();
  if (of.projectId) query.set("project_id", of.projectId);
  if (of.archived) query.set("archived", "true");
  const search = query.toString();
  return list<Chat>(`${ASSISTANT_API}/chats${search && `?${search}`}`, "chats", signal);
}

export const createChat = (projectId?: string) =>
  call<Chat>(`${ASSISTANT_API}/chats`, { method: "POST", body: projectId ? { project_id: projectId } : {} });

/** 404 for a chat that does not exist and for somebody else's, alike. */
export const fetchChat = (id: string, signal?: AbortSignal) => call<ChatDetail>(chatUrl(id), { signal });

export const patchChat = (id: string, changes: { title?: string; archived?: boolean }) =>
  call<Chat>(chatUrl(id), { method: "PATCH", body: changes });

export const sendMessage = (id: string, message: NewMessage) =>
  call<SentMessage>(chatUrl(id, "/messages"), { method: "POST", body: message });

export const searchChats = (words: string, signal?: AbortSignal) =>
  list<SearchResult>(`${ASSISTANT_API}/search?${new URLSearchParams({ q: words })}`, "results", signal);

export const fetchProjects = (signal?: AbortSignal) => list<Project>(`${ASSISTANT_API}/projects`, "projects", signal);

export const createProject = (name: string) =>
  call<Project>(`${ASSISTANT_API}/projects`, { method: "POST", body: { name } });

export const patchProject = (id: string, changes: { name?: string; instructions?: string }) =>
  call<Project>(projectUrl(id), { method: "PATCH", body: changes });

export const fetchPrompts = (signal?: AbortSignal) => list<Prompt>(`${ASSISTANT_API}/prompts`, "prompts", signal);

/**
 * The answer being written, from its first word, however late the reader
 * comes: `delta {text}`, `step {id, label}`, then `done {message}` with the
 * answer as stored. A stream that ends without `done` lost its connection.
 */
export async function* readAnswer(chatId: string, signal: AbortSignal): AsyncGenerator<ChatStreamEvent> {
  const res = await ask(`/api/assistant/chats/${encodeURIComponent(chatId)}/stream`, { signal });
  yield* readChatStream(res);
}
