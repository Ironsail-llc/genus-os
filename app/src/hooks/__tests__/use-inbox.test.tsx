import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bridge, decision, reply, task } from "@/components/views/inbox/__tests__/fixtures";
import { useDecisions } from "@/components/views/inbox/use-decisions";
import { DECISIONS_QUERY_KEY } from "@/lib/inbox/pending";
import { useInbox } from "../use-inbox";

let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);
const setHidden = (hidden: boolean) => {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => (hidden ? "hidden" : "visible") });
  act(() => void document.dispatchEvent(new Event("visibilitychange")));
};

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
});
afterEach(() => {
  setHidden(false);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("useInbox", () => {
  it("counts everything the Inbox lists and reads only the first few of it", async () => {
    const { fetchMock, calls } = bridge([decision(1), decision(2), decision(3), decision(4), task(5)]);
    vi.stubGlobal("fetch", fetchMock);
    const { result } = renderHook(() => useInbox(), { wrapper });
    expect(result.current.isLoading).toBe(true);
    await waitFor(() => expect(result.current.count).toBe(5));
    expect(calls[0].path).toBe("/decisions");
    expect(calls[0].params.get("limit")).toBe("3");
    expect(result.current.items.length).toBeLessThanOrEqual(3);
  });

  it("says the same number as the Inbox's own list, as soon as that is read", async () => {
    let rows = [decision(1)];
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => bridge(rows).fetchMock(url, init));
    const badge = renderHook(() => useInbox(), { wrapper });
    await waitFor(() => expect(badge.result.current.count).toBe(1));
    rows = [decision(1), decision(2), task(3)];
    renderHook(() => useDecisions({ state: "open", owner: "all", group: "", q: "" }, true), { wrapper });
    await waitFor(() => expect(badge.result.current.count).toBe(3));
  });

  it("reads again when something was settled anywhere", async () => {
    const { fetchMock } = bridge([decision(1)]);
    vi.stubGlobal("fetch", fetchMock);
    renderHook(() => useInbox(), { wrapper });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await act(() => client.invalidateQueries({ queryKey: DECISIONS_QUERY_KEY }));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("has nothing for a role without an Inbox, and does not call that a failure", async () => {
    vi.stubGlobal("fetch", async () => reply({ detail: "Not allowed" }, 403));
    const { result } = renderHook(() => useInbox(), { wrapper });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current).toMatchObject({ count: 0, items: [], error: null });
  });

  it("says a list it could not read, and keeps the last figure", async () => {
    let broken = false;
    const good = bridge([decision(1), decision(2)]).fetchMock;
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) =>
      broken ? reply({ message: "The database is restarting." }, 503) : good(url, init),
    );
    const { result } = renderHook(() => useInbox(), { wrapper });
    await waitFor(() => expect(result.current.count).toBe(2));
    broken = true;
    await act(() => client.invalidateQueries({ queryKey: DECISIONS_QUERY_KEY }));
    await waitFor(() => expect(result.current.error).toBe("The database is restarting."));
    expect(result.current.count).toBe(2);
  });

  it("polls faster while the Inbox is open, and not at all in a hidden tab", async () => {
    vi.useFakeTimers();
    const { fetchMock } = bridge([decision(1)]);
    vi.stubGlobal("fetch", fetchMock);
    const { rerender } = renderHook(({ active }) => useInbox({ active }), { wrapper, initialProps: { active: false } });
    await act(() => vi.advanceTimersByTimeAsync(31_000));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(fetchMock).toHaveBeenCalledTimes(2);
    rerender({ active: true });
    await act(() => vi.advanceTimersByTimeAsync(31_000));
    expect(fetchMock).toHaveBeenCalledTimes(3);
    setHidden(true);
    await act(() => vi.advanceTimersByTimeAsync(300_000));
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });
});
