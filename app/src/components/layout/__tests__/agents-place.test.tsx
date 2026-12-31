/** The Agents place: the team with each agent's activity beside it, automations and the marketplace. */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

vi.mock("@/components/views/agents-view", () => ({
  AgentsView: ({ onOpenActivity }: { onOpenActivity?: (a: { id: string; name: string }) => void }) => (
    <button onClick={() => onOpenActivity?.({ id: "main", name: "Main" })}>activity</button>
  ),
}));
vi.mock("@/components/views/agents/agent-activity", () => ({
  AgentActivity: ({ agentId, onOpenRun }: { agentId: string; onOpenRun: (id: string) => void }) => (
    <button onClick={() => onOpenRun("r1")}>runs of {agentId}</button>
  ),
}));

import { AgentsPlace } from "../places/agents-place";
import { ShellContext, type ShellValue } from "../places/shell-context";

function renderPlace(role = "owner") {
  const value = {
    route: { place: "agents", settingsPage: "providers" },
    navigate: vi.fn(),
    role,
    navContext: { rootAtHome: true },
    tabBadges: {},
    agents: { agents: [], summary: {}, isLoading: false },
  } as unknown as ShellValue;
  render(
    <ShellContext.Provider value={value}>
      <AgentsPlace visible />
    </ShellContext.Provider>,
  );
  return value;
}

describe("AgentsPlace", () => {
  it("joins the team, automations and the marketplace", () => {
    const { navigate } = renderPlace();
    expect(screen.getByRole("navigation", { name: "Agents" })).toHaveTextContent("TeamAutomationsMarketplace");
    fireEvent.click(screen.getByTestId("tab-automations"));
    expect(navigate).toHaveBeenCalledWith("agents", "automations");
  });

  it("opens one agent's activity beside the team, and a run from it", async () => {
    const { navigate } = renderPlace();
    fireEvent.click(await screen.findByText("activity"));
    fireEvent.click(await screen.findByText("runs of main"));
    expect(navigate).toHaveBeenCalledWith("admin", "runs", { run: "r1" });
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.queryByTestId("detail-panel")).toBeNull();
  });

  it("gives a member the team alone, without activity the bridge would refuse", async () => {
    renderPlace("member");
    // One tab is no choice, so no bar is drawn.
    expect(screen.queryByRole("navigation", { name: "Agents" })).toBeNull();
    fireEvent.click(await screen.findByText("activity"));
    expect(screen.queryByTestId("detail-panel")).toBeNull();
  });
});
