import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";

// Mock hooks
const mockUseTasks = vi.fn();
const mockUseAgents = vi.fn();

vi.mock("@/hooks/use-tasks", () => ({
  useTasks: (...args: unknown[]) => mockUseTasks(...args),
}));

vi.mock("@/hooks/use-agents", () => ({
  useAgents: () => mockUseAgents(),
}));

// Mock next/image
vi.mock("next/image", () => ({
  default: (props: Record<string, unknown>) => <img alt="" {...props} />,
}));

// Mock shadcn tooltip
vi.mock("@/components/ui/tooltip", () => ({
  Tooltip: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  TooltipTrigger: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  TooltipContent: ({ children }: { children: React.ReactNode }) => <span>{children}</span>,
}));

// Mock child components to keep tests focused on AppShell logic
vi.mock("@/components/canvas/live-canvas", () => ({
  LiveCanvas: () => <div data-testid="live-canvas">LiveCanvas</div>,
}));

// The real panel draws its own collapse button when told it is docked; the
// stand-in does the same so these tests exercise the shell's wiring.
vi.mock("@/components/chat-panel", () => ({
  ChatPanel: ({
    variant,
    landing,
    mayListAgents,
    docked,
    onCollapse,
  }: {
    variant?: string;
    landing?: React.ReactNode;
    mayListAgents?: boolean | null;
    docked?: boolean;
    onCollapse?: () => void;
  }) => (
    <div
      data-testid="chat-panel"
      data-variant={variant ?? ""}
      data-may-list={String(mayListAgents)}
    >
      ChatPanel
      {variant === "page" && landing}
      {docked && (
        <button data-testid="chat-dock-close" aria-label="Collapse chat panel" onClick={onCollapse} />
      )}
    </div>
  ),
}));

// The session the shell reads the owner's name from; no session by default.
const mockUseSession = vi.fn();
vi.mock("next-auth/react", () => ({
  useSession: () => mockUseSession(),
  SessionProvider: ({ children }: { children: React.ReactNode }) => children,
}));

vi.mock("@/components/business/task-board", () => ({
  TaskBoard: ({ tasks }: { tasks: unknown[] }) => (
    <div data-testid="task-board">{tasks.length} tasks</div>
  ),
}));

vi.mock("@/components/business/agent-status", () => ({
  AgentStatus: ({ agents }: { agents: unknown[] }) => (
    <div data-testid="agent-status">{agents.length} agents</div>
  ),
}));

vi.mock("@/components/business/metric-grid", () => ({
  MetricGrid: () => <div data-testid="metric-grid">Metrics</div>,
}));

