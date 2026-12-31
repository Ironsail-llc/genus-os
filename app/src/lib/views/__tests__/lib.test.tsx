import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { draftSince, queryView, ViewError } from "../api";
import { useViewEdits } from "../edits";
import { filterText, formatCell, opsFor } from "../format";
import { parseViewRoute } from "@/hooks/use-view-route";
import { messageContext, takeLinkedView } from "../on-screen";
import { recordLink } from "@/lib/records/ref";
import { leaveScreen, reportScreen, screenContext } from "../screen";
import type { ViewSpec } from "../types";
import { mockViews, refusal, savedView, TASK_SPEC, tasks } from "./fixtures";

afterEach(() => vi.unstubAllGlobals());

const withParams = (params: Record<string, unknown>): ViewSpec => ({
  ...TASK_SPEC,
  blocks: [{ ...TASK_SPEC.blocks[0], source: { name: "tasks", params: { ...TASK_SPEC.blocks[0].source!.params, ...params } } }],
});
const paramsOf = (spec: ViewSpec) => spec.blocks[0].source!.params!;

describe("a person's own changes to a view", () => {
  const byTitle = [{ field: "title", dir: "asc" as const }];
  const high = [{ field: "status", op: "eq" as const, value: "TODO" }];

  it("keeps a sort chosen by hand when the assistant narrows the list", () => {
    const { result, rerender } = renderHook(({ spec }) => useViewEdits(spec), { initialProps: { spec: TASK_SPEC } });
    act(() => result.current.change("b1", { params: { sort: byTitle } }));
    expect(result.current.dirty).toBe(true);
    rerender({ spec: withParams({ filters: high }) });
    expect(paramsOf(result.current.spec)).toMatchObject({ sort: byTitle, filters: high });
  });

  it("gives way where the assistant changed the same thing", () => {
    const { result, rerender } = renderHook(({ spec }) => useViewEdits(spec), { initialProps: { spec: TASK_SPEC } });
    act(() => result.current.change("b1", { params: { filters: [{ field: "owner", op: "eq", value: "x" }], offset: 50 } }));
    rerender({ spec: withParams({ filters: high }) });
    expect(paramsOf(result.current.spec)).toMatchObject({ filters: high, offset: 0 });
  });

  it("never keeps the page somebody was on", () => {
    const { result } = renderHook(() => useViewEdits(TASK_SPEC));
    act(() => result.current.change("b1", { params: { offset: 50 } }));
    expect(paramsOf(result.current.spec).offset).toBe(50);
    expect(paramsOf(result.current.toSave).offset).toBe(0);
    expect(result.current.dirty).toBe(false);
  });

  it("is clean again once put back, or reset", () => {
    const { result } = renderHook(() => useViewEdits(TASK_SPEC));
    act(() => result.current.change("b1", { columns: ["title"] }));
    expect(result.current.dirty).toBe(true);
    act(() => result.current.reset());
    expect(result.current.dirty).toBe(false);
    act(() => result.current.change("b1", { params: { search: "a" } }));
    act(() => result.current.change("b1", { params: { search: "" } }));
    expect(result.current.dirty).toBe(false);
  });
});

describe("what a chat message says about the screen", () => {
  beforeEach(() => window.history.replaceState(null, "", "/?v=work"));

  it("carries ids only, each record once, at most fifty", () => {
    const ref = { type: "task" as const, id: "t1", name: "secret" };
    reportScreen("a", { viewId: "v1", selection: [ref, ref] });
    expect(screenContext("r1")).toEqual({ place: "work", roomId: "r1", viewId: "v1", selection: [{ type: "task", id: "t1" }] });
    reportScreen("a", { selection: Array.from({ length: 80 }, (_, i) => ({ type: "task" as const, id: `t${i}` })) });
    expect(screenContext()?.selection).toHaveLength(50);
    leaveScreen("a");
  });

  it("is absent when nothing is on screen, and names the view last worked in", () => {
    expect(screenContext()).toBeUndefined();
    reportScreen("a", { viewId: "v1", selection: [] });
    reportScreen("b", { viewId: "v2", selection: [] });
    expect(screenContext()?.viewId).toBe("v2");
    leaveScreen("b");
    expect(screenContext()?.viewId).toBe("v1");
    leaveScreen("a");
  });

  it("still means the view the chat took the screen from, until another is on it", () => {
    expect(messageContext("r1", null)).toBeUndefined();
    expect(messageContext("r1", "v1")).toEqual({ place: "work", roomId: "r1", viewId: "v1", selection: [] });
    reportScreen("a", { viewId: "v2", selection: [] });
    expect(messageContext(undefined, "v1")?.viewId).toBe("v2");
    leaveScreen("a");
  });
});

