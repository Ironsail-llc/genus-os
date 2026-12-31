/**
 * useTasks through the shared data layer: the shell's live reader and the
 * home metrics' plain reader share one list_tasks request, an optimistic write
 * shows in every reader at once, and an abandoned request is aborted.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

const stream = vi.hoisted(() => ({ events: [] as Array<{ id: string; type: string }> }));
vi.mock("@/lib/event-bus/use-event-stream", () => ({
  useEventStream: () => ({ events: stream.events, connected: false, synced: false }),
}));

import { useTasks } from "../use-tasks";

function Reader({ id, live }: { id: string; live?: boolean }) {
  const { tasks, approveTask } = useTasks({ live });
  return (
    <>
      <span data-testid={id}>{tasks.map((t) => `${t.id}:${t.status}`).join(",")}</span>
      <button data-testid={`${id}-approve`} onClick={() => void approveTask("1", "looks good")} />
    </>
  );
}

function withClient(children: ReactNode) {
  const client = new QueryClient();
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

const signals: AbortSignal[] = [];

/** A server with one task in review, which it moves to done when it is approved. */
function mockTasks(pending = false) {
  let status = "REVIEW";
  const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.signal) signals.push(init.signal);
    const body = JSON.parse(String(init?.body ?? "{}")) as { tool?: string };
    if (body.tool === "list_tasks" && pending) return new Promise<Response>(() => {});
    if (body.tool === "list_tasks") {
      return {
        ok: true,
        status: 200,
        json: async () => ({ data: { tasks: [{ id: "1", title: "One", status }] } }),
      } as Response;
    }
    if (body.tool === "approve_task") status = "DONE";
    return { ok: true, status: 200, json: async () => ({}) } as Response;
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function listCalls(fetchMock: ReturnType<typeof mockTasks>) {
  return fetchMock.mock.calls.filter(
    ([, init]) => JSON.parse(String(init?.body ?? "{}")).tool === "list_tasks"
  ).length;
}

afterEach(() => {
  signals.length = 0;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("useTasks — shared data layer", () => {
  it("sends one list_tasks request for a live and a plain reader under one client", async () => {
    const fetchMock = mockTasks();
    render(withClient(<><Reader id="shell" live /><Reader id="home" /><Reader id="dash" /></>));
    await waitFor(() => expect(screen.getByTestId("dash").textContent).toBe("1:REVIEW"));
    expect(screen.getByTestId("shell").textContent).toBe("1:REVIEW");
    expect(listCalls(fetchMock)).toBe(1);
  });

  it("shows an optimistic approval in every reader at once", async () => {
    mockTasks();
    render(withClient(<><Reader id="shell" live /><Reader id="home" /></>));
    await waitFor(() => expect(screen.getByTestId("home").textContent).toBe("1:REVIEW"));
    fireEvent.click(screen.getByTestId("shell-approve"));
    // The cache notifies its readers on the next tick, all in one batch.
    await waitFor(() => expect(screen.getByTestId("shell").textContent).toBe("1:DONE"));
    expect(screen.getByTestId("home").textContent).toBe("1:DONE");
  });

  it("asks for open tasks and a higher limit only when told to", async () => {
    const fetchMock = mockTasks();
    function Wide() {
      useTasks({ openOnly: true, limit: 500 });
      return null;
    }
    render(withClient(<><Reader id="plain" /><Wide /></>));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const sent = fetchMock.mock.calls.map(([, init]) => JSON.parse(String(init?.body)).params);
    expect(sent).toEqual([{ limit: "100" }, { excludeResolved: "true", limit: "500" }]);
  });

  it("names the task to resolve the way the action route reads it", async () => {
    const fetchMock = mockTasks();
    function Resolver() {
      const { resolveTask } = useTasks();
      return <button onClick={() => void resolveTask("1", "Paid")}>Resolve</button>;
    }
    render(withClient(<Resolver />));
    fireEvent.click(screen.getByText("Resolve"));
    const sent = fetchMock.mock.calls.map(([, init]) => JSON.parse(String(init?.body)));
    expect(sent).toContainEqual({ tool: "resolve_task", params: { task_id: "1", resolution: "Paid" } });
  });

  it("reads every task list again after a write, whichever one made it", async () => {
    const fetchMock = mockTasks();
    function Wide() {
      useTasks({ openOnly: true, limit: 500 });
      return null;
    }
    render(withClient(<><Reader id="plain" /><Wide /></>));
    const lists = () =>
      fetchMock.mock.calls
        .map(([, init]) => JSON.parse(String(init?.body)))
        .filter((body) => body.tool === "list_tasks")
        .map((body) => body.params.limit);
    await waitFor(() => expect(lists()).toEqual(["100", "500"]));
    await waitFor(() => expect(screen.getByTestId("plain")).toHaveTextContent("1:REVIEW"));
    fireEvent.click(screen.getByTestId("plain-approve"));
    await waitFor(() => expect(lists().slice(2).sort()).toEqual(["100", "500"]));
  });

  it.each(["task.approved", "task.rejected"])("reads the list again on %s", async (type) => {
    const fetchMock = mockTasks();
    const client = new QueryClient();
    const ui = () => <QueryClientProvider client={client}><Reader id="live" live /></QueryClientProvider>;
    const { rerender } = render(ui());
    await waitFor(() => expect(screen.getByTestId("live")).toHaveTextContent("1:REVIEW"));
    const before = fetchMock.mock.calls.length;
    stream.events = [{ id: "e1", type }];
    rerender(ui());
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(before));
    stream.events = [];
  });

  it("aborts the request in flight when the last reader unmounts", async () => {
    mockTasks(true);
    const { unmount } = render(withClient(<Reader id="home" />));
    await waitFor(() => expect(signals).toHaveLength(1));
    unmount();
    await waitFor(() => expect(signals[0].aborted).toBe(true));
  });
});
