/** A stand-in for the Assistant's routes: what the screens ask for, and an answer a test writes by hand. */
import { vi } from "vitest";
import type { Chat, ChatDetail, Message, Project, Prompt, SearchResult } from "@/lib/assistant/types";

export const A = "aaaaaaaa-1111-4111-8111-111111111111";
export const B = "bbbbbbbb-1111-4111-8111-111111111111";
export const NEW = "cccccccc-1111-4111-8111-111111111111";
export const P = "dddddddd-1111-4111-8111-111111111111";

export const chat = (id: string, title: string, extra: Partial<Chat> = {}): Chat => ({
  id, title, project_id: null, archived_at: null, last_message_at: new Date().toISOString(), ...extra,
});
export const said = (id: string, role: Message["role"], content: string, extra: Partial<Message> = {}): Message => ({
  id, role, content, created_at: new Date().toISOString(), ...extra,
});

export interface Answer {
  say: (event: string, data: unknown) => void;
  close: () => void;
  /** The screen let go of it. */
  left: () => boolean;
}

type Reply = Response | Promise<Response>;
type Handler = (body: Record<string, unknown>, url: URL) => Reply | undefined;

export const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

export function fakeServer() {
  const state = {
    chats: [] as Chat[],
    messages: {} as Record<string, Message[]>,
    running: {} as Record<string, string | null>,
    projects: [] as Project[],
    prompts: [] as Prompt[],
    results: [] as SearchResult[],
  };
  const answers: Record<string, Answer[]> = {};
  const calls: Array<{ method: string; path: string; body: Record<string, unknown> }> = [];
  const overrides: Record<string, Handler> = {};

  const detail = (id: string): ChatDetail | null => {
    const found = state.chats.find((c) => c.id === id);
    return found ? { chat: found, messages: [...(state.messages[id] ?? [])], running: state.running[id] ?? null } : null;
  };

  const openAnswer = (id: string, signal?: AbortSignal | null): Response => {
    let out!: ReadableStreamDefaultController<Uint8Array>;
    let open = true;
    const body = new ReadableStream<Uint8Array>({ start: (c) => void (out = c) });
    signal?.addEventListener("abort", () => {
      if (open) out.error(new DOMException("aborted", "AbortError"));
      open = false;
    });
    (answers[id] ??= []).push({
      say: (event, data) => out.enqueue(new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)),
      close: () => {
        open = false;
        out.close();
      },
      left: () => Boolean(signal?.aborted),
    });
    return new Response(body);
  };

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
    const url = new URL(String(input), "http://app.test");
    const method = init.method ?? "GET";
    const path = url.pathname.replace("/api/bridge/api/assistant", "").replace("/api/assistant", "");
    const body = typeof init.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : {};
    calls.push({ method, path: path + url.search, body });
    const taken = overrides[`${method} ${path}`]?.(body, url);
    if (taken) return taken;

    const [, kind, id, rest] = path.split("/");
    if (kind === "chats" && !id && method === "GET") {
      const project = url.searchParams.get("project_id");
      const archived = url.searchParams.get("archived") === "true";
      return reply({
        chats: state.chats.filter((c) => Boolean(c.archived_at) === archived && (!project || c.project_id === project)),
      });
    }
    if (kind === "chats" && !id) {
      const made = chat(NEW, "", { project_id: (body.project_id as string) ?? null });
      state.chats = [made, ...state.chats];
      return reply(made, 201);
    }
    if (kind === "chats" && rest === "stream") return openAnswer(id, init.signal);
    if (kind === "chats" && rest === "messages") {
      const message = said(`u-${calls.length}`, "user", String(body.text));
      (state.messages[id] ??= []).push(message);
      state.running[id] = `t-${calls.length}`;
      return reply({ message, running: state.running[id] }, 202);
    }
    if (kind === "chats" && method === "PATCH") {
      state.chats = state.chats.map((c) =>
        c.id !== id ? c : {
          ...c,
          ...("title" in body && { title: String(body.title) }),
          ...("archived" in body && { archived_at: body.archived ? new Date().toISOString() : null }),
        },
      );
      return reply(state.chats.find((c) => c.id === id));
    }
    if (kind === "chats") {
      const found = detail(id);
      return found ? reply(found) : reply({ detail: "not found" }, 404);
    }
    if (kind === "projects" && method === "GET") return reply({ projects: state.projects });
    if (kind === "projects" && method === "POST") {
      const made = { id: P, name: String(body.name), instructions: "" };
      state.projects = [...state.projects, made];
      return reply(made, 201);
    }
    if (kind === "projects") {
      state.projects = state.projects.map((p) => (p.id === id ? { ...p, ...body } : p));
      return reply(state.projects.find((p) => p.id === id));
    }
    if (kind === "prompts") return reply({ prompts: state.prompts });
    if (kind === "search") return reply({ results: state.results });
    return reply({ detail: "not found" }, 404);
  });

  return {
    state,
    calls,
    fetchMock,
    /** Every stream opened for a chat, oldest first. */
    answers: (id: string) => answers[id] ?? [],
    /** Take one route over: `on("PATCH /chats/…", () => reply(…, 500))`. Return nothing to let it through. */
    on: (route: string, handler: Handler) => void (overrides[route] = handler),
    finish(id: string, message: Message) {
      (state.messages[id] ??= []).push(message);
      state.running[id] = null;
      answers[id]?.at(-1)?.say("done", { message });
    },
  };
}
