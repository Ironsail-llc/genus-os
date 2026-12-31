/**
 * Work: one place for workspaces, tasks, goals and sales. Who sees what is
 * exactly what it was: the bridge's own list for each person, the company
 * list for an owner or admin only, and goals and sales for operators only.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AGENT_ID, ARCHIVED_ID, REPORT_ID, TASK_ID, reply, room, summary } from "@/lib/rooms/__tests__/fixtures";
import { navigateTo } from "@/lib/rooms/navigate";
import type { Access, RoomSummary } from "@/lib/rooms/types";

const session = vi.hoisted(() => ({ role: "member" as string | undefined, status: "authenticated" }));
vi.mock("next-auth/react", () => ({
  useSession: () => ({
    data: session.status === "loading" ? null : { role: session.role },
    status: session.status,
    update: vi.fn(),
  }),
}));
vi.mock("@/lib/event-bus/use-event-stream", () => ({
  useEventStream: () => ({ events: [], connected: true, synced: true }),
}));
const chat = vi.hoisted(() => ({ broken: false }));
vi.mock("@/components/chat-panel", () => ({
  ChatPanel: (props: { room?: { id: string; readOnly?: boolean } }) => {
    if (chat.broken) throw new Error("broken on purpose");
    return <div data-testid="room-chat" data-readonly={String(Boolean(props.room?.readOnly))} />;
  },
}));
// The lazily loaded screens, resolved at once.
vi.mock("next/dynamic", async () => {
  const React = await import("react");
  return {
    default: (load: () => Promise<React.ComponentType>) => {
      const Lazy = React.lazy(async () => ({ default: await load() }));
      return function Dynamic(props: Record<string, unknown>) {
        return React.createElement(React.Suspense, { fallback: null }, React.createElement(Lazy, props));
      };
    },
  };
});

import { WorkView } from "@/components/views/work-view";
import { savedView } from "@/lib/views/__tests__/fixtures";
import { screenContext } from "@/lib/views/screen";
import type { SavedView } from "@/lib/views/types";

const REVIEW_ID = "66666666-6666-4666-8666-666666666666";
const COMPANY_ID = "77777777-7777-4777-8777-777777777777";
const DAY = 86_400_000;
const ago = (days: number) => new Date(Date.now() - days * DAY).toISOString();

const LIST: RoomSummary[] = [
  summary({ mine: true, failedRuns: 2, unread: 3 }),
  summary({ id: AGENT_ID, kind: "agent", title: "Research desk", mine: false, failedRuns: 0 }),
  summary({ id: TASK_ID, kind: "task", title: "Renew the lease", mine: false, paused: true, failedRuns: 0 }),
];
const TASKS = [
  { id: "t-new", title: "Book the venue", status: "TODO", priority: "normal", assignedToAgent: "main", requiresHuman: false, createdAt: ago(1) },
  { id: "t-old", title: "Answer the auditor", status: "REVIEW", priority: "high", assignedToAgent: "", requiresHuman: true, createdAt: ago(20), body: "They asked twice." },
  { id: "t-done", title: "Close the quarter", status: "DONE", priority: "normal", assignedToAgent: "main", requiresHuman: false, createdAt: ago(30) },
];

let rooms: RoomSummary[];
let roomsStatus: number;
let access: Access;
let tasksStatus: number;
let saved: SavedView[];
let savedStatus: number;
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  session.role = "member";
  session.status = "authenticated";
  rooms = LIST;
  roomsStatus = 200;
  tasksStatus = 200;
  savedStatus = 200;
  saved = [
    savedView({ id: "v1", title: "Open tasks", state: "saved" }),
    savedView({ id: "v2", title: "New companies", state: "saved", mine: false, visibility: "shared", ownerName: "Bob" }),
  ];
  access = "shared";
  window.history.replaceState(null, "", "/?v=work");
  fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === "/api/bridge/api/rooms") return reply({ rooms }, roomsStatus);
    if (url === "/api/bridge/api/rooms?archived=true")
      return reply({ rooms: [...rooms, summary({ id: ARCHIVED_ID, title: "Old pipeline", archived: true, mine: true })] });
    if (url === "/api/bridge/api/rooms?scope=all")
      return session.role === "admin" || session.role === "owner"
        ? reply({
            rooms: [
              ...rooms.map((r) => ({ ...r, mine: false })),
              {
                ...summary({ id: COMPANY_ID, title: "Someone else's", mine: false }),
                assigned: [{ userId: "u-bob", displayName: "Bob" }],
              },
            ],
          })
        : reply({ detail: "forbidden" }, 403);
    if (url === "/api/bridge/api/rooms/agents") return reply({ agents: [{ agentId: "main", name: "Main" }] });
    if (url.startsWith("/api/bridge/api/rooms/")) {
      if (init?.method === "POST") return reply({ ok: true });
      const id = url.split("/")[5];
      if (url.endsWith("/editions")) return reply({ editions: [] });
      if (url.endsWith("/tasks")) return reply({ tasks: [] });
      const found = rooms.find((r) => r.id === id);
      return found ? reply(room({ ...found, access })) : reply({ error: "Not found" }, 404);
    }
    if (url === "/api/actions/execute") {
      const { tool, params } = JSON.parse(String(init?.body));
      if (tool !== "list_tasks") return reply({ data: {} });
      return reply(
        { data: { tasks: params.excludeResolved ? TASKS.filter((t) => t.status !== "DONE") : TASKS } },
        tasksStatus,
      );
    }
    if (url === "/api/bridge/api/tasks/t-far") return reply({ ...TASKS[0], id: "t-far", title: "From long ago" });
    if (url.startsWith("/api/bridge/api/tasks/")) return reply({ error: "task not found" }, 404);
    if (url === "/api/bridge/api/views") return reply({ views: saved }, savedStatus);
    if (url === "/api/bridge/api/views/v1") return reply(saved[0]);
    if (url === "/api/bridge/api/goals") return reply({ goals: [], enabled: true });
    if (url === "/api/bridge/api/sales")
      return reply({ prospects: [], actions: [], jobs: [], budgets: [], settings: {} });
    return reply({ error: `unexpected ${url}` }, 500);
  });
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

function view(props: Partial<React.ComponentProps<typeof WorkView>> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const ui = (extra = {}) => (
    <QueryClientProvider client={client}>
      <WorkView visible {...props} {...extra} />
    </QueryClientProvider>
  );
  const utils = render(ui());
  return { ...utils, update: (extra: object) => utils.rerender(ui(extra)) };
}
const asked = (url: string) => fetchMock.mock.calls.filter(([u]) => String(u) === url).length;
const tabs = () => within(screen.getByRole("navigation", { name: "Work" })).getAllByRole("button").map((t) => t.textContent);
const go = (route: string) => navigateTo(route);
const openTab = (id: string) => fireEvent.click(screen.getByTestId(`tab-${id}`));

describe("WorkView: who sees what", () => {
  it.each(["member", "user", "viewer"])("gives a %s no goals, sales or company list", async (role) => {
    session.role = role;
    view();
    await screen.findByTestId(`workspace-${REPORT_ID}`);
    expect(tabs()).toEqual(["Workspaces", "Tasks", "Saved views"]);
    expect(screen.queryByTestId("rooms-admin-entry")).toBeNull();
    expect(asked("/api/bridge/api/rooms?scope=all")).toBe(0);
  });

  it("opens an auditor's Work on the tasks, and asks for no list that refuses them", async () => {
    session.role = "auditor";
    view();
    expect(await screen.findByTestId("work-tasks")).toBeVisible();
    for (const [tab, link] of [["workspaces", `&room=${AGENT_ID}`], ["views", "&tab=views"], ["views", "&tab=views&view=v1"]]) {
      act(() => go(`/?v=work${link}`));
      expect(await within(await screen.findByTestId(`work-${tab}`)).findByTestId("work-no-access")).toBeVisible();
    }
    expect(fetchMock.mock.calls.filter(([u]) => /\/api\/(rooms|views)/.test(String(u)))).toEqual([]);
  });

  it.each(["owner", "admin"])("gives an %s goals, sales and the company list", async (role) => {
    session.role = role;
    view();
    await screen.findByTestId(`workspace-${REPORT_ID}`);
    expect(tabs()).toEqual(["Workspaces", "Tasks", "Goals", "Sales", "Saved views"]);
    fireEvent.click(await screen.findByTestId("rooms-admin-entry"));
    expect(await screen.findByText("Someone else's")).toBeInTheDocument();
  });

  it.each(["member", "viewer"])("shows a %s exactly the workspaces the bridge lists for them", async (role) => {
    session.role = role;
    rooms = [LIST[1]];
    view();
    await screen.findByTestId(`workspace-${AGENT_ID}`);
    expect(screen.getAllByTestId(/^workspace-[0-9a-f]{8}/)).toHaveLength(1);
  });

  it.each(["goals", "sales"])("refuses a member's link to %s without reading it", async (tab) => {
    window.history.replaceState(null, "", `/?v=work&tab=${tab}`);
    view();
    expect(await screen.findByTestId("work-no-access")).toHaveTextContent(/owner or admin/i);
    expect(asked(`/api/bridge/api/${tab}`)).toBe(0);
  });

  it("does not call an owner a stranger while the role is still loading", () => {
    session.status = "loading";
    window.history.replaceState(null, "", "/?v=work&tab=goals");
    view();
    expect(screen.queryByTestId("work-no-access")).toBeNull();
    expect(asked("/api/bridge/api/goals")).toBe(0);
  });

  it.each([
    ["viewer", "true"],
    ["shared", "false"],
    ["assigned", "false"],
    ["admin", "false"],
  ] as const)("opens a workspace as %s with the chat read-only: %s", async (level, readOnly) => {
    access = level;
    window.history.replaceState(null, "", `/?v=work&room=${AGENT_ID}`);
    view();
    expect(await screen.findByTestId("room-chat")).toHaveAttribute("data-readonly", readOnly);
  });
});

describe("WorkView: workspaces", () => {
  it("groups every kind, with its state and unread count", async () => {
    rooms = [...LIST, { ...summary({ id: REVIEW_ID, title: "Creators to review" }), kind: "review" as never }];
    view();
    const report = await screen.findByTestId(`workspace-${REPORT_ID}`);
    expect(report).toHaveTextContent("Last 2 runs failed");
    expect(within(report).getByLabelText("3 unread")).toBeInTheDocument();
    expect(screen.getByTestId(`workspace-${TASK_ID}`)).toHaveTextContent("Paused");
    // A kind this build has no name for is still listed, first, under a plain one.
    const headings = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(headings).toEqual(["Review lists", "Reports", "Agents", "Tasks"]);
  });

  it("filters by kind, ownership, state and words", async () => {
    view();
    await screen.findByTestId(`workspace-${REPORT_ID}`);
    const shown = () => screen.queryAllByTestId(/^workspace-[0-9a-f]{8}/).map((e) => e.dataset.testid);
    const pick = (label: string, value: string) =>
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    pick("Kind", "agent");
    expect(shown()).toEqual([`workspace-${AGENT_ID}`]);
    pick("Kind", "");
    pick("Whose", "mine");
    expect(shown()).toEqual([`workspace-${REPORT_ID}`]);
    pick("Whose", "shared");
    expect(shown()).toEqual([`workspace-${AGENT_ID}`, `workspace-${TASK_ID}`]);
    pick("State", "paused");
    expect(shown()).toEqual([`workspace-${TASK_ID}`]);
    fireEvent.change(screen.getByLabelText("Search workspaces"), { target: { value: "zzz" } });
    expect(shown()).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(shown()).toHaveLength(3);
  });

  it("finds the archived ones the person can still open", async () => {
    view();
    await screen.findByTestId(`workspace-${REPORT_ID}`);
    expect(screen.queryByText("Old pipeline")).toBeNull();
    expect(asked("/api/bridge/api/rooms?archived=true")).toBe(0);
    fireEvent.change(screen.getByLabelText("State"), { target: { value: "archived" } });
    expect(await screen.findByTestId(`workspace-${ARCHIVED_ID}`)).toHaveTextContent("Archived");
    expect(screen.getAllByTestId(/^workspace-[0-9a-f]{8}/)).toHaveLength(1);
  });

  it("lets an admin search every workspace of the company, and offers a member no such thing", async () => {
    session.role = "admin";
    const admin = view();
    await screen.findByTestId(`workspace-${REPORT_ID}`);
    fireEvent.change(screen.getByLabelText("Whose"), { target: { value: "company" } });
    const theirs = await screen.findByTestId(`workspace-${COMPANY_ID}`);
    expect(theirs).toHaveTextContent("Assigned: Bob");
    expect(theirs).not.toHaveTextContent("Shared with you");
    fireEvent.change(screen.getByLabelText("Search workspaces"), { target: { value: "someone" } });
    expect(screen.getAllByTestId(/^workspace-[0-9a-f]{8}/)).toHaveLength(1);
    admin.unmount();

    session.role = "member";
    view();
    await screen.findByTestId(`workspace-${REPORT_ID}`);
    expect(within(screen.getByLabelText("Whose")).queryByRole("option", { name: "Everyone in the company" })).toBeNull();
  });

  it("opens a workspace inside Work and comes back to the same filters", async () => {
    view();
    await screen.findByTestId(`workspace-${REPORT_ID}`);
    fireEvent.change(screen.getByLabelText("Search workspaces"), { target: { value: "research" } });
    fireEvent.click(screen.getByTestId(`workspace-${AGENT_ID}`));
    expect(await screen.findByTestId("room-view")).toBeInTheDocument();
    expect(window.location.search).toBe(`?v=work&room=${AGENT_ID}`);
    fireEvent.click(screen.getByRole("button", { name: "Back to workspaces" }));
    expect(screen.queryByTestId("room-view")).toBeNull();
    expect(window.location.search).toBe("?v=work&tab=workspaces");
    expect(screen.getByLabelText("Search workspaces")).toHaveValue("research");
  });

  it("says a workspace that is not theirs is not available, with the way back to Work", async () => {
    window.history.replaceState(null, "", `/?v=work&room=${COMPANY_ID}`);
    view();
    const gone = await screen.findByTestId("room-unavailable");
    fireEvent.click(within(gone).getByText("Back to workspaces"));
    expect(window.location.search).toBe("?v=work&tab=workspaces");
  });

  it("loses only the workspace when it fails to draw", async () => {
    chat.broken = true;
    const quiet = vi.spyOn(console, "error").mockImplementation(() => {});
    window.history.replaceState(null, "", `/?v=work&room=${AGENT_ID}`);
    view();
    await waitFor(() => expect(quiet).toHaveBeenCalled());
    fireEvent.click(await screen.findByRole("button", { name: "Back to workspaces" }));
    expect(screen.getByTestId(`workspace-${REPORT_ID}`)).toBeInTheDocument();
    chat.broken = false;
    quiet.mockRestore();
  });

  it("closes the open workspace while another place is showing", async () => {
    window.history.replaceState(null, "", `/?v=work&room=${AGENT_ID}`);
    const { update } = view();
    await screen.findByTestId("room-view");
    update({ visible: false });
    expect(screen.queryByTestId("room-view")).toBeNull();
  });

  it("says what to do when there are none, and when the list fails", async () => {
    rooms = [];
    const first = view();
    expect(await screen.findByText("No workspaces yet")).toBeInTheDocument();
    first.unmount();
    roomsStatus = 503;
    view();
    const error = await screen.findByTestId("work-error");
    roomsStatus = 200;
    rooms = LIST;
    fireEvent.click(within(error).getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId(`workspace-${REPORT_ID}`)).toBeInTheDocument();
  });

  it("opens on the tasks where nothing serves workspaces", async () => {
    roomsStatus = 404;
    view();
    await waitFor(() => expect(tabs()).toEqual(["Tasks", "Saved views"]));
    expect(await screen.findByLabelText("Search tasks")).toBeInTheDocument();
  });

  it("opens a new workspace in Work, not in Chat", async () => {
    view();
    fireEvent.click(await screen.findByTestId("new-workspace-button"));
    await screen.findByRole("option", { name: "Main" });
    const base = fetchMock.getMockImplementation() as typeof fetch;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) =>
      url === "/api/bridge/api/rooms" && init?.method === "POST"
        ? reply(room({ id: AGENT_ID, kind: "agent" }), 201)
        : base(url, init),
    );
    fireEvent.click(screen.getByTestId("new-workspace-create"));
    await waitFor(() => expect(window.location.search).toBe(`?v=work&room=${AGENT_ID}`));
  });
});

describe("WorkView: tasks", () => {
  beforeEach(() => window.history.replaceState(null, "", "/?v=work&tab=tasks"));
  const titles = () =>
    within(screen.getByRole("table"))
      .getAllByRole("row")
      .slice(1)
      .map((r) => within(r).getAllByRole("button")[0].textContent);

  it("lists open tasks, newest first, and sorts by a column", async () => {
    view();
    await screen.findByRole("table");
    expect(titles()).toEqual(["Book the venue", "Answer the auditor"]);
    fireEvent.click(screen.getByRole("button", { name: "Title" }));
    expect(titles()).toEqual(["Answer the auditor", "Book the venue"]);
    expect(screen.getByRole("columnheader", { name: "Title" })).toHaveAttribute("aria-sort", "ascending");
    fireEvent.click(screen.getByRole("button", { name: "Title" }));
    expect(titles()).toEqual(["Book the venue", "Answer the auditor"]);
  });

  it("narrows to what needs a person and what is older than a week", async () => {
    view();
    await screen.findByRole("table");
    const person = screen.getByRole("button", { name: "Needs a person" });
    fireEvent.click(person);
    expect(person).toHaveAttribute("aria-pressed", "true");
    expect(titles()).toEqual(["Answer the auditor"]);
    fireEvent.click(person);
    fireEvent.click(screen.getByRole("button", { name: "Older than a week" }));
    expect(titles()).toEqual(["Answer the auditor"]);
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "all" } });
    await waitFor(() => expect(titles()).toEqual(["Answer the auditor", "Close the quarter"]));
  });

  it("opens a task from its row and from its link, and closes it", async () => {
    view();
    await screen.findByRole("table");
    fireEvent.click(screen.getByRole("button", { name: "Answer the auditor" }));
    expect(window.location.search).toBe("?v=work&tab=tasks&task=t-old");
    const detail = await screen.findByTestId("work-detail");
    expect(within(detail).getByText("They asked twice.")).toBeInTheDocument();
    expect(within(detail).getByTestId("approve-button")).toBeInTheDocument();
    fireEvent.click(within(detail).getByRole("button", { name: "Close" }));
    expect(window.location.search).toBe("?v=work&tab=tasks");
  });

  it("reads a linked task the list does not hold, and says so when there is none", async () => {
    window.history.replaceState(null, "", "/?v=work&tab=tasks&task=t-far");
    view();
    expect(await within(await screen.findByTestId("work-detail")).findByText("From long ago")).toBeInTheDocument();
    go("/?v=work&tab=tasks&task=t-gone");
    expect(await screen.findByText("This task isn't available")).toBeInTheDocument();
  });

  it("keeps the board one click away", async () => {
    view();
    await screen.findByRole("table");
    fireEvent.click(screen.getByRole("button", { name: "Board" }));
    expect(await screen.findByTestId("task-board")).toBeInTheDocument();
    expect(await screen.findByText("Close the quarter")).toBeInTheDocument();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("says the list failed instead of showing an empty one", async () => {
    tasksStatus = 500;
    view();
    expect(await screen.findByTestId("work-error")).toBeInTheDocument();
    expect(screen.queryByText("Nothing here")).toBeNull();
  });
});

describe("WorkView: saved views", () => {
  beforeEach(() => window.history.replaceState(null, "", "/?v=work&tab=views"));

  it("lists the person's own and the shared ones, and finds one by name", async () => {
    view();
    expect(await screen.findByTestId("saved-view-v1")).toHaveTextContent("Only you");
    expect(within(screen.getByRole("region", { name: "Shared with you" })).getByTestId("saved-view-v2")).toHaveTextContent(
      "From Bob",
    );
    fireEvent.change(screen.getByLabelText("Search saved views"), { target: { value: "new" } });
    expect(screen.queryByTestId("saved-view-v1")).toBeNull();
    expect(screen.getByTestId("saved-view-v2")).toBeInTheDocument();
  });

  it("opens one at its own address, and comes back to the list as it was", async () => {
    view();
    fireEvent.change(await screen.findByLabelText("Search saved views"), { target: { value: "open" } });
    fireEvent.click(await screen.findByTestId("saved-view-v1"));
    expect(window.location.search).toBe("?v=work&tab=views&view=v1");
    expect(await screen.findByTestId("view-pane")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Back to saved views" }));
    expect(window.location.search).toBe("?v=work&tab=views");
    expect(screen.queryByTestId("view-pane")).toBeNull();
    expect(screen.getByLabelText("Search saved views")).toHaveValue("open");
  });

  it("is what the assistant is told is on screen only while Work is", async () => {
    window.history.replaceState(null, "", "/?v=work&tab=views&view=v1");
    const { update } = view();
    await screen.findByTestId("view-pane");
    await waitFor(() => expect(screenContext()?.viewId).toBe("v1"));
    update({ visible: false });
    expect(screenContext()).toBeUndefined();
  });

  it("says what to do when there are none, when they fail and when the role may not", async () => {
    saved = [];
    const none = view();
    expect(await screen.findByText("No saved views yet")).toBeInTheDocument();
    none.unmount();
    savedStatus = 500;
    const failed = view();
    expect(await screen.findByTestId("work-error")).toHaveTextContent("Saved views could not be loaded");
    failed.unmount();
    savedStatus = 403;
    view();
    expect(await screen.findByText("Your role cannot use saved views")).toBeInTheDocument();
  });
});

describe("WorkView: goals and sales", () => {
  beforeEach(() => {
    session.role = "admin";
  });

  it("hosts them under the one tab bar, with no second title", async () => {
    view();
    await screen.findByTestId(`workspace-${REPORT_ID}`);
    openTab("goals");
    expect(await screen.findByLabelText("Search goals")).toBeInTheDocument();
    expect(window.location.search).toBe("?v=work&tab=goals");
    openTab("sales");
    expect(await screen.findByLabelText("Search prospects")).toBeInTheDocument();
    expect(screen.queryByTestId("page-header")).toBeNull();
  });

  it("keeps the new-goal form out of the way until asked", async () => {
    window.history.replaceState(null, "", "/?v=work&tab=goals");
    view();
    const button = await screen.findByRole("button", { name: "New goal" });
    expect(screen.queryByLabelText("Objective")).toBeNull();
    fireEvent.click(button);
    expect(screen.getByLabelText("Objective")).toBeInTheDocument();
  });
});
