import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { withClient } from "@/components/rooms/__tests__/controls-harness";
import { COMPLETE, mockViews, refusal, TASK_SPEC, taskRow, tasks } from "@/lib/views/__tests__/fixtures";
import { screenContext } from "@/lib/views/screen";
import type { ViewBlock, ViewSpec } from "@/lib/views/types";
import { ViewRenderer } from "../view-renderer";

vi.mock("@/lib/event-bus/use-event-stream", () => ({ useEventStream: () => stream }));
const stream = { events: [] as { id: string; type: string }[] };

let width = 1200;
beforeEach(() => {
  width = 1200;
  stream.events = [];
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(() => ({ width }) as DOMRect);
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const view = (block: Partial<ViewBlock>): ViewSpec => ({ version: 1, title: "V", blocks: [{ id: "b1", component: "render_data_table", ...block }] });
const live = (component: string, params = {}, props = {}): ViewSpec => view({ component, source: { name: "tasks", params }, props });

describe("a live table", () => {
  it("asks the server for the rows it draws, and for every change of order or search", async () => {
    const api = mockViews({ "POST /query": tasks() });
    withClient(<ViewRenderer spec={TASK_SPEC} />);
    expect(await screen.findByRole("button", { name: "Task 1" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Title" }));
    await waitFor(() => expect(api.calls("POST /query").at(-1)).toMatchObject({ source: "tasks", params: { sort: [{ field: "title", dir: "asc" }] } }));
    expect(screen.getByRole("columnheader", { name: "Title" })).toHaveAttribute("aria-sort", "ascending");
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "report" } });
    await waitFor(() => expect(api.calls("POST /query").at(-1)).toMatchObject({ params: { search: "report", sort: [{ field: "title", dir: "asc" }] } }));
  });

  it("adds a filter in words and takes it away again", async () => {
    const api = mockViews({ "POST /query": tasks() });
    withClient(<ViewRenderer spec={TASK_SPEC} />);
    fireEvent.click(await screen.findByRole("button", { name: "Filter" }));
    fireEvent.change(screen.getByRole("combobox", { name: "Field" }), { target: { value: "status" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Value" }), { target: { value: "DONE" } });
    fireEvent.click(screen.getByRole("button", { name: "Add filter" }));
    await waitFor(() => expect(api.calls("POST /query").at(-1)).toMatchObject({ params: { filters: [{ field: "status", op: "eq", value: "DONE" }], offset: 0 } }));
    fireEvent.click(await screen.findByRole("button", { name: "Remove filter: Status is Done" }));
    await waitFor(() => expect(screen.queryByRole("list", { name: "Filters" })).toBeNull());
  });

  it("shows the columns somebody chose, and never none", async () => {
    mockViews({ "POST /query": tasks() });
    withClient(<ViewRenderer spec={view({ source: { name: "tasks" }, props: { columns: ["title", "owner"] } })} />);
    fireEvent.click(await screen.findByRole("button", { name: "Columns" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Owner" }));
    await waitFor(() => expect(screen.queryByRole("columnheader", { name: "Owner" })).toBeNull());
    expect(screen.getByRole("checkbox", { name: "Title" })).toBeDisabled();
  });

  it("pages through a long list", async () => {
    const api = mockViews({ "POST /query": tasks({ total: 120 }) });
    withClient(<ViewRenderer spec={TASK_SPEC} />);
    fireEvent.click(await screen.findByRole("button", { name: "Next" }));
    await waitFor(() => expect(api.calls("POST /query").at(-1)).toMatchObject({ params: { offset: 50 } }));
  });

  it("stacks the fields under the name when it is narrow", async () => {
    width = 358;
    mockViews({ "POST /query": tasks() });
    withClient(<ViewRenderer spec={TASK_SPEC} />);
    await screen.findByRole("button", { name: "Task 1" });
    expect(screen.queryByRole("columnheader", { name: "Owner" })).toBeNull();
    expect(screen.getAllByText("sample-agent")[0].tagName).toBe("DD");
    expect(screen.getByRole("combobox", { name: "Sort by" })).toBeInTheDocument();
  });
});

describe("states", () => {
  it.each([
    [403, "view-no-access", /don't have access/],
    [404, "view-missing", /no longer here/],
    [500, "view-error", /could not be loaded/],
  ])("says what a %s means", async (status, testId, words) => {
    mockViews({ "POST /query": () => refusal(status as number, "Refused") });
    withClient(<ViewRenderer spec={TASK_SPEC} />);
    expect(await screen.findByTestId(testId as string)).toHaveTextContent(words as RegExp);
  });

  it("recovers with Try again", async () => {
    const api = mockViews({ "POST /query": () => refusal(500, "Down") });
    withClient(<ViewRenderer spec={TASK_SPEC} />);
    const again = await screen.findByRole("button", { name: "Try again" });
    api.answers["POST /query"] = tasks();
    fireEvent.click(again);
    expect(await screen.findByRole("button", { name: "Task 1" })).toBeInTheDocument();
  });

  it("an empty list says what to do next; a narrowed one offers to widen", async () => {
    const api = mockViews({ "POST /query": tasks({ rows: [] }) });
    const { unmount } = withClient(<ViewRenderer spec={TASK_SPEC} />);
    expect(await screen.findByTestId("view-empty")).toHaveTextContent("Nothing here yet");
    unmount();
    withClient(<ViewRenderer spec={live("render_data_table", { search: "zzz" })} />);
    fireEvent.click(await screen.findByRole("button", { name: "Clear filters" }));
    await waitFor(() => expect(api.calls("POST /query").at(-1)).toMatchObject({ params: { search: "", filters: [] } }));
  });
});

describe("actions", () => {
  it("offers what the server offers and fits, asks with the server's words, then reads the list again", async () => {
    const api = mockViews({ "POST /query": tasks(), "POST /action": { ok: true, target: { type: "task", id: "t1" }, message: "Task completed" } });
    withClient(<ViewRenderer spec={TASK_SPEC} />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Select Task 1" }));
    const bar = screen.getByTestId("selection-bar");
    expect(bar).toHaveTextContent("1 selected");
    fireEvent.click(within(bar).getByRole("button", { name: "Complete" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Complete this task?");
    expect(api.calls("POST /action")).toHaveLength(0);
    const before = api.calls("POST /query").length;
    fireEvent.click(within(dialog).getByRole("button", { name: "Complete" }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Task completed"));
    expect(api.calls("POST /action")).toEqual([{ action: "task.complete", target: { type: "task", id: "t1" }, input: {}, expectedRev: 101 }]);
    expect(api.calls("POST /query").length).toBeGreaterThan(before);
    expect(screen.queryByTestId("selection-bar")).toBeNull();
  });

  it("hides an action one of the rows does not fit, and any the view leaves out", async () => {
    mockViews({ "POST /query": tasks() });
    const { unmount } = withClient(<ViewRenderer spec={TASK_SPEC} />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Select every row on this page" }));
    expect(within(screen.getByTestId("selection-bar")).queryByRole("button", { name: "Complete" })).toBeNull();
    unmount();
    withClient(<ViewRenderer spec={view({ source: { name: "tasks" }, actions: ["task.complete"] })} />);
    await screen.findByRole("button", { name: "Task 1" });
    expect(screen.queryByRole("button", { name: "Edit title" })).toBeNull();
  });

  it("keeps what failed selected and retries only that, with its new revision", async () => {
    let rev = 101;
    const api = mockViews({
      "POST /query": () => tasks({ rows: [{ ...taskRow(1), rev }, taskRow(2)] }),
      "POST /action": (body: Record<string, unknown>) => {
        if (body.expectedRev === 101) {
          rev = 555;
          return refusal(409, "Someone changed this", { currentRev: 555 });
        }
        return { ok: true, target: body.target, message: "Task completed" };
      },
    });
    withClient(<ViewRenderer spec={TASK_SPEC} />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Select every row on this page" }));
    fireEvent.click(screen.getByRole("button", { name: "Complete" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Complete" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Task 1: Someone changed this");
    fireEvent.click(within(dialog).getByRole("button", { name: "Complete" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.calls("POST /action").map((c) => [(c.target as { id: string }).id, c.expectedRev])).toEqual([["t1", 101], ["t2", 102], ["t1", 555]]);
  });

  it("edits a cell where it stands and says what the server refused", async () => {
    const api = mockViews({ "POST /query": tasks(), "POST /action": () => refusal(422, "Title cannot be empty") });
    withClient(<ViewRenderer spec={TASK_SPEC} />);
    fireEvent.click((await screen.findAllByRole("button", { name: "Edit title" }))[0]);
    const box = screen.getByRole("textbox", { name: "Title" });
    fireEvent.change(box, { target: { value: "New name" } });
    fireEvent.submit(box);
    expect(await screen.findByRole("alert")).toHaveTextContent("Title cannot be empty");
    expect(api.calls("POST /action")[0]).toEqual({ action: "task.update", target: { type: "task", id: "t1" }, input: { title: "New name" }, expectedRev: 101 });
    fireEvent.keyDown(box, { key: "Escape" });
    expect(screen.getByRole("button", { name: "Task 1" })).toBeInTheDocument();
  });

  it("reads the list again when someone else changes a task", async () => {
    const api = mockViews({ "POST /query": tasks() });
    const { rerender } = withClient(<ViewRenderer spec={TASK_SPEC} />);
    await screen.findByRole("button", { name: "Task 1" });
    const before = api.calls("POST /query").length;
    stream.events = [{ id: "9", type: "task.updated" }];
    rerender(<ViewRenderer spec={TASK_SPEC} className="x" />);
    await waitFor(() => expect(api.calls("POST /query").length).toBeGreaterThan(before));
  });
});

describe("the detail panel", () => {
  const openFirst = async () => fireEvent.click(await screen.findByRole("button", { name: "Task 1" }));

  it("stands beside the list only while the list keeps 560px", async () => {
    mockViews({ "POST /query": tasks({ rows: [taskRow(1)] }) });
    width = 950;
    const { unmount } = withClient(<ViewRenderer spec={TASK_SPEC} />);
    await openFirst();
    expect(screen.getByTestId("record-panel")).toHaveAttribute("data-covering", "false");
    expect(screen.queryByRole("button", { name: "Back" })).toBeNull();
    unmount();
    width = 949;
    withClient(<ViewRenderer spec={TASK_SPEC} />);
    await openFirst();
    expect(screen.getByTestId("record-panel")).toHaveAttribute("data-covering", "true");
    expect(screen.getByTestId("view-blocks")).toHaveAttribute("inert");
  });

  it("Back returns to the same scroll, filters and selection", async () => {
    width = 390;
    mockViews({ "POST /query": tasks({ rows: [taskRow(1)] }) });
    withClient(<ViewRenderer spec={live("render_data_table", { filters: [{ field: "status", op: "eq", value: "TODO" }] })} />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Select Task 1" }));
    const list = screen.getByTestId("view-blocks");
    list.scrollTop = 240;
    await openFirst();
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.queryByTestId("record-panel")).toBeNull();
    expect(screen.getByTestId("view-blocks")).toBe(list);
    expect(list.scrollTop).toBe(240);
    expect(list).not.toHaveAttribute("inert");
    expect(screen.getByRole("checkbox", { name: "Select Task 1" })).toBeChecked();
    expect(screen.getByRole("button", { name: "Remove filter: Status is To do" })).toBeInTheDocument();
  });

  it("reads the one record by id, and links to its page", async () => {
    const api = mockViews({ "POST /query": tasks({ rows: [taskRow(1)] }) });
    withClient(<ViewRenderer spec={TASK_SPEC} />);
    await openFirst();
    const panel = screen.getByTestId("record-panel");
    expect(await within(panel).findByRole("heading", { name: "Task 1" })).toBeInTheDocument();
    expect(api.calls("POST /query").at(-1)).toMatchObject({ params: { filters: [{ field: "id", op: "eq", value: "t1" }], limit: 1 } });
    expect(within(panel).getByRole("link", { name: "Open page" })).toHaveAttribute("href", "/?v=work&tab=tasks&task=t1");
    fireEvent.keyDown(panel, { key: "Escape" });
    expect(screen.queryByTestId("record-panel")).toBeNull();
  });
});

describe("what the assistant is told", () => {
  it("is the view, the record that is open and the rows picked", async () => {
    mockViews({ "POST /query": tasks() });
    const { unmount } = withClient(<ViewRenderer spec={TASK_SPEC} viewId="v1" />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Select Task 2" }));
    fireEvent.click(screen.getByRole("button", { name: "Task 1" }));
    expect(screenContext()).toMatchObject({ viewId: "v1", selection: [{ type: "task", id: "t1" }, { type: "task", id: "t2" }] });
    act(() => unmount());
    expect(screenContext()).toBeUndefined();
  });
});

describe("other blocks", () => {
  it("a board has a lane for each value and moves a card with the field's own action", async () => {
    const api = mockViews({ "POST /query": tasks(), "POST /action": { ok: true, target: {}, message: "ok" } });
    withClient(<ViewRenderer spec={live("render_task_board", {}, { split: "status" })} />);
    const lane = await screen.findByRole("region", { name: "To do" });
    expect(within(lane).getByRole("button", { name: "Task 1" })).toBeInTheDocument();
    fireEvent.change(within(lane).getByRole("combobox", { name: "Move Task 1" }), { target: { value: "IN_PROGRESS" } });
    await waitFor(() => expect(api.calls("POST /action")[0]).toMatchObject({ action: "task.update", input: { status: "IN_PROGRESS" } }));
  });

  /** 37 + 21 tasks, two to a page: more than any one answer holds. */
  const manyTasks = (body: Record<string, unknown>) => {
    const params = body.params as { group?: unknown; offset?: number };
    if (params.group) {
      return tasks({ rows: [["TODO", 37], ["IN_PROGRESS", 21]].map(([status, value]) => ({ ref: null, rev: null, cells: { status, value } })), total: 2 });
    }
    const at = params.offset ?? 0;
    return tasks({ rows: [taskRow(at + 1), taskRow(at + 2, { status: "IN_PROGRESS" })], total: 58 });
  };

  it("a board counts every matching record in a lane, not the cards it has loaded", async () => {
    const api = mockViews({ "POST /query": manyTasks });
    const filters = [{ field: "status", op: "neq" as const, value: "DONE" }];
    withClient(<ViewRenderer spec={live("render_task_board", { filters, search: "x", limit: 2 }, { split: "status" })} />);
    const lane = await screen.findByRole("region", { name: "To do" });
    await waitFor(() => expect(within(lane).getByRole("heading")).toHaveTextContent("To do 37"));
    expect(screen.getByRole("region", { name: "In progress" })).toHaveTextContent("In progress 21");
    expect(within(screen.getByRole("region", { name: "Done" })).getByRole("heading")).toHaveTextContent("Done 0");
    expect(screen.getByText("2 of 58 loaded")).toBeInTheDocument();
    const counted = api.calls("POST /query").find((b) => (b.params as { group?: unknown }).group);
    expect(counted?.params).toEqual({ filters, search: "x", group: { field: "status", measure: "count" } });
  });

  it("a board loads the next cards beside the ones it has", async () => {
    mockViews({ "POST /query": manyTasks });
    withClient(<ViewRenderer spec={live("render_task_board", { limit: 2 }, { split: "status" })} />);
    fireEvent.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByText("4 of 58 loaded")).toBeInTheDocument();
    const lane = screen.getByRole("region", { name: "To do" });
    expect(within(lane).getByRole("button", { name: "Task 1" })).toBeInTheDocument();
    expect(within(lane).getByRole("button", { name: "Task 3" })).toBeInTheDocument();
  });

  it("a board never shows a loaded count as the total when the totals do not come", async () => {
    mockViews({ "POST /query": (body: Record<string, unknown>) => ((body.params as { group?: unknown }).group ? refusal(500, "no") : manyTasks(body)) });
    withClient(<ViewRenderer spec={live("render_task_board", { limit: 2 }, { split: "status" })} />);
    const lane = await screen.findByRole("region", { name: "To do" });
    expect(within(lane).getByRole("heading")).toHaveTextContent("To do 1 loaded");
  });

  it("a board with every card loaded counts them and asks for nothing more", async () => {
    const api = mockViews({ "POST /query": tasks() });
    withClient(<ViewRenderer spec={live("render_task_board", {}, { split: "status" })} />);
    expect(within(await screen.findByRole("region", { name: "To do" })).getByRole("heading")).toHaveTextContent("To do 1");
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
    expect(api.calls("POST /query")).toHaveLength(1);
  });

  it("a chart that leaves groups out says so", async () => {
    const rows = [{ ref: null, rev: null, cells: { status: "TODO", value: 4 } }];
    mockViews({ "POST /query": tasks({ rows, total: 83 }) });
    withClient(<ViewRenderer spec={live("render_metric_grid", { group: { field: "status", measure: "count" }, limit: 1 })} />);
    expect(await screen.findByText("Showing 1 of 83 groups.")).toBeInTheDocument();
  });

  it("a timeline says how many records it leaves out", async () => {
    mockViews({ "POST /query": tasks({ rows: [taskRow(1), taskRow(2, { created_at: null })], total: 120 }) });
    withClient(<ViewRenderer spec={live("render_timeline")} />);
    expect(await screen.findByText("Showing 1 of 120. The rest are further on or have no date.")).toBeInTheDocument();
  });

  it("a record block says when others match too", async () => {
    mockViews({ "POST /query": tasks({ rows: [taskRow(1)], total: 3 }) });
    withClient(<ViewRenderer spec={live("render_record")} />);
    expect(await screen.findByText("The first of 3 that match.")).toBeInTheDocument();
  });

  it("a record block shows its fields", async () => {
    mockViews({ "POST /query": tasks({ rows: [taskRow(1)] }) });
    withClient(<ViewRenderer spec={live("render_record", {}, { columns: ["owner"] })} />);
    expect(await screen.findByTestId("record-fields")).toHaveTextContent("Ownersample-agent");
  });

  it("a number counts every matching record, not the page", async () => {
    mockViews({ "POST /query": tasks({ total: 1234 }) });
    withClient(<ViewRenderer spec={live("render_metric_card", {}, { title: "Open" })} />);
    expect(await screen.findByTestId("metric-value")).toHaveTextContent("1,234");
  });

  it("grouped numbers use the words of the field", async () => {
    mockViews({ "POST /query": tasks({ rows: [{ ref: null, rev: null, cells: { status: "TODO", value: 4 } }, { ref: null, rev: null, cells: { status: null, value: 1 } }] }) });
    withClient(<ViewRenderer spec={live("render_metric_grid", { group: { field: "status", measure: "count" } })} />);
    const grid = await screen.findByTestId("metric-grid");
    expect(grid).toHaveTextContent("To do4");
    expect(grid).toHaveTextContent("Not set1");
  });

  it("a timeline places records by date", async () => {
    mockViews({ "POST /query": tasks() });
    withClient(<ViewRenderer spec={live("render_timeline", {}, { detail: "owner" })} />);
    expect(await screen.findAllByTestId("timeline-event")).toHaveLength(2);
  });

  it("text comes from its props and asks the server nothing", async () => {
    const api = mockViews({});
    withClient(<ViewRenderer spec={view({ component: "render_markdown", props: { content: "Hello there" } })} />);
    expect(await screen.findByText("Hello there")).toBeInTheDocument();
    expect(api.sent).toHaveLength(0);
  });

  it("a form is the action the server describes, on one record", async () => {
    const api = mockViews({ "POST /query": tasks({ rows: [taskRow(1)] }), "POST /action": { ok: true, target: {}, message: "Task completed" } });
    withClient(<ViewRenderer spec={view({ component: "render_form", props: { action: "task.complete", target: { type: "task", id: "t1" } } })} />);
    const form = await screen.findByTestId("view-form");
    expect(await within(form).findByText(COMPLETE.confirm!.body)).toBeInTheDocument();
    fireEvent.change(within(form).getByRole("textbox"), { target: { value: "Sent" } });
    fireEvent.click(within(form).getByRole("button", { name: "Complete" }));
    expect(await within(form).findByText("Task completed")).toBeInTheDocument();
    expect(api.calls("POST /action")[0]).toMatchObject({ input: { note: "Sent" }, expectedRev: 101 });
  });

  it("a form this person may not send says so", async () => {
    mockViews({ "POST /query": tasks({ rows: [taskRow(1)], actions: [] }) });
    withClient(<ViewRenderer spec={view({ component: "render_form", props: { action: "task.approve", target: { type: "task", id: "t1" } } })} />);
    expect(await screen.findByTestId("view-no-access")).toBeInTheDocument();
  });
});
