"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { flushSync } from "react-dom";
import dynamic, { type DynamicOptionsLoadingProps } from "next/dynamic";
import { useSession } from "next-auth/react";
import { Sidebar } from "./sidebar";
import { MobileTabBar } from "./mobile-tab-bar";
import {
  isAuditReaderRole,
  isComingSoonView,
  viewGroupLabel,
  viewTitles,
  type ViewId,
} from "./nav-config";
import { ChatPanel } from "@/components/chat-panel";
import { SurfaceBoundary, withSurfaceBoundary } from "@/components/surface-boundary";
import { MfaSetupBanner } from "@/components/mfa-setup-banner";
import { ErrorBoundary } from "@/components/error-boundary";
import { isChunkLoadError } from "@/lib/chunk-load-error";
import { reloadPage } from "@/lib/reload-page";
import { ActingTenantBanner, TenantSwitcher } from "@/components/layout/tenant-switcher";
import { useHasChildTenants } from "@/hooks/use-accessible-tenants";
import { isRootAtHome } from "@/lib/tenant-session";
import { ThemeToggle } from "@/components/business/theme-toggle";
import { CommandPalette } from "@/components/business/command-palette";
import { useTasks } from "@/hooks/use-tasks";
import { useAgents } from "@/hooks/use-agents";
import { useInbox } from "@/hooks/use-inbox";
import { useScreenSize } from "@/hooks/use-mobile";
import { useViewRoute } from "@/hooks/use-view-route";
import { useVisualState } from "@/hooks/use-visual-state";
import { QueryProvider } from "@/lib/query/query-client";
import { PanelRight, PanelRightOpen, Zap } from "lucide-react";
import { readChatDockOpen, subscribeChatDockOpen, writeChatDockOpen } from "@/lib/chat/dock-state";
import { RoomRail } from "@/components/rooms/room-rail";
import { ROOM_SLOTS_WITH_CONTROLS as DEFAULT_ROOM_SLOTS } from "@/components/rooms/room-controls-lazy";
import { HUB_ROOM_SLOTS } from "@/components/rooms/room-sections";
import { RoomRailHeader } from "@/components/rooms/new-in-workspaces";
import { useRooms } from "@/hooks/use-rooms";

// The conversation canvas (agent-pushed components + chat-driven dashboards)
// loads only when the rail first opens, keeping it out of the chat bundle.
const LiveCanvas = dynamic(
  () => import("@/components/canvas/live-canvas").then((m) => m.LiveCanvas),
  { ssr: false },
);

/**
 * What stands in a view's place while its chunk downloads on first visit.
 * A failed download is rethrown so the view's boundary shows it: the app
 * router's loader throws by itself, the pages-router one hands it here.
 */
function ViewLoading({ error }: DynamicOptionsLoadingProps) {
  if (error) throw error;
  return (
    <div
      className="flex h-full flex-col gap-3 p-4"
      data-testid="view-loading"
      aria-busy="true"
      aria-label="Loading"
    >
      <div className="h-6 w-48 animate-pulse rounded-md bg-muted" />
      <div className="h-24 w-full max-w-3xl animate-pulse rounded-lg bg-muted/60" />
      <div className="h-24 w-full max-w-3xl animate-pulse rounded-lg bg-muted/60" />
    </div>
  );
}

/**
 * What a view that failed leaves in its place. A chunk that did not download
 * usually means the Helm was updated since this tab opened (the new build no
 * longer serves the old chunk hashes), so the way out is a reload.
 */
function ViewFailed({ chunk }: { chunk: boolean }) {
  return (
    <div
      className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center"
      data-testid="view-load-failed"
    >
      <p className="text-sm font-medium text-foreground">
        {chunk ? "This screen could not be loaded" : "This screen failed to render"}
      </p>
      <p className="max-w-sm text-xs text-muted-foreground">
        {chunk
          ? "The Helm was probably updated since this tab was opened. Reload to get the new version; nothing has been changed."
          : "Something in it threw while drawing. Reload the Helm, or pick another screen; nothing has been changed."}
      </p>
      <button
        type="button"
        onClick={reloadPage}
        data-testid="view-load-failed-reload"
        className="mt-1 rounded-md border border-border px-2.5 py-1 text-xs text-foreground hover:bg-accent"
      >
        Reload
      </button>
    </div>
  );
}

