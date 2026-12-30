import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { parseWorkRoute, useWorkRoute, workLink } from "@/components/work/work-route";
import { REPORT_ID } from "@/lib/rooms/__tests__/fixtures";
import { navigateTo } from "@/lib/rooms/navigate";

afterEach(() => window.history.replaceState(null, "", "/"));

describe("parseWorkRoute", () => {
  it("reads the tab, workspace, task and item", () => {
    expect(parseWorkRoute("?v=work")).toEqual({ tab: "workspaces" });
    expect(parseWorkRoute("?v=work&tab=goals")).toEqual({ tab: "goals" });
    expect(parseWorkRoute("?v=work&tab=tasks&task=t-1")).toEqual({ tab: "tasks", task: "t-1" });
    expect(parseWorkRoute(`?v=work&room=${REPORT_ID}`)).toEqual({ tab: "workspaces", room: REPORT_ID });
    expect(parseWorkRoute(`?v=work&room=${REPORT_ID}&item=item-7`)).toEqual({
      tab: "workspaces",
      room: REPORT_ID,
      item: "item-7",
    });
  });

  it("falls back on values it does not know", () => {
    expect(parseWorkRoute("?v=work&tab=nope")).toEqual({ tab: "workspaces" });
    expect(parseWorkRoute("?v=work&room=../secrets")).toEqual({ tab: "workspaces" });
    expect(parseWorkRoute("?v=work&tab=tasks&task=a%2Fb")).toEqual({ tab: "tasks" });
  });

  it("reads the links older pages and agents still carry", () => {
    expect(parseWorkRoute(`?v=chat&room=${REPORT_ID}`)).toEqual({ tab: "workspaces", room: REPORT_ID });
    expect(parseWorkRoute("?v=tasks")).toEqual({ tab: "tasks" });
    expect(parseWorkRoute("?v=sales")).toEqual({ tab: "sales" });
  });

  it("leaves other places' links alone", () => {
    expect(parseWorkRoute("?v=chat")).toBeNull();
    expect(parseWorkRoute("?v=records&tab=tasks")).toBeNull();
    expect(parseWorkRoute("")).toBeNull();
  });
});

describe("workLink", () => {
  it("writes the one link each record has, and reads it back", () => {
    expect(workLink({ tab: "workspaces", room: REPORT_ID })).toBe(`/?v=work&room=${REPORT_ID}`);
    expect(workLink({ tab: "workspaces", room: REPORT_ID, item: "i-1" })).toBe(`/?v=work&room=${REPORT_ID}&item=i-1`);
    expect(workLink({ tab: "tasks", task: "t-1" })).toBe("/?v=work&tab=tasks&task=t-1");
    expect(workLink({ tab: "goals" })).toBe("/?v=work&tab=goals");
    expect(workLink({ tab: "views", view: "v-1" })).toBe("/?v=work&tab=views&view=v-1");
    expect(parseWorkRoute("?v=work&tab=views&view=v-1")).toEqual({ tab: "views", view: "v-1" });
  });
});

describe("useWorkRoute", () => {
  it("follows Back and in-app links, and keeps its place while hidden", () => {
    window.history.replaceState(null, "", "/?v=work&tab=tasks");
    const { result, rerender } = renderHook(({ visible }) => useWorkRoute(visible), {
      initialProps: { visible: true },
    });
    expect(result.current).toEqual({ tab: "tasks" });
    act(() => navigateTo(`/?v=work&room=${REPORT_ID}`));
    expect(result.current).toEqual({ tab: "workspaces", room: REPORT_ID });

    rerender({ visible: false });
    act(() => navigateTo("/?v=chat"));
    expect(result.current).toEqual({ tab: "workspaces", room: REPORT_ID });

    // The shell's own navigation pushes without announcing it: being shown is enough.
    window.history.pushState(null, "", "/?v=work");
    rerender({ visible: true });
    expect(result.current).toEqual({ tab: "workspaces" });
  });
});
