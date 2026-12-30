import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { KnowledgeView } from "../knowledge-view";

const taught = {
  id: "taught-1",
  title: "Opening checklist",
  kind: "taught",
  excerpt: "Check the queue",
  body: "Check the queue before opening.",
  staff_only: true,
  version: 2,
  updated_at: "2026-01-02T12:00:00Z",
  updated_by: "human-1",
  updated_by_name: "Alice",
  source: "knowledge_page",
  removed: false,
};
const external = {
  id: "external-1",
  title: "Vendor guide",
  kind: "external",
  excerpt: "Reference guide",
  version: 1,
  updated_at: null,
  updated_by: null as string | null,
  source: "external_article",
  removed: false,
  source_url: "https://example.com/documents?collection=team-1",
};

const fetchMock = vi.fn();
const calls: Array<{ url: string; method: string; body: Record<string, unknown> | null }> = [];
let list = [taught, external];
let mutationStatus = 200;
let conflictDetail = "Changed meanwhile";
let current = taught;
let malformedMutation = false;
let paged = false;
let releasePage: (() => void) | null = null;
let listStatus = 200;
let listDetail = "";
let consumerAgents: string[] | undefined;
let builtInRecall = false;
let relatedOnly = false;
let repeatedTitle = false;
let previewFits = true;

