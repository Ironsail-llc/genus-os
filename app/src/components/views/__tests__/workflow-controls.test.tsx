/**
 * Pausing, running and rescheduling a workflow from its row.
 *
 * The bridge in these tests keeps what was set, as the engine does. So a row is
 * judged by what it says once the answer is back, not by what was sent.
 */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AutomationsView } from "../automations-view";
import { WorkflowsSection } from "../automations/workflows-section";
import type { WorkflowState } from "@/lib/automations/workflow-state";

const NOW = "2026-06-15T12:00:00+00:00";
const ALICE = "11111111-1111-4111-8111-111111111111";
const BOB = "22222222-2222-4222-8222-222222222222";
const REPORT = "nightly-report"; // runs on a schedule
const ORDERS = "order-flow"; // runs on events

const BY_ALICE = { by: ALICE, by_name: "Alice", at: NOW };
const SHIPPED = { cron: "0 6 * * *", timezone: "America/New_York" };
const stamped = (s: { cron: string; timezone: string }) => ({
  cron: s.cron,
  timezone: s.timezone,
  stamp: `${s.cron} ${s.timezone}`,
});

function state(id: string, over: Partial<WorkflowState> = {}): WorkflowState {
  return {
    workflow_id: id,
    name: id,
    paused: null,
    resumed: null,
    waiting: { count: 0, since: null },
    schedule:
      id === REPORT
        ? {
            ...stamped(SHIPPED),
            next_run: "2026-06-16T10:00:00+00:00",
            managed: false,
            set: null,
            shipped: SHIPPED,
          }
        : null,
    ...over,
  };
}

function reply(body: unknown, status = 200): Response {
  return { ok: status < 400, status, json: async () => body } as Response;
}

type Call = { method: string; path: string; body: unknown };

function mockBridge({
  rows = [state(REPORT), state(ORDERS)],
  listed = [REPORT, ORDERS],
  refuse = {},
  stateReply,
  started = { status: "started" },
}: {
  rows?: WorkflowState[];
  listed?: string[];
  refuse?: Record<string, [number, string]>;
  stateReply?: () => Response;
  started?: { status: string; error_message?: string | null };
} = {}) {
  const calls: Call[] = [];
  const held = new Map(rows.map((row) => [row.workflow_id, structuredClone(row)]));
  const runs: Record<string, unknown>[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (!url.startsWith("/api/bridge/api/workflows")) return reply({ automations: [] });
    const path = url.slice("/api/bridge/api/workflows".length);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, path, body });
    if (path === "") {
      return reply(listed.map((workflow_id) => ({ workflow_id, runs: runs.length, failures: 0 })));
    }
    if (path === "/state") {
      return stateReply?.() ?? reply({ workflows: [...held.values()], you: ALICE });
    }
    const [, id, action] = path.split("/");
    if (action === "runs") return reply(runs);
    const refusal = refuse[`${method} ${action}`];
    if (refusal) return reply({ detail: refusal[1] }, refusal[0]);
    const row = held.get(id)!;
    if (action === "pause") Object.assign(row, { paused: { ...BY_ALICE, reason: "" }, resumed: null });
    if (action === "resume") Object.assign(row, { paused: null, resumed: BY_ALICE });
    if (action === "run") {
      runs.unshift({
        id: "run-1",
        workflow_id: id,
        status: "running",
        trigger_type: "manual",
        started_at: NOW,
        started_by: ALICE,
        started_by_name: "Alice",
      });
      return reply({ ...started, run_id: "run-1" });
    }
    if (action === "schedule") {
      const set = method === "PUT";
      const now = row.schedule!;
      if (body.written_from !== now.stamp) {
        return reply({ detail: `the schedule is now ${now.cron} (${now.timezone})` }, 409);
      }
      row.schedule = { ...now, ...stamped(set ? body : SHIPPED), set: set ? BY_ALICE : null };
    }
    return reply(row);
  });
  vi.stubGlobal("fetch", fetchMock);
  const changes = () => calls.filter((call) => call.method !== "GET");
  const reads = (path: string) => calls.filter((c) => c.method === "GET" && c.path === path).length;
  return { calls, changes, reads, held };
}

async function rowOf(id: string) {
  const row = await screen.findByTestId(`workflow-row-${id}`);
  await waitFor(() => expect(within(row).getByRole("button", { name: "Run now" })).toBeTruthy());
  return row;
}

