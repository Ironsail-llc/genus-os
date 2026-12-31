import { fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useVisualState, VisualStateProvider } from "@/hooks/use-visual-state";
import { withClient } from "@/components/rooms/__tests__/controls-harness";
import { mockViews, savedView, TASK_SPEC, tasks } from "@/lib/views/__tests__/fixtures";
import { LiveCanvas } from "../live-canvas";

vi.mock("@/lib/event-bus/use-event-stream", () => ({ useEventStream: () => ({ events: [] }) }));
afterEach(() => vi.unstubAllGlobals());

function Agent() {
  const { showView } = useVisualState();
  return (
    <>
      <button onClick={() => showView({ viewId: "v1", rev: 1, title: "Open tasks" })}>show</button>
      <button onClick={() => showView({ viewId: "v1", rev: 2, title: "Late tasks" })}>change</button>
    </>
  );
}

describe("LiveCanvas with a stored view", () => {
  it("draws it live and changes it in place", async () => {
    let answer = savedView();
    mockViews({ "GET /v1": () => answer, "POST /query": tasks() });
    withClient(<VisualStateProvider><Agent /><LiveCanvas /></VisualStateProvider>);
    fireEvent.click(screen.getByText("show"));
    const table = await screen.findByTestId("live-table");
    expect(await screen.findByRole("button", { name: "Task 1" })).toBeInTheDocument();
    answer = savedView({ rev: 2, title: "Late tasks", spec: { ...TASK_SPEC, title: "Late tasks" } });
    fireEvent.click(screen.getByText("change"));
    expect(await screen.findByRole("heading", { name: "Late tasks" })).toBeInTheDocument();
    expect(screen.getByTestId("live-table")).toBe(table);
  });

  it("offers saved views from any page", async () => {
    mockViews({ "GET": { views: [savedView({ state: "saved" })] }, "GET /v1": savedView(), "POST /query": tasks() });
    withClient(<VisualStateProvider><LiveCanvas /></VisualStateProvider>);
    fireEvent.click(await screen.findByTestId("views-menu"));
    fireEvent.click(await screen.findByRole("button", { name: /Open tasks/ }));
    expect(await screen.findByTestId("view-pane")).toBeInTheDocument();
  });
});
