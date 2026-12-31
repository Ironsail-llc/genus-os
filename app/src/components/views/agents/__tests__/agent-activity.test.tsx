import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import { AgentActivity } from "../agent-activity";

const reply = (body: unknown, status = 200) =>
  ({ ok: status < 400, status, json: async () => body }) as Response;

const RUNS = [
  { id: "r1", agent_id: "main", status: "completed", trigger_type: "cron", started_at: new Date().toISOString(), duration_ms: 1200 },
  { id: "r2", agent_id: "main", status: "failed", trigger_type: "webchat", started_at: null },
];

function renderActivity(fetchMock: ReturnType<typeof vi.fn>) {
  vi.stubGlobal("fetch", fetchMock);
  const onOpenRun = vi.fn();
  const view = render(<AgentActivity agentId="main" name="Main" onOpenRun={onOpenRun} />);
  return { onOpenRun, ...view };
}

afterEach(() => vi.unstubAllGlobals());

describe("AgentActivity", () => {
  it("lists this agent's latest runs and opens one", async () => {
    const fetchMock = vi.fn(async () => reply(RUNS));
    const { onOpenRun } = renderActivity(fetchMock);
    const row = await screen.findByTestId("agent-run-r1");
    expect(row).toHaveTextContent(/completed/i);
    expect(screen.getByTestId("agent-run-r2")).toHaveTextContent(/failed/i);
    const url = new URL(String((fetchMock.mock.calls as unknown[][])[0][0]), "http://localhost");
    expect(url.pathname).toBe("/api/bridge/api/runs");
    expect(url.searchParams.get("agent")).toBe("main");
    fireEvent.click(row);
    expect(onOpenRun).toHaveBeenCalledWith("r1");
  });

  it("says what an empty list means", async () => {
    renderActivity(vi.fn(async () => reply([])));
    expect(await screen.findByTestId("agent-activity-empty")).toHaveTextContent("has not run in the last 7 days");
  });

  it("tells somebody without access whom to ask, with no retry that cannot help", async () => {
    renderActivity(vi.fn(async () => reply({}, 403)));
    expect(await screen.findByTestId("agent-activity-no-access")).toHaveTextContent(/owner or admin/);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("offers to try again when the list could not be read", async () => {
    const fetchMock = vi.fn(async () => reply({}, 502));
    renderActivity(fetchMock);
    fetchMock.mockImplementation(async () => reply(RUNS));
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByTestId("agent-run-r1")).toBeInTheDocument());
  });
});
