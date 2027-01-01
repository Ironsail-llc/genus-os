/** Words a person keeps to use again, from the opening screen. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import type { Prompt } from "@/lib/assistant/types";
import { AssistantPlace } from "../assistant-place";
import { fakeServer, reply } from "./server";

let server: ReturnType<typeof fakeServer>;
const SUM: Prompt = { id: "p1", title: "Sum up my notes", body: "Sum up these notes: " };
const open = () => {
  window.history.replaceState(null, "", "/?v=assistant");
  return render(<AssistantPlace visible />);
};
const openPrompts = async () => {
  open();
  fireEvent.click(await screen.findByRole("button", { name: "Saved prompts" }));
  return within(await screen.findByRole("dialog", { name: "Saved prompts" }));
};
const write = (box: HTMLElement, value: string) => fireEvent.change(box, { target: { value } });
const changes = () => server.calls.filter((c) => c.method !== "GET");

beforeEach(() => {
  server = fakeServer();
  server.state.prompts = [SUM];
  server.on("POST /prompts", (body) => {
    const made = { id: "p2", ...body } as Prompt;
    server.state.prompts = [...server.state.prompts, made];
    return reply(made, 201);
  });
  server.on("PATCH /prompts/p1", (body) => {
    server.state.prompts = server.state.prompts.map((p) => (p.id === "p1" ? { ...p, ...body } : p));
    return reply(server.state.prompts[0]);
  });
  server.on("DELETE /prompts/p1", () => {
    server.state.prompts = [];
    return new Response(null, { status: 204 });
  });
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("saved prompts", () => {
  it("offers every one of them on the opening screen", async () => {
    server.state.prompts = [1, 2, 3, 4].map((n) => ({ id: `p${n}`, title: `Prompt ${n}`, body: `Words ${n}` }));
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Prompt 4" }));
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("Words 4");
  });

  it("keeps a new one, which is then offered", async () => {
    const dialog = await openPrompts();
    fireEvent.click(await dialog.findByRole("button", { name: "New prompt" }));
    const name = dialog.getByRole("textbox", { name: "Name" });
    expect(name).toHaveFocus();
    expect(dialog.getByRole("button", { name: "Save" })).toBeDisabled();
    write(name, "Chase it");
    write(dialog.getByRole("textbox", { name: "What it puts in the message box" }), "Chase this: ");
    fireEvent.click(dialog.getByRole("button", { name: "Save" }));
    expect(await dialog.findByText("Chase it")).toBeVisible();
    expect(changes()).toMatchObject([{ method: "POST", path: "/prompts", body: { title: "Chase it", body: "Chase this: " } }]);
    fireEvent.click(dialog.getByRole("button", { name: "Close" }));
    expect(await screen.findByRole("button", { name: "Chase it" })).toBeVisible();
    await waitFor(() => expect(screen.getByRole("button", { name: "Saved prompts" })).toHaveFocus());
  });

  it("changes one", async () => {
    const dialog = await openPrompts();
    fireEvent.click(await dialog.findByRole("button", { name: "Change Sum up my notes" }));
    expect(dialog.getByRole("textbox", { name: "What it puts in the message box" })).toHaveValue(SUM.body);
    write(dialog.getByRole("textbox", { name: "Name" }), "Sum up");
    fireEvent.click(dialog.getByRole("button", { name: "Save" }));
    expect(await dialog.findByText("Sum up")).toBeVisible();
    expect(changes()).toMatchObject([{ method: "PATCH", path: "/prompts/p1", body: { title: "Sum up", body: SUM.body } }]);
  });

  it("deletes one only when that is said twice", async () => {
    const dialog = await openPrompts();
    fireEvent.click(await dialog.findByRole("button", { name: "Delete Sum up my notes" }));
    expect(changes()).toHaveLength(0);
    fireEvent.click(dialog.getByRole("button", { name: "Keep" }));
    fireEvent.click(dialog.getByRole("button", { name: "Delete Sum up my notes" }));
    fireEvent.click(dialog.getByRole("button", { name: "Delete" }));
    expect(await dialog.findByText("Nothing saved yet.")).toBeVisible();
    expect(changes()).toMatchObject([{ method: "DELETE", path: "/prompts/p1" }]);
  });

  it("keeps the words when they were not saved, and says so", async () => {
    server.on("POST /prompts", () => reply({}, 500));
    const dialog = await openPrompts();
    fireEvent.click(await dialog.findByRole("button", { name: "New prompt" }));
    write(dialog.getByRole("textbox", { name: "Name" }), "Chase it");
    write(dialog.getByRole("textbox", { name: "What it puts in the message box" }), "Chase this");
    fireEvent.click(dialog.getByRole("button", { name: "Save" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("The prompt was not saved.");
    expect(dialog.getByRole("textbox", { name: "Name" })).toHaveValue("Chase it");
  });

  it("does not say it was not saved when the reply was lost", async () => {
    server.on("POST /prompts", () => Promise.reject(new TypeError("offline")));
    const dialog = await openPrompts();
    fireEvent.click(await dialog.findByRole("button", { name: "New prompt" }));
    write(dialog.getByRole("textbox", { name: "Name" }), "Chase it");
    write(dialog.getByRole("textbox", { name: "What it puts in the message box" }), "Chase this");
    fireEvent.click(dialog.getByRole("button", { name: "Save" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent(/^There was no answer, so this may have been done\. Look before you try again\.$/);
  });

  it("says when they could not be read, and asks again", async () => {
    let down = true;
    server.on("GET /prompts", () => (down ? reply({}, 500) : undefined));
    const dialog = await openPrompts();
    expect(await dialog.findByRole("alert")).toHaveTextContent("Your prompts could not be loaded.");
    down = false;
    await act(async () => fireEvent.click(dialog.getByRole("button", { name: "Try again" })));
    expect(await dialog.findByText(SUM.title)).toBeVisible();
  });
});
