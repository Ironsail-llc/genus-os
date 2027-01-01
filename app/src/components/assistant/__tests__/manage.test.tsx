/** Deleting chats and projects, and moving a chat into or out of a project. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { AssistantPlace } from "../assistant-place";
import { A, B, P, chat, fakeServer, refuse, reply, said } from "./server";

const C = "eeeeeeee-1111-4111-8111-111111111111";
const P2 = "ffffffff-1111-4111-8111-111111111111";
let server: ReturnType<typeof fakeServer>;
const open = (search = "?v=assistant") => {
  window.history.replaceState(null, "", `/${search}`);
  return render(<AssistantPlace visible />);
};
const list = () => within(screen.getByRole("navigation", { name: "Your chats" }));
const page = () => within(screen.getByRole("region", { name: "Project" }));
const menu = async (where: ReturnType<typeof list>, name: string) => {
  fireEvent.keyDown(await where.findByRole("button", { name: `Options for ${name}` }), { key: "Enter" });
  await screen.findByRole("menu");
};
const pick = async (item: string) => fireEvent.click(await screen.findByRole("menuitem", { name: item }));
const moveTo = async (project: string) => {
  fireEvent.keyDown(await screen.findByRole("menuitem", { name: "Move to project" }), { key: "ArrowRight" });
  await pick(project);
};
const writes = () => server.calls.filter((c) => c.method !== "GET").map(({ method, path, body }) => ({ method, path, body }));

beforeEach(() => {
  server = fakeServer();
  server.state.chats = [chat(A, "Late orders"), chat(B, "Price sheet"), chat(C, "Who is off", { projectId: P })];
  server.state.messages[A] = [said(1, "user", "Which are late?")];
  server.state.projects = [{ id: P, name: "Handbook", instructions: "" }, { id: P2, name: "Returns", instructions: "" }];
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("deleting a chat", () => {
  it("is the last choice, says what goes, and does nothing until that is confirmed", async () => {
    open();
    await menu(list(), "Late orders");
    expect(screen.getAllByRole("menuitem").map((i) => i.textContent)).toEqual(["Rename", "Move to project", "Archive", "Delete"]);
    await pick("Delete");
    const ask = within(await screen.findByRole("alertdialog", { name: "Delete Late orders?" }));
    expect(ask.getByText("Its messages and files are deleted with it. This cannot be undone.")).toBeVisible();
    await waitFor(() => expect(ask.getByRole("button", { name: "Cancel" })).toHaveFocus());
    fireEvent.click(ask.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(list().getByRole("button", { name: "Options for Late orders" })).toHaveFocus());
    expect(writes()).toEqual([]);
  });

  it("goes to the opening screen when it was the open one", async () => {
    open(`?v=assistant&chat=${A}`);
    await screen.findByText("Which are late?");
    await menu(list(), "Late orders");
    await pick("Delete");
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(window.location.search).toBe("?v=assistant"));
    await waitFor(() => expect(list().queryByRole("link", { name: "Late orders" })).toBeNull());
    expect(writes()).toEqual([{ method: "DELETE", path: `/chats/${A}`, body: {} }]);
    expect(screen.queryByText("This chat is not here")).toBeNull();
  });

  it("leaves another open chat where it is", async () => {
    open(`?v=assistant&chat=${A}`);
    await menu(list(), "Price sheet");
    await pick("Delete");
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(list().queryByRole("link", { name: "Price sheet" })).toBeNull());
    expect(window.location.search).toBe(`?v=assistant&chat=${A}`);
    await waitFor(() => expect(list().getByRole("button", { name: "New chat" })).toHaveFocus());
  });

  it.each([0, 502, 504])("does not say it is still there when the reply was lost (%i)", async (status) => {
    server.on(`DELETE /chats/${A}`, () => {
      server.state.chats = server.state.chats.filter((c) => c.id !== A);
      return status ? reply({}, status) : Promise.reject(new TypeError("offline"));
    });
    open();
    await menu(list(), "Late orders");
    await pick("Delete");
    const ask = within(await screen.findByRole("alertdialog"));
    fireEvent.click(ask.getByRole("button", { name: "Delete" }));
    expect(await ask.findByRole("alert")).toHaveTextContent(/^There was no answer, so this may have been done\./);
  });

  it("says so when it did not work, and is done when the chat was gone already", async () => {
    server.on(`DELETE /chats/${A}`, () => reply({}, 500));
    open();
    await menu(list(), "Late orders");
    await pick("Delete");
    const ask = within(await screen.findByRole("alertdialog"));
    fireEvent.click(ask.getByRole("button", { name: "Delete" }));
    expect(await ask.findByRole("alert")).toHaveTextContent("Late orders was not deleted.");
    server.on(`DELETE /chats/${A}`, () => {
      server.state.chats = server.state.chats.filter((c) => c.id !== A);
      return refuse(404, "not_found", "That is not here.");
    });
    fireEvent.click(ask.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(list().queryByRole("link", { name: "Late orders" })).toBeNull();
  });

  it("works for an archived one too", async () => {
    server.state.chats = [chat(A, "Late orders", { archived: true })];
    open();
    fireEvent.click(await list().findByRole("button", { name: "Archived chats" }));
    fireEvent.click(await list().findByRole("button", { name: "Delete Late orders" }));
    fireEvent.click(within(await screen.findByRole("alertdialog", { name: "Delete Late orders?" })).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(await list().findByText("Nothing is archived.")).toBeVisible();
  });
});

describe("deleting a project", () => {
  it("says that its files go and its chats stay, and shows them", async () => {
    open(`?v=assistant&project=${P}`);
    await menu(list(), "Handbook");
    expect(screen.getAllByRole("menuitem").map((i) => i.textContent)).toEqual(["Rename", "Delete"]);
    await pick("Delete");
    const ask = within(await screen.findByRole("alertdialog", { name: "Delete Handbook?" }));
    expect(
      ask.getByText("Its files and instructions are deleted with it. Its chats stay, outside any project. This cannot be undone."),
    ).toBeVisible();
    fireEvent.click(ask.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(window.location.search).toBe("?v=assistant"));
    expect(await list().findByRole("link", { name: "Who is off" })).toBeVisible();
    await waitFor(() => expect(list().queryByRole("link", { name: "Handbook" })).toBeNull());
    expect(writes()).toEqual([{ method: "DELETE", path: `/projects/${P}`, body: {} }]);
  });
});

describe("moving a chat", () => {
  it("goes into a project, with a way back", async () => {
    open(`?v=assistant&chat=${A}`);
    await menu(list(), "Late orders");
    await moveTo("Handbook");
    expect(await list().findByText("Moved Late orders to Handbook.")).toBeVisible();
    await waitFor(() => expect(list().queryByRole("link", { name: "Late orders" })).toBeNull());
    // Still open, and the list says where it is now.
    expect(window.location.search).toBe(`?v=assistant&chat=${A}`);
    expect(list().getByRole("link", { name: "Handbook" })).toHaveAttribute("aria-current", "true");
    fireEvent.click(list().getByRole("button", { name: "Undo" }));
    expect(await list().findByRole("link", { name: "Late orders" })).toBeVisible();
    expect(writes().map((w) => w.body)).toEqual([{ projectId: P }, { projectId: null }]);
  });

  it("is not offered where there is no project", async () => {
    server.state.projects = [];
    open();
    await menu(list(), "Late orders");
    expect(screen.queryByRole("menuitem", { name: "Move to project" })).toBeNull();
  });

  it("goes to another project or out of any, from the project's page", async () => {
    open(`?v=assistant&project=${P}`);
    await menu(page(), "Who is off");
    expect(screen.getAllByRole("menuitem").map((i) => i.textContent)).toEqual([
      "Rename", "Move to project", "Take out of Handbook", "Archive", "Delete",
    ]);
    await pick("Take out of Handbook");
    expect(await list().findByRole("link", { name: "Who is off" })).toBeVisible();
    expect(await page().findByText("No chats yet.")).toBeVisible();
    fireEvent.click(page().getByRole("button", { name: "Undo" }));
    await menu(page(), "Who is off");
    fireEvent.keyDown(await screen.findByRole("menuitem", { name: "Move to project" }), { key: "ArrowRight" });
    expect(await screen.findByRole("menuitem", { name: "Returns" })).toBeVisible();
    expect(screen.queryByRole("menuitem", { name: "Handbook" })).toBeNull();
  });

  it("says when it did not work", async () => {
    server.on(`PATCH /chats/${A}`, () => reply({}, 500));
    open();
    await menu(list(), "Late orders");
    await moveTo("Returns");
    expect(await list().findByRole("alert")).toHaveTextContent("The chat was not moved.");
    expect(list().getByRole("link", { name: "Late orders" })).toBeVisible();
  });
});
