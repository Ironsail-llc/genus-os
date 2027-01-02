/** Done under your name: what the Assistant did as this person. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";

import { AssistantPlace } from "../assistant-place";
import { fakeServer, reply } from "./server";

let server: ReturnType<typeof fakeServer>;
const open = async () => {
  window.history.replaceState(null, "", "/account/connections");
  render(<AssistantPlace visible />);
  return within(await screen.findByRole("region", { name: "Done under your name" }));
};
beforeEach(() => {
  server = fakeServer();
  server.on("GET /api/bridge/api/connections", () => reply({ connections: [] }));
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("done under your name", () => {
  it("gives today's by the clock and older ones by the day", async () => {
    const today = new Date();
    today.setHours(0, 1);
    const old = new Date(today.getTime() - 86_400_000);
    server.on("GET /activity", () =>
      reply({ activity: [{ id: "1", at: today.toISOString(), text: "Created 3 tasks in Tracker" }, { id: "2", at: old.toISOString(), text: "Read a file" }] }),
    );
    const list = await open();
    const [first, second] = await list.findAllByRole("listitem");
    expect(first).toHaveTextContent(`${today.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}Created 3 tasks in Tracker`);
    expect(second).toHaveTextContent("YesterdayRead a file");
  });

  it("says when there is nothing, and when it could not be read", async () => {
    server.on("GET /activity", () => reply({ activity: [] }));
    expect(await (await open()).findByText("Nothing yet.")).toBeVisible();
  });

  it("does not show an unread list as an empty one", async () => {
    server.on("GET /activity", () => reply({}, 500));
    const list = await open();
    expect(await list.findByText("This list could not be loaded.")).toBeVisible();
    expect(list.queryByText("Nothing yet.")).toBeNull();
  });
});
