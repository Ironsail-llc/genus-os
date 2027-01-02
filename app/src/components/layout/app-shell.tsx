"use client";

import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { flushSync } from "react-dom";
import { useSession } from "next-auth/react";
import { PanelRight, PanelRightOpen, Zap } from "lucide-react";
import { Sidebar } from "./sidebar";
import { MobileTabBar } from "./mobile-tab-bar";
import { CanvasPanel } from "./canvas-panel";
import { isOperatorRole, places, visiblePlaces, type PlaceId } from "./nav-config";
import { TodaySections } from "./today-panel";
import { ViewBoundary } from "./places/lazy-view";
import { PLACE_MOUNTS } from "./places/mounts";
import { ShellContext, type ShellValue } from "./places/shell-context";
import { ChatPanel } from "@/components/chat-panel";
import { PageTitleShown } from "@/components/business/page-header";
import { ShowViewContext } from "@/components/canvas/show-view-context";
import type { ShownView } from "@/components/canvas/view-pane";
import { SurfaceBoundary } from "@/components/surface-boundary";
import { MfaSetupBanner } from "@/components/mfa-setup-banner";
import { ActingTenantBanner, TenantSwitcher } from "@/components/layout/tenant-switcher";
import { useHasChildTenants } from "@/hooks/use-accessible-tenants";
import { isRootAtHome } from "@/lib/tenant-session";
import { ThemeToggle } from "@/components/business/theme-toggle";
import { CommandPalette } from "@/components/business/command-palette";
import { useServices } from "@/components/business/use-home-metrics";
import { systemStatus, tasksToReview } from "@/lib/shell-status";
import { useTasks } from "@/hooks/use-tasks";
import { useAgents } from "@/hooks/use-agents";
import { useInbox } from "@/hooks/use-inbox";
import { useScreenSize } from "@/hooks/use-mobile";
import { useViewRoute } from "@/hooks/use-view-route";
import { useVisualState } from "@/hooks/use-visual-state";
import { QueryProvider } from "@/lib/query/query-client";
import { canvasStorageKey, readCanvasOpen, writeCanvasOpen } from "@/lib/chat/canvas-state";
import { takeLinkedView } from "@/lib/views/on-screen";
import { readChatDockOpen, subscribeChatDockOpen, writeChatDockOpen } from "@/lib/chat/dock-state";
import { useRooms } from "@/hooks/use-rooms";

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

/** Nothing outside this page changes the stored canvas choice while it is open. */
const subscribeNothing = () => () => {};

/**
 * The canvas beside the chat. On a desktop it is a column, open unless this
 * person collapsed it. On anything narrower the two do not fit side by side,
 * so the chat and the canvas take turns at full width.
 */
function useCanvas({ person, inChat, sideBySide }: { person?: string; inChat: boolean; sideBySide: boolean }) {
  const key = canvasStorageKey(person);
  const stored = useSyncExternalStore(
    subscribeNothing,
    () => readCanvasOpen(key),
    () => true,
  );
  // A choice made on this page applies at once and holds even if storage refuses it.
  const [chosen, setChosen] = useState<boolean | null>(null);
  const [face, setFace] = useState<"chat" | "canvas">("chat");
  // What it shows: Today, or what the conversation drew.
  const [drawing, setDrawing] = useState(false);
  // On a narrow screen a page drawn unasked does not take the screen: the switch says it is there.
  const [news, setNews] = useState(false);

  // A visual the agent asks for mid-chat — a [RENDER:…] component or
  // [DASHBOARD:…] data — must be seen where the operator is looking, so it
  // takes the canvas and opens a collapsed one. That is not the person's
  // choice, so it is not remembered. Adjusted during render rather than in an
  // effect; closing it afterwards sticks until the next visual.
  const { viewStack, pendingAgentData, dashboardCode } = useVisualState();
  const [seenViews, setSeenViews] = useState(viewStack.length);
  const [seenAgentData, setSeenAgentData] = useState(pendingAgentData);
  const viewPushed = viewStack.length > seenViews;
  const lastViewClosed = viewStack.length === 0 && seenViews > 0;
  const agentAsked = pendingAgentData !== seenAgentData && Boolean(pendingAgentData);
  if (viewStack.length !== seenViews) setSeenViews(viewStack.length);
  if (pendingAgentData !== seenAgentData) setSeenAgentData(pendingAgentData);
  if (viewPushed || agentAsked) {
    setDrawing(true);
    if (inChat && sideBySide) setChosen(true);
    if (!sideBySide && face === "chat") setNews(true);
  } else if (lastViewClosed) {
    setDrawing(false);
  }

  const show = (next: "chat" | "canvas") => {
    setFace(next);
    if (next === "canvas") setNews(false);
  };
  const open = sideBySide ? (chosen ?? stored) : face === "canvas";
  return {
    open,
    show,
    /** Bring a view to the front: one just drawn for the person, or one they chose. */
    reveal: () => {
      setDrawing(true);
      if (sideBySide) setChosen(true);
      else show("canvas");
    },
    toggle: () => {
      if (!sideBySide) return show(open ? "chat" : "canvas");
      setChosen(!open);
      writeCanvasOpen(key, !open);
    },
    news: news && face === "chat",
    panel: {
      drawing,
      onDrawingChange: setDrawing,
      hasView: viewStack.length > 0 || Boolean(dashboardCode),
    },
  };
}

