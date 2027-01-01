import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { AssistantPlace } from "../assistant-place";
import { A, B, NEW, P, chat, fakeServer, reply } from "./server";

let server: ReturnType<typeof fakeServer>;
const open = (search = `?v=assistant&project=${P}`) => {
  window.history.replaceState(null, "", `/${search}`);
  return render(<AssistantPlace visible />);
};
const list = () => screen.getByRole("navigation", { name: "Your chats" });
const page = () => screen.getByRole("region", { name: "Project" });

beforeEach(() => {
  server = fakeServer();
  server.state.projects = [{ id: P, name: "Handbook", instructions: "Be brief." }];
  server.state.chats = [chat(A, "Who is off on Monday", { projectId: P }), chat(B, "Something else")];
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("a project's page", () => {
  it("shows its own chats and how to work in it", async () => {
    open();
    expect(await within(page()).findByRole("heading", { level: 1, name: "Handbook" })).toBeVisible();
    expect(await within(page()).findByRole("link", { name: /Who is off on Monday\s*Today/ })).toBeVisible();
    expect(within(page()).queryByText("Something else")).toBeNull();
    expect(within(page()).getByRole("textbox", { name: "How to work here" })).toHaveValue("Be brief.");
    expect(within(list()).getByRole("link", { name: "Handbook" })).toHaveAttribute("aria-current", "page");
  });

  it("starts a chat that belongs to it", async () => {
    open();
    fireEvent.change(await within(page()).findByRole("textbox", { name: "Message" }), { target: { value: "Hello" } });
    fireEvent.click(within(page()).getByRole("button", { name: "Send" }));
    await waitFor(() => expect(window.location.search).toBe(`?v=assistant&chat=${NEW}`));
    expect(server.calls.find((c) => c.method === "POST")?.body).toEqual({ projectId: P });
    // The list still says where the person is: in that project.
    expect(within(list()).getByRole("link", { name: "Handbook" })).toHaveAttribute("aria-current", "true");
  });

  it("saves the instructions when asked, and says so", async () => {
    open();
    const box = await within(page()).findByRole("textbox", { name: "How to work here" });
    expect(within(page()).queryByRole("button", { name: "Save" })).toBeNull();
    fireEvent.change(box, { target: { value: "Give the order number." } });
    fireEvent.click(within(page()).getByRole("button", { name: "Save" }));
    expect(await within(page()).findByText("Saved")).toBeVisible();
    expect(server.calls.find((c) => c.method === "PATCH")?.body).toEqual({ instructions: "Give the order number." });
    expect(within(page()).queryByRole("button", { name: "Save" })).toBeNull();
  });

  it("keeps the words when they could not be saved", async () => {
    server.on(`PATCH /projects/${P}`, () => reply({}, 500));
    open();
    const box = await within(page()).findByRole("textbox", { name: "How to work here" });
    fireEvent.change(box, { target: { value: "New" } });
    fireEvent.click(within(page()).getByRole("button", { name: "Save" }));
    expect(await within(page()).findByRole("alert")).toHaveTextContent("were not saved");
    expect(box).toHaveValue("New");
  });

  it("says there are no chats yet, and when they could not be read", async () => {
    server.state.chats = [];
    const view = open();
    expect(await within(page()).findByText("No chats yet.")).toBeVisible();
    view.unmount();
    server.on("GET /chats", (_, url) => (url.searchParams.has("projectId") ? reply({}, 500) : undefined));
    open();
    expect(await within(page()).findByText("This project's chats could not be loaded.")).toBeVisible();
  });

  it("says a project is not there", async () => {
    open(`?v=assistant&project=${NEW}`);
    expect(await within(page()).findByRole("heading", { name: "This project is not here" })).toBeVisible();
  });
});

describe("making a project", () => {
  it("takes a name in the list and opens the new page", async () => {
    server.state.projects = [];
    open("?v=assistant");
    fireEvent.click(await within(list()).findByRole("button", { name: "New project" }));
    const box = within(list()).getByRole("textbox", { name: "Project name" });
    expect(box).toHaveFocus();
    fireEvent.change(box, { target: { value: "Stock take" } });
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(window.location.search).toBe(`?v=assistant&project=${P}`));
    expect(await within(page()).findByRole("heading", { level: 1, name: "Stock take" })).toBeVisible();
  });

  // The focus moves to the button while the key is still down: a browser would press it.
  it.each(["Enter", "Escape"])("uses %s up, so it does not open a second box", async (key) => {
    open("?v=assistant");
    fireEvent.click(await within(list()).findByRole("button", { name: "New project" }));
    const box = within(list()).getByRole("textbox", { name: "Project name" });
    fireEvent.change(box, { target: { value: "Stock take" } });
    expect(fireEvent.keyDown(box, { key })).toBe(false);
    await act(async () => {});
  });

  it("leaves the focus with somebody who clicked elsewhere", async () => {
    open("?v=assistant");
    fireEvent.click(await within(list()).findByRole("button", { name: "New project" }));
    const message = screen.getByRole("textbox", { name: "Message" });
    act(() => message.focus());
    expect(within(list()).queryByRole("textbox", { name: "Project name" })).toBeNull();
    expect(message).toHaveFocus();
  });

  it("does not say it was not made when the reply was lost, and shows what is there", async () => {
    server.on("POST /projects", () => {
      server.state.projects = [...server.state.projects, { ...server.state.projects[0], id: NEW, name: "Returns" }];
      return Promise.reject(new TypeError("offline"));
    });
    open("?v=assistant");
    fireEvent.click(await within(list()).findByRole("button", { name: "New project" }));
    const box = within(list()).getByRole("textbox", { name: "Project name" });
    fireEvent.change(box, { target: { value: "Returns" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(await within(list()).findByRole("alert")).toHaveTextContent(/^There was no answer, so this may have been done\./);
    expect(await within(list()).findByRole("link", { name: "Returns" })).toBeVisible();
  });

  it("makes nothing on Escape, and says when it did not work", async () => {
    server.on("POST /projects", () => reply({}, 500));
    open("?v=assistant");
    fireEvent.click(await within(list()).findByRole("button", { name: "New project" }));
    fireEvent.keyDown(within(list()).getByRole("textbox", { name: "Project name" }), { key: "Escape" });
    await act(async () => {});
    expect(server.calls.some((c) => c.method === "POST")).toBe(false);
    expect(within(list()).getByRole("button", { name: "New project" })).toHaveFocus();
    fireEvent.click(within(list()).getByRole("button", { name: "New project" }));
    const box = within(list()).getByRole("textbox", { name: "Project name" });
    fireEvent.change(box, { target: { value: "X" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(await within(list()).findByRole("alert")).toHaveTextContent("The project was not made.");
  });
});