/**
 * A wall around one lazily loaded view: its chunk failing to download (or the
 * view throwing) costs that screen, not the sidebar, the chat and every other
 * view. The panel shows only while the view is the active one.
 */
function ViewBoundary({ visible, children }: { visible: boolean; children: ReactNode }) {
  return (
    <ErrorBoundary
      fallback={(error) => (visible ? <ViewFailed chunk={isChunkLoadError(error)} /> : null)}
    >
      {children}
    </ErrorBoundary>
  );
}

// Each view is its own chunk, fetched the first time the operator opens it:
// the first load of the Helm carries the shell and the chat, not sixteen
// screens. The shell is client-only, so none of them renders on the server.
const DashboardView = withSurfaceBoundary(
  "Dashboard",
  dynamic(
    () => import("@/components/views/dashboard-view").then((m) => m.DashboardView),
    { ssr: false, loading: ViewLoading },
  ),
);
const SalesView = withSurfaceBoundary(
  "Sales",
  dynamic(
    () => import("@/components/views/sales-view").then((m) => m.SalesView),
    { ssr: false, loading: ViewLoading },
  ),
);
const InboxView = withSurfaceBoundary(
  "Inbox",
  dynamic(
    () => import("@/components/views/inbox-view").then((m) => m.InboxView),
    { ssr: false, loading: ViewLoading },
  ),
);
const GoalsView = withSurfaceBoundary(
  "Goals",
  dynamic(
    () => import("@/components/views/goals-view").then((m) => m.GoalsView),
    { ssr: false, loading: ViewLoading },
  ),
);
const TasksView = withSurfaceBoundary(
  "Tasks",
  dynamic(
    () => import("@/components/views/tasks-view").then((m) => m.TasksView),
    { ssr: false, loading: ViewLoading },
  ),
);
const AgentsView = withSurfaceBoundary(
  "Agents",
  dynamic(
    () => import("@/components/views/agents-view").then((m) => m.AgentsView),
    { ssr: false, loading: ViewLoading },
  ),
);
const MarketplaceView = withSurfaceBoundary(
  "Marketplace",
  dynamic(
    () => import("@/components/views/marketplace-view").then((m) => m.MarketplaceView),
    { ssr: false, loading: ViewLoading },
  ),
);
const FleetView = withSurfaceBoundary(
  "Fleet",
  dynamic(
    () => import("@/components/views/fleet-view").then((m) => m.FleetView),
    { ssr: false, loading: ViewLoading },
  ),
);
const RunsView = withSurfaceBoundary(
  "Runs",
  dynamic(
    () => import("@/components/views/runs-view").then((m) => m.RunsView),
    { ssr: false, loading: ViewLoading },
  ),
);
const AutomationsView = withSurfaceBoundary(
  "Automations",
  dynamic(
    () => import("@/components/views/automations-view").then((m) => m.AutomationsView),
    { ssr: false, loading: ViewLoading },
  ),
);
const MemoryView = withSurfaceBoundary(
  "Memory",
  dynamic(
    () => import("@/components/views/memory-view").then((m) => m.MemoryView),
    { ssr: false, loading: ViewLoading },
  ),
);
const KnowledgeView = withSurfaceBoundary(
  "Knowledge",
  dynamic(
    () => import("@/components/views/knowledge-view").then((m) => m.KnowledgeView),
    { ssr: false, loading: ViewLoading },
  ),
);
const AuditView = withSurfaceBoundary(
  "Audit",
  dynamic(
    () => import("@/components/views/audit-view").then((m) => m.AuditView),
    { ssr: false, loading: ViewLoading },
  ),
);
const LogsView = withSurfaceBoundary(
  "Logs",
  dynamic(
    () => import("@/components/views/logs-view").then((m) => m.LogsView),
    { ssr: false, loading: ViewLoading },
  ),
);
const CommandCentreView = withSurfaceBoundary(
  "Command centre",
  dynamic(
    () => import("@/components/views/command-centre-view").then((m) => m.CommandCentreView),
    { ssr: false, loading: ViewLoading },
  ),
);
const HealthView = withSurfaceBoundary(
  "Health",
  dynamic(
    () => import("@/components/views/health-view").then((m) => m.HealthView),
    { ssr: false, loading: ViewLoading },
  ),
);
const SettingsView = withSurfaceBoundary(
  "Settings",
  dynamic(
    () => import("@/components/views/settings-view").then((m) => m.SettingsView),
    { ssr: false, loading: ViewLoading },
  ),
);
// A workspace (room) opens in the chat view's place; its chunk (the edition
// renderer, the room header) is fetched the first time one is opened.
const RoomView = dynamic(
  () => import("@/components/rooms/room-view").then((m) => m.RoomView),
  { ssr: false, loading: ViewLoading },
);
const ComingSoonView = dynamic(
  () => import("@/components/views/coming-soon-view").then((m) => m.ComingSoonView),
  { ssr: false, loading: ViewLoading },
);