describe("the views API", () => {
  it("keeps the server's words, status and revision", async () => {
    mockViews({ "POST /query": () => refusal(409, "It changed", { currentRev: 7 }) });
    const err = await queryView("tasks", {}).catch((e) => e);
    expect(err).toBeInstanceOf(ViewError);
    expect(err).toMatchObject({ message: "It changed", status: 409, currentRev: 7, stale: true });
  });

  it("says so when no answer comes", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    await expect(queryView("tasks", {})).rejects.toMatchObject({ status: 0 });
  });

  it("finds the view a lost reply drew, and not an older one", async () => {
    mockViews({ "GET /current": { view: savedView() } });
    const drawn = Date.parse(savedView().updatedAt);
    expect(await draftSince(new Date(drawn - 1000))).toEqual({ viewId: "v1", rev: 1, title: "Open tasks" });
    expect(await draftSince(new Date(drawn + 60_000))).toBeNull();
  });
});

describe("words", () => {
  const { columns } = tasks();
  it("shows a value the way its column says", () => {
    expect(formatCell(columns[1], "IN_PROGRESS")).toBe("In progress");
    expect(formatCell(columns[0], null)).toBe("");
    expect(formatCell({ ...columns[0], type: "boolean" }, false)).toBe("No");
    expect(formatCell({ ...columns[0], type: "date" }, "not a date")).toBe("not a date");
  });
  it("reads a filter back in plain words", () => {
    expect(filterText({ field: "status", op: "in", value: ["TODO", "DONE"] }, columns)).toBe("Status is one of To do, Done");
    expect(filterText({ field: "owner", op: "is_null", value: true }, columns)).toBe("Owner is empty");
    expect(filterText({ field: "company_id", op: "eq", value: "22222222-2222-4222-8222-222222222222" }, columns)).toBe("At one company");
    expect(filterText({ field: "company_id", op: "is_null", value: true }, columns)).toBe("Not linked to a company");
    const seen = { key: "last_activity_at", label: "Last activity", type: "date" as const, sortable: true, filterable: true };
    expect(filterText({ field: "last_activity_at", op: "gte", value: "now-30d" }, [seen])).toBe("Last activity is on or after 30 days ago");
  });
  it("offers only operators a column can take", () => {
    expect(opsFor(columns[1])).not.toContain("contains");
    expect(opsFor(columns[3])).toContain("gte");
  });
  it("links a record only to a page the app really opens", () => {
    const agent = recordLink({ type: "agent", id: "a&b" })!;
    expect(agent).toBe("/?v=agents&agent=a%26b");
    expect(parseViewRoute(agent.slice(1)).place).toBe("agents");
    const room = "11111111-1111-4111-8111-111111111111";
    expect(parseViewRoute(recordLink({ type: "workspace", id: room })!.slice(1))).toMatchObject({ place: "work", room });
    expect(recordLink({ type: "person", id: room })).toBe(`/?v=records&type=person&id=${room}`);
    expect(recordLink({ type: "task", id: "t1" })).toBe("/?v=work&tab=tasks&task=t1");
    expect(recordLink({ type: "run", id: "r1" })).toBe("/?v=admin&tab=runs&run=r1");
    // An id no link can carry, or a type this app has no page for.
    expect(recordLink({ type: "person", id: "x" })).toBeNull();
    expect(recordLink({ type: "unheard-of", id: "x" })).toBeNull();
  });
  it("takes the view out of a link once, and only a real id", () => {
    const id = "22222222-2222-4222-8222-222222222222";
    window.history.replaceState(null, "", `/?v=chat&view=${id}&x=1`);
    expect(takeLinkedView()).toEqual({ viewId: id, rev: 0, title: "View" });
    expect(window.location.search).toBe("?v=chat&x=1");
    expect(takeLinkedView()).toBeNull();
    window.history.replaceState(null, "", "/?v=chat&view=../x");
    expect(takeLinkedView()).toBeNull();
  });
});
