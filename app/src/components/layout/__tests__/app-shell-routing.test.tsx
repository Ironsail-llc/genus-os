import { bridge, decision, id } from "@/components/views/inbox/__tests__/fixtures";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, act, waitFor } from "@testing-library/react";

// Mutable so a test can stand in for the agent pushing a visual mid-chat.
const mockVisual = vi.hoisted(() => ({
  viewStack: [] as Array<{ toolName: string; props: Record<string, unknown>; title: string }>,
  pendingAgentData: null as Record<string, unknown> | null,
  showView: vi.fn(),
}));
// The shell's live readers (tasks, workspaces) share one event stream; jsdom
// has no EventSource, so it is stood in for here as in app-shell.test.tsx.
vi.mock("@/lib/event-bus/use-event-stream", () => ({
  useEventStream: () => ({ events: [], connected: false, synced: false }),
}));
vi.mock("@/hooks/use-visual-state", () => ({
  useVisualState: () => ({
    notifyConversationUpdate: vi.fn(),
    setRender: vi.fn(),
    currentView: mockVisual.viewStack.at(-1) ?? null,
    viewStack: mockVisual.viewStack,
    pendingAgentData: mockVisual.pendingAgentData,
    showView: mockVisual.showView,
    popView: vi.fn(),
    clearViews: vi.fn(),
    canvasMode: "idle",
    setCanvasMode: vi.fn(),
    dashboardCode: null,
    setDashboardCode: vi.fn(),
    clearDashboard: vi.fn(),
    isUpdating: false,
    submitAction: vi.fn(),
    resolveAction: vi.fn(),
    pushView: vi.fn(),
  }),
}));

vi.mock("@/hooks/use-throttle", () => ({ useThrottle: (v: string) => v }));

vi.mock("@/hooks/use-tasks", () => ({
  useTasks: () => ({
    tasks: [],
    isLoading: false,
    approveTask: vi.fn(),
    rejectTask: vi.fn(),
    answerQuestion: vi.fn(),
  }),
}));

vi.mock("@/hooks/use-agents", () => ({
  useAgents: () => ({
    agents: [],
    summary: { healthy: 3, degraded: 0, failed: 0, sleeping: 2, total: 5 },
    isLoading: false,
  }),
}));

vi.mock("@/hooks/use-dashboard-agent", () => ({
  useDashboardAgent: () => ({ error: null, retry: vi.fn(), dismiss: vi.fn() }),
}));
vi.mock("@/components/canvas/live-canvas", () => ({
  LiveCanvas: () => <div data-testid="live-canvas" />,
}));
vi.mock("@/lib/api/health", () => ({ fetchHealth: vi.fn().mockResolvedValue({ status: "ok", services: [] }) }));
vi.mock("@/lib/api/people", () => ({ fetchPeople: vi.fn().mockResolvedValue([]) }));
vi.mock("@/lib/api/conversations", () => ({ fetchConversations: vi.fn().mockResolvedValue([]) }));
vi.mock("@/lib/api/memory", () => ({ searchMemory: vi.fn().mockResolvedValue([]) }));
vi.mock("cronstrue", () => ({ default: { toString: (expr: string) => expr } }));

const mockSession = vi.hoisted(() => ({
  role: "owner" as string | undefined,
  status: "authenticated" as "authenticated" | "loading" | "unauthenticated",
}));
vi.mock("next-auth/react", () => ({
  useSession: () => ({
    data: mockSession.status === "loading" ? undefined : { role: mockSession.role },
    status: mockSession.status,
    update: vi.fn(),
  }),
  SessionProvider: ({ children }: { children: React.ReactNode }) => children,
  signOut: vi.fn(),
  signIn: vi.fn(),
}));

function desktopViewport() {
  Object.defineProperty(window, "innerWidth", { writable: true, configurable: true, value: 1280 });
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes("min-width: 1024px"),
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
}

// Views load on first visit; the first import of a real view module in a test
// file includes its transform, which can outlast the default one second.
const CHUNK_WAIT = { timeout: 5000 };

