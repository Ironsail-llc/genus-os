import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { StrictMode } from "react";
import { act, renderHook, waitFor } from "@testing-library/react";
import { formatViewRoute, parseViewRoute, useViewRoute } from "../use-view-route";

const ROOM = "11111111-1111-4111-8111-111111111111";
const canonical = (search: string) => formatViewRoute(parseViewRoute(search), search);

describe("parseViewRoute", () => {
  it("reads a place and its tab", () => {
    expect(parseViewRoute("?v=work&tab=tasks")).toEqual({
      place: "work",
      tab: "tasks",
      settingsPage: "providers",
    });
  });

  it("leaves the tab open when the link names none, so the place picks its first", () => {
    expect(parseViewRoute("?v=admin")).toEqual({ place: "admin", settingsPage: "providers" });
  });

  it("tolerates a query string without the leading ?", () => {
    expect(parseViewRoute("v=agents").place).toBe("agents");
  });

  it("falls back to chat for an unknown or missing place", () => {
    for (const search of ["?v=not-a-view", "", "?v=", "?v=constructor", "?v=__proto__"]) {
      expect(parseViewRoute(search)).toEqual({ place: "chat", settingsPage: "providers" });
    }
  });

  it("drops a tab the place does not have", () => {
    expect(parseViewRoute("?v=work&tab=nope").tab).toBeUndefined();
    expect(parseViewRoute("?v=work&tab=runs").tab).toBeUndefined();
    expect(parseViewRoute("?v=chat&tab=tasks").tab).toBeUndefined();
  });

  it("reads the settings page only on Settings, and the first page for an unknown one", () => {
    expect(parseViewRoute("?v=admin&tab=settings&s=flags").settingsPage).toBe("flags");
    expect(parseViewRoute("?v=admin&tab=settings&s=nope").settingsPage).toBe("providers");
    expect(parseViewRoute("?v=admin&tab=runs&s=flags").settingsPage).toBe("providers");
  });

  it("reads the run a link opens, only on Runs and only when it looks like an id", () => {
    expect(parseViewRoute("?v=admin&tab=runs&run=r-1").run).toBe("r-1");
    expect(parseViewRoute("?v=admin&run=r-1")).toMatchObject({ tab: "runs", run: "r-1" });
    expect(parseViewRoute("?v=admin&tab=logs&run=r-1").run).toBeUndefined();
    expect(parseViewRoute("?v=admin&tab=runs&run=../x").run).toBeUndefined();
  });
});

describe("links from before the places", () => {
  it.each([
    ["?v=tasks", "?v=work&tab=tasks"],
    ["?v=goals", "?v=work&tab=goals"],
    ["?v=sales", "?v=work&tab=sales"],
    ["?v=knowledge", "?v=records&tab=knowledge"],
    ["?v=workflows", "?v=agents&tab=automations"],
    ["?v=marketplace", "?v=agents&tab=marketplace"],
    ["?v=dashboard", "?v=chat"],
    ["?v=canvas", "?v=chat"],
    ["?v=org", "?v=admin&tab=org"],
    ["?v=runs", "?v=admin&tab=runs"],
    ["?v=fleet", "?v=admin&tab=fleet"],
    ["?v=memory", "?v=admin&tab=memory"],
    ["?v=audit", "?v=admin&tab=audit"],
    ["?v=logs", "?v=admin&tab=logs"],
    ["?v=logs&q=x&since=7d", "?v=admin&tab=logs&q=x&since=7d"],
    ["?v=health", "?v=admin&tab=health"],
    ["?v=settings", "?v=admin&tab=settings&s=providers"],
    ["?v=settings&s=users", "?v=admin&tab=settings&s=users"],
    ["?v=controls", "?v=admin&tab=settings&s=flags"],
    ["?v=agents&agent=main", "?v=agents&agent=main"],
    ["?v=inbox", "?v=inbox"],
    ["?v=chat", "?v=chat"],
    [`?v=chat&room=${ROOM}`, `?v=work&room=${ROOM}`],
    [`?room=${ROOM}`, `?v=work&room=${ROOM}`],
  ])("%s opens %s", (from, to) => {
    const wanted = new URLSearchParams(to);
    wanted.sort();
    const got = new URLSearchParams(canonical(from));
    got.sort();
    expect(got.toString()).toBe(wanted.toString());
    // And the new link is already where it lands: no second redirect.
    expect(canonical(canonical(from))).toBe(canonical(from));
  });
});