vi.mock("@/hooks/use-visual-state", () => ({
  useVisualState: () => ({
    currentView: null,
    viewStack: [],
    popView: vi.fn(),
    clearViews: vi.fn(),
    canvasMode: "idle",
    setCanvasMode: vi.fn(),
    dashboardCode: null,
    dashboardCodeType: null,
    setDashboardCode: vi.fn(),
    clearDashboard: vi.fn(),
    isUpdating: false,
    submitAction: vi.fn(),
    resolveAction: vi.fn(),
  }),
  VisualStateProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

vi.mock("@/hooks/use-dashboard-agent", () => ({
  useDashboardAgent: vi.fn(),
}));

vi.mock("@/lib/event-bus/use-event-stream", () => ({
  useEventStream: () => ({ events: [] }),
}));

const mockScreenSize = vi.fn(() => "desktop");
vi.mock("@/hooks/use-mobile", () => ({
  useScreenSize: () => mockScreenSize(),
  useIsMobile: () => mockScreenSize() === "mobile",
}));

import { AppShell } from "@/components/layout/app-shell";

// Views load on first visit; the first import of a real view module in a test
// file includes its transform, which can outlast the default one second.
const CHUNK_WAIT = { timeout: 5000 };

describe("AppShell", () => {
  beforeEach(() => {
    // The active view lives in the query string now — reset it between tests.
    window.history.replaceState(null, "", "/");
    mockUseSession.mockReturnValue({ data: null, status: "unauthenticated", update: vi.fn() });
    // The dock's open state is remembered per browser — start every test fresh.
    window.localStorage.clear();
    mockScreenSize.mockReturnValue("desktop");
    mockUseTasks.mockReturnValue({
      tasks: [
        { id: "1", title: "Test Task", status: "REVIEW" },
        { id: "2", title: "Task 2", status: "TODO" },
      ],
      isLoading: false,
      refetch: vi.fn(),
      updateTaskStatus: vi.fn(),
      approveTask: vi.fn(),
      rejectTask: vi.fn(),
    });
    mockUseAgents.mockReturnValue({
      agents: [
        { name: "classifier", status: "healthy", schedule: "0 * * * *" },
        { name: "vision", status: "failed", schedule: "*/10 * * * *" },
      ],
      summary: { healthy: 1, degraded: 0, failed: 1, sleeping: 0, total: 2 },
      isLoading: false,
      refetch: vi.fn(),
    });
  });

  it("renders the sidebar", () => {
    render(<AppShell />);
    expect(screen.getByTestId("sidebar")).toBeInTheDocument();
  });

  it("renders the header bar", () => {
    render(<AppShell />);
    expect(screen.getByTestId("header-bar")).toBeInTheDocument();
    // brand lockup lives in the sidebar since the B3 chrome rework
    expect(screen.getByTestId("sidebar-bolt")).toHaveTextContent(/Genus\s*OS/);
  });

  it("header shows current view title", () => {
    render(<AppShell />);
    expect(screen.getByTestId("header-title")).toHaveTextContent("Agent chat");
  });

  it("header names the place, whichever of its tabs is open", async () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-work"));
    expect(screen.getByTestId("header-title")).toHaveTextContent("Work");
    fireEvent.click(await screen.findByTestId("tab-tasks"));
    expect(screen.getByTestId("header-title")).toHaveTextContent("Work");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Work");
  });

  it("header shows system status dot", () => {
    render(<AppShell />);
    const dot = screen.getByTestId("system-status-dot");
    expect(dot).toBeInTheDocument();
    // 1 failed agent -> warning-token dot
    expect(dot.className).toContain("bg-warning");
    expect(screen.getByTestId("system-status")).toHaveTextContent("1 agent needs a look");
  });

  it("says one number of tasks to review on Work and in Today, without those the Inbox counts", () => {
    mockUseSession.mockReturnValue({ data: { role: "owner" }, status: "authenticated", update: vi.fn() });
    mockUseTasks.mockReturnValue({
      tasks: [
        { id: "1", title: "One", status: "REVIEW" },
        { id: "2", title: "Two", status: "REVIEW", requiresHuman: true },
      ],
      isLoading: false,
    });
    render(<AppShell />);
    expect(screen.getByTestId("badge-work")).toHaveTextContent("1");
    expect(screen.getByText("1 task to review")).toBeInTheDocument();
  });

  it.each([["owner", "true"], ["member", "false"], ["viewer", "false"]])("lets the chat ask for the agent listing only for an operator (%s)", (role, may) => {
    mockUseSession.mockReturnValue({ data: { role }, status: "authenticated", update: vi.fn() });
    render(<AppShell />);
    expect(screen.getByTestId("chat-panel")).toHaveAttribute("data-may-list", may);
  });

  it("opens an empty chat on the same Today on a phone", () => {
    mockScreenSize.mockReturnValue("mobile");
    render(<AppShell />);
    const chat = screen.getByTestId("chat-panel");
    for (const part of ["today-needs-you", "today-workspaces", "today-agents"]) {
      expect(chat).toContainElement(screen.getByTestId(part));
    }
  });

  it("renders chat panel", () => {
    render(<AppShell />);
    expect(screen.getByTestId("chat-panel")).toBeInTheDocument();
  });

  it("opens on chat with Today beside it, and mounts no other place", () => {
    render(<AppShell />);
    expect(screen.getByTestId("header-title")).toHaveTextContent("Agent chat");
    expect(screen.getByTestId("canvas-panel")).toBeVisible();
    expect(screen.getByTestId("today-panel")).toBeVisible();
    // The generated canvas costs a model call, so nothing mounts it on load.
    expect(screen.queryByTestId("live-canvas")).toBeNull();
    expect(screen.queryByTestId("place-work")).toBeNull();
  });

  it("puts the canvas after the chat, in a container a view can measure, with no third column", () => {
    render(<AppShell />);
    const chat = screen.getByTestId("chat-container");
    const canvas = screen.getByTestId("canvas-panel");
    expect(chat.compareDocumentPosition(canvas) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(canvas.className).toContain("@container/canvas");
    expect(canvas.className).toContain("min-w-0");
    expect(chat.className).toContain("w-[400px]");
    const row = canvas.parentElement!;
    const shown = [...row.children].filter((el) => !el.className.includes("hidden"));
    expect(shown).toEqual([chat, canvas]);
  });

  it("collapses the canvas and remembers it for this person only", () => {
    const as = (id: string) =>
      mockUseSession.mockReturnValue({ data: { user: { id } }, status: "authenticated", update: vi.fn() });
    as("u-alice");
    const first = render(<AppShell />);
    fireEvent.click(screen.getByTestId("canvas-rail-toggle"));
    expect(screen.queryByTestId("canvas-panel")).toBeNull();
    expect(screen.getByTestId("canvas-rail-toggle")).toHaveAttribute("aria-pressed", "false");
    first.unmount();

    const second = render(<AppShell />);
    expect(screen.queryByTestId("canvas-panel")).toBeNull();
    second.unmount();

    as("u-bob");
    render(<AppShell />);
    expect(screen.getByTestId("canvas-panel")).toBeInTheDocument();
  });

  it("draws the generated canvas only when asked, and goes back to Today", async () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("canvas-draw-ai"));
    expect(await screen.findByTestId("live-canvas")).toBeInTheDocument();
    expect(screen.queryByTestId("today-panel")).toBeNull();
    fireEvent.click(screen.getByTestId("canvas-today"));
    expect(screen.getByTestId("today-panel")).toBeInTheDocument();
    expect(screen.queryByTestId("live-canvas")).toBeNull();
  });

  it("centres the chat home stage at a readable width once the canvas is collapsed", () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("canvas-rail-toggle"));
    const stage = screen.getByTestId("chat-container");
    const wrapper = stage.querySelector(".max-w-5xl");
    expect(wrapper).not.toBeNull();
    expect(wrapper!.className).toContain("mx-auto");
    expect(wrapper!.className).toContain("w-full");
    expect(wrapper!.contains(screen.getByTestId("chat-panel"))).toBe(true);
  });

  it("does not cap the docked chat beside another view", () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-inbox"));
    expect(screen.getByTestId("chat-container").querySelector(".max-w-5xl")).toBeNull();
  });

  it("tells the chat panel it is the page on the chat home and the dock elsewhere", () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("canvas-rail-toggle"));
    expect(screen.getByTestId("chat-panel")).toHaveAttribute("data-variant", "page");
    fireEvent.click(screen.getByTestId("nav-inbox"));
    expect(screen.getByTestId("chat-panel")).toHaveAttribute("data-variant", "dock");
  });

  it("greets the owner by the first name in the session", () => {
    mockUseSession.mockReturnValue({
      data: { user: { name: "Alice Example" } },
      status: "authenticated",
      update: vi.fn(),
    });
    render(<AppShell />);
    expect(screen.getByTestId("today-greeting")).toHaveTextContent(/, Alice$/);
  });

  it("greets without a name when the session has none", () => {
    mockUseSession.mockReturnValue({
      data: { user: { email: "agent@example.com" } },
      status: "authenticated",
      update: vi.fn(),
    });
    render(<AppShell />);
    expect(screen.getByTestId("today-greeting")).toHaveTextContent(/^Good (morning|afternoon|evening)$/);
  });

  it.each(["mobile", "tablet"])("on a %s, a view asked for from Today takes the full width", (size) => {
    mockScreenSize.mockReturnValue(size);
    render(<AppShell />);
    expect(screen.queryByTestId("canvas-panel")).toBeNull();
    fireEvent.click(screen.getByTestId("canvas-draw-ai"));
    expect(screen.getByTestId("canvas-panel")).toBeVisible();
    expect(screen.getByTestId("chat-panel")).not.toBeVisible();
    expect(window.location.search).toBe("");
  });

  it("switches between the tabs of a place, keeping each mounted", async () => {
    window.history.replaceState(null, "", "/?v=work&tab=tasks");
    render(<AppShell />);
    expect(await screen.findByTestId("work-tasks", {}, CHUNK_WAIT)).toBeVisible();
    fireEvent.click(await screen.findByTestId("tab-workspaces"));
    expect(screen.getByTestId("work-tasks")).not.toBeVisible();
  });

  it("switches to agents view", async () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-agents"));
    expect((await screen.findByTestId("agents-view", {}, CHUNK_WAIT)).style.display).toBe("flex");
  });

  it("toggles the docked chat panel beside another view", () => {
    render(<AppShell />);
    // The docked width only applies off the chat view, which owns the column.
    fireEvent.click(screen.getByTestId("nav-inbox"));
    const chatContainer = screen.getByTestId("chat-container");
    // Initially open (400px)
    expect(chatContainer.style.width).toBe("400px");
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    expect(chatContainer.style.width).toBe("0px");
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    expect(chatContainer.style.width).toBe("400px");
  });

  it("collapses the docked chat from the panel's own header", () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-inbox"));
    const chatContainer = screen.getByTestId("chat-container");
    expect(chatContainer.style.width).toBe("400px");
    fireEvent.click(screen.getByTestId("chat-dock-close"));
    expect(chatContainer.style.width).toBe("0px");
    // The sidebar toggle reports the same state.
    expect(screen.getByTestId("chat-panel-toggle")).toHaveAttribute("aria-pressed", "false");
  });

  it("reopens a collapsed dock from the tab at the right edge", () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-inbox"));
    expect(screen.queryByTestId("chat-dock-open")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("chat-dock-close"));
    const tab = screen.getByTestId("chat-dock-open");
    expect(tab).toHaveAttribute("aria-label", "Open chat panel");
    fireEvent.click(tab);
    expect(screen.getByTestId("chat-container").style.width).toBe("400px");
    expect(screen.getByTestId("chat-panel-toggle")).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByTestId("chat-dock-open")).not.toBeInTheDocument();
  });

  it("remembers a collapse and a reopen across loads", () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-inbox"));
    fireEvent.click(screen.getByTestId("chat-dock-close"));
    expect(window.localStorage.getItem("genus.chatDockOpen")).toBe("false");
    fireEvent.click(screen.getByTestId("chat-dock-open"));
    expect(window.localStorage.getItem("genus.chatDockOpen")).toBe("true");
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    expect(window.localStorage.getItem("genus.chatDockOpen")).toBe("false");
  });

  it("starts collapsed when the browser remembered a collapse", () => {
    window.localStorage.setItem("genus.chatDockOpen", "false");
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-inbox"));
    expect(screen.getByTestId("chat-container").style.width).toBe("0px");
    expect(screen.getByTestId("chat-panel-toggle")).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByTestId("chat-dock-open")).toBeInTheDocument();
  });

  it("follows a collapse made in another tab when it is written", () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-inbox"));
    const chatContainer = screen.getByTestId("chat-container");
    expect(chatContainer.style.width).toBe("400px");
    // Another tab writes the key; this tab hears it through the storage event.
    window.localStorage.setItem("genus.chatDockOpen", "false");
    act(() => {
      window.dispatchEvent(
        new StorageEvent("storage", { key: "genus.chatDockOpen", newValue: "false" }),
      );
    });
    expect(chatContainer.style.width).toBe("0px");
    expect(screen.getByTestId("chat-panel-toggle")).toHaveAttribute("aria-pressed", "false");
  });

  it("follows another tab's write even after a dock control was used here", () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-inbox"));
    const chatContainer = screen.getByTestId("chat-container");
    fireEvent.click(screen.getByTestId("chat-dock-close"));
    expect(chatContainer.style.width).toBe("0px");
    // Another tab reopens the dock after this tab collapsed it.
    window.localStorage.setItem("genus.chatDockOpen", "true");
    act(() => {
      window.dispatchEvent(
        new StorageEvent("storage", { key: "genus.chatDockOpen", newValue: "true" }),
      );
    });
    expect(chatContainer.style.width).toBe("400px");
  });

  it("moves focus to the reopen tab when the dock collapses from its header", () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-inbox"));
    const close = screen.getByTestId("chat-dock-close");
    close.focus();
    fireEvent.click(close);
    expect(document.activeElement).toBe(screen.getByTestId("chat-dock-open"));
  });

  it("takes a collapsed dock's controls out of reach, and gives focus back on reopen", () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-inbox"));
    const dock = screen.getByTestId("chat-panel").parentElement!;
    expect(dock).not.toHaveAttribute("inert");
    fireEvent.click(screen.getByTestId("chat-dock-close"));
    expect(dock).toHaveAttribute("inert");
    fireEvent.click(screen.getByTestId("chat-dock-open"));
    expect(dock).not.toHaveAttribute("inert");
    expect(screen.getByTestId("chat-container").contains(document.activeElement)).toBe(true);
  });

  it("ignores another tab's write to a different key", () => {
    render(<AppShell />);
    fireEvent.click(screen.getByTestId("nav-inbox"));
    const chatContainer = screen.getByTestId("chat-container");
    window.localStorage.setItem("genus.chatDockOpen", "false");
    act(() => {
      window.dispatchEvent(
        new StorageEvent("storage", { key: "some.other.key", newValue: "x" }),
      );
    });
    expect(chatContainer.style.width).toBe("400px");
  });

  it("offers no collapse or reopen control on the chat home", () => {
    window.localStorage.setItem("genus.chatDockOpen", "false");
    render(<AppShell />);
    expect(screen.getByTestId("header-title")).toHaveTextContent("Agent chat");
    expect(screen.getByTestId("chat-panel")).toBeInTheDocument();
    expect(screen.queryByTestId("chat-panel-toggle")).not.toBeInTheDocument();
    expect(screen.queryByTestId("chat-dock-close")).not.toBeInTheDocument();
    expect(screen.queryByTestId("chat-dock-open")).not.toBeInTheDocument();
  });

  it("badges Work, and its Tasks tab, with the tasks in review", () => {
    mockUseSession.mockReturnValue({ data: { role: "owner" }, status: "authenticated", update: vi.fn() });
    render(<AppShell />);
    expect(screen.getByTestId("badge-work").textContent).toBe("1"); // 1 REVIEW task
    fireEvent.click(screen.getByTestId("nav-work"));
    expect(screen.getByTestId("badge-tab-tasks").textContent).toBe("1");
  });

  it("shows unhealthy badge count from agents", () => {
    render(<AppShell />);
    const badge = screen.getByTestId("badge-agents");
    expect(badge.textContent).toBe("1"); // 1 failed agent
  });

  it("calls useTasks with live=true", () => {
    render(<AppShell />);
    expect(mockUseTasks).toHaveBeenCalledWith({ live: true });
  });

  it("keeps an opened place mounted, showing only the active one", async () => {
    window.history.replaceState(null, "", "/?v=work&tab=tasks");
    render(<AppShell />);
    await screen.findByTestId("work-tasks", {}, CHUNK_WAIT);
    fireEvent.click(screen.getByTestId("nav-agents"));
    expect((await screen.findByTestId("agents-view", {}, CHUNK_WAIT)).style.display).toBe("flex");
    expect(screen.getByTestId("work-tasks")).not.toBeVisible();
  });
});