async function renderShell() {
  const { AppShell } = await import("../app-shell");
  return render(<AppShell />);
}

describe("AppShell — URL-synced views", () => {
  beforeEach(() => {
    mockSession.role = "owner";
    mockSession.status = "authenticated";
    desktopViewport();
    window.history.replaceState(null, "", "/");
    window.localStorage.clear();
    mockVisual.viewStack = [];
    mockVisual.pendingAgentData = null;
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ messages: [], active: false }),
      text: () => Promise.resolve(JSON.stringify({ messages: [], active: false })),
    }) as unknown as typeof fetch;
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    window.history.replaceState(null, "", "/");
  });

  it("defaults to chat on desktop", async () => {
    await renderShell();
    expect(screen.getByTestId("header-title").textContent).toBe("Chat");
    expect(screen.getByTestId("nav-chat")).toHaveAttribute("aria-current", "page");
  });

  it("writes the place, then the tab, into the query string", async () => {
    await renderShell();
    fireEvent.click(screen.getByTestId("nav-admin"));
    expect(window.location.search).toBe("?v=admin");
    expect(screen.getByTestId("header-title").textContent).toBe("Admin");
    expect(await screen.findByTestId("tab-runs")).toHaveAttribute("aria-current", "page");
    fireEvent.click(await screen.findByTestId("tab-health"));
    expect(window.location.search).toBe("?v=admin&tab=health");
  });

  it("lands on the place and tab an old link names, and corrects the address", async () => {
    window.history.replaceState(null, "", "/?v=fleet");
    await renderShell();
    expect(screen.getByTestId("header-title").textContent).toBe("Admin");
    expect(await screen.findByTestId("tab-fleet")).toHaveAttribute("aria-current", "page");
    await waitFor(() => expect(window.location.search).toBe("?v=admin&tab=fleet"));
  });

  it("falls back to chat for an unknown view", async () => {
    window.history.replaceState(null, "", "/?v=bogus");
    await renderShell();
    expect(screen.getByTestId("header-title").textContent).toBe("Chat");
  });

  it("follows real back navigation, across places and tabs", async () => {
    await renderShell();
    fireEvent.click(screen.getByTestId("nav-admin"));
    fireEvent.click(await screen.findByTestId("tab-health"));
    fireEvent.click(screen.getByTestId("nav-inbox"));
    act(() => window.history.back());
    await waitFor(() => expect(screen.getByTestId("header-title").textContent).toBe("Admin"));
    expect(await screen.findByTestId("tab-health")).toHaveAttribute("aria-current", "page");
    act(() => window.history.back());
    await waitFor(() => expect(screen.getByTestId("tab-runs")).toHaveAttribute("aria-current", "page"));
  });

  it("does not stack history entries for the place already showing", async () => {
    await renderShell();
    fireEvent.click(screen.getByTestId("nav-admin"));
    const push = vi.spyOn(window.history, "pushState");
    fireEvent.click(screen.getByTestId("nav-admin"));
    fireEvent.click(screen.getByTestId("nav-admin"));
    expect(push).not.toHaveBeenCalled();
  });

  it("decides nothing about settings while the session is loading", async () => {
    mockSession.status = "loading";
    window.history.replaceState(null, "", "/?v=settings&s=flags");
    await renderShell();
    // The owner must not be told the screen is not theirs before the role is known.
    expect(screen.queryByTestId("settings-restricted")).toBeNull();
    expect(await screen.findByTestId("settings-loading", {}, CHUNK_WAIT)).toBeInTheDocument();
  });

  it("round-trips a settings sub-page", async () => {
    window.history.replaceState(null, "", "/?v=settings&s=flags");
    await renderShell();
    expect(await screen.findByTestId("tab-settings")).toHaveAttribute("aria-current", "page");
    expect(await screen.findByTestId("settings-nav-flags", {}, CHUNK_WAIT)).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("keeps the canvas to Chat", async () => {
    await renderShell();
    expect(screen.getByTestId("canvas-panel")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("nav-admin"));
    expect(screen.queryByTestId("canvas-panel")).toBeNull();
    expect(screen.queryByTestId("canvas-rail-toggle")).toBeNull();
  });

  it("opens a collapsed canvas on a visual the agent pushes mid-chat, without changing what is remembered", async () => {
    const { rerender } = await renderShell();
    fireEvent.click(screen.getByTestId("canvas-rail-toggle"));
    expect(screen.queryByTestId("canvas-panel")).toBeNull();
    const stored = JSON.stringify({ ...window.localStorage });
    mockVisual.viewStack = [{ toolName: "render_bar_chart", props: {}, title: "bar chart" }];
    const { AppShell } = await import("../app-shell");
    rerender(<AppShell />);
    expect(screen.getByTestId("canvas-panel")).toBeInTheDocument();
    expect(await screen.findByTestId("live-canvas")).toBeInTheDocument();
    expect(JSON.stringify({ ...window.localStorage })).toBe(stored);

    // Closing the last view goes back to Today, not to a generated page.
    mockVisual.viewStack = [];
    rerender(<AppShell />);
    expect(screen.getByTestId("today-panel")).toBeInTheDocument();
  });

  it("draws a dashboard the agent asks for mid-chat", async () => {
    const { rerender } = await renderShell();
    expect(screen.getByTestId("today-panel")).toBeInTheDocument();
    mockVisual.pendingAgentData = { intent: "bar_chart" };
    const { AppShell } = await import("../app-shell");
    rerender(<AppShell />);
    expect(await screen.findByTestId("live-canvas")).toBeInTheDocument();
  });

  it("offers a non-operator no settings, whatever place they open", async () => {
    mockSession.role = "viewer";
    window.history.replaceState(null, "", "/?v=admin");
    await renderShell();
    expect(screen.getByTestId("header-title").textContent).toBe("Status");
    expect(screen.queryByTestId("tab-settings")).toBeNull();
    expect(await screen.findByTestId("tab-health")).toBeInTheDocument();
  });

  it("opens a linked view on the canvas beside Chat, and leaves a saved view's link to Work", async () => {
    window.history.replaceState(null, "", `/?v=chat&view=${id(7)}`);
    const { unmount } = await renderShell();
    await waitFor(() => expect(mockVisual.showView).toHaveBeenCalledWith({ viewId: id(7), rev: 0, title: "View" }));
    unmount();
    mockVisual.showView.mockClear();
    window.history.replaceState(null, "", `/?v=work&tab=views&view=${id(7)}`);
    await renderShell();
    expect(await screen.findByRole("button", { name: "Back to saved views" }, CHUNK_WAIT)).toBeInTheDocument();
    expect(window.location.search).toBe(`?v=work&tab=views&view=${id(7)}`);
    expect(mockVisual.showView).not.toHaveBeenCalled();
  });

  it("opens Records for a member, on people, without the operator's tab", async () => {
    mockSession.role = "member";
    window.history.replaceState(null, "", "/?v=records");
    await renderShell();
    expect(await screen.findByTestId("tab-people", {}, CHUNK_WAIT)).toHaveAttribute("aria-current", "page");
    expect(screen.queryByTestId("tab-knowledge")).toBeNull();
  });

  it("shows the real Inbox at ?v=inbox", async () => {
    vi.stubGlobal("fetch", bridge([decision(1)]).fetchMock);
    window.history.replaceState(null, "", "/?v=inbox");
    await renderShell();
    expect(screen.getByTestId("header-title").textContent).toBe("Inbox");
    expect(await screen.findByTestId("inbox-view", {}, CHUNK_WAIT)).toBeInTheDocument();
  });

  /**
   * The shell keeps every opened view mounted and hides the inactive ones, so
   * it hands each of these the role: the operator-only ones must not put an
   * operator-gated read on the bridge for a member who never navigated there.
   */
  it.each([
    ["memory", "Memory"],
    ["audit", "Audit"],
    ["logs", "Logs"],
  ])("shows the %s view at its old link", async (view, title) => {
    window.history.replaceState(null, "", `/?v=${view}`);
    await renderShell();
    expect(screen.getByTestId(`tab-${view}`).textContent).toBe(title);
    expect(await screen.findByTestId(`${view}-view`, {}, CHUNK_WAIT)).toBeInTheDocument();
  });

  it("tells a member the Observe screens are not theirs, rather than asking the bridge", async () => {
    mockSession.role = "member";
    window.history.replaceState(null, "", "/?v=audit");
    await renderShell();
    expect(await screen.findByTestId("audit-not-yours", {}, CHUNK_WAIT)).toBeInTheDocument();
  });

  describe("command centre", () => {
    const ACCESSIBLE = [
      { id: "acme-parent", display_name: "Acme Holdings", parent_tenant_id: null, is_home: true },
      { id: "acme-child-a", display_name: "Acme Child A", parent_tenant_id: "acme-parent", is_home: false },
    ];

    function routedFetch(accessible: unknown) {
      global.fetch = vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url = typeof input === "string" ? input : String(input);
        const body = url.includes("/api/tenants/accessible")
          ? accessible
          : url.includes("/api/org/overview")
            ? { as_of: "2026-11-18T12:00:00+00:00", has_children: true, switching_enabled: false, tenants: [] }
            : { messages: [], active: false };
        return Promise.resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve(body),
          text: () => Promise.resolve(JSON.stringify(body)),
        });
      }) as unknown as typeof fetch;
    }

    function accessibleCalls() {
      return (global.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.filter(([input]) =>
        String(input).includes("/api/tenants/accessible"),
      );
    }

    it("is a tab for an owner whose account has child tenants, never the one Admin opens on", async () => {
      routedFetch(ACCESSIBLE);
      await renderShell();

      fireEvent.click(screen.getByTestId("nav-admin"));
      const tab = await screen.findByTestId("tab-org");
      expect(await screen.findByTestId("tab-runs")).toHaveAttribute("aria-current", "page");
      fireEvent.click(tab);

      expect(window.location.search).toBe("?v=admin&tab=org");
      expect(await screen.findByTestId("command-centre-view", {}, CHUNK_WAIT)).toBeInTheDocument();
    });

    it("is not in the nav for an owner with no child tenants", async () => {
      routedFetch([ACCESSIBLE[0]]);
      window.history.replaceState(null, "", "/?v=admin");
      await renderShell();

      await waitFor(() => expect(accessibleCalls().length).toBeGreaterThan(0));
      expect(screen.queryByTestId("tab-org")).toBeNull();
    });

    it("asks for the accessible tenants once, for the nav and the tenant picker together", async () => {
      routedFetch(ACCESSIBLE);
      window.history.replaceState(null, "", "/?v=admin");
      await renderShell();

      await screen.findByTestId("tab-org");
      await new Promise((r) => setTimeout(r, 50));
      expect(accessibleCalls()).toHaveLength(1);
    });
  });

  it("badges the sidebar Inbox and lists the same decisions on Today, from one read", async () => {
    const open = {
      decisions: [decision(1, { title: "Send the vendor note" })],
      total: 1,
      groups: [],
      counts: { open: 1, mine: 0, unassigned: 1, expired: 0, practice: 0 },
      scope: "tenant",
    };
    global.fetch = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : String(input);
      const body = url.includes("/api/decisions") ? open : { messages: [], active: false };
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve(body),
        text: () => Promise.resolve(JSON.stringify(body)),
      });
    }) as unknown as typeof fetch;

    await renderShell();

    await waitFor(() => expect(screen.getByTestId("badge-inbox").textContent).toBe("1"));

    expect(await screen.findByText("Send the vendor note")).toBeInTheDocument();
    const reads = (global.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.filter(
      ([input]) => String(input).includes("/api/decisions")
    );
    expect(reads).toHaveLength(1);
  });
});