const button = (row: HTMLElement, name: string) =>
  within(row).getByRole("button", { name }) as HTMLButtonElement;

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.setSystemTime(new Date(NOW));
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("a paused workflow", () => {
  it("says who paused it, when, and how many events wait since when", async () => {
    const at = "2026-06-15T11:55:00+00:00";
    mockBridge({
      rows: [
        state(ORDERS, {
          paused: { ...BY_ALICE, at, reason: "" },
          waiting: { count: 3, since: at },
        }),
      ],
    });
    render(<WorkflowsSection visible canWrite />);
    const row = await rowOf(ORDERS);
    expect(row.textContent).toContain("Paused by you, 5 minutes ago");
    expect(row.textContent).toMatch(/3 waiting since .*2026/);
    // Not "one after another": a workflow may run several at a time.
    expect(row.textContent).toContain("Events that arrive wait and run once it is resumed.");
    expect(button(row, "Resume").disabled).toBe(false);
    expect(within(row).queryByRole("button", { name: "Pause" })).toBeNull();
    expect(button(row, "Run now").disabled).toBe(true);
  });

  it("names another person, or says it was an administrator when there is no name", async () => {
    mockBridge({
      rows: [
        state(ORDERS, { paused: { by: BOB, by_name: "Bob", at: NOW, reason: "" } }),
        state(REPORT, { paused: { by: "someone-else", by_name: "", at: NOW, reason: "" } }),
      ],
    });
    render(<WorkflowsSection visible canWrite />);
    expect((await rowOf(ORDERS)).textContent).toContain("Paused by Bob, just now");
    expect((await rowOf(REPORT)).textContent).toContain("Paused by an administrator, just now");
  });

  it("reads as past when the browser's clock is behind the server's", async () => {
    const at = "2026-06-15T12:00:40+00:00";
    mockBridge({ rows: [state(ORDERS, { paused: { ...BY_ALICE, at, reason: "" } })] });
    render(<WorkflowsSection visible canWrite />);
    expect((await rowOf(ORDERS)).textContent).toContain("Paused by you, just now");
  });

  it("says that a scheduled time that passes meanwhile is not made up", async () => {
    const paused = { ...BY_ALICE, reason: "" };
    mockBridge({ rows: [state(REPORT, { paused }), state(ORDERS, { paused })] });
    render(<WorkflowsSection visible canWrite />);
    expect((await rowOf(REPORT)).textContent).toMatch(/scheduled time .* is not made up/);
    expect((await rowOf(REPORT)).textContent).not.toContain("Next run");
    expect((await rowOf(ORDERS)).textContent).not.toMatch(/scheduled time/);
  });

  it("shows the engine's own reason when the engine holds it", async () => {
    const reason = "whether it is paused could not be read, so it is held";
    mockBridge({ rows: [state(ORDERS, { paused: { by: "", by_name: "", at: "", reason } })] });
    render(<WorkflowsSection visible canWrite />);
    const row = await rowOf(ORDERS);
    expect(row.textContent).toContain(reason);
    expect(row.textContent).not.toContain("Paused by");
  });
});

describe("Pause and Resume", () => {
  it("pauses the workflow, and the row says so", async () => {
    const bridge = mockBridge();
    render(<WorkflowsSection visible canWrite />);
    const row = await rowOf(ORDERS);
    fireEvent.click(button(row, "Pause"));
    await waitFor(() => expect(row.textContent).toContain("Paused by you, just now"));
    expect(bridge.changes()).toEqual([
      { method: "POST", path: `/${ORDERS}/pause`, body: undefined },
    ]);
    expect((await rowOf(REPORT)).textContent).not.toContain("Paused");
  });

  it("resumes it, and follows the waiting events until none is left", async () => {
    const paused = { ...BY_ALICE, reason: "" };
    const waiting = { count: 3, since: NOW };
    const bridge = mockBridge({ rows: [state(ORDERS, { paused, waiting })] });
    render(<WorkflowsSection visible canWrite />);
    const row = await rowOf(ORDERS);
    fireEvent.click(button(row, "Resume"));
    await waitFor(() => expect(row.textContent).toContain("Resumed by you, just now"));
    const count = () => within(row).queryByTestId(`workflow-waiting-${ORDERS}`);
    expect(count()?.textContent).toContain("3 waiting");

    bridge.held.get(ORDERS)!.waiting = { count: 0, since: null };
    await vi.advanceTimersByTimeAsync(6_000); // well before the page's usual minute
    await waitFor(() => expect(count()).toBeNull());
  });

  it("says when it is not known how many events wait", async () => {
    mockBridge({ rows: [state(ORDERS, { waiting: null })] });
    render(<WorkflowsSection visible canWrite />);
    expect((await rowOf(ORDERS)).textContent).toMatch(/how many events wait is not known/i);
  });
});

