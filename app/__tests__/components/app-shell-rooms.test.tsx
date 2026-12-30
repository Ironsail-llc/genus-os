/**
 * Workspaces in the shell: the list in Work, `?v=work&room={id}` (and the old
 * `?v=chat&room={id}`) opening one, opening it marking it read, and the main
 * conversation staying mounted throughout so nothing typed there is lost.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AGENT_ID, EDITIONS, REPORT_ID, SUMMARIES, reply, room } from "@/lib/rooms/__tests__/fixtures";

vi.mock("@/hooks/use-tasks", () => ({
  useTasks: () => ({ tasks: [], isLoading: false, approveTask: vi.fn(), rejectTask: vi.fn(), answerQuestion: vi.fn() }),
}));
vi.mock("@/hooks/use-agents", () => ({
  useAgents: () => ({
    agents: [],
    summary: { healthy: 0, degraded: 0, failed: 0, sleeping: 0, total: 0 },
    isLoading: false,
  }),
}));
vi.mock("@/hooks/use-inbox", () => ({
  useInbox: () => ({ items: [], count: 0, isLoading: false, error: null, refresh: vi.fn(), answer: vi.fn() }),
}));
vi.mock("@/hooks/use-accessible-tenants", () => ({ useHasChildTenants: () => false }));
vi.mock("@/components/layout/tenant-switcher", () => ({
  TenantSwitcher: () => null,
  ActingTenantBanner: () => null,
}));
vi.mock("@/components/mfa-setup-banner", () => ({ MfaSetupBanner: () => null }));
vi.mock("@/components/canvas/live-canvas", () => ({ LiveCanvas: () => <div data-testid="live-canvas" /> }));
vi.mock("@/components/chat-panel", () => ({
  ChatPanel: ({ room, variant }: { room?: { id: string }; variant?: string }) => (
    <div data-testid={room ? "room-chat-panel" : "chat-panel"} data-room={room?.id ?? ""} data-variant={variant ?? ""} />
  ),
}));
vi.mock("@/hooks/use-visual-state", () => ({
  useVisualState: () => ({ viewStack: [], pendingAgentData: null, pushView: vi.fn() }),
  VisualStateProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock("@/lib/event-bus/use-event-stream", () => ({
  useEventStream: () => ({ events: [], connected: true, synced: true }),
}));
vi.mock("@/components/business/bar-chart", () => ({
  BarChart: ({ title }: { title: string }) => <div data-testid="bar-chart">{title}</div>,
}));
const mockScreenSize = vi.fn(() => "desktop");
vi.mock("@/hooks/use-mobile", () => ({
  useScreenSize: () => mockScreenSize(),
  useIsMobile: () => mockScreenSize() === "mobile",
}));

import { AppShell } from "@/components/layout/app-shell";

const WAIT = { timeout: 5000 };
vi.setConfig({ testTimeout: 15000 });
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  mockScreenSize.mockReturnValue("desktop");
  window.localStorage.clear();
  fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === "/api/bridge/api/rooms") return reply({ rooms: SUMMARIES });
    if (url === `/api/bridge/api/rooms/${REPORT_ID}`) return reply(room());
    if (url === `/api/bridge/api/rooms/${AGENT_ID}`) return reply(room({ id: AGENT_ID, kind: "agent", title: "Research desk" }));
    if (url.endsWith("/editions")) return reply({ editions: url.includes(REPORT_ID) ? EDITIONS : [] });
    if (url.endsWith("/read") && init?.method === "POST") return reply({ ok: true });
    return reply({});
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("workspaces in the shell", () => {
  it("lists the workspaces in Work, and not beside the chat", async () => {
    window.history.replaceState(null, "", "/?v=chat");
    render(<AppShell />);
    expect(screen.queryByRole("navigation", { name: "Workspaces" })).toBeNull();
    fireEvent.click(screen.getByTestId("nav-work"));
    const nav = await screen.findByRole("navigation", { name: "Workspaces" }, WAIT);
    expect(await within(nav).findByText("Weekly sales")).toBeInTheDocument();
    expect(within(nav).getByTestId("room-rail-main")).not.toHaveAttribute("aria-current");
    expect(screen.getByTestId("chat-panel")).toHaveAttribute("data-variant", "dock");
  });

  it.each(["work", "chat"])("opens a workspace from a ?v=%s link and marks it read", async (view) => {
    window.history.replaceState(null, "", `/?v=${view}&room=${REPORT_ID}`);
    render(<AppShell />);
    const roomView = await screen.findByTestId("room-view", {}, WAIT);
    expect(await within(roomView).findByRole("heading", { level: 1 })).toHaveTextContent("Weekly sales");
    expect(within(roomView).getByTestId("room-chat-panel")).toHaveAttribute("data-room", REPORT_ID);
    await waitFor(() => expect(window.location.search).toBe(`?v=work&room=${REPORT_ID}`));
    // One conversation at a time: the main one stays mounted, out of sight.
    expect(screen.getByTestId("chat-panel")).not.toBeVisible();
    expect(screen.queryByTestId("chat-panel-toggle")).toBeNull();
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(`/api/bridge/api/rooms/${REPORT_ID}/read`, expect.objectContaining({ method: "POST" })),
    );
    await screen.findByTestId(`room-rail-item-${REPORT_ID}`);
    expect(screen.queryByTestId(`room-unread-${REPORT_ID}`)).toBeNull();
    expect(screen.getByTestId("header-title")).toHaveTextContent("Work");
  });

  it("moves between workspaces, back to the list, and to the main conversation", async () => {
    window.history.replaceState(null, "", "/?v=work");
    render(<AppShell />);
    fireEvent.click(await screen.findByTestId(`room-rail-item-${AGENT_ID}`, {}, WAIT));
    expect(window.location.search).toBe(`?v=work&room=${AGENT_ID}`);
    expect(await screen.findByTestId("room-view", {}, WAIT)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("tab-workspaces"));
    expect(screen.queryByTestId("room-view")).toBeNull();
    fireEvent.click(screen.getByTestId("room-rail-main"));
    expect(window.location.search).toBe("?v=chat");
    expect(screen.getByTestId("chat-panel")).toBeVisible();
  });

  it("follows the back button out of a workspace", async () => {
    window.history.replaceState(null, "", "/?v=work");
    render(<AppShell />);
    fireEvent.click(await screen.findByTestId(`room-rail-item-${AGENT_ID}`, {}, WAIT));
    await screen.findByTestId("room-view", {}, WAIT);
    await act(async () => {
      window.history.replaceState(null, "", "/?v=work");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(screen.queryByTestId("room-view")).toBeNull();
  });

  it("opens Work on Tasks, with no Workspaces tab, while nothing serves the list", async () => {
    fetchMock.mockImplementation(async () => reply({ error: "Not found" }, 404));
    window.history.replaceState(null, "", "/?v=work");
    render(<AppShell />);
    await waitFor(() => expect(screen.queryByTestId("tab-workspaces")).toBeNull());
    // One tab is no choice, so there is no strip: the page itself says Tasks.
    expect(await screen.findByTestId("tasks-view", {}, WAIT)).toBeVisible();
    expect(screen.queryByText(/Workspaces unavailable/)).toBeNull();
  });

  it("on a phone, lists the workspaces and folds the list to a button inside one", async () => {
    mockScreenSize.mockReturnValue("mobile");
    window.history.replaceState(null, "", "/?v=work");
    render(<AppShell />);
    fireEvent.click(await screen.findByTestId(`room-rail-item-${REPORT_ID}`, {}, WAIT));
    expect(await screen.findByTestId("room-view", {}, WAIT)).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Workspaces" })).toBeNull();
    expect(screen.getByTestId("room-rail-toggle")).toBeInTheDocument();
  });
});
