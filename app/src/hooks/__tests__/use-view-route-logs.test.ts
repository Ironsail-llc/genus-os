/**
 * A Logs search is a `q` parameter on Admin's Logs tab: the link the run
 * drawer's "Logs for this run" opens. Only Logs reads it, and leaving drops it.
 */
import { afterEach, describe, expect, it } from "vitest";
import { act, renderHook } from "@testing-library/react";

import { logsLink, parseViewRoute, useViewRoute } from "../use-view-route";

const QUERY = '"run_id=r1"';

describe("the logs query parameter", () => {
  afterEach(() => window.history.replaceState(null, "", "/"));

  it("reads a query on Logs, from the new link and the old one", () => {
    for (const base of ["?v=admin&tab=logs", "?v=logs"]) {
      expect(parseViewRoute(`${base}&q=${encodeURIComponent(QUERY)}`)).toEqual({
        place: "admin",
        tab: "logs",
        settingsPage: "providers",
        query: QUERY,
      });
    }
  });

  it("adds no query key when there is none, or on another tab", () => {
    expect("query" in parseViewRoute("?v=logs")).toBe(false);
    expect("query" in parseViewRoute("?v=logs&q=")).toBe(false);
    expect(parseViewRoute(`?v=runs&q=${encodeURIComponent(QUERY)}`).query).toBeUndefined();
  });

  it("builds the link a page can put in an href, with the window it should open on", () => {
    const since = "2099-01-01T08:55:00.000Z";
    expect(logsLink(QUERY)).toBe(`?v=admin&tab=logs&q=${encodeURIComponent(QUERY)}`);
    expect(parseViewRoute(logsLink(QUERY, since))).toMatchObject({ query: QUERY, since });
    expect(parseViewRoute("?v=logs&q=x&since=7d").since).toBe("7d");
  });

  it("drops a window the bridge would refuse, or one without a search", () => {
    expect("since" in parseViewRoute("?v=logs&q=x&since=yesterday")).toBe(false);
    expect("since" in parseViewRoute("?v=logs&since=7d")).toBe(false);
  });

  it("opens Logs on a query and window through the hook, and drops both on leaving", () => {
    const { result } = renderHook(() => useViewRoute());
    act(() => result.current.openLogs(QUERY, "7d"));
    expect(result.current).toMatchObject({ place: "admin", tab: "logs", query: QUERY, since: "7d" });
    expect(new URLSearchParams(window.location.search).get("q")).toBe(QUERY);

    act(() => result.current.navigate("admin", "runs"));
    expect(result.current.query).toBeUndefined();
    expect(window.location.search).toBe("?v=admin&tab=runs");
  });
});