describe("Run now", () => {
  it("starts one run, and the run list says who started it", async () => {
    const bridge = mockBridge();
    render(<WorkflowsSection visible canWrite />);
    const row = await rowOf(ORDERS);
    fireEvent.click(button(row, "Run now"));
    fireEvent.click(await within(row).findByRole("button", { name: "Runs" }));
    const run = await within(row).findByTestId("workflow-run-run-1");
    expect(run.textContent).toContain("started by you");
    expect(bridge.changes()).toEqual([{ method: "POST", path: `/${ORDERS}/run`, body: undefined }]);
  });

  it.each([
    ["the event names no order", "The run failed: the event names no order"],
    [null, "The run failed. It is listed under Runs."],
  ])("says why a run failed at once: %s", async (error_message, said) => {
    mockBridge({ started: { status: "failed", error_message } });
    render(<WorkflowsSection visible canWrite />);
    const row = await rowOf(ORDERS);
    fireEvent.click(button(row, "Run now"));
    expect(await within(row).findByText(said)).toBeTruthy();
  });

  it("shows the reason when the engine refuses, and reads the row again", async () => {
    const bridge = mockBridge({
      refuse: { "POST run": [409, "This workflow is paused. Resume it to run it."] },
    });
    render(<WorkflowsSection visible canWrite />);
    const row = await rowOf(ORDERS);
    const before = bridge.reads("/state");
    fireEvent.click(button(row, "Run now"));
    expect(await within(row).findByText("This workflow is paused. Resume it to run it.")).toBeTruthy();
    await waitFor(() => expect(bridge.reads("/state")).toBeGreaterThan(before));
  });
});

describe("the schedule", () => {
  it("is shown in words with its time zone and the engine's next run", async () => {
    mockBridge();
    render(<WorkflowsSection visible canWrite />);
    const row = await rowOf(REPORT);
    expect(row.textContent).toMatch(/06:00 AM/);
    expect(row.textContent).toContain("America/New_York");
    expect(row.textContent).toContain("Next run in 22 hours");
    expect((await rowOf(ORDERS)).textContent).not.toContain("Next run");
  });

  it("takes another one, says who set it, and goes back to the shipped one", async () => {
    const bridge = mockBridge();
    render(<WorkflowsSection visible canWrite />);
    const row = await rowOf(REPORT);
    fireEvent.click(button(row, "Schedule"));
    fireEvent.change(within(row).getByLabelText(/^Cron/), { target: { value: "30 14 * * *" } });
    fireEvent.change(within(row).getByLabelText(/^Time zone/), {
      target: { value: "Europe/London" },
    });
    fireEvent.click(button(row, "Save schedule"));
    await waitFor(() => expect(row.textContent).toMatch(/02:30 PM/));
    expect(row.textContent).toContain("Set by you, just now");
    expect(row.textContent).toMatch(/Shipped with: At 06:00 AM/);
    expect(within(row).queryByLabelText(/^Cron/)).toBeNull();

    fireEvent.click(button(row, "Schedule"));
    fireEvent.click(button(row, "Back to the shipped schedule"));
    await waitFor(() => expect(row.textContent).not.toContain("Set by"));
    expect(row.textContent).toMatch(/06:00 AM/);
    expect(bridge.changes()).toEqual([
      {
        method: "PUT",
        path: `/${REPORT}/schedule`,
        body: {
          cron: "30 14 * * *",
          timezone: "Europe/London",
          written_from: "0 6 * * * America/New_York",
        },
      },
      {
        method: "DELETE",
        path: `/${REPORT}/schedule`,
        body: { written_from: "30 14 * * * Europe/London" },
      },
    ]);
  });

  it("is not saved over one that somebody else set while the form was open", async () => {
    const bridge = mockBridge();
    const { rerender } = render(<WorkflowsSection visible canWrite refreshed={0} />);
    const row = await rowOf(REPORT);
    fireEvent.click(button(row, "Schedule"));
    fireEvent.change(within(row).getByLabelText(/^Cron/), { target: { value: "0 7 * * *" } });

    const held = bridge.held.get(REPORT)!;
    const bobs = stamped({ cron: "0 9 * * *", timezone: "UTC" });
    held.schedule = { ...held.schedule!, ...bobs, set: { by: BOB, by_name: "Bob", at: NOW } };
    rerender(<WorkflowsSection visible canWrite refreshed={1} />);
    await waitFor(() => expect(row.textContent).toContain("Set by Bob"));

    fireEvent.click(button(row, "Save schedule"));
    expect(await within(row).findByText("the schedule is now 0 9 * * * (UTC)")).toBeTruthy();
    expect(row.textContent).toContain("Set by Bob");

    fireEvent.click(button(row, "Schedule"));
    fireEvent.click(button(row, "Schedule"));
    const cron = within(row).getByLabelText(/^Cron/) as HTMLInputElement;
    expect(cron.value).toBe("0 9 * * *");
    fireEvent.change(cron, { target: { value: "0 7 * * *" } });
    fireEvent.click(button(row, "Save schedule"));
    await waitFor(() => expect(row.textContent).toContain("Set by you"));
  });

  it("does not send one the scheduler would refuse, and keeps the form on a refusal", async () => {
    const bridge = mockBridge({
      refuse: { "PUT schedule": [422, "'Mars/Base' is not a time zone"] },
    });
    render(<WorkflowsSection visible canWrite />);
    const row = await rowOf(REPORT);
    fireEvent.click(button(row, "Schedule"));
    const cron = within(row).getByLabelText(/^Cron/);
    // The engine says when it runs next, once it is saved: the two can differ.
    expect(cron.closest("form")!.textContent).toContain("At 06:00 AM");
    expect(cron.closest("form")!.textContent).not.toMatch(/next/i);
    fireEvent.change(cron, { target: { value: "0 25 * * *" } });
    expect(button(row, "Save schedule").disabled).toBe(true);
    expect(bridge.changes()).toEqual([]);

    fireEvent.change(cron, { target: { value: "0 7 * * *" } });
    fireEvent.click(button(row, "Save schedule"));
    expect(await within(row).findByText("'Mars/Base' is not a time zone")).toBeTruthy();
    expect((within(row).getByLabelText(/^Cron/) as HTMLInputElement).value).toBe("0 7 * * *");
  });

  it("cannot be given to a workflow without one, or changed when the deployment sets it", async () => {
    const managed = { ...state(REPORT).schedule!, managed: true };
    mockBridge({ rows: [state(ORDERS), state(REPORT, { schedule: managed })] });
    render(<WorkflowsSection visible canWrite />);
    expect(within(await rowOf(ORDERS)).queryByRole("button", { name: "Schedule" })).toBeNull();
    const row = await rowOf(REPORT);
    expect(within(row).queryByRole("button", { name: "Schedule" })).toBeNull();
    expect(row.textContent).toMatch(/set by the deployment/);
  });
});

