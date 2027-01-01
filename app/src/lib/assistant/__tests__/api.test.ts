/** The one place that knows the Assistant's routes and what they answer. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  AssistantError,
  createChat,
  createProject,
  fetchChat,
  fetchChats,
  fetchProjects,
  fetchPrompts,
  patchChat,
  patchProject,
  readAnswer,
  searchChats,
  sendMessage,
} from "../api";

const CHAT = "11111111-1111-4111-8111-111111111111";
const PROJECT = "22222222-2222-4222-8222-222222222222";
const BASE = "/api/bridge/api/assistant";
const fetchMock = vi.fn();

const answer = (body: unknown, status = 200) =>
  fetchMock.mockResolvedValueOnce(new Response(JSON.stringify(body), { status }));
const sent = () => {
  const [url, init = {}] = fetchMock.mock.calls.at(-1)!;
  return { url, method: init.method ?? "GET", body: init.body ? JSON.parse(init.body) : undefined };
};

beforeEach(() => vi.stubGlobal("fetch", fetchMock));
afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("chats", () => {
  it("lists the caller's chats, a project's, or the archived ones", async () => {
    answer({ chats: [{ id: CHAT, title: "Late orders" }] });
    expect(await fetchChats()).toHaveLength(1);
    expect(sent().url).toBe(`${BASE}/chats`);
    answer({ chats: [] });
    await fetchChats({ projectId: PROJECT });
    expect(sent().url).toBe(`${BASE}/chats?project_id=${PROJECT}`);
    answer({ chats: [] });
    await fetchChats({ archived: true });
    expect(sent().url).toBe(`${BASE}/chats?archived=true`);
  });

  it("starts, reads, renames and archives a chat", async () => {
    answer({ id: CHAT });
    await createChat(PROJECT);
    expect(sent()).toEqual({ url: `${BASE}/chats`, method: "POST", body: { project_id: PROJECT } });
    answer({ chat: { id: CHAT }, messages: [], running: null });
    expect((await fetchChat(CHAT)).running).toBeNull();
    answer({ id: CHAT, title: "New" });
    await patchChat(CHAT, { title: "New" });
    expect(sent()).toEqual({ url: `${BASE}/chats/${CHAT}`, method: "PATCH", body: { title: "New" } });
    answer({ id: CHAT });
    await patchChat(CHAT, { archived: true });
    expect(sent().body).toEqual({ archived: true });
  });

  it("sends a message with the id that makes a second try safe", async () => {
    answer({ message: { id: "m1" }, running: "t1" }, 202);
    expect((await sendMessage(CHAT, { text: "Hello", request_id: "r1" })).running).toBe("t1");
    expect(sent()).toEqual({ url: `${BASE}/chats/${CHAT}/messages`, method: "POST", body: { text: "Hello", request_id: "r1" } });
  });

  it("searches with the words escaped", async () => {
    answer({ results: [] });
    await searchChats("a&b c");
    expect(sent().url).toBe(`${BASE}/search?q=a%26b+c`);
  });
});

describe("projects and prompts", () => {
  it("lists, creates and changes projects", async () => {
    answer({ projects: [{ id: PROJECT, name: "Handbook", instructions: "" }] });
    expect(await fetchProjects()).toHaveLength(1);
    answer({ id: PROJECT });
    await createProject("Handbook");
    expect(sent()).toEqual({ url: `${BASE}/projects`, method: "POST", body: { name: "Handbook" } });
    answer({ id: PROJECT });
    await patchProject(PROJECT, { instructions: "Be brief" });
    expect(sent()).toEqual({ url: `${BASE}/projects/${PROJECT}`, method: "PATCH", body: { instructions: "Be brief" } });
  });

  it("reads saved prompts", async () => {
    answer({ prompts: [{ id: "p1", text: "Sum up my notes", hint: "Paste them in" }] });
    expect((await fetchPrompts())[0].text).toBe("Sum up my notes");
  });
});

describe("refusals", () => {
  it("carry the status and the server's own words", async () => {
    answer({ detail: "This chat is already answering." }, 409);
    const refused = await sendMessage(CHAT, { text: "x", request_id: "r" }).catch((e) => e);
    expect(refused).toBeInstanceOf(AssistantError);
    expect(refused).toMatchObject({ status: 409, said: "This chat is already answering." });
  });

  it("are status 0 when nothing answered, or the answer was not one", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("offline"));
    expect(await fetchChats().catch((e) => e)).toMatchObject({ status: 0 });
    fetchMock.mockResolvedValueOnce(new Response("<html>", { status: 200 }));
    expect(await fetchChats().catch((e) => e)).toMatchObject({ status: 0 });
    answer({ unexpected: true });
    expect(await fetchChats().catch((e) => e)).toMatchObject({ status: 0 });
  });
});

describe("readAnswer", () => {
  it("yields what the stream says, from the dashboard's own streaming route", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response('event: delta\ndata: {"text":"Hi"}\n\nevent: done\ndata: {"message":{"id":"m2"}}\n\n'),
    );
    const events = [];
    for await (const event of readAnswer(CHAT, new AbortController().signal)) events.push(event);
    expect(sent().url).toBe(`/api/assistant/chats/${CHAT}/stream`);
    expect(events).toEqual([
      { event: "delta", data: { text: "Hi" } },
      { event: "done", data: { message: { id: "m2" } } },
    ]);
  });

  it("refuses like every other read", async () => {
    answer({ detail: "not found" }, 404);
    const read = readAnswer(CHAT, new AbortController().signal).next();
    expect(await read.catch((e) => e)).toMatchObject({ status: 404 });
  });
});
