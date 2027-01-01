/** The Assistant's open chat or project is in the address, and nowhere else's. */
import { afterEach, describe, expect, it } from "vitest";
import { act, renderHook } from "@testing-library/react";

import { formatViewRoute, parseViewRoute, useViewRoute } from "../use-view-route";

const CHAT = "11111111-1111-4111-8111-111111111111";
const PROJECT = "22222222-2222-4222-8222-222222222222";

describe("the Assistant's address", () => {
  afterEach(() => window.history.replaceState(null, "", "/"));

  it("reads the open chat or project", () => {
    expect(parseViewRoute(`?v=assistant&chat=${CHAT}`)).toMatchObject({ place: "assistant", chat: CHAT });
    expect(parseViewRoute(`?v=assistant&project=${PROJECT}`)).toMatchObject({ place: "assistant", project: PROJECT });
  });

  it("ignores an id that is not one, and a chat named on another place", () => {
    expect(parseViewRoute("?v=assistant&chat=../x").chat).toBeUndefined();
    expect(parseViewRoute(`?v=work&chat=${CHAT}`).chat).toBeUndefined();
  });

  it("opens one thing at a time: a chat wins over a project", () => {
    const route = parseViewRoute(`?v=assistant&chat=${CHAT}&project=${PROJECT}`);
    expect(route.project).toBeUndefined();
    expect(formatViewRoute(route, `?v=assistant&chat=${CHAT}&project=${PROJECT}`)).toBe(`?v=assistant&chat=${CHAT}`);
  });

  it("is moved by navigate, and left behind on leaving", () => {
    const { result } = renderHook(() => useViewRoute());
    act(() => result.current.navigate("assistant", undefined, { chat: CHAT }));
    expect(window.location.search).toBe(`?v=assistant&chat=${CHAT}`);
    act(() => result.current.navigate("assistant", undefined, { project: PROJECT }));
    expect(window.location.search).toBe(`?v=assistant&project=${PROJECT}`);
    act(() => result.current.navigate("inbox"));
    expect(window.location.search).toBe("?v=inbox");
  });

  it("leaves home where it was: a bare address is still Agent chat", () => {
    expect(parseViewRoute("").place).toBe("chat");
  });
});
