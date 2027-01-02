/** A stand-in for the Assistant's routes: what the screens ask for, and an answer a test writes by hand. */
import { vi } from "vitest";
import * as REAL from "./real-answers";
import type { Chat, Message, Project, Prompt, SearchResult } from "@/lib/assistant/types";

export const A = "aaaaaaaa-1111-4111-8111-111111111111";
export const B = "bbbbbbbb-1111-4111-8111-111111111111";
export const NEW = "cccccccc-1111-4111-8111-111111111111";
export const P = "dddddddd-1111-4111-8111-111111111111";

export const chat = (id: string, title: string, extra: Partial<Chat> = {}): Chat => ({
  ...REAL.CHAT, id, title, lastMessageAt: new Date().toISOString(), createdAt: new Date().toISOString(), ...extra,
});
export const said = (id: Message["id"], role: Message["role"], content: string, extra: Partial<Message> = {}): Message => ({
  ...REAL.ASKED, id, role, content, ...extra,
});

export interface Answer {
  say: (event: string, data: unknown) => void;
  close: () => void;
  /** The screen let go of it. */
  left: () => boolean;
}

type Reply = Response | Promise<Response>;
type Handler = (body: Record<string, unknown>, url: URL) => Reply | undefined;

export const refuse = (status: number, error: string, message: string) =>
  new Response(JSON.stringify({ detail: { ...REAL.REFUSAL.detail, error, message } }), { status });

export const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

