/**
 * Today: what the Chat place opens on. Built from what the shell already
 * reads, so it draws at once and asks no model for anything.
 */
import { describe, it, expect, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";

const health = vi.hoisted(() => ({ troubled: [] as { name: string; label?: string; status: string }[] }));
vi.mock("@/components/business/use-home-metrics", () => ({
  useHomeMetrics: () => ({ troubled: health.troubled, healthFailure: null }),
}));
const quick = vi.hoisted(() => ({ run: vi.fn(), failure: null as unknown }));
vi.mock("@/components/business/quick-actions", () => ({
  useQuickActions: () => ({
    actions: [{ label: "Contacts", icon: () => null }],
    failure: quick.failure,
    run: quick.run,
  }),
}));

import { ShellContext, type ShellValue } from "../places/shell-context";
import { TodayPanel } from "../today-panel";

const ROOM = "11111111-1111-4111-8111-111111111111";
const room = (id: string, title: string, lastActivityAt: string, extra = {}) => ({
  id, title, lastActivityAt, kind: "report", agentId: "main", paused: false, archived: false, unread: 0, ...extra,
});

function shell(overrides: Record<string, unknown> = {}): ShellValue {
  return {
    navigate: vi.fn(),
    openRoom: vi.fn(),
    role: "owner",
    navContext: {},
    reviewCount: 0,
    inbox: { items: [], count: 0, isLoading: false, error: null, refusedAsNonOperator: false },
    rooms: { rooms: [], available: true, isLoading: false, error: null },
    agents: { agents: [{ name: "Main", status: "healthy" }], summary: {}, isLoading: false, error: null },
    ...overrides,
  } as unknown as ShellValue;
}

function renderToday(value = shell(), props: Partial<React.ComponentProps<typeof TodayPanel>> = {}) {
  const onDraw = vi.fn();
  render(
    <ShellContext.Provider value={value}>
      <TodayPanel onDraw={onDraw} {...props} />
    </ShellContext.Provider>,
  );
  return { value, onDraw };
}

describe("TodayPanel", () => {
  it("greets the person by first name, and without one when the session has none", () => {
    renderToday(shell({ ownerName: "Alice" }));
    expect(screen.getByTestId("today-greeting")).toHaveTextContent(/^Good (morning|afternoon|evening), Alice$/);
    cleanup();
    renderToday();
    expect(screen.getByTestId("today-greeting")).toHaveTextContent(/^Good (morning|afternoon|evening)$/);
  });

  it("says so plainly when nothing needs you and everything runs", () => {
    renderToday();
    expect(screen.getByTestId("today-needs-you")).toHaveTextContent("Nothing is waiting on you");
    expect(screen.getByTestId("today-agents")).toHaveTextContent("No agent needs a look");
    expect(screen.getByTestId("today-workspaces")).toHaveTextContent("No workspaces yet");
  });

  it("lists what is waiting with its deadline, the real total, and the way in", () => {
    const items = [1, 2, 3, 4].map((n) => ({
      id: `q${n}`, kind: "question", question: `Question ${n}?`,
      expires_at: new Date(Date.now() + 2 * 3_600_000 + 60_000).toISOString(),
    }));
    const { value } = renderToday(shell({
      reviewCount: 2,
      inbox: { items, count: 7, isLoading: false, error: null, refusedAsNonOperator: false },
    }));
    const section = within(screen.getByTestId("today-needs-you"));
    expect(section.getByText("Question 1?")).toBeInTheDocument();
    expect(section.getAllByText("Due in 2 hours")).toHaveLength(3);
    expect(section.queryByText("Question 4?")).toBeNull();
    fireEvent.click(section.getByText("See all 7 in your inbox"));
    expect(value.navigate).toHaveBeenCalledWith("inbox");
    fireEvent.click(section.getByText("2 tasks to review"));
    expect(value.navigate).toHaveBeenCalledWith("work", "tasks");
  });

  it("never calls a queue it could not read empty", () => {
    renderToday(shell({
      inbox: { items: [], count: 0, isLoading: false, error: "Error 502", refusedAsNonOperator: false },
    }));
    const section = screen.getByTestId("today-needs-you");
    expect(section).not.toHaveTextContent("Nothing is waiting");
    expect(section).toHaveTextContent("Your inbox could not be read");
  });

  it("shows the latest workspaces first, without the archived, and opens one", () => {
    const { value } = renderToday(shell({
      rooms: {
        available: true, isLoading: false, error: null,
        rooms: [
          room("a", "Older", "2026-11-01T00:00:00Z"),
          room(ROOM, "Weekly sales", "2026-11-20T00:00:00Z", { unread: 2 }),
          room("c", "Gone", "2026-11-21T00:00:00Z", { archived: true }),
        ],
      },
    }));
    const rows = within(screen.getByTestId("today-workspaces")).getAllByRole("button");
    expect(rows[0]).toHaveTextContent("Weekly sales");
    expect(rows[0]).toHaveTextContent("2 new");
    expect(rows[1]).toHaveTextContent("Older");
    expect(screen.queryByText("Gone")).toBeNull();
    fireEvent.click(rows[0]);
    expect(value.openRoom).toHaveBeenCalledWith(ROOM);
  });

  it("says nothing about workspaces where nothing serves them", () => {
    renderToday(shell({ rooms: { rooms: [], available: false, isLoading: false, error: null } }));
    expect(screen.queryByTestId("today-workspaces")).toBeNull();
  });

  it("names the agents and services in trouble, worst first", () => {
    health.troubled = [{ name: "bridge", label: "Bridge", status: "unhealthy" }];
    const { value } = renderToday(shell({
      agents: {
        isLoading: false, error: null, summary: {},
        agents: [
          { name: "Fine", status: "healthy" },
          { name: "Slow", status: "degraded", statusSummary: "Took too long" },
          { name: "Broken", agentId: "broken", status: "failed", statusSummary: "Timed out twice" },
        ],
      },
    }));
    health.troubled = [];
    const rows = within(screen.getByTestId("today-agents")).getAllByRole("button");
    expect(rows.map((r) => r.textContent)).toEqual([
      expect.stringContaining("Broken"),
      expect.stringContaining("Slow"),
      expect.stringContaining("1 service needs a look"),
    ]);
    expect(rows[0]).toHaveTextContent("Timed out twice");
    fireEvent.click(rows[0]);
    expect(value.navigate).toHaveBeenCalledWith("agents", "team");
    fireEvent.click(rows[2]);
    expect(value.navigate).toHaveBeenCalledWith("admin", "health");
  });

  it("offers ready-made views, and a drawn one only on request", () => {
    const { onDraw } = renderToday();
    fireEvent.click(screen.getByText("Contacts"));
    expect(quick.run).toHaveBeenCalledTimes(1);
    expect(onDraw).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("canvas-draw-ai"));
    expect(onDraw).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("canvas-last-view")).toBeNull();
  });

  it("leads back to the last view when there is one", () => {
    const onLastView = vi.fn();
    renderToday(shell(), { onLastView });
    fireEvent.click(screen.getByTestId("canvas-last-view"));
    expect(onLastView).toHaveBeenCalledTimes(1);
  });
});
