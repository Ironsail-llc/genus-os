import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { withClient } from "@/components/rooms/__tests__/controls-harness";
import { mockViews, refusal, savedView, TASK_SPEC, tasks } from "@/lib/views/__tests__/fixtures";
import { ViewPane } from "../view-pane";

vi.mock("@/lib/event-bus/use-event-stream", () => ({ useEventStream: () => ({ events: [] }) }));
afterEach(() => vi.unstubAllGlobals());

const pane = (props: Partial<React.ComponentProps<typeof ViewPane>> = {}) => (
  <ViewPane viewId="v1" rev={1} title="Open tasks" onShow={vi.fn()} onClose={vi.fn()} {...props} />
);

describe("a stored view", () => {
  it("is changed in place when the assistant changes it: the screen never goes blank", async () => {
    let answer: unknown = savedView();
    mockViews({ "GET /v1": () => answer, "POST /query": tasks() });
    const { rerender } = withClient(pane());
    const table = await screen.findByTestId("live-table");
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Task 1" }));
    answer = savedView({ rev: 2, title: "Late tasks", spec: { ...TASK_SPEC, title: "Late tasks" } });
    rerender(pane({ rev: 2 }));
    expect(screen.getByTestId("live-table")).toBe(table);
    expect(await screen.findByRole("heading", { name: "Late tasks" })).toBeInTheDocument();
    expect(screen.getByTestId("live-table")).toBe(table);
    expect(screen.getByRole("checkbox", { name: "Select Task 1" })).toBeChecked();
  });

  it("is saved with what is on screen, at the revision it was read", async () => {
    const saved = savedView({ rev: 2, state: "saved", title: "Mine", visibility: "shared" });
    const onShow = vi.fn();
    const api = mockViews({ "GET /v1": savedView(), "POST /query": tasks(), "PUT /v1": saved });
    withClient(pane({ onShow }));
    fireEvent.click(await screen.findByRole("button", { name: "Owner" }));
    fireEvent.click(screen.getByRole("button", { name: "Save view" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "Name" }), { target: { value: "Mine" } });
    fireEvent.click(within(dialog).getByRole("checkbox"));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onShow).toHaveBeenCalledWith({ viewId: "v1", rev: 2, title: "Mine" }));
    const [body] = api.calls("PUT /v1");
    expect(body).toMatchObject({ expectedRev: 1, save: true, title: "Mine", visibility: "shared" });
    expect(JSON.stringify(body.spec)).toContain('"sort":[{"field":"owner","dir":"asc"}]');
  });

  it("cannot be shared while it holds fixed figures", async () => {
    const figures = { id: "m", component: "render_metric_card", props: { title: "Cost", value: 12 } };
    mockViews({ "GET /v1": savedView({ spec: { ...TASK_SPEC, blocks: [...TASK_SPEC.blocks, figures] } }), "POST /query": tasks() });
    withClient(pane());
    fireEvent.click(await screen.findByRole("button", { name: "Save view" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("checkbox")).toBeDisabled();
    expect(dialog).toHaveTextContent("It holds fixed figures, which would show everyone the same");
  });

  it("somebody else's is saved as a copy; a viewer is offered neither", async () => {
    const shared = savedView({ mine: false, canEdit: false, state: "saved", visibility: "shared" });
    const api = mockViews({ "GET /v1": shared, "POST /query": tasks(), "POST": savedView({ id: "v2" }) });
    const { unmount } = withClient(pane());
    fireEvent.click(await screen.findByRole("button", { name: "Save a copy" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.calls("POST")).toHaveLength(1));
    unmount();
    mockViews({ "GET /v1": { ...shared, canSave: false }, "POST /query": tasks() });
    withClient(pane());
    await screen.findByTestId("view-pane");
    expect(screen.queryByRole("button", { name: /save/i })).toBeNull();
  });

  it("does not overwrite a newer one", async () => {
    mockViews({ "GET /v1": savedView(), "POST /query": tasks(), "PUT /v1": () => refusal(409, "stale", { currentRev: 5 }) });
    withClient(pane());
    fireEvent.click(await screen.findByRole("button", { name: "Save view" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/changed while you had it open/);
  });

  it("asks twice before it deletes", async () => {
    const onClose = vi.fn();
    const api = mockViews({ "GET /v1": savedView({ state: "saved" }), "POST /query": tasks(), "DELETE /v1": () => new Response(null, { status: 204 }) });
    withClient(pane({ onClose }));
    fireEvent.click(await screen.findByRole("button", { name: "Edit view" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete view" }));
    expect(api.calls("DELETE /v1")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Delete for good" }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it("opens another from the menu", async () => {
    const onShow = vi.fn();
    mockViews({ "GET /v1": savedView(), "POST /query": tasks(), "GET": { views: [savedView({ id: "v9", title: "Shared list", mine: false, rev: 4 })] } });
    withClient(pane({ onShow }));
    fireEvent.click(await screen.findByTestId("views-menu"));
    fireEvent.click(await screen.findByRole("button", { name: /Shared list/ }));
    expect(onShow).toHaveBeenCalledWith({ viewId: "v9", rev: 4, title: "Shared list" });
  });

  it("one that is gone says so", async () => {
    mockViews({});
    withClient(pane());
    expect(await screen.findByTestId("view-missing")).toBeInTheDocument();
  });
});