describe("formatViewRoute", () => {
  it("writes the tab, and the settings page only for Settings", () => {
    expect(formatViewRoute({ place: "admin", tab: "health", settingsPage: "flags" })).toBe("?v=admin&tab=health");
    expect(formatViewRoute({ place: "admin", tab: "settings", settingsPage: "secrets" })).toBe(
      "?v=admin&tab=settings&s=secrets",
    );
  });

  it("keeps parameters that are nobody's, and a record's only on its own place", () => {
    const next = { place: "inbox", settingsPage: "providers" } as const;
    expect(formatViewRoute(next, "?v=work&tab=tasks&task=t1&debug=1")).toBe("?v=inbox&debug=1");
    expect(canonical("?v=work&tab=tasks&task=t1")).toBe("?v=work&tab=tasks&task=t1");
    expect(canonical("?v=records&type=person&id=p1")).toBe("?v=records&type=person&id=p1");
    expect(canonical("?v=inbox&item=question:q1")).toBe("?v=inbox&item=question%3Aq1");
    expect(canonical(`?v=work&room=${ROOM}&item=i1`)).toBe(`?v=work&room=${ROOM}&item=i1`);
  });
});

describe("useViewRoute", () => {
  beforeEach(() => window.history.replaceState(null, "", "/"));
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.replaceState(null, "", "/");
  });

  it("starts on chat and leaves a bare URL alone", () => {
    const { result } = renderHook(() => useViewRoute());
    expect(result.current.place).toBe("chat");
    expect(window.location.search).toBe("");
  });

  it("adopts the place and tab named in the URL on mount", () => {
    window.history.replaceState(null, "", "/?v=admin&tab=fleet");
    const { result } = renderHook(() => useViewRoute());
    expect(result.current).toMatchObject({ place: "admin", tab: "fleet" });
  });

  it("writes where it goes into the query string", () => {
    const { result } = renderHook(() => useViewRoute());
    act(() => result.current.navigate("work", "tasks"));
    expect(result.current).toMatchObject({ place: "work", tab: "tasks" });
    expect(window.location.search).toBe("?v=work&tab=tasks");
    act(() => result.current.navigate("admin", "settings", { settingsPage: "channels" }));
    expect(result.current.settingsPage).toBe("channels");
    expect(window.location.search).toBe("?v=admin&tab=settings&s=channels");
  });

  it("moves every reader of the route at once", () => {
    const a = renderHook(() => useViewRoute());
    const b = renderHook(() => useViewRoute());
    act(() => a.result.current.navigate("inbox"));
    expect(b.result.current.place).toBe("inbox");
  });

  it("drops the record that was open when somebody navigates", () => {
    window.history.replaceState(null, "", "/?v=work&tab=tasks&task=t1");
    const { result } = renderHook(() => useViewRoute());
    act(() => result.current.navigate("work", "tasks"));
    expect(window.location.search).toBe("?v=work&tab=tasks");
  });

  it("follows real back and forward", async () => {
    const { result } = renderHook(() => useViewRoute());
    act(() => result.current.navigate("inbox"));
    act(() => result.current.navigate("agents"));
    act(() => window.history.back());
    await waitFor(() => expect(result.current.place).toBe("inbox"));
    act(() => window.history.forward());
    await waitFor(() => expect(result.current.place).toBe("agents"));
  });

  it("pushes one history entry per navigation under StrictMode, and none for the same place", () => {
    const push = vi.spyOn(window.history, "pushState");
    const { result } = renderHook(() => useViewRoute(), { wrapper: StrictMode });
    act(() => result.current.navigate("agents"));
    act(() => result.current.navigate("agents"));
    expect(push).toHaveBeenCalledTimes(1);
  });

  it("rewrites an old or unknown link without adding a history entry", async () => {
    const push = vi.spyOn(window.history, "pushState");
    window.history.replaceState(null, "", "/?v=controls");
    const { result, unmount } = renderHook(() => useViewRoute());
    expect(result.current).toMatchObject({ place: "admin", tab: "settings", settingsPage: "flags" });
    await waitFor(() => expect(window.location.search).toBe("?v=admin&tab=settings&s=flags"));
    unmount();

    window.history.replaceState(null, "", "/?v=bogus");
    renderHook(() => useViewRoute());
    await waitFor(() => expect(window.location.search).toBe("?v=chat"));
    expect(push).not.toHaveBeenCalled();
  });

  it("rewrites an old link followed inside the app too", async () => {
    const { result } = renderHook(() => useViewRoute());
    act(() => {
      window.history.pushState(null, "", "/?v=tasks");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(result.current).toMatchObject({ place: "work", tab: "tasks" });
    await waitFor(() => expect(window.location.search).toBe("?v=work&tab=tasks"));
  });
});