export function fakeServer() {
  const state = {
    chats: [] as Chat[],
    messages: {} as Record<string, Message[]>,
    /** Chats with an answer being written. */
    running: {} as Record<string, boolean>,
    /** Chats with more before the page they answer with. */
    earlier: {} as Record<string, Message[]>,
    projects: [] as Project[],
    /** The failed answer a running one is written in place of. */
    replaces: {} as Record<string, Message["id"] | undefined>,
    prompts: [] as Prompt[],
    results: [] as SearchResult[],
  };
  const answers: Record<string, Answer[]> = {};
  const calls: Array<{ method: string; path: string; body: Record<string, unknown> }> = [];
  const overrides: Record<string, Handler> = {};

  const page = (id: string, before: string | null) => {
    const earlier = state.earlier[id] ?? [];
    return before
      ? { messages: earlier, hasMore: false }
      : { messages: [...(state.messages[id] ?? [])], hasMore: earlier.length > 0 };
  };
  const event = (name: string, data: unknown) => new TextEncoder().encode(`event: ${name}\ndata: ${JSON.stringify(data)}\n\n`);

  const openAnswer = (id: string, signal?: AbortSignal | null): Response => {
    let out!: ReadableStreamDefaultController<Uint8Array>;
    let open = true;
    const body = new ReadableStream<Uint8Array>({ start: (c) => void (out = c) });
    // As the engine does: a running answer is told from its start, and no answer is said too.
    const asked = state.messages[id]?.findLast((m) => m.role === "user");
    if (state.running[id]) out.enqueue(event("turn", { chatId: id, message: asked, replaces: state.replaces[id] }));
    else {
      out.enqueue(event("idle", {}));
      out.close();
      open = false;
      return new Response(body);
    }
    signal?.addEventListener("abort", () => {
      if (open) out.error(new DOMException("aborted", "AbortError"));
      open = false;
    });
    (answers[id] ??= []).push({
      say: (name, data) => out.enqueue(event(name, data)),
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

    const [, kind, id, rest, messageId, again] = path.split("/");
    if (kind === "chats" && !id && method === "GET") {
      const project = url.searchParams.get("projectId");
      const archived = url.searchParams.get("archived") === "true";
      return reply({
        chats: state.chats.filter((c) => c.archived === archived && (!project || c.projectId === project)),
        hasMore: false,
      });
    }
    if (kind === "chats" && !id) {
      const made = chat(NEW, "", { projectId: (body.projectId as string) ?? null, lastMessageAt: null });
      state.chats = [made, ...state.chats];
      return reply(made, 201);
    }
    if (kind === "chats" && rest === "stream") return openAnswer(id, init.signal);
    if (kind === "chats" && again === "retry") {
      if (state.running[id]) return refuse(409, "busy", "The assistant is still answering in this chat.");
      const asked = state.messages[id].findLastIndex((m) => m.role === "user");
      const failed = state.messages[id].slice(asked).find((m) => String(m.id) === messageId && m.failed);
      if (!failed) return reply(REAL.NOT_FAILED, 422);
      state.running[id] = true;
      state.replaces[id] = failed.id;
      return new Response(event("turn", { chatId: id, message: state.messages[id][asked], replaces: failed.id }));
    }
    if (kind === "chats" && rest === "messages" && method === "POST") {
      const message = said(1000 + calls.length, "user", String(body.content));
      (state.messages[id] ??= []).push(message);
      state.running[id] = true;
      return new Response(event("turn", { chatId: id, message }));
    }
    if (kind === "chats" && rest === "stop") {
      const was = Boolean(state.running[id]);
      return reply({ stopped: was });
    }
    if (kind === "chats" && method === "DELETE") {
      state.chats = state.chats.filter((c) => c.id !== id);
      return new Response(null, { status: 204 });
    }
    // Its chats stay, in no project.
    if (kind === "projects" && method === "DELETE") {
      state.projects = state.projects.filter((p) => p.id !== id);
      state.chats = state.chats.map((c) => (c.projectId === id ? { ...c, projectId: null } : c));
      return new Response(null, { status: 204 });
    }
    if (kind === "chats" && method === "PATCH") {
      state.chats = state.chats.map((c) =>
        c.id !== id ? c : {
          ...c,
          ...("title" in body && { title: String(body.title) }),
          ...("archived" in body && { archived: Boolean(body.archived) }),
          ...("projectId" in body && { projectId: body.projectId as string | null }),
        },
      );
      return reply(state.chats.find((c) => c.id === id));
    }
    if (kind === "chats") {
      const found = state.chats.find((c) => c.id === id);
      if (found) return reply(rest === "messages" ? page(id, url.searchParams.get("before")) : found);
      return reply(REAL.REFUSAL, 404);
    }
    if (kind === "projects" && method === "GET") return reply({ projects: state.projects });
    if (kind === "projects" && method === "POST") {
      const made = { ...REAL.PROJECT, id: P, name: String(body.name), instructions: "" };
      state.projects = [...state.projects, made];
      return reply(made, 201);
    }
    if (kind === "projects") {
      state.projects = state.projects.map((p) => (p.id === id ? { ...p, ...body } : p));
      return reply(state.projects.find((p) => p.id === id));
    }
    if (kind === "files" && !id && method === "GET") return reply({ files: [] });
    if (kind === "prompts") return reply({ prompts: state.prompts });
    if (kind === "search") return reply({ results: state.results });
    return reply(REAL.REFUSAL, 404);
  });

  return {
    state,
    calls,
    fetchMock,
    /** Every stream opened for a chat, oldest first. */
    answers: (id: string) => answers[id] ?? [],
    /** Take one route over: `on("PATCH /chats/…", () => reply(…, 500))`. Return nothing to let it through. */
    on: (route: string, handler: Handler) => void (overrides[route] = handler),
    finish(id: string, message: Message, status = message.failed ? "failed" : "completed") {
      const held = (state.messages[id] ??= []);
      const at = held.findIndex((m) => m.id === message.id);
      if (at < 0) held.push(message);
      else held[at] = message;
      state.running[id] = false;
      delete state.replaces[id];
      answers[id]?.at(-1)?.say("done", { ...REAL.DONE, text: message.content, status, messageId: message.id, items: message.items, failed: message.failed });
    },
  };
}
