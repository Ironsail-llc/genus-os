import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GoalsView } from "@/components/views/goals-view";

const goal = {
  id: "g1", objective: "Deliver report", success_criteria: ["Receipt verified"],
  kind: "long", mode: "finite", status: "waiting", version: 4, parent_goal_id: null,
  checkpoint: "Report sent", next_action: "Verify receipt", blocker: "",
  ready_at: "2030-01-01T00:00:00Z", tokens_used: 42, token_budget: 1000000, cost_usd: 0.02,
  cost_budget_usd: 5, attempts: 3, max_attempts: 50, deadline_at: "2030-02-01T00:00:00Z",
  evidence: [], wait: { reason: "Waiting for reply" }, assessment: null,
  tasks: [{ id: "t1", title: "Send report", status: "DONE" }], runs: [], history: [],
};
const response = (body: unknown, ok = true) => Promise.resolve({ ok, json: async () => body });
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("GoalsView", () => {
  it("shows waiting goals, linked tasks and pause controls", async () => {
    const fetch = vi.fn((_path: string, options?: RequestInit) => {
      if (options?.method === "PATCH") return response({ goal: { ...goal, status: "paused", version: 5 } });
      return _path.endsWith("/g1") ? response({ goal }) : response({ goals: [goal], enabled: true });
    });
    vi.stubGlobal("fetch", fetch);
    render(<GoalsView visible />);
    fireEvent.click(await screen.findByRole("button", { name: /Deliver report/ }));
    expect(await screen.findByText("Send report · DONE")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/bridge/api/goals/g1", expect.objectContaining({
      method: "PATCH", body: JSON.stringify({ action: "pause", version: 4 }),
    })));
  });

  it("creates an ongoing goal with explicit criteria", async () => {
    const fetch = vi.fn((_path: string, options?: RequestInit) => options?.method === "POST"
      ? response({ goal }) : response({ goals: [], enabled: false }));
    vi.stubGlobal("fetch", fetch);
    render(<GoalsView visible />);
    fireEvent.change(screen.getByLabelText("Objective"), { target: { value: "Keep reports current" } });
    fireEvent.change(screen.getByLabelText("Success criteria, one per line"), { target: { value: "Updated daily\nReceipt verified" } });
    fireEvent.change(screen.getByLabelText(/Goal type/), { target: { value: "long" } });
    fireEvent.click(screen.getByLabelText("Ongoing target"));
    fireEvent.click(screen.getByRole("button", { name: "Set goal" }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/bridge/api/goals", expect.objectContaining({
      method: "POST", body: expect.stringContaining('"mode":"ongoing"'),
    })));
  });

  it("surfaces stale update errors instead of claiming success", async () => {
    vi.stubGlobal("fetch", vi.fn((path: string, options?: RequestInit) => options?.method === "PATCH"
      ? response({ detail: "stale goal version; reload before updating" }, false)
      : path.endsWith("/g1") ? response({ goal }) : response({ goals: [goal], enabled: true })));
    render(<GoalsView visible />);
    fireEvent.click(await screen.findByRole("button", { name: /Deliver report/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("stale goal version");
  });

  it("removes token budget controls and displays optional monetary USD budget with Unlimited default", async () => {
    const unlimitedGoal = {
      ...goal,
      id: "g-unbounded",
      status: "queued" as const,
      token_budget: 1000000,
      tokens_used: 4200,
      cost_usd: 0.025,
      cost_budget_usd: null,
      max_attempts: null,
      deadline_at: null,
    };
    const fetch = vi.fn((path: string, options?: RequestInit) => {
      if (options?.method === "POST") return response({ goal: unlimitedGoal });
      return path.endsWith("/g-unbounded")
        ? response({ goal: unlimitedGoal })
        : response({ goals: [unlimitedGoal], enabled: true });
    });
    vi.stubGlobal("fetch", fetch);
    render(<GoalsView visible />);

    expect(screen.queryByLabelText(/Token budget/i)).not.toBeInTheDocument();
    expect(screen.getByLabelText(/Monetary budget \(USD\)/i)).toHaveAttribute("placeholder", "Unlimited");

    fireEvent.click(await screen.findByRole("button", { name: /Deliver report/ }));
    const details = await screen.findByRole("region", { name: "Goal details" });
    expect(details).toHaveTextContent("Budget: Unlimited");
    expect(details).toHaveTextContent("$0.0250 spent");
    expect(details).toHaveTextContent("4,200 tokens");
    expect(details).not.toHaveTextContent("/ 1,000,000");
  });

  it("supports setting a monetary USD budget or clearing it to unlimited on resume", async () => {
    const blockedGoal = {
      ...goal,
      id: "g-blocked",
      status: "blocked" as const,
      version: 9,
      blocker: "cost ceiling reached ($5.00/$5.00)",
      cost_usd: 5.0,
      cost_budget_usd: 5.0,
    };
    const fetch = vi.fn((path: string, options?: RequestInit) => {
      if (options?.method === "PATCH") {
        return response({ goal: { ...blockedGoal, status: "queued", version: 10, cost_budget_usd: null } });
      }
      return path.endsWith("/g-blocked")
        ? response({ goal: blockedGoal })
        : response({ goals: [blockedGoal], enabled: true });
    });
    vi.stubGlobal("fetch", fetch);
    render(<GoalsView visible />);

    fireEvent.click(await screen.findByRole("button", { name: /Deliver report/ }));
    await screen.findByRole("region", { name: "Goal details" });
    expect(screen.queryByLabelText(/token budget/i)).not.toBeInTheDocument();

    // Editing to $5,000 sends cost_budget_usd: 5000
    fireEvent.change(screen.getByLabelText(/Update monetary budget \(USD\)/i), { target: { value: "5000" } });
    fireEvent.click(screen.getByRole("button", { name: /Resume/i }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/bridge/api/goals/g-blocked", expect.objectContaining({
      method: "PATCH",
      body: JSON.stringify({ action: "resume", version: 9, cost_budget_usd: 5000 }),
    })));
  });

  it("allows clearing monetary budget to Unlimited when resuming a blocked goal", async () => {
    const blockedGoal = {
      ...goal,
      id: "g-clear",
      status: "blocked" as const,
      version: 9,
      blocker: "cost ceiling reached ($5.00/$5.00)",
      cost_usd: 5.0,
      cost_budget_usd: 5.0,
    };
    const fetch = vi.fn((path: string, options?: RequestInit) => {
      if (options?.method === "PATCH") {
        return response({ goal: { ...blockedGoal, status: "queued", version: 10, cost_budget_usd: null } });
      }
      return path.endsWith("/g-clear")
        ? response({ goal: blockedGoal })
        : response({ goals: [blockedGoal], enabled: true });
    });
    vi.stubGlobal("fetch", fetch);
    render(<GoalsView visible />);

    fireEvent.click(await screen.findByRole("button", { name: /Deliver report/ }));
    await screen.findByRole("region", { name: "Goal details" });
    fireEvent.click(screen.getByLabelText(/Unlimited \(clear monetary budget\)/i));
    fireEvent.click(screen.getByRole("button", { name: /Resume/i }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/bridge/api/goals/g-clear", expect.objectContaining({
      method: "PATCH",
      body: JSON.stringify({ action: "resume", version: 9, cost_budget_usd: null }),
    })));
  });

  it("provides an optional Require human review before completion checkbox defaulted unchecked", async () => {
    const fetch = vi.fn((_path: string, options?: RequestInit) => options?.method === "POST"
      ? response({ goal }) : response({ goals: [], enabled: true }));
    vi.stubGlobal("fetch", fetch);
    render(<GoalsView visible />);

    const checkbox = screen.getByLabelText("Require human review before completion") as HTMLInputElement;
    expect(checkbox.checked).toBe(false);

    fireEvent.change(screen.getByLabelText("Objective"), { target: { value: "Ship feature" } });
    fireEvent.change(screen.getByLabelText("Success criteria, one per line"), { target: { value: "Tests pass" } });
    fireEvent.click(checkbox);
    expect(checkbox.checked).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Set goal" }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/bridge/api/goals", expect.objectContaining({
      method: "POST", body: expect.stringContaining('"human_review":true'),
    })));
  });

  it("shows a Recovery needed badge, pending external action count, and Mark reconciled button when recovery_required is true", async () => {
    const recoveringGoal = {
      ...goal,
      id: "g-recover",
      status: "queued" as const,
      version: 6,
      recovery_required: true,
      action_evidence: { pending: 2, confirmed: 1 },
    };
    const reconciledGoal = {
      ...recoveringGoal,
      version: 7,
      recovery_required: false,
      action_evidence: { pending: 0, confirmed: 1 },
    };
    let current = recoveringGoal;
    const fetch = vi.fn((path: string, options?: RequestInit) => {
      if (options?.method === "PATCH") {
        current = reconciledGoal;
        return response({ goal: reconciledGoal });
      }
      return path.endsWith("/g-recover")
        ? response({ goal: current })
        : response({ goals: [current], enabled: true });
    });
    vi.stubGlobal("fetch", fetch);
    render(<GoalsView visible />);

    const card = await screen.findByRole("button", { name: /Deliver report/ });
    expect(card).toHaveTextContent("Recovery needed");

    fireEvent.click(card);
    const details = await screen.findByRole("region", { name: "Goal details" });
    expect(details).toHaveTextContent("Recovery needed");
    expect(details).toHaveTextContent(/2 pending/i);

    fireEvent.click(screen.getByRole("button", { name: "Mark reconciled" }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/bridge/api/goals/g-recover", expect.objectContaining({
      method: "PATCH",
      body: JSON.stringify({ action: "reconciled", version: 6, note: "Reconciled by operator" }),
    })));
  });

  it("hides Recovery needed badge and Mark reconciled button when recovery_required is false", async () => {
    const healthyGoal = { ...goal, id: "g-healthy", recovery_required: false };
    const fetch = vi.fn((path: string) =>
      path.endsWith("/g-healthy")
        ? response({ goal: healthyGoal })
        : response({ goals: [healthyGoal], enabled: true })
    );
    vi.stubGlobal("fetch", fetch);
    render(<GoalsView visible />);

    fireEvent.click(await screen.findByRole("button", { name: /Deliver report/ }));
    await screen.findByRole("region", { name: "Goal details" });
    expect(screen.queryByText("Recovery needed")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Mark reconciled" })).not.toBeInTheDocument();
  });
});


it("refreshes selected goal progress and uses its latest version for controls", async () => {
  let poll: (() => void) | undefined;
  vi.spyOn(globalThis, "setInterval").mockImplementation((callback) => {
    poll = callback as () => void;
    return 1 as unknown as ReturnType<typeof setInterval>;
  });
  let current = goal;
  const fetch = vi.fn((path: string, options?: RequestInit) => options?.method === "PATCH"
    ? response({ goal: current })
    : path.endsWith("/g1") ? response({ goal: current }) : response({ goals: [current], enabled: true }));
  vi.stubGlobal("fetch", fetch);
  render(<GoalsView visible />);
  fireEvent.click(await screen.findByRole("button", { name: /Deliver report/ }));
  await screen.findByRole("button", { name: "Pause" });
  current = { ...goal, version: 7, checkpoint: "Receipt checked by live agent" };
  await act(async () => { poll?.(); });
  expect(await screen.findByText("Receipt checked by live agent")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Pause" }));
  await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/bridge/api/goals/g1", expect.objectContaining({
    method: "PATCH", body: JSON.stringify({ action: "pause", version: 7 }),
  })));
});