beforeEach(() => {
  calls.length = 0;
  list = [taught, external];
  mutationStatus = 200;
  conflictDetail = "Changed meanwhile";
  current = taught;
  malformedMutation = false;
  paged = false;
  releasePage = null;
  listStatus = 200;
  listDetail = "";
  consumerAgents = undefined;
  builtInRecall = false;
  relatedOnly = false;
  repeatedTitle = false;
  previewFits = true;
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ url, method, body });
    const reply = (status: number, value: unknown) =>
      ({ ok: status >= 200 && status < 300, status, json: async () => value }) as Response;
    if (url.endsWith("/search-preview")) return reply(200, relatedOnly ? {
      match: null, suggestions: repeatedTitle ? [
        { title: "Moss register", version: 1, fits: true },
        { title: "Moss register", version: 1, fits: true },
      ] : [{ title: "Related guide", version: 4, fits: true }], related_only: true,
    } : {
      match: { title: "Opening checklist", version: 2, fits: previewFits }, suggestions: [], related_only: false,
    });
    if (method !== "GET") {
      if (mutationStatus >= 400) return reply(mutationStatus, { detail: conflictDetail });
      return reply(mutationStatus, { item: malformedMutation ? { id: taught.id, version: 3 } :
        { ...current, ...body, version: 3 } });
    }
    if (url.includes("/history")) {
      return reply(200, {
        versions: [
          { ...taught, version: 2, reason: "Updated" },
          { ...taught, version: 1, body: "Old checklist", reason: "Created" },
        ],
      });
    }
    if (url.endsWith("/taught-1")) return reply(200, { item: current });
    if (url.endsWith("/taught-2")) return reply(200, { item: { ...taught, id: "taught-2", title: "Second guide" } });
    if (url.includes("/api/knowledge")) {
      if (listStatus !== 200) return reply(listStatus, { detail: listDetail });
      if (paged && url.includes("cursor=50")) {
        await new Promise<void>((resolve) => { releasePage = resolve; });
        return reply(200, { items: [{ ...taught, id: "taught-last", title: "Last guide" }], next_cursor: null });
      }
      return reply(200, { items: list, next_cursor: paged ? "50" : null, consumer_agents: consumerAgents, built_in_recall: builtInRecall });
    }
    throw new Error(`unexpected ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => vi.unstubAllGlobals());

describe("Knowledge", () => {
  it("labels ambiguous related preview as a three-result check", async () => {
    builtInRecall = true;
    relatedOnly = true;
    repeatedTitle = true;
    render(<KnowledgeView role="owner" visible />);
    const panel = await screen.findByRole("region", { name: "Check agent search" });
    fireEvent.change(within(panel).getByRole("searchbox", { name: /agent search terms/i }), {
      target: { value: "Moss register" },
    });
    fireEvent.click(within(panel).getByRole("button", { name: "Check" }));
    await within(panel).findAllByText(/Moss register.*Version 1/);
    expect(panel.textContent).toMatch(/up to three related articles/i);
    expect(panel.textContent).toMatch(/one result.*may receive none.*titles repeat/i);
  });

  it("checks the saved direct article and labels related suggestions separately", async () => {
    builtInRecall = true;
    render(<KnowledgeView role="owner" visible />);
    const panel = await screen.findByRole("region", { name: "Check agent search" });
    fireEvent.change(within(panel).getByRole("searchbox", { name: /agent search terms/i }), {
      target: { value: "Opening checklist" },
    });
    fireEvent.click(within(panel).getByRole("button", { name: "Check" }));
    expect(await within(panel).findByText(/Opening checklist.*Version 2/)).toBeInTheDocument();
    expect(within(panel).getByText(/fits.*search result budget/i)).toBeInTheDocument();
    expect(calls.at(-1)).toEqual({
      url: "/api/bridge/api/knowledge/search-preview", method: "POST", body: { query: "Opening checklist" },
    });
    relatedOnly = true;
    fireEvent.change(within(panel).getByRole("searchbox", { name: /agent search terms/i }), {
      target: { value: "other guide" },
    });
    fireEvent.click(within(panel).getByRole("button", { name: "Check" }));
    expect(await within(panel).findByText(/Related guide.*Version 4/)).toBeInTheDocument();
    expect(within(panel).getByText(/related suggestions only/i)).toBeInTheDocument();
    expect(panel.textContent).toMatch(/one result.*stricter/i);
    expect(panel.textContent).toMatch(/weak|close matches/i);
  });

  it("discards replies for earlier terms without changing the unsaved document", async () => {
    builtInRecall = true;
    render(<KnowledgeView role="owner" />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    fireEvent.change(await screen.findByLabelText("Body"), { target: { value: "Work in progress" } });
    const panel = await screen.findByRole("region", { name: "Check agent search" });
    const input = within(panel).getByRole("searchbox");
    const button = within(panel).getByRole("button", { name: "Check" });
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => { finish = resolve; });
    fetchMock.mockImplementationOnce(() => pending);
    fireEvent.change(input, { target: { value: "Initial terms" } });
    fireEvent.click(button);
    fireEvent.change(input, { target: { value: "Newer terms" } });
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({
      match: null, suggestions: [], related_only: false,
    })));
    fireEvent.click(button);
    await within(panel).findByText(/no current shared article/i);
    await act(async () => {
      finish(new Response(JSON.stringify({
        match: { title: "Earlier match", version: 2, fits: true },
        suggestions: [], related_only: false,
      })));
      await pending;
    });
    expect(within(panel).queryByText(/earlier match/i)).toBeNull();
    expect(within(panel).getByText(/no current shared article/i)).toBeInTheDocument();
    expect(screen.getByLabelText("Body")).toHaveValue("Work in progress");
  });

  it("distinguishes an invalid reply from a checked miss", async () => {
    builtInRecall = true;
    render(<KnowledgeView role="owner" />);
    const panel = await screen.findByRole("region", { name: "Check agent search" });
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ suggestions: [] })));
    fireEvent.change(within(panel).getByRole("searchbox"), { target: { value: "Any terms" } });
    fireEvent.click(within(panel).getByRole("button", { name: "Check" }));
    expect(await within(panel).findByRole("alert")).toHaveTextContent(/unavailable/i);
    expect(within(panel).queryByText(/no current shared article/i)).toBeNull();
  });

  it("does not offer built-in search preview for an unspecified provider", async () => {
    render(<KnowledgeView role="owner" visible />);
    await screen.findByText("Opening checklist");
    expect(screen.queryByRole("region", { name: "Check agent search" })).toBeNull();
    expect(calls.some((call) => call.url.endsWith("/search-preview"))).toBe(false);
  });

  it("explains when a selected saved article is too large to deliver", async () => {
    builtInRecall = true;
    previewFits = false;
    render(<KnowledgeView role="owner" visible />);
    const panel = await screen.findByRole("region", { name: "Check agent search" });
    fireEvent.change(within(panel).getByRole("searchbox", { name: /agent search terms/i }), {
      target: { value: "Opening checklist" },
    });
    fireEvent.click(within(panel).getByRole("button", { name: "Check" }));
    expect(await within(panel).findByText(/exceeds.*budget.*agent skips it/i)).toBeInTheDocument();
  });

  it("shows current metadata and rebases only fields the editor did not change", async () => {
    render(<KnowledgeView role="owner" />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByLabelText("Body");
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "My new text" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Correction" } });
    current = { ...taught, title: "Updated heading", body: "Another edit", staff_only: false, version: 3 };
    mutationStatus = 409;
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const latest = await screen.findByLabelText("Current version");
    expect(latest).toHaveTextContent("Updated heading");
    expect(latest).toHaveTextContent("Another edit");
    expect(latest).toHaveTextContent("Team taught");
    fireEvent.click(screen.getByRole("button", { name: "Edit against latest version" }));
    expect(screen.getByLabelText("Title")).toHaveValue("Updated heading");
    expect(screen.getByLabelText("Body")).toHaveValue("My new text");
    expect(screen.getByRole("checkbox", { name: /staff only/i })).not.toBeChecked();
    mutationStatus = 200;
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.filter((call) => call.method === "PUT").at(-1)?.body).toMatchObject({
      title: "Updated heading", body: "My new text", staff_only: false, expected_version: 3,
    }));
  });

  it("keeps deliberate metadata edits when rebasing a conflict", async () => {
    render(<KnowledgeView role="owner" />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByLabelText("Body");
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "My heading" } });
    fireEvent.click(screen.getByRole("checkbox", { name: /staff only/i }));
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Correction" } });
    current = { ...taught, title: "Other heading", body: "Other text", version: 3 };
    mutationStatus = 409;
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    fireEvent.click(await screen.findByRole("button", { name: "Edit against latest version" }));
    expect(screen.getByLabelText("Title")).toHaveValue("My heading");
    expect(screen.getByLabelText("Body")).toHaveValue("Other text");
    expect(screen.getByRole("checkbox", { name: /staff only/i })).not.toBeChecked();
  });

  it("asks before restoring over an unsaved draft", async () => {
    render(<KnowledgeView role="owner" />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByLabelText("Body");
    fireEvent.click(screen.getByRole("button", { name: "History" }));
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "Unsaved revision" } });
    fireEvent.click(await screen.findByRole("button", { name: "Restore version 1" }));
    expect(screen.getByLabelText("Body")).toHaveValue("Unsaved revision");
    expect(calls.some((call) => call.url.endsWith("/restore"))).toBe(false);
    expect(screen.getByText(/restoring an earlier version will discard it/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
    expect(calls.some((call) => call.url.endsWith("/restore"))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Restore version 1" }));
    fireEvent.click(screen.getByRole("button", { name: "Discard draft and restore" }));
    await waitFor(() => expect(calls.some((call) => call.url.endsWith("/restore"))).toBe(true));
  });

  it("withdraws an earlier restore confirmation when a save is unconfirmed", async () => {
    render(<KnowledgeView role="owner" />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    fireEvent.change(await screen.findByLabelText("Body"), { target: { value: "Keep this draft" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Correction" } });
    fireEvent.click(screen.getByRole("button", { name: "History" }));
    fireEvent.click(await screen.findByRole("button", { name: "Restore version 1" }));
    expect(screen.getByRole("button", { name: "Discard draft and restore" })).toBeEnabled();

    mutationStatus = 502;
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText(/change may have saved/i);
    expect(screen.getByLabelText("Body")).toHaveValue("Keep this draft");
    expect(screen.queryByRole("button", { name: "Discard draft and restore" })).toBeNull();
    expect(screen.getByRole("button", { name: "Restore version 1" })).toBeDisabled();
  });

  it("shows unavailable service without create or empty-list claims, and distinguishes a transient failure", async () => {
    listStatus = 503;
    listDetail = "Team knowledge is not configured for this workspace.";
    const { unmount } = render(<KnowledgeView role="owner" />);
    expect(await screen.findByText(/Knowledge is unavailable on this workspace/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New document" })).toBeNull();
    expect(screen.queryByText("No documents found.")).toBeNull();
    unmount();
    listDetail = "Team knowledge is temporarily unavailable.";
    render(<KnowledgeView role="owner" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("temporarily unavailable");
    expect(screen.queryByText("No documents found.")).toBeNull();
    expect(screen.getByRole("button", { name: "Refresh" })).toBeInTheDocument();
  });

  it("does not claim an unconfigured create may have saved", async () => {
    render(<KnowledgeView role="owner" />);
    await screen.findByText("Opening checklist");
    fireEvent.click(screen.getByRole("button", { name: "New document" }));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "New guide" } });
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "New text" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "New guidance" } });
    mutationStatus = 503;
    conflictDetail = "Team knowledge is not configured for this workspace.";
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByText(/Knowledge is unavailable on this workspace/i)).toBeInTheDocument();
    expect(screen.queryByText(/may have saved/i)).toBeNull();
    expect(screen.queryByRole("button", { name: "New document" })).toBeNull();
  });

  it("explains consumers from the list response with a generic fallback", async () => {
    consumerAgents = ["agent-one", "agent-two"];
    const { unmount } = render(<KnowledgeView role="owner" />);
    expect(await screen.findByText(/agent-one/)).toHaveTextContent("agent-two");
    unmount();
    consumerAgents = undefined;
    render(<KnowledgeView role="owner" />);
    expect(await screen.findByText(/Agents can retrieve matching documents/i)).toBeInTheDocument();
  });
  it("keeps conflicting records visible for review without offering a write", async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        items: list,
        next_cursor: null,
        warnings: [
          { id: taught.id, reason: "ambiguous" },
          { id: "document-without-history", reason: "untracked" },
        ],
      }),
    });
    render(<KnowledgeView role="admin" />);
    const warning = await screen.findByRole("alert");
    expect(warning).toHaveTextContent("document-without-history");
    expect(warning).toHaveTextContent(/missing history/i);
    expect(warning).toHaveTextContent(/different versions/i);
    fireEvent.click(screen.getByRole("button", { name: /opening checklist/i }));
    expect(await screen.findByLabelText("Body")).toHaveValue(taught.body);
    expect(screen.getByLabelText("Body")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Remove document" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "History" }));
    expect(await screen.findByRole("button", { name: "Restore version 1" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "New document" }));
    expect(screen.getByLabelText("Body")).toBeEnabled();
    expect(calls.every((call) => call.method === "GET")).toBe(true);
  });

  it("labels an external article by its kind, independent of provider names", async () => {
    list = [taught, { ...external, updated_by: "external-editor", source: "another_connector" }];
    render(<KnowledgeView role="owner" />);
    expect(await screen.findByRole("link", { name: /vendor guide/i })).toHaveTextContent("External article");
  });

  it("cannot restore the first document's history over the second document", async () => {
    list = [taught, { ...taught, id: "taught-2", title: "Second guide" }];
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    const history = await screen.findByRole("button", { name: "History" });
    let finish!: (value: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve; }));
    fireEvent.click(history);
    fireEvent.click(screen.getByRole("button", { name: /second guide/i }));
    expect(await screen.findByDisplayValue("Second guide")).toBeInTheDocument();
    await act(async () => finish({
      ok: true,
      json: async () => ({ versions: [{ ...taught, version: 1, body: "First document only." }] }),
    } as Response));
    expect(screen.queryByText("First document only.")).toBeNull();
    expect(screen.queryByRole("button", { name: /restore version 1/i })).toBeNull();
  });

  it("cannot overwrite a new draft with a late document response", async () => {
    render(<KnowledgeView role="owner" visible />);
    const first = await screen.findByRole("button", { name: /opening checklist/i });
    let finish!: (value: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve; }));
    fireEvent.click(first);
    fireEvent.click(screen.getByRole("button", { name: "New document" }));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Keep this title" } });
    await act(async () => finish({ ok: true, json: async () => ({ item: taught }) } as Response));
    expect(screen.getByLabelText("Title")).toHaveValue("Keep this title");
  });

  it("loads the current document after an uncertain save when the draft stays unchanged", async () => {
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByDisplayValue(taught.body);
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "Unconfirmed edit" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Correction" } });
    malformedMutation = true;
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));
    await screen.findByText(/may have saved/i);
    current = { ...taught, body: "Current saved body", version: 3 };
    fireEvent.click(screen.getByRole("button", { name: /load current document/i }));
    expect(await screen.findByDisplayValue("Current saved body")).toBeInTheDocument();
    expect(screen.getByLabelText("Reason")).toHaveValue("");
    expect(screen.queryByRole("button", { name: /load current document/i })).toBeNull();
  });

  it("keeps a newer body draft during uncertain reload until a fresh discard choice", async () => {
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByDisplayValue(taught.body);
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "Unconfirmed edit" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Correction" } });
    malformedMutation = true;
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));
    await screen.findByText(/may have saved/i);
    current = { ...taught, body: "Current saved body", version: 3 };
    let finish!: (value: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve; }));
    fireEvent.click(screen.getByRole("button", { name: /load current document/i }));
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "Later draft" } });
    await act(async () => finish({ ok: true, status: 200, json: async () => ({ item: current }) } as Response));
    expect(screen.getByLabelText("Body")).toHaveValue("Later draft");
    expect(screen.getByLabelText("Reason")).toHaveValue("Correction");
    expect(screen.getByRole("button", { name: /load current document/i })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(/draft changed.*load again/i);
    fireEvent.click(screen.getByRole("button", { name: /load current document/i }));
    expect(await screen.findByDisplayValue("Current saved body")).toBeInTheDocument();
  });

  it("keeps a newer removal reason during uncertain reload", async () => {
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByDisplayValue(taught.body);
    fireEvent.click(screen.getByRole("button", { name: /remove document/i }));
    fireEvent.change(screen.getByLabelText("Removal reason"), { target: { value: "First reason" } });
    malformedMutation = true;
    fireEvent.click(screen.getByRole("button", { name: /confirm remove/i }));
    await screen.findByText(/may have saved/i);
    let finish!: (value: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve; }));
    fireEvent.click(screen.getByRole("button", { name: /load current document/i }));
    fireEvent.change(screen.getByLabelText("Removal reason"), { target: { value: "Later reason" } });
    await act(async () => finish({ ok: true, status: 200, json: async () => ({ item: taught }) } as Response));
    expect(screen.getByLabelText("Removal reason")).toHaveValue("Later reason");
    expect(screen.getByRole("button", { name: /load current document/i })).toBeInTheDocument();
  });

  it("keeps the open document and draft stable during a pending save", async () => {
    list = [taught, { ...taught, id: "taught-2", title: "Second guide" }];
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByDisplayValue(taught.body);
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "Saved revision" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Correction" } });
    fireEvent.click(screen.getByRole("button", { name: /second guide/i }));
    expect(screen.getByText(/You have an unsaved draft/)).toBeInTheDocument();

    let finish!: (value: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve; }));
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));
    expect(screen.getByRole("button", { name: "Discard draft and open" })).toBeDisabled();
    await act(async () => finish({
      ok: true,
      status: 200,
      json: async () => ({ item: { ...taught, body: "Saved revision", version: 3 } }),
    } as Response));
    expect(screen.getByLabelText("Body")).toHaveValue("Saved revision");
    expect(screen.getByLabelText("Title")).toHaveValue(taught.title);
    expect(screen.getByText("Document saved.")).toBeInTheDocument();
  });

  it("loads restored fields even if a replacement response is delayed", async () => {
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByDisplayValue(taught.body);
    fireEvent.click(screen.getByRole("button", { name: "History" }));
    await screen.findByRole("button", { name: "Restore version 1" });
    let finish!: (value: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve; }));
    fireEvent.click(screen.getByRole("button", { name: "Restore version 1" }));
    expect(screen.getByLabelText("Reason")).toBeDisabled();
    await act(async () => finish({
      ok: true,
      status: 200,
      json: async () => ({ item: { ...taught, title: "Earlier heading", body: "Earlier body", version: 4 } }),
    } as Response));
    expect(screen.getByLabelText("Title")).toHaveValue("Earlier heading");
    expect(screen.getByLabelText("Body")).toHaveValue("Earlier body");
  });

  it("keeps edits typed while a different document is loading", async () => {
    list = [taught, { ...taught, id: "taught-2", title: "Second guide" }];
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    expect(await screen.findByLabelText("Body")).toHaveValue(taught.body);

    let finish!: (value: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve; }));
    fireEvent.click(screen.getByRole("button", { name: /second guide/i }));
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "My new unsaved draft" } });
    await act(async () => finish({
      ok: true,
      json: async () => ({ item: { ...taught, id: "taught-2", title: "Second guide" } }),
    } as Response));

    expect(screen.getByLabelText("Body")).toHaveValue("My new unsaved draft");
    expect(screen.getByLabelText("Title")).toHaveValue("Opening checklist");
    expect(screen.getByText(/unsaved draft.*discard it/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Discard draft and open" }));
    expect(await screen.findByDisplayValue("Second guide")).toBeInTheDocument();
  });

  it("keeps edits typed after Save starts while advancing the saved version", async () => {
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    fireEvent.change(await screen.findByLabelText("Body"), { target: { value: "Submitted draft" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Correction" } });

    let finish!: (value: Response) => void;
    fetchMock.mockImplementationOnce((url: string, init?: RequestInit) => {
      calls.push({ url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null });
      return new Promise<Response>((resolve) => { finish = resolve; });
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(calls.at(-1)?.body).toMatchObject({ body: "Submitted draft", expected_version: 2 });
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "Newer unsaved draft" } });
    await act(async () => finish({
      ok: true,
      json: async () => ({ item: { ...taught, body: "Submitted draft", version: 3 } }),
    } as Response));

    expect(screen.getByLabelText("Body")).toHaveValue("Newer unsaved draft");
    expect(screen.getByLabelText("Reason")).toHaveValue("Correction");
    expect(screen.getByText(/Version 3/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.at(-1)?.body).toMatchObject({
      body: "Newer unsaved draft", expected_version: 3,
    }));
  });


  it("shows the staff name on both the list and history while keeping the ID off the page", async () => {
    render(<KnowledgeView role="admin" visible />);
    const entry = await screen.findByRole("button", { name: /opening checklist/i });
    expect(entry).toHaveTextContent("Alice");
    fireEvent.click(entry);
    fireEvent.click(await screen.findByRole("button", { name: "History" }));
    const history = await screen.findByLabelText("Document history");
    expect(history).toHaveTextContent("Alice");
    expect(document.body).not.toHaveTextContent("human-1");
  });

  it("does not read when hidden, loading, or a non-operator role", async () => {
    const { rerender } = render(<KnowledgeView role="member" visible />);
    expect(screen.queryByText("Opening checklist")).toBeNull();
    rerender(<KnowledgeView role={undefined} roleLoading visible />);
    rerender(<KnowledgeView role="owner" visible={false} />);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("explains a direct knowledge link to a member without making a request", () => {
    render(<KnowledgeView role="member" visible />);
    expect(screen.getByText("Knowledge is an operator screen")).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("lists taught documents and external links without opening external details", async () => {
    render(<KnowledgeView role="admin" visible />);
    expect(await screen.findByText("Opening checklist")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: /vendor guide/i });
    expect(link).toHaveAttribute("href", "https://example.com/documents?collection=team-1");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.queryByRole("button", { name: /edit vendor guide/i })).toBeNull();
    expect(calls.every((call) => !call.url.includes("external-1"))).toBe(true);
    expect(screen.getByText(/Knowledge page/)).toBeInTheDocument();
  });

  it("searches the team collection and can show removed documents", async () => {
    render(<KnowledgeView role="owner" visible />);
    await screen.findByText("Opening checklist");
    fireEvent.change(screen.getByRole("searchbox", { name: /search knowledge/i }), {
      target: { value: "queue" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^search$/i }));
    await waitFor(() => expect(calls.some((call) => call.url.includes("q=queue"))).toBe(true));
    fireEvent.click(screen.getByRole("checkbox", { name: /show removed/i }));
    await waitFor(() =>
      expect(calls.some((call) => call.url.includes("include_removed=true"))).toBe(true),
    );
  });

  it("creates a staff-only taught document using bounded fields", async () => {
    render(<KnowledgeView role="owner" visible />);
    await screen.findByText("Opening checklist");
    fireEvent.click(screen.getByRole("button", { name: /new document/i }));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Shift notes" } });
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "Check the queue." } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "New process" } });
    const audience = screen.getByRole("checkbox", { name: /staff only/i });
    expect(audience).toHaveAccessibleDescription(/built-in service.*general agent memory search/i);
    expect(audience).toHaveAccessibleDescription(/leave it off.*shared guidance/i);
    fireEvent.click(audience);
    fireEvent.click(screen.getByRole("button", { name: /^create$/i }));
    await waitFor(() =>
      expect(calls).toContainEqual({
        url: "/api/bridge/api/knowledge",
        method: "POST",
        body: {
          title: "Shift notes",
          body: "Check the queue.",
          reason: "New process",
          staff_only: true,
        },
      }),
    );
  });

  it("edits and removes with the server version, keeping a stale draft on 409", async () => {
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    expect(await screen.findByDisplayValue("Check the queue before opening.")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "New detail" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Correction" } });
    mutationStatus = 409;
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));
    expect(await screen.findByText(/Changed meanwhile\. Review the current version/)).toBeInTheDocument();
    expect(screen.getByLabelText("Body")).toHaveValue("New detail");
    expect(calls.find((call) => call.method === "PUT")?.body).toEqual({
      title: taught.title,
      body: "New detail",
      staff_only: true,
      reason: "Correction",
      expected_version: 2,
    });
    mutationStatus = 200;
    fireEvent.click(screen.getByRole("button", { name: /use current version/i }));
    fireEvent.click(screen.getByRole("button", { name: /remove document/i }));
    fireEvent.change(screen.getByLabelText("Removal reason"), { target: { value: "Obsolete" } });
    fireEvent.click(screen.getByRole("button", { name: /^confirm remove$/i }));
    await waitFor(() =>
      expect(calls.some((call) =>
        call.method === "DELETE" &&
        call.body?.expected_version === 2 &&
        call.body?.reason === "Obsolete"
      )).toBe(true),
    );
  });

  it("shows history and restores an older nonremoved version with concurrency guard", async () => {
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByDisplayValue("Check the queue before opening.");
    fireEvent.click(screen.getByRole("button", { name: /history/i }));
    expect(await screen.findByText("Old checklist")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /restore version 2/i })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /restore version 1/i }));
    await waitFor(() =>
      expect(calls.some((call) =>
        call.url.endsWith("/taught-1/restore") &&
        call.method === "POST" &&
        call.body?.version === 1 &&
        call.body?.expected_version === 2
      )).toBe(true),
    );
  });

  it("accepts a created item with its full canonical body and source", async () => {
    mutationStatus = 201;
    render(<KnowledgeView role="owner" visible />);
    await screen.findByText("Opening checklist");
    fireEvent.click(screen.getByRole("button", { name: /new document/i }));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Shift notes" } });
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "Keep this body." } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "New process" } });
    fireEvent.click(screen.getByRole("button", { name: /^create$/i }));
    expect(await screen.findByRole("status")).toHaveTextContent("Document saved.");
    expect(screen.getByLabelText("Body")).toHaveValue("Keep this body.");
  });

  it("keeps one sentence ending when a conflict already has punctuation", async () => {
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByDisplayValue("Check the queue before opening.");
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "My correction" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Fix" } });
    current = { ...taught, version: 3 };
    mutationStatus = 409;
    conflictDetail = "Changed since reading.";
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));
    expect(await screen.findByText("Changed since reading. Review the current version before saving again.")).toBeInTheDocument();
  });

  it("never rebases a draft on a different document after a conflict", async () => {
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByDisplayValue("Check the queue before opening.");
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "My correction" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Fix" } });
    current = { ...taught, id: "different", version: 3, body: "A different guide" };
    mutationStatus = 409;
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));
    expect(await screen.findByText(/current version could not be loaded/)).toBeInTheDocument();
    expect(screen.getByLabelText("Body")).toHaveValue("My correction");
    expect(screen.queryByText("A different guide")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /edit against latest version/i })).not.toBeInTheDocument();
  });

  it("shows the latest text on a conflict and requires a deliberate rebase", async () => {
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByDisplayValue("Check the queue before opening.");
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "My correction" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Fix" } });
    current = { ...taught, version: 3, body: "Another staff member's correction." };
    mutationStatus = 409;
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));
    expect(await screen.findByText("Another staff member's correction.")).toBeInTheDocument();
    expect(screen.getByLabelText("Body")).toHaveValue("My correction");
    expect(screen.getByRole("button", { name: /^save$/i })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /edit against latest version/i }));
    mutationStatus = 200;
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));
    await waitFor(() => expect(calls.filter((call) => call.method === "PUT").at(-1)?.body).toMatchObject({
      body: "My correction", expected_version: 3,
    }));
  });

  it("holds further writes if a success response has no full item", async () => {
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByDisplayValue("Check the queue before opening.");
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "Unconfirmed edit" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Fix" } });
    malformedMutation = true;
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/may have saved/i);
    expect(screen.getByLabelText("Body")).toHaveValue("Unconfirmed edit");
    expect(screen.getByRole("button", { name: /^save$/i })).toBeDisabled();
  });

  it("loads more than 50 rows once while the next page is pending", async () => {
    paged = true;
    list = Array.from({ length: 50 }, (_, n) => ({ ...taught, id: `taught-${n}`, title: `Guide ${n}` }));
    render(<KnowledgeView role="owner" visible />);
    expect(await screen.findByText("Guide 49")).toBeInTheDocument();
    const more = screen.getByRole("button", { name: /load more/i });
    fireEvent.click(more);
    expect(more).toBeDisabled();
    fireEvent.click(more);
    releasePage?.();
    expect(await screen.findByText("Last guide")).toBeInTheDocument();
    expect(calls.filter((call) => call.url.includes("cursor=50"))).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /load more/i })).toBeNull();
  });

  it("keeps an unsaved draft until the operator explicitly discards it", async () => {
    list = [taught, { ...taught, id: "taught-2", title: "Second guide" }];
    render(<KnowledgeView role="owner" visible />);
    fireEvent.click(await screen.findByRole("button", { name: /opening checklist/i }));
    await screen.findByDisplayValue("Check the queue before opening.");
    fireEvent.change(screen.getByLabelText("Body"), { target: { value: "Unsaved work" } });
    fireEvent.click(screen.getByRole("button", { name: /second guide/i }));
    expect(screen.getByLabelText("Body")).toHaveValue("Unsaved work");
    expect(screen.getByText(/You have an unsaved draft/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /discard draft and open/i }));
    expect(await screen.findByDisplayValue("Second guide")).toBeInTheDocument();
  });
});
