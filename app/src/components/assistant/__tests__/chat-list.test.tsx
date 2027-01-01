import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { AssistantPlace } from "../assistant-place";
import { ROLE_REFUSAL } from "./real-answers";
import { A, B, P, chat, fakeServer, reply, said } from "./server";

let server: ReturnType<typeof fakeServer>;
const open = (search = "?v=assistant") => {
  window.history.replaceState(null, "", `/${search}`);
  return render(<AssistantPlace visible />);
};
const list = () => screen.getByRole("navigation", { name: "Your chats" });
const row = (name: string) => within(list()).findByRole("link", { name });
/** Open a row's menu from the keyboard and choose. */
async function choose(name: string, item: string) {
  fireEvent.keyDown(within(list()).getByRole("button", { name: `Options for ${name}` }), { key: "Enter" });
  fireEvent.click(await screen.findByRole("menuitem", { name: item }));
}

beforeEach(() => {
  server = fakeServer();
  server.state.chats = [chat(A, "Late orders"), chat(B, "Price sheet", { lastMessageAt: "2020-01-01T09:00:00Z" })];
  server.state.projects = [{ id: P, name: "Handbook", instructions: "" }];
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("the chat list", () => {
  it("lists projects, then today's and earlier chats, and marks the open one", async () => {
    open(`?v=assistant&chat=${A}`);
    expect(await row("Late orders")).toHaveAttribute("aria-current", "page");
    expect(await row("Handbook")).toBeInTheDocument();
    expect(within(list()).getAllByRole("heading").map((h) => h.textContent)).toEqual(["Projects", "Today", "Earlier"]);
    fireEvent.click(await row("Price sheet"));
    expect(window.location.search).toBe(`?v=assistant&chat=${B}`);
    expect(await row("Price sheet")).toHaveAttribute("aria-current", "page");
    expect(await row("Late orders")).not.toHaveAttribute("aria-current");
  });

  it("leaves a new tab to the browser", async () => {
    open();
    const link = await row("Late orders");
    expect(link).toHaveAttribute("href", `/?v=assistant&chat=${A}`);
    fireEvent.click(link, { metaKey: true });
    expect(window.location.search).toBe("?v=assistant");
  });

  it("says it is loading, then that there is nothing yet", async () => {
    server.state.chats = [];
    server.state.projects = [];
    open();
    expect(within(list()).getByRole("status", { name: "Loading your chats" })).toBeInTheDocument();
    expect(await within(list()).findByText("Your chats will be listed here.")).toBeInTheDocument();
  });

  it("says when the list could not be read, and reads it again", async () => {
    let down = true;
    server.on("GET /chats", () => (down ? reply({}, 500) : undefined));
    open();
    expect(await within(list()).findByText("Your chats could not be loaded.")).toBeInTheDocument();
    down = false;
    fireEvent.click(within(list()).getByRole("button", { name: "Try again" }));
    expect(await row("Late orders")).toBeInTheDocument();
  });

  it("reads nothing while another place has the screen", async () => {
    render(<AssistantPlace visible={false} />);
    await act(async () => {});
    expect(server.calls).toEqual([]);
  });

  it("names a chat the server has not named yet", async () => {
    server.state.chats = [chat(A, "")];
    open();
    expect(await row("New chat")).toHaveAttribute("href", `/?v=assistant&chat=${A}`);
  });
});

describe("renaming", () => {
  it("edits the name in place, saves on Enter and gives the focus back", async () => {
    open();
    await row("Late orders");
    await choose("Late orders", "Rename");
    const box = await screen.findByRole("textbox", { name: "New name" });
    await waitFor(() => expect(box).toHaveFocus());
    expect(box).toHaveValue("Late orders");
    fireEvent.change(box, { target: { value: "  Overdue orders " } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(await row("Overdue orders")).toHaveFocus();
    expect(server.calls.find((c) => c.method === "PATCH")).toMatchObject({ path: `/chats/${A}`, body: { title: "Overdue orders" } });
  });

  it("leaves the focus with somebody who clicked elsewhere", async () => {
    open();
    await row("Late orders");
    await choose("Late orders", "Rename");
    const box = await screen.findByRole("textbox", { name: "New name" });
    await waitFor(() => expect(box).toHaveFocus());
    fireEvent.change(box, { target: { value: "Overdue orders" } });
    const message = screen.getByRole("textbox", { name: "Message" });
    act(() => message.focus());
    expect(await row("Overdue orders")).toBeInTheDocument();
    expect(message).toHaveFocus();
  });

  it("changes nothing on Escape, or for an empty name", async () => {
    open();
    await row("Late orders");
    for (const [value, key] of [["Other", "Escape"], ["   ", "Enter"]]) {
      await choose("Late orders", "Rename");
      const box = await screen.findByRole("textbox", { name: "New name" });
      fireEvent.change(box, { target: { value } });
      fireEvent.keyDown(box, { key });
      expect(await row("Late orders")).toBeInTheDocument();
    }
    expect(server.calls.some((c) => c.method === "PATCH")).toBe(false);
  });

  it("keeps the old name and says so when it was refused", async () => {
    server.on(`PATCH /chats/${A}`, () => reply({}, 500));
    open();
    await row("Late orders");
    await choose("Late orders", "Rename");
    const box = await screen.findByRole("textbox", { name: "New name" });
    fireEvent.change(box, { target: { value: "Other" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(await within(list()).findByRole("alert")).toHaveTextContent("The name was not changed.");
    expect(await row("Late orders")).toBeInTheDocument();
  });
});

describe("a role that only reads", () => {
  it("is told why nothing changed", async () => {
    server.on(`PATCH /chats/${A}`, () => reply(ROLE_REFUSAL, 403));
    open();
    await row("Late orders");
    await choose("Late orders", "Archive");
    expect(await within(list()).findByRole("alert")).toHaveTextContent("The chat was not archived. Your role does not allow this.");
  });
});

describe("archiving", () => {
  it("takes the chat off the list, with a way back", async () => {
    open(`?v=assistant&chat=${A}`);
    await row("Late orders");
    await choose("Late orders", "Archive");
    await waitFor(() => expect(within(list()).queryByRole("link", { name: "Late orders" })).toBeNull());
    // The chat that was open is gone from the screen too.
    expect(window.location.search).toBe("?v=assistant");
    fireEvent.click(within(list()).getByRole("button", { name: "Undo" }));
    expect(await row("Late orders")).toBeInTheDocument();
  });

  it("keeps archived chats where they can be found and restored", async () => {
    server.state.chats = [chat(A, "Late orders", { archived: true})];
    open();
    await within(list()).findByText("Your chats will be listed here.");
    fireEvent.click(within(list()).getByRole("button", { name: "Archived chats" }));
    fireEvent.click(await within(list()).findByRole("button", { name: "Restore Late orders" }));
    fireEvent.click(within(list()).getByRole("button", { name: "Back to your chats" }));
    expect(await row("Late orders")).toBeInTheDocument();
  });
});

describe("searching", () => {
  const search = async (words: string) => {
    open();
    await row("Late orders");
    fireEvent.click(within(list()).getByRole("button", { name: "Search your chats" }));
    const box = screen.getByRole("searchbox", { name: "Search your chats" });
    expect(box).toHaveFocus();
    fireEvent.change(box, { target: { value: words } });
    return box;
  };

  it("finds words in the caller's chats and opens one", async () => {
    server.state.messages[B] = [said("m", "user", "the price of ink")];
    server.state.results = [{ chat: chat(B, "Price sheet"), snippet: "the price of ink" }];
    await search("ink");
    const found = await within(list()).findByRole("link", { name: /Price sheet.*the price of ink/ });
    expect(server.calls.filter((c) => c.path.startsWith("/search")).map((c) => c.path)).toEqual(["/search?q=ink"]);
    fireEvent.click(found);
    expect(window.location.search).toBe(`?v=assistant&chat=${B}`);
  });

  it("says when nothing matches, and when it could not look", async () => {
    const box = await search("zebra");
    expect(await within(list()).findByText("No chat mentions that.")).toBeInTheDocument();
    server.on("GET /search", () => reply({}, 503));
    fireEvent.change(box, { target: { value: "lion" } });
    expect(await within(list()).findByText("The search did not work.")).toBeInTheDocument();
  });

  it("closes on Escape and gives the focus back", async () => {
    const box = await search("x");
    fireEvent.keyDown(box, { key: "Escape" });
    expect(await row("Late orders")).toBeInTheDocument();
    expect(within(list()).getByRole("button", { name: "Search your chats" })).toHaveFocus();
  });
});