const STATUS_TONES = {
  good: { text: "text-success", dot: "bg-success" },
  look: { text: "text-warning", dot: "bg-warning" },
  unknown: { text: "text-muted-foreground", dot: "bg-muted-foreground/50" },
} as const;

function AppShellBody() {
  const screenSize = useScreenSize();
  const isMobile = screenSize === "mobile";

  // Chat-first everywhere; where the Helm is round-trips through `?v=`.
  const route = useViewRoute();
  const { place, navigate, openRoom, openLogs } = route;
  const isChat = place === "chat";
  // The Assistant is the person's own screen: it brings its own list and title.
  const isAssistant = place === "assistant";

  // A place mounts the first time it is shown and then stays mounted, hidden
  // by its own `visible` prop, so its state survives switching away. Adjusted
  // during render, not in an effect, so the first frame of a newly opened
  // place is already its skeleton.
  const [visited, setVisited] = useState<ReadonlySet<PlaceId>>(() => new Set([place]));
  if (!visited.has(place)) setVisited(new Set(visited).add(place));

  // The role the auth layer already exposes. Used for nav gating only — server
  // -side authorization of these screens is NOT this component's job and is
  // enforced independently by the bridge on every request.
  //
  // `status` matters: the first client render of a next-auth session is
  // "loading" with no data, and an owner must not be told a screen is not
  // theirs while the role is merely unknown.
  const { data: session, status } = useSession();
  const role = session?.role;
  // The opening screen greets the person by first name; none when the session has none.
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

  // One reader of each listing, for the badges and every place that shows it.
  const tasks = useTasks({ live: true });
  const agents = useAgents();
  const readAs = status === "loading" ? null : role;
  const rooms = useRooms({ live: true, role: readAs });
  // One poll for the waiting queue, feeding the view AND the Inbox badge.
  // Mounted here rather than in the view because the badge has to be right on
  // every screen — which is also why `active` sets the poll's cadence rather
  // than switching it off: a badge that only moved while its own screen was
  // open would be telling the operator nothing, on every other screen.
  const inbox = useInbox({ active: place === "inbox", role: readAs });

  const reviewCount = tasksToReview(tasks.tasks, role);
  const unhealthyCount = agents.summary.degraded + agents.summary.failed;
  const services = useServices();
  const systems = systemStatus({
    services: services.troubled.length,
    agents: unhealthyCount,
    known: services.health !== null && !(agents.isLoading && agents.agents.length === 0),
    failed: Boolean(services.healthFailure || agents.error),
  });
  const badges = { inbox: inbox.count, work: reviewCount, agents: unhealthyCount };

  // Whether to offer the command centre: a parent tenant's owner or admin, at home.
  const hasChildTenants = useHasChildTenants();
  const workspacesServed = rooms.available;
  const rootAtHome = isRootAtHome(session);
  const navContext = useMemo(
    () => ({ hasChildTenants, workspacesServed, rootAtHome }),
    [hasChildTenants, workspacesServed, rootAtHome],
  );
  const header = visiblePlaces(role, navContext).find((p) => p.id === place) ?? places.find((p) => p.id === place)!;

  const canvas = useCanvas({
    person: session?.user?.id,
    inChat: isChat,
    sideBySide: screenSize === "desktop",
  });
  const canvasShown = isChat && canvas.open;
  // On Chat a reply's view opens on the canvas; docked elsewhere, over the chat.
  const { showView } = useVisualState();
  const showInCanvas = (view: ShownView) => {
    showView(view);
    canvas.reveal();
  };
  // An empty chat with no canvas beside it opens on the same Today.
  const landing = (
    <TodaySections
      onDraw={canvas.reveal}
      onLastView={canvas.panel.hasView ? canvas.reveal : undefined}
      // Side by side the canvas shows an opened view by itself.
      onViewOpened={screenSize === "desktop" ? undefined : () => canvas.show("canvas")}
    />
  );
  // Not asked for while the role is unknown, nor for a role that is refused it.
  const mayListAgents = status === "loading" ? null : isOperatorRole(role);
  // A link to a view, from the assistant or a colleague.
  const openLinkedView = useEffectEvent(() => {
    const view = takeLinkedView();
    if (view) showInCanvas(view);
  });
  useEffect(() => {
    if (route.view) openLinkedView();
  }, [route.view]);
  // Side by side the chat is a column; otherwise an open canvas has the screen.
  const canvasCovers = canvasShown && screenSize !== "desktop";
  // An open workspace has its own conversation: two side by side only confuse.
  const docked = !isChat && !isAssistant && !route.room;

  const shell: ShellValue = {
    route,
    navigate,
    openRoom,
    openLogs,
    screenSize,
    role,
    roleLoading: status === "loading",
    ownerName,
    rootAtHome,
    navContext,
    tabBadges: { tasks: reviewCount },
    reviewCount,
    inbox,
    tasks,
    agents,
    rooms,
  };

  const nav = {
    activePlace: place,
    onNavigate: (next: PlaceId) => navigate(next),
    badges,
    role,
    navContext,
  };

  return (
    <ShellContext.Provider value={shell}>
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
      <CommandPalette onNavigate={navigate} role={role} navContext={navContext} />
      {!isMobile && (
        <Sidebar
          {...nav}
          slim={isAssistant}
          chatOpen={chatOpen}
          onChatToggle={docked ? () => setChatDockOpen(!chatOpen) : undefined}
        />
      )}

      {/* Main content area — replaced by the chat panel on mobile */}
      {!(isMobile && isChat) && (
        <div className={`flex-1 min-w-0 min-h-0 flex flex-col relative ${isMobile ? "pb-14" : ""}`}>
          {/* The one page header: it names the place, whichever tab is open. */}
          {!isAssistant && (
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

            <div className="flex items-baseline gap-2.5 min-w-0">
              <h1 className="text-sm font-semibold tracking-tight truncate" data-testid="header-title">
                {header.label}
              </h1>
              <span className="hidden truncate text-xs text-muted-foreground lg:inline">{header.description}</span>
            </div>

            <div className="ml-auto flex items-center gap-3">
              <TenantSwitcher />
              {isChat && (
                <button
                  type="button"
                  onClick={canvas.toggle}
                  aria-pressed={canvas.open}
                  data-testid="canvas-rail-toggle"
                  className={`relative inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-xs transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-ring ${
                    canvas.open
                      ? "border-primary/25 bg-primary/10 text-foreground"
                      : "border-border text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <PanelRight className="size-3.5" />
                  Canvas
                  {canvas.news && <NewsDot />}
                </button>
              )}
              {!isMobile && (
                <kbd className="rounded-md border border-border bg-card px-1.5 py-0.5 font-mono text-[10.5px] text-muted-foreground">
                  ⌘K
                </kbd>
              )}
              <span
                className={`inline-flex items-center gap-1.5 text-xs font-medium ${STATUS_TONES[systems.tone].text}`}
                data-testid="system-status"
              >
                <span
                  className={`w-1.5 h-1.5 rounded-full ${STATUS_TONES[systems.tone].dot}`}
                  data-testid="system-status-dot"
                />
                <span className={isMobile ? "sr-only" : undefined}>{systems.text}</span>
              </span>
              <HeaderClock />
              <ThemeToggle />
            </div>
          </header>
          )}

          <div className="flex-1 min-h-0 flex">
            <div
              className={`relative flex-1 min-w-0 min-h-0 ${isChat ? "hidden" : ""}`}
              data-testid="views-container"
            >
              {/* The header above names the place and its tab bar the screen, so
                  no screen draws its own title a second time. */}
              <PageTitleShown value>
              {(Object.keys(PLACE_MOUNTS) as (keyof typeof PLACE_MOUNTS)[]).map((id) => {
                const Mount = PLACE_MOUNTS[id];
                return (
                  visited.has(id) && (
                    <ViewBoundary key={id} visible={place === id}>
                      <Mount visible={place === id} />
                    </ViewBoundary>
                  )
                );
              })}
              </PageTitleShown>
            </div>

            {/* The main conversation: the page on Chat, a column beside an open
                canvas, and a dock beside every other place. One element, so
                it is never remounted and nothing typed in it is lost. */}
            {!isMobile && (
              <div
                className={
                  !isChat
                    ? "shrink-0 border-l border-border transition-[width] duration-200 overflow-hidden"
                    : canvasCovers
                      ? "hidden"
                      : canvasShown
                        ? "w-[400px] shrink-0 min-h-0 border-r border-border"
                        : "flex-1 min-w-0 min-h-0"
                }
                style={isChat ? undefined : { width: docked && chatOpen ? 400 : 0 }}
                data-testid="chat-container"
              >
                {/* A collapsed dock stays mounted (the chat keeps its state), so
                    it is made inert: nothing hidden stays in the tab order. */}
                <div
                  ref={dockRef}
                  tabIndex={-1}
                  hidden={Boolean(route.room) || isAssistant || canvasCovers}
                  inert={canvasCovers || (!isChat && !(docked && chatOpen))}
                  className={`h-full focus:outline-none ${
                    !isChat ? "w-[400px]" : canvasShown ? "w-full" : "mx-auto w-full max-w-5xl"
                  }`}
                >
                  <SurfaceBoundary name="Chat">
                    <ShowViewContext.Provider value={isChat ? showInCanvas : null}>
                    <ChatPanel
                      variant={isChat && !canvasShown ? "page" : "dock"}
                      landing={landing}
                      mayListAgents={mayListAgents}
                      docked={!isChat}
                      onCollapse={collapseDockFromPanel}
                    />
                    </ShowViewContext.Provider>
                  </SurfaceBoundary>
                </div>
              </div>
            )}

            {canvasShown && <CanvasPanel {...canvas.panel} />}

            {/* A collapsed dock leaves a slim tab at the right edge to reopen it; the
                collapsed rail's own left border draws its edge. */}
            {!isMobile && docked && !chatOpen && (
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

      {/* Phone chat — full screen, no page header; the chat and the canvas take turns. */}
      {isMobile && isChat && (
        <div className="flex-1 min-h-0 pb-14 flex flex-col" data-testid="chat-container">
          <div role="group" aria-label="Show" className="flex shrink-0 gap-1 border-b border-border p-1">
            {(["chat", "canvas"] as const).map((face) => {
              const on = (face === "canvas") === canvas.open;
              return (
                <button
                  key={face}
                  type="button"
                  onClick={() => canvas.show(face)}
                  aria-pressed={on}
                  data-testid={`chat-face-${face}`}
                  className={`relative min-h-[36px] flex-1 rounded-md text-xs font-medium transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-ring ${
                    on ? "bg-primary/10 text-foreground" : "text-muted-foreground"
                  }`}
                >
                  {face === "chat" ? "Chat" : "Canvas"}
                  {face === "canvas" && canvas.news && <NewsDot />}
                </button>
              );
            })}
          </div>
          <div className="flex-1 min-h-0" hidden={canvas.open}>
            <SurfaceBoundary name="Chat">
              <ShowViewContext.Provider value={showInCanvas}>
                <ChatPanel mobile variant="page" landing={landing} mayListAgents={mayListAgents} />
              </ShowViewContext.Provider>
            </SurfaceBoundary>
          </div>
          {canvas.open && <CanvasPanel {...canvas.panel} />}
        </div>
      )}

      {isMobile && <MobileTabBar {...nav} />}
      </div>
    </div>
    </ShellContext.Provider>
  );
}

/** Something was drawn while the chat had the screen. */
function NewsDot() {
  return (
    <span
      role="status"
      aria-label="New view"
      data-testid="canvas-news"
      className="ml-1 inline-block size-1.5 rounded-full bg-primary align-middle"
    />
  );
}
