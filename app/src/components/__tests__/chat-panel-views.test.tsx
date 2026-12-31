import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { leaveScreen, reportScreen } from "@/lib/views/screen";
import { savedView } from "@/lib/views/__tests__/fixtures";
import { ShowViewContext } from "@/components/canvas/show-view-context";
import { ChatPanel } from "../chat-panel";

vi.setConfig({ testTimeout: 30_000 });
const visual = vi.hoisted(() => ({
  notifyConversationUpdate: vi.fn(),
  setRender: vi.fn(),
  showView: vi.fn(),
  currentView: null as null | { toolName: string },
}));
vi.mock("@/hooks/use-visual-state", () => ({ useVisualState: () => visual }));
vi.mock("@/hooks/use-throttle", () => ({ useThrottle: (value: string) => value }));

const ROOM = "11111111-1111-4111-8111-111111111111";
const VIEW = { event: "view", data: { view_id: "v1", rev: 3, title: "Open tasks" } };
const LONG = "word ".repeat(60).trim();

function sse(events: { event: string; data: Record<string, unknown> }[]) {
  return new Response(events.map((e) => `event: ${e.event}\ndata: ${JSON.stringify(e.data)}\n\n`).join(""), {
    headers: { "content-type": "text/event-stream" },
  });
}

function backend(events: Parameters<typeof sse>[0], more: (url: string) => unknown = () => undefined) {
  const sent: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === "/api/chat/send") {
      sent.push(JSON.parse(String(init?.body)));
      return sse(events);
    }
    return new Response(JSON.stringify(more(url) ?? { messages: [], agents: [] }));
  }));
  return sent;
}

async function send(ui = <ChatPanel />) {
  render(ui);
  await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
  fireEvent.change(screen.getByTestId("chat-input"), { target: { value: "show my tasks" } });
  await act(async () => { fireEvent.click(screen.getByTestId("send-button")); });
}

describe("ChatPanel and views", () => {
  beforeEach(() => {
    localStorage.clear();
    window.history.replaceState(null, "", "/?v=chat");
    visual.currentView = null;
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.clearAllMocks();
    leaveScreen("t");
  });

  it("sends the ids of what is open and selected, and nothing when nothing is", async () => {
    reportScreen("t", { viewId: "v1", selection: [{ type: "task", id: "t1" }] });
    const sent = backend([{ event: "done", data: { text: "ok" } }]);
    await send();
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].ui_context).toEqual({ place: "chat", viewId: "v1", selection: [{ type: "task", id: "t1" }] });
    leaveScreen("t");
    fireEvent.change(screen.getByTestId("chat-input"), { target: { value: "and now" } });
    await act(async () => { fireEvent.click(screen.getByTestId("send-button")); });
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[1]).not.toHaveProperty("ui_context");
  });

  it("puts the view on the canvas, opens it from the reply, and draws no page over it", async () => {
    backend([VIEW, { event: "done", data: { text: LONG } }]);
    await send();
    await waitFor(() => expect(visual.showView).toHaveBeenCalledWith({ viewId: "v1", rev: 3, title: "Open tasks" }));
    expect(await screen.findByTestId("shown-view")).toHaveTextContent("Open “Open tasks”");
    expect(visual.notifyConversationUpdate).not.toHaveBeenCalled();
  });

  it.each([
    ["marker in the reply", { event: "delta", data: { text: 'Here. [RENDER:render_contact_table:{"contacts":[]}]' } }],
    ["render event", { event: "render", data: { component: "render_contact_table", props: { contacts: [] } } }],
  ])("a %s does not cover the view drawn in the same turn, and still draws in the next", async (_, drawing) => {
    const turns = [[VIEW, drawing], [drawing]];
    const sent = backend([]);
    const plain = globalThis.fetch;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const reply = await plain(input, init);
      return String(input) === "/api/chat/send" ? sse([...turns[sent.length - 1], { event: "done", data: { text: "Here." } }]) : reply;
    }));
    await send();
    await waitFor(() => expect(visual.showView).toHaveBeenCalled());
    await screen.findByTestId("shown-view");
    expect(visual.setRender).not.toHaveBeenCalled();
    fireEvent.change(screen.getByTestId("chat-input"), { target: { value: "draw it" } });
    await act(async () => { fireEvent.click(screen.getByTestId("send-button")); });
    await waitFor(() => expect(visual.setRender).toHaveBeenCalledTimes(1));
  });

  it("a later reply does not draw over the view that is open", async () => {
    visual.currentView = { toolName: "view" };
    backend([{ event: "done", data: { text: LONG } }]);
    await send();
    await screen.findByText(LONG);
    expect(visual.notifyConversationUpdate).not.toHaveBeenCalled();
  });

  it("in a workspace it opens beside that conversation, and never on the main canvas", async () => {
    backend([{ event: "room", data: { roomId: ROOM } }, VIEW, { event: "done", data: { text: "Here" } }]);
    const show = vi.fn();
    await send(
      <ShowViewContext.Provider value={show}>
        <ChatPanel room={{ id: ROOM }} />
      </ShowViewContext.Provider>,
    );
    await waitFor(() => expect(show).toHaveBeenCalledWith({ viewId: "v1", rev: 3, title: "Open tasks" }));
    show.mockClear();
    fireEvent.click(await screen.findByTestId("shown-view"));
    expect(show).toHaveBeenCalledTimes(1);
    expect(visual.showView).not.toHaveBeenCalled();
  });

  it("opens at once on the canvas of a phone's chat, as beside a wide one", async () => {
    backend([VIEW, { event: "done", data: { text: "Here" } }]);
    const show = vi.fn();
    await send(
      <ShowViewContext.Provider value={show}>
        <ChatPanel mobile variant="page" />
      </ShowViewContext.Provider>,
    );
    await waitFor(() => expect(show).toHaveBeenCalledWith({ viewId: "v1", rev: 3, title: "Open tasks" }));
  });

  it("opens over the chat where no canvas stands beside it", async () => {
    backend([VIEW, { event: "done", data: { text: "Here" } }]);
    await send();
    fireEvent.click(await screen.findByTestId("shown-view"));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });

  it("a workspace message says both what is on screen and what its list has open", async () => {
    reportScreen("t", { viewId: "v1", selection: [{ type: "task", id: "t1" }] });
    const sent = backend([{ event: "done", data: { text: "ok" } }]);
    window.history.replaceState(null, "", `/?v=work&room=${ROOM}`);
    await send(<ChatPanel room={{ id: ROOM, uiContext: { workspace_kind: "review", selected_item_id: "i1", view_id: "list-view" } }} />);
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].ui_context).toEqual({
      place: "work",
      roomId: ROOM,
      viewId: "v1",
      selection: [{ type: "task", id: "t1" }],
      workspace_kind: "review",
      selected_item_id: "i1",
      view_id: "list-view",
    });
  });

  it("finds the view again when the stream was lost", async () => {
    backend([{ event: "delta", data: { text: "Working" } }], (url) => {
      if (url.startsWith("/api/chat/outcome")) return { terminal: true, state: "completed", text: "Done.", reconciliation_pending: false };
      if (url.endsWith("/views/current")) return { view: savedView({ rev: 6, updatedAt: new Date().toISOString() }) };
    });
    await send();
    await waitFor(() => expect(visual.showView).toHaveBeenCalledWith({ viewId: "v1", rev: 6, title: "Open tasks" }));
  });
});
