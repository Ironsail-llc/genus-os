/**
 * A workspace opens in Work (`/?v=work&room={id}`). The link every room tool
 * and every stored message carries, `/?v=chat&room={id}`, lands there too.
 */
import { afterEach, describe, expect, it } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";

import { formatViewRoute, parseViewRoute, useViewRoute } from "../use-view-route";

const ROOM = "11111111-1111-4111-8111-111111111111";

describe("the room parameter", () => {
  afterEach(() => window.history.replaceState(null, "", "/"));

  it("opens a workspace in Work, from the new link and the old one", () => {
    const open = { place: "work", tab: "workspaces", settingsPage: "providers", room: ROOM };
    expect(parseViewRoute(`?v=work&room=${ROOM}`)).toEqual(open);
    expect(parseViewRoute(`?v=chat&room=${ROOM}`)).toEqual(open);
    expect(parseViewRoute(`?room=${ROOM}`)).toEqual(open);
  });

  it("adds no room key when there is none", () => {
    expect("room" in parseViewRoute("?v=chat")).toBe(false);
    expect("room" in parseViewRoute("?v=work")).toBe(false);
  });

  it("ignores a room on any other tab, and a value that is not a room id", () => {
    expect(parseViewRoute(`?v=work&tab=tasks&room=${ROOM}`).room).toBeUndefined();
    expect(parseViewRoute(`?v=inbox&room=${ROOM}`).room).toBeUndefined();
    expect(parseViewRoute("?v=chat&room=agent:main:primary")).toEqual({
      place: "chat",
      settingsPage: "providers",
    });
  });

  it("writes the one link a workspace has", () => {
    expect(formatViewRoute({ place: "work", tab: "workspaces", settingsPage: "providers", room: ROOM })).toBe(
      `?v=work&room=${ROOM}`,
    );
  });

  it("opens and leaves a workspace through the hook", () => {
    const { result } = renderHook(() => useViewRoute());
    act(() => result.current.openRoom(ROOM));
    expect(window.location.search).toBe(`?v=work&room=${ROOM}`);
    expect(result.current).toMatchObject({ place: "work", room: ROOM });

    // Leaving goes back to the main conversation, as it always has.
    act(() => result.current.openRoom(null));
    expect(window.location.search).toBe("?v=chat");
    expect(result.current.room).toBeUndefined();
  });

  it("strips a malformed room from the address bar on load", async () => {
    window.history.replaceState(null, "", "/?v=chat&room=not-a-room");
    renderHook(() => useViewRoute());
    await waitFor(() => expect(window.location.search).toBe("?v=chat"));
  });

  it("follows an old workspace link opened inside the app, keeping the item it names", async () => {
    window.history.replaceState(null, "", "/?v=work&tab=goals");
    const { result } = renderHook(() => useViewRoute());
    act(() => {
      window.history.pushState(null, "", `/?v=chat&room=${ROOM}&item=i1`);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(result.current).toMatchObject({ place: "work", tab: "workspaces", room: ROOM });
    await waitFor(() => expect(window.location.search).toBe(`?v=work&room=${ROOM}&item=i1`));
    act(() => result.current.navigate("inbox"));
    expect(window.location.search).toBe("?v=inbox");
  });

  it("tells a view that reads the address itself about every navigation", () => {
    const { result } = renderHook(() => useViewRoute());
    const seen: string[] = [];
    const read = () => seen.push(window.location.search);
    window.addEventListener("popstate", read);
    act(() => result.current.openRoom(ROOM));
    act(() => result.current.navigate("work", "tasks"));
    window.removeEventListener("popstate", read);
    expect(seen).toEqual([`?v=work&room=${ROOM}`, "?v=work&tab=tasks"]);
  });
});
