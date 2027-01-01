/** The sheet beside the chat, with a made-up kind of thing on it. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { AssistantPlace } from "../assistant-place";
import { SheetBody, SheetFoot, SheetHead } from "../sheet";
import { SHEETS, type SheetProps } from "../sheet-kinds";
import { A, B, chat, fakeServer, said } from "./server";

function Page({ item, onAskForChange }: SheetProps) {
  return (
    <>
      <SheetHead title={item.title} sub="For the tests" />
      <SheetBody>What is on it</SheetBody>
      <SheetFoot>
        <button type="button" onClick={onAskForChange}>Ask for a change</button>
      </SheetFoot>
    </>
  );
}

let server: ReturnType<typeof fakeServer>;
const width = window.innerWidth;
const setWidth = (value: number) =>
  Object.defineProperty(window, "innerWidth", { writable: true, configurable: true, value });
const open = () => {
  window.history.replaceState(null, "", `/?v=assistant&chat=${A}`);
  return render(<AssistantPlace visible />);
};
const card = () => screen.findByRole("button", { name: /A page/ });
const sheet = () => screen.queryByRole("complementary", { name: "A page" });
const page = { kind: "page", id: "i1", title: "A page" };

beforeEach(() => {
  SHEETS.page = { Body: Page, opensItself: true };
  server = fakeServer();
  server.state.chats = [chat(A, "Late orders"), chat(B, "Price sheet")];
  server.state.messages = {
    [A]: [said(1, "user", "Show me"), said(2, "assistant", "Here it is.", { items: [page, { kind: "not-known-here", id: "x", title: "Something new" }] })],
    [B]: [said(3, "user", "Hi"), said(4, "assistant", "Hello.")],
  };
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  delete SHEETS.page;
  setWidth(width);
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("the sheet beside the chat", () => {
  it("opens from its card, takes the focus, and gives it back", async () => {
    open();
    expect(sheet()).toBeNull();
    fireEvent.click(await card());
    expect(sheet()).toHaveTextContent("What is on it");
    expect(within(sheet()!).getByRole("heading", { name: "A page" })).toHaveFocus();
    expect(await card()).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(within(sheet()!).getByRole("button", { name: "Close" }));
    expect(sheet()).toBeNull();
    expect(await card()).toHaveFocus();
  });

  it("closes on Escape", async () => {
    open();
    fireEvent.click(await card());
    fireEvent.keyDown(sheet()!, { key: "Escape" });
    expect(sheet()).toBeNull();
  });

  it("shows no card for something this dashboard cannot open", async () => {
    open();
    await card();
    expect(screen.queryByText("Something new")).toBeNull();
  });

  it("does not follow somebody into another chat", async () => {
    open();
    fireEvent.click(await card());
    fireEvent.click(screen.getByRole("link", { name: "Price sheet" }));
    await screen.findByText("Hello.");
    expect(sheet()).toBeNull();
  });

  it("opens what has just been made, and leaves the focus in the message box", async () => {
    server.state.messages[A] = [said(1, "user", "Show me")];
    server.state.running[A] = true;
    open();
    await waitFor(() => expect(server.answers(A)).toHaveLength(1));
    const box = screen.getByRole("textbox", { name: "Message" });
    box.focus();
    act(() => server.finish(A, said(2, "assistant", "Here it is.", { items: [page] })));
    await waitFor(() => expect(sheet()).toBeInTheDocument());
    expect(box).toHaveFocus();
  });

  it("asks for a change in the message box", async () => {
    open();
    fireEvent.click(await card());
    const box = screen.getByRole("textbox", { name: "Message" });
    expect(box).toHaveAttribute("placeholder", "Ask for a change");
    fireEvent.click(screen.getByRole("button", { name: "Ask for a change" }));
    expect(box).toHaveFocus();
  });
});

describe("the sheet on a phone", () => {
  it("covers the chat, and asking for a change goes back to it", async () => {
    setWidth(390);
    open();
    fireEvent.click(await card());
    const dialog = await screen.findByRole("dialog", { name: "A page" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Ask for a change" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Message" })).toHaveFocus());
  });

  it("waits to be opened when something new is made", async () => {
    setWidth(390);
    server.state.messages[A] = [said(1, "user", "Show me")];
    server.state.running[A] = true;
    open();
    await waitFor(() => expect(server.answers(A)).toHaveLength(1));
    act(() => server.finish(A, said(2, "assistant", "Here it is.", { items: [page] })));
    await card();
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("sending to an agent from a phone", () => {
  it("is in the sheet's menu", async () => {
    setWidth(390);
    server.on("GET /agents", () => new Response(JSON.stringify({ agents: [{ id: "shipping", name: "Shipping agent" }] })));
    open();
    fireEvent.click(await card());
    const over = within(await screen.findByRole("dialog", { name: "A page" }));
    fireEvent.keyDown(over.getByRole("button", { name: "More" }), { key: "Enter" });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Send to an agent" }));
    const hand = within(await screen.findByRole("dialog", { name: "For an agent" }));
    expect(await hand.findByRole("button", { name: "Send to Shipping agent" })).toBeVisible();
    expect(hand.queryByRole("button", { name: "More" })).toBeNull();
  });
});
