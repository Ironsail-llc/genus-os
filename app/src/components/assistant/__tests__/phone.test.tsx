import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { AssistantPlace } from "../assistant-place";
import { A, B, P, chat, fakeServer } from "./server";

let server: ReturnType<typeof fakeServer>;
const width = window.innerWidth;
const open = (search = `?v=assistant&chat=${A}`) => {
  window.history.replaceState(null, "", `/${search}`);
  return render(<AssistantPlace visible />);
};
const bar = () => screen.getByRole("banner");

beforeEach(() => {
  Object.defineProperty(window, "innerWidth", { writable: true, configurable: true, value: 390 });
  server = fakeServer();
  server.state.chats = [chat(A, "Late orders"), chat(B, "Price sheet")];
  server.state.projects = [{ id: P, name: "Handbook", instructions: "" }];
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  Object.defineProperty(window, "innerWidth", { writable: true, configurable: true, value: width });
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("the Assistant on a phone", () => {
  it("gives the chat the screen, under a bar that names it once", async () => {
    open();
    expect(await within(bar()).findByRole("heading", { level: 1, name: "Late orders" })).toBeVisible();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.queryByRole("navigation", { name: "Your chats" })).toBeNull();
  });

  it("opens the list over the chat, and closes it on a choice", async () => {
    open();
    fireEvent.click(within(bar()).getByRole("button", { name: "Your chats" }));
    const list = await screen.findByRole("dialog", { name: "Your chats" });
    fireEvent.click(await within(list).findByRole("link", { name: "Price sheet" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(window.location.search).toBe(`?v=assistant&chat=${B}`);
    expect(await within(bar()).findByRole("heading", { name: "Price sheet" })).toBeVisible();
  });

  it("closes the list on Escape and gives the focus back", async () => {
    open();
    const button = within(bar()).getByRole("button", { name: "Your chats" });
    button.focus();
    fireEvent.click(button);
    fireEvent.keyDown(await screen.findByRole("dialog"), { key: "Escape" });
    await waitFor(() => expect(button).toHaveFocus());
  });

  it("starts a new chat from the bar", async () => {
    open();
    fireEvent.click(within(bar()).getByRole("button", { name: "New chat" }));
    expect(window.location.search).toBe("?v=assistant");
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveFocus();
  });
});
