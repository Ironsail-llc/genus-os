import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useVisualState, VisualStateProvider } from "../use-visual-state";

const mount = () => renderHook(() => useVisualState(), { wrapper: VisualStateProvider }).result;
const view = (viewId: string, rev = 1) => ({ viewId, rev, title: viewId });

describe("a stored view on the canvas", () => {
  it("is replaced where it is when it changes, and stacked when it is another", () => {
    const state = mount();
    act(() => state.current.showView(view("v1")));
    act(() => state.current.showView(view("v1", 2)));
    expect(state.current.viewStack).toHaveLength(1);
    expect(state.current.currentView?.props).toEqual({ viewId: "v1", rev: 2 });
    act(() => state.current.showView(view("v2")));
    expect(state.current.viewStack).toHaveLength(2);
    act(() => state.current.popView());
    expect(state.current.currentView?.title).toBe("v1");
  });

  it("is not covered by a page that arrives late", () => {
    const state = mount();
    act(() => state.current.showView(view("v1")));
    act(() => state.current.setDashboardCode("<p>welcome</p>", "html"));
    expect(state.current.canvasMode).toBe("native");
  });

  it("gives way to a drawing the agent asked for, and Back returns to it", () => {
    const state = mount();
    act(() => state.current.showView(view("v1")));
    act(() => state.current.notifyConversationUpdate([{ role: "user", content: "draw" }], { values: [1] }));
    act(() => state.current.setDashboardCode("<p>chart</p>", "html"));
    expect(state.current.canvasMode).toBe("dashboard");
    act(() => state.current.popView());
    expect(state.current.canvasMode).toBe("native");
    expect(state.current.currentView?.title).toBe("v1");
  });
});