function HeaderClock() {
  const [time, setTime] = useState("");

  useEffect(() => {
    const update = () => {
      setTime(
        new Date().toLocaleTimeString("en-US", {
          hour: "numeric",
          minute: "2-digit",
          timeZone: "America/New_York",
        })
      );
    };
    update();
    const interval = setInterval(update, 60_000);
    return () => clearInterval(interval);
  }, []);

  return <span className="text-xs text-muted-foreground tabular-nums">{time} ET</span>;
}

/**
 * The shell owns the dashboard's one request cache: every view and badge under
 * it reads tasks, agents and the other listings through the same client, so a
 * listing three of them show costs one request.
 */
export function AppShell() {
  return (
    <QueryProvider>
      <AppShellBody />
    </QueryProvider>
  );
}

function AppShellBody() {
  const screenSize = useScreenSize();
  const isMobile = screenSize === "mobile";

  // Chat-first on both desktop and mobile; the view round-trips through ?v=.
  const {
    view,
    settingsPage,
    room: routeRoom,
    query: logsQuery,
    since: logsSince,
    navigate,
    openRoom,
    openLogs,
  } = useViewRoute();

  // A view mounts the first time it is shown and then stays mounted, hidden by
  // its own `visible` prop, so its state survives switching away. A view never
  // opened is neither downloaded nor mounted. Adjusted during render, not in an
  // effect, so the first frame of a newly opened view is already its skeleton.
  const [visited, setVisited] = useState<ReadonlySet<ViewId>>(() => new Set([view]));
  if (!visited.has(view)) setVisited(new Set(visited).add(view));
  // Each opened view sits behind its own boundary, so a chunk that fails to
  // download costs that screen and nothing else.
  const mount = (id: ViewId, element: ReactNode) =>
    visited.has(id) && (
      <ViewBoundary key={id} visible={view === id}>
        {element}
      </ViewBoundary>
    );

  // The role the auth layer already exposes. Used for nav gating only — server
  // -side authorization of these screens is NOT this component's job and is
  // enforced independently by the bridge on every request.
  //
  // `status` matters: the first client render of a next-auth session is
  // "loading" with no data, and an owner must not be told a screen is not
  // theirs while the role is merely unknown.
  const { data: session, status } = useSession();
  const roleLoading = status === "loading";
  const role = session?.role;
  // Whether to offer the command centre: a parent tenant's owner or admin, at home.
  const hasChildTenants = useHasChildTenants();
  // The landing greets the owner by first name; none when the session has none.
  const ownerName = session?.user?.name?.trim().split(/\s+/)[0] || undefined;

  // The dock's open state is remembered per browser. The server cannot see that
  // choice, so it renders open and the stored value is adopted right after
  // hydration (a lazy useState read would leave the server's attributes on the
  // sidebar toggle). A choice made on this page applies at once and is written
  // where the operator acts rather than in an effect; it holds even if storage
  // refuses the write. Another tab's write (the `storage` event) drops that
  // choice, so the latest decision in any tab wins.
  const [chosenChatOpen, setChosenChatOpen] = useState<boolean | null>(null);
  const subscribeStoredChatOpen = useCallback(
    (onChange: () => void) =>
      subscribeChatDockOpen(() => {
        setChosenChatOpen(null);
        onChange();
      }),
    [],
  );
  const storedChatOpen = useSyncExternalStore(subscribeStoredChatOpen, readChatDockOpen, () => true);
  const chatOpen = chosenChatOpen ?? storedChatOpen;
  const setChatDockOpen = (open: boolean) => {
    setChosenChatOpen(open);
    writeChatDockOpen(open);
  };
  // Focus follows the dock: collapsing from the panel's own header would leave
  // it on a button nobody can see, and reopening from the edge tab would drop
  // it on the page when the tab goes away.
  const dockRef = useRef<HTMLDivElement>(null);
  const dockTabRef = useRef<HTMLButtonElement>(null);
  const collapseDockFromPanel = () => {
    flushSync(() => setChatDockOpen(false));
    dockTabRef.current?.focus();
  };
  const reopenDockFromTab = () => {
    flushSync(() => setChatDockOpen(true));
    dockRef.current?.focus();
  };
  const [canvasRailOpen, setCanvasRailOpen] = useState(false);
  const { viewStack, pendingAgentData } = useVisualState();
  const [seenVisualCount, setSeenVisualCount] = useState(viewStack.length);
  const [seenAgentData, setSeenAgentData] = useState(pendingAgentData);

  // Lift data fetching — single source for sidebar badges + views
  const { tasks, isLoading: tasksLoading, approveTask, rejectTask, answerQuestion } =
    useTasks({ live: true });
  const { agents, summary: agentSummary, isLoading: agentsLoading } = useAgents();

  // One poll for the waiting queue, feeding the view AND both Inbox badges.
  // Mounted here rather than in the view because the badge has to be right on
  // every screen — which is also why `active` sets the poll's cadence rather
  // than switching it off: a badge that only moved while its own screen was
  // open would be telling the operator nothing, on every other screen. Two
  // pollers on one operator-gated route would let the number beside the word
  // disagree with the list behind it.
  const inbox = useInbox({ active: view === "inbox" });

  const reviewCount = tasks.filter((t) => t.status === "REVIEW").length;
  const unhealthyCount = agentSummary.degraded + agentSummary.failed;
  const allHealthy = agentSummary.failed === 0 && agentSummary.degraded === 0;

  const isChatView = view === "chat";
  // The workspaces rail and a workspace in the main conversation's place live
  // on the chat view only; every other view docks the main conversation.
  const activeRoom = isChatView ? (routeRoom ?? null) : null;
  const rooms = useRooms({ live: true });
  const railHeader = <RoomRailHeader rooms={rooms.rooms} activeRoomId={activeRoom} onSelect={openRoom} isLoading={rooms.isLoading} error={rooms.error} />;
  // On mobile chat is full-screen with its own header; on desktop it is the
  // main column, optionally flanked by the canvas rail.
  const mobileInChat = isMobile && isChatView;
  // The canvas belongs to the main conversation: it is not drawn over a workspace.
  const showCanvasRail = !isMobile && isChatView && canvasRailOpen && !activeRoom;
  // No rail while nothing serves the rooms list (it answered 404).
  const showRoomRail = isChatView && !showCanvasRail && rooms.available;
  // Below desktop width the rail is one button with a list that drops down
  // from it, so it sits ABOVE the chat in a column: in the row it shares on
  // desktop, its list would open below the viewport and be clipped.
  const railStacked = showRoomRail && screenSize !== "desktop";

  // A visual the agent asks for mid-chat — a [RENDER:…] component or
  // [DASHBOARD:…] data — must be seen where the operator is looking, so it
  // opens the rail (mounting the canvas, whose dashboard agent then renders
  // the data). Adjusted during render rather than in an effect; closing the
  // rail afterwards sticks until the next visual.
  const canAutoOpen = isChatView && !isMobile && !activeRoom;
  if (viewStack.length !== seenVisualCount) {
    setSeenVisualCount(viewStack.length);
    if (viewStack.length > seenVisualCount && canAutoOpen) setCanvasRailOpen(true);
  }
  if (pendingAgentData !== seenAgentData) {
    setSeenAgentData(pendingAgentData);
    if (pendingAgentData && canAutoOpen) setCanvasRailOpen(true);
  }

  return (
    <div className="flex h-full w-full flex-col">
      {/* Above the shell, not inside a view: an owner who owes a second factor
          must see it whatever they navigate to, and it has no dismiss. */}
      <MfaSetupBanner />
      {/* Above the shell for the same reason: whatever view is open, and on
          mobile chat where there is no header, the operator must see that
          every page is another tenant's data. */}
      <ActingTenantBanner />
      <div
        className="flex flex-col md:flex-row flex-1 min-h-0 w-full"
        data-testid="app-shell"
      >
      <CommandPalette onNavigate={navigate} role={role} hasChildTenants={hasChildTenants} />
      {/* Desktop sidebar — hidden on mobile */}
      {!isMobile && (
        <Sidebar
          activeView={view}
          activeSettingsPage={settingsPage}
          onNavigate={navigate}
          chatOpen={chatOpen}
          onChatToggle={() => setChatDockOpen(!chatOpen)}
          reviewCount={reviewCount}
          unhealthyCount={unhealthyCount}
          inboxCount={inbox.count}
          role={role}
          hasChildTenants={hasChildTenants}
        />
      )}

      {/* Main content area — replaced by the chat panel on mobile */}
      {!mobileInChat && (
        <div className={`flex-1 min-w-0 min-h-0 flex flex-col relative ${isMobile ? "pb-14" : ""}`}>
          {/* Header bar */}
          <header
            className="h-12 shrink-0 flex items-center gap-3 px-4 border-b border-border bg-background/80 backdrop-blur-sm"
            data-testid="header-bar"
          >
            {/* Brand appears here only on mobile — desktop carries it in the sidebar */}
            {isMobile && (
              <span
                aria-hidden
                className="flex size-5 items-center justify-center rounded-md bg-gradient-to-br from-primary to-brand-2 text-white"
              >
                <Zap className="size-3" fill="currentColor" strokeWidth={0} />
              </span>
            )}

            <div className="flex items-baseline gap-1.5 min-w-0">
              {!isMobile && (
                <span className="text-xs text-muted-foreground/70">{viewGroupLabel(view)} /</span>
              )}
              <span className="text-sm font-semibold tracking-tight truncate" data-testid="header-title">
                {viewTitles[view]}
              </span>
            </div>

            <div className="ml-auto flex items-center gap-3">
              <TenantSwitcher />
              {!isMobile && isChatView && !activeRoom && (
                <button
                  onClick={() => setCanvasRailOpen((prev) => !prev)}
                  aria-pressed={canvasRailOpen}
                  data-testid="canvas-rail-toggle"
                  className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-xs transition-colors ${
                    canvasRailOpen
                      ? "border-primary/25 bg-primary/10 text-foreground"
                      : "border-border text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <PanelRight className="size-3.5" />
                  Canvas
                </button>
              )}
              {!isMobile && (
                <kbd className="rounded-md border border-border bg-card px-1.5 py-0.5 font-mono text-[10.5px] text-muted-foreground">
                  ⌘K
                </kbd>
              )}
              <span
                className={`inline-flex items-center gap-1.5 text-xs font-medium ${allHealthy ? "text-success" : "text-warning"}`}
              >
                <span
                  className={`w-1.5 h-1.5 rounded-full ${allHealthy ? "bg-success" : "bg-warning"}`}
                  data-testid="system-status-dot"
                />
                {!isMobile && (allHealthy ? "Nominal" : `${unhealthyCount} unhealthy`)}
              </span>
              <HeaderClock />
              <ThemeToggle />
            </div>
          </header>

          <div className="flex-1 min-h-0 flex">
            {/* Views mount on first visit and then stay mounted; the chat view hands the width to the panel. */}
            <div
              className={`relative flex-1 min-w-0 min-h-0 ${isChatView && !isMobile ? "hidden" : ""}`}
              data-testid="views-container"
            >
              {mount("dashboard", <DashboardView visible={view === "dashboard"} />)}
              {mount("sales", <SalesView visible={view === "sales"} role={role} />)}
              {mount(
                "inbox",
                <InboxView
                  visible={view === "inbox"}
                  items={inbox.items}
                  isLoading={inbox.isLoading}
                  error={inbox.error}
                  unrenderable={inbox.unrenderable}
                  refusedAsNonOperator={inbox.refusedAsNonOperator}
                  onRefresh={() => void inbox.refresh()}
                  onAnswer={inbox.answer}
                  onOpenRuns={() => navigate("runs")}
                  role={role}
                  roleLoading={roleLoading}
                />,
              )}
              {mount("goals", <GoalsView visible={view === "goals"} />)}
              {mount(
                "tasks",
                <TasksView
                  visible={view === "tasks"}
                  tasks={tasks}
                  isLoading={tasksLoading}
                  onApprove={approveTask}
                  onReject={rejectTask}
                  onAnswer={answerQuestion}
                />,
              )}
              {mount(
                "agents",
                <AgentsView
                  visible={view === "agents"}
                  agents={agents}
                  summary={agentSummary}
                  isLoading={agentsLoading}
                  role={role}
                  roleLoading={roleLoading}
                />,
              )}
              {mount("marketplace", <MarketplaceView visible={view === "marketplace"} />)}
              {mount(
                "knowledge",
                <KnowledgeView visible={view === "knowledge"} role={role} roleLoading={roleLoading} />,
              )}
              {mount("org", <CommandCentreView visible={view === "org"} />)}
              {mount("fleet", <FleetView visible={view === "fleet"} />)}
              {mount(
                "runs",
                <RunsView
                  visible={view === "runs"}
                  // Only a role that may open the Logs page is offered the link.
                  openLogs={isAuditReaderRole(role) ? openLogs : undefined}
                />,
              )}
              {/*
                Automations keeps the "workflows" view id: the sidebar, every
                bookmark and the nav tests all address it by that name, and the
                label has read "Automations" since B6. Only the contents changed.
              */}
              {mount(
                "workflows",
                <AutomationsView
                  visible={view === "workflows"}
                  role={role}
                  roleLoading={roleLoading}
                />,
              )}
              {/*
                The three Observe screens. Each is handed the role because a
                view stays mounted once opened: without it a member's Helm would
                keep an operator-gated read on the bridge going for a screen
                they may not see.
              */}
              {mount(
                "memory",
                <MemoryView visible={view === "memory"} role={role} roleLoading={roleLoading} />,
              )}
              {mount(
                "audit",
                <AuditView visible={view === "audit"} role={role} roleLoading={roleLoading} />,
              )}
              {mount(
                "logs",
                <LogsView
                  visible={view === "logs"}
                  role={role}
                  roleLoading={roleLoading}
                  rootAtHome={isRootAtHome(session)}
                  hasChildTenants={hasChildTenants}
                  query={logsQuery}
                  since={logsSince}
                />,
              )}
              {mount("health", <HealthView visible={view === "health"} />)}
              {mount(
                "settings",
                <SettingsView
                  visible={view === "settings"}
                  page={settingsPage}
                  onPageChange={(page) => navigate("settings", page)}
                  role={role}
                  roleLoading={roleLoading}
                />,
              )}
              {isComingSoonView(view) && (
                <ViewBoundary visible>
                  <ComingSoonView view={view} />
                </ViewBoundary>
              )}
            </div>

            {/* The conversation canvas, when open, is the chat view's main
                stage; chat docks beside it as a narrow column. */}
            {showCanvasRail && (
              <section
                className="flex-1 min-w-0 min-h-0"
                data-testid="canvas-rail"
                aria-label="Canvas"
              >
                <LiveCanvas />
              </section>
            )}

            {/* Chat — docked rail beside other views (and beside an open
                canvas); the main column on chat otherwise. */}
            {!isMobile && (
              <div
                className={
                  isChatView && !showCanvasRail
                    ? `flex-1 min-w-0 min-h-0 flex ${railStacked ? "flex-col" : ""}`
                    : isChatView
                      ? "w-[420px] shrink-0 min-h-0 border-l border-border"
                      : "shrink-0 border-l border-border transition-[width] duration-200 overflow-hidden"
                }
                style={isChatView ? undefined : { width: chatOpen ? 400 : 0 }}
                data-testid="chat-container"
              >
                {showRoomRail && (
                  <RoomRail
                    rooms={rooms.rooms}
                    activeRoomId={activeRoom}
                    onSelect={openRoom}
                    isLoading={rooms.isLoading}
                    error={rooms.error}
                    collapsed={railStacked}
                    header={railHeader}
                  />
                )}
                {/* A collapsed dock stays mounted (the chat keeps its state), so
                    it is made inert: nothing hidden stays in the tab order. The
                    main conversation stays mounted under an open workspace too. */}
                <div
                  ref={dockRef}
                  tabIndex={-1}
                  hidden={Boolean(activeRoom)}
                  inert={(!isChatView && !chatOpen) || Boolean(activeRoom)}
                  className={`focus:outline-none ${
                    isChatView && !showCanvasRail
                      ? `${railStacked ? "flex-1 min-h-0" : "h-full"} mx-auto w-full max-w-5xl`
                      : isChatView
                        ? "h-full w-full"
                        : "h-full w-[400px]"
                  }`}
                >
                  <SurfaceBoundary name="Chat">
                    <ChatPanel
                      variant={isChatView && !showCanvasRail ? "page" : "dock"}
                      ownerName={ownerName}
                      docked={!isChatView}
                      onCollapse={collapseDockFromPanel}
                    />
                  </SurfaceBoundary>
                </div>
                {activeRoom && (
                  <div className="flex-1 min-w-0 min-h-0">
                    <SurfaceBoundary name="Workspace">
                      <RoomView
                        key={activeRoom}
                        roomId={activeRoom}
                        onLeave={() => openRoom(null)}
                        markRead={rooms.markRead}
                        slots={{ ...DEFAULT_ROOM_SLOTS, ...HUB_ROOM_SLOTS }}
                      />
                    </SurfaceBoundary>
                  </div>
                )}
              </div>
            )}

            {/* A collapsed dock leaves a slim tab at the right edge to reopen it; the
                collapsed rail's own left border draws its edge. */}
            {!isMobile && !isChatView && !chatOpen && (
              <button
                type="button"
                ref={dockTabRef}
                onClick={reopenDockFromTab}
                aria-label="Open chat panel"
                title="Open chat panel"
                className="shrink-0 w-7 flex items-start justify-center pt-3 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                data-testid="chat-dock-open"
              >
                <PanelRightOpen className="size-4" />
              </button>
            )}
          </div>
        </div>
      )}

      {/* Mobile chat — full screen, no duplicate header */}
      {mobileInChat && (
        <div className="flex-1 min-h-0 pb-14 flex flex-col" data-testid="chat-container">
          {rooms.available && (
          <RoomRail
            rooms={rooms.rooms}
            activeRoomId={activeRoom}
            onSelect={openRoom}
            isLoading={rooms.isLoading}
            error={rooms.error}
            collapsed
            header={railHeader}
          />
          )}
          {activeRoom && (
            <div className="flex-1 min-h-0">
              <SurfaceBoundary name="Workspace">
                <RoomView
                  key={activeRoom}
                  roomId={activeRoom}
                  onLeave={() => openRoom(null)}
                  markRead={rooms.markRead}
                  slots={{ ...DEFAULT_ROOM_SLOTS, ...HUB_ROOM_SLOTS }}
                />
              </SurfaceBoundary>
            </div>
          )}
          <div className="flex-1 min-h-0" hidden={Boolean(activeRoom)}>
            <SurfaceBoundary name="Chat">
              <ChatPanel
                mobile
                variant="page"
                ownerName={ownerName}
                // No canvas on the mobile chat home: a quick action's view
                // renders in the Dashboard view, so go there.
                onViewOpened={() => navigate("dashboard")}
              />
            </SurfaceBoundary>
          </div>
        </div>
      )}

      {/* Mobile bottom tab bar — fixed to bottom, always visible */}
      {isMobile && (
        <MobileTabBar
          activeView={view}
          activeSettingsPage={settingsPage}
          onNavigate={navigate}
          reviewCount={reviewCount}
          unhealthyCount={unhealthyCount}
          inboxCount={inbox.count}
          role={role}
          hasChildTenants={hasChildTenants}
        />
      )}
      </div>
    </div>
  );
}