describe("what the list shows around it", () => {
  it("a workflow that only the engine knows is listed too, as never run", async () => {
    mockBridge({ listed: [ORDERS] });
    render(<WorkflowsSection visible canWrite />);
    const row = await rowOf(REPORT);
    expect(row.textContent).toContain("never run");
    expect(screen.getByTestId("workflows-section").textContent).toContain("2 defined or run");
  });

  it("stays when the engine does not answer, and says what is missing", async () => {
    mockBridge({ stateReply: () => reply({ detail: "the engine did not answer" }, 502) });
    render(<WorkflowsSection visible canWrite />);
    const row = await screen.findByTestId(`workflow-row-${ORDERS}`);
    const missing = await screen.findByTestId("workflows-state-error");
    expect(missing.textContent).toContain("the engine did not answer");
    expect(within(row).queryByRole("button", { name: "Pause" })).toBeNull();
  });

  it("a member sees no buttons, and what is set is not even asked for", async () => {
    const bridge = mockBridge();
    render(<WorkflowsSection visible canWrite={false} />);
    const row = await screen.findByTestId(`workflow-row-${REPORT}`);
    for (const name of ["Pause", "Resume", "Run now", "Schedule"]) {
      expect(within(row).queryByRole("button", { name })).toBeNull();
    }
    expect(bridge.reads("/state")).toBe(0);
  });
});

describe("on the Automations page", () => {
  it.each([
    ["owner", 1],
    ["admin", 1],
    ["member", 0],
  ])("an %s asks for what is set %i time(s)", async (role, times) => {
    const bridge = mockBridge();
    render(<AutomationsView visible role={role} />);
    await screen.findByTestId(`workflow-row-${ORDERS}`);
    expect(bridge.reads("/state")).toBe(times);
  });

  it("Refresh reads the workflows and what is set again", async () => {
    const bridge = mockBridge();
    render(<AutomationsView visible role="owner" />);
    await rowOf(ORDERS);
    fireEvent.click(screen.getByTestId("automations-refresh"));
    await waitFor(() => expect(bridge.reads("/state")).toBe(2));
    await waitFor(() => expect(bridge.reads("")).toBe(2));
  });
});
