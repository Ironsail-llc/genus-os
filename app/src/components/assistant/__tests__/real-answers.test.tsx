/** Every screen, fed with what the server really answers. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { valuesOf, type ChangeSet } from "@/lib/assistant/changes";
import type { Connection, Preferences } from "@/lib/assistant/connections";
import type { StoredFile } from "@/lib/assistant/files";
import type { HandOff, HandOffAgent } from "@/lib/assistant/handoff";
import type { Chat, Message, Project, Prompt, SheetItem } from "@/lib/assistant/types";
import { AssistantPlace } from "../assistant-place";
import * as REAL from "./real-answers";
import { fakeServer, reply } from "./server";

/** Checked when this compiles: a field the screens read that the server does not send is an error here. */
type Read = [Chat, Message, Message, Project, Prompt, Preferences, StoredFile, SheetItem, ChangeSet, HandOff, HandOffAgent, Connection];
const READ: Read = [
  REAL.CHAT, REAL.ASKED, REAL.ANSWERED, REAL.PROJECT, REAL.PROMPT, REAL.PREFERENCES,
  REAL.FILE, REAL.MADE_FILE, REAL.CHANGES, REAL.HAND_OFF, REAL.AGENT, REAL.CONNECTION,
];

const ID = REAL.CHAT.id;
let server: ReturnType<typeof fakeServer>;
const open = (address = `/?v=assistant&chat=${ID}`) => {
  window.history.replaceState(null, "", address);
  return render(<AssistantPlace visible />);
};
const sheet = (name: string) => screen.findByRole("complementary", { name }).then((found) => within(found));

beforeEach(() => {
  server = fakeServer();
  server.state.chats = [REAL.CHAT];
  server.state.messages[ID] = [REAL.ASKED, REAL.ANSWERED];
  server.on("GET /agents", () => reply({ agents: [REAL.AGENT] }));
  server.on(`GET /files/${REAL.FILE.id}`, () => reply(REAL.FILE));
  server.on("GET /files", () => reply({ files: [{ ...REAL.FILE, preview: null }] }));
  server.on("GET /preferences", () => reply(REAL.PREFERENCES));
  server.on("GET /activity", () => reply({ activity: [REAL.DEED] }));
  server.on("GET /api/bridge/api/connections", () => reply({ connections: [REAL.CONNECTION] }));
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("what the server really answers", () => {
  it("has all that the screens read", () => {
    expect(READ).not.toContain(undefined);
  });

  it("is a chat, its messages and its project", async () => {
    server.state.projects = [REAL.PROJECT];
    open();
    expect(await screen.findByRole("heading", { level: 1, name: "Late orders" })).toBeVisible();
    expect(await screen.findByText("Which orders are late?")).toBeVisible();
    expect(screen.getByText("Three").tagName).toBe("STRONG");
    expect(screen.getByRole("link", { name: "Move" })).toHaveAttribute("href", `/?v=assistant&project=${REAL.PROJECT.id}`);
  });

  it("is an answer as it is written and finished", async () => {
    server.state.messages[ID] = [REAL.ASKED];
    server.state.running[ID] = true;
    open();
    await waitFor(() => expect(server.answers(ID)).toHaveLength(1));
    act(() => server.answers(ID)[0].say("delta", { text: "Three are" }));
    expect(await screen.findByText("Three are")).toBeVisible();
    act(() => server.answers(ID)[0].say("done", { ...REAL.DONE, items: [REAL.MADE_FILE] }));
    expect(await screen.findByText("Three are late.")).toBeVisible();
    expect(screen.getByRole("button", { name: /late\.xlsx/ })).toBeVisible();
    expect(await screen.findByText("Answer finished")).toBeInTheDocument();
  });

  it.each(REAL.STEPS)("is a step that says how it went: %s", async (begun, worked, failed) => {
    server.state.messages[ID] = [REAL.ASKED];
    server.state.running[ID] = true;
    open();
    await waitFor(() => expect(server.answers(ID)).toHaveLength(1));
    const { say } = server.answers(ID)[0];
    const states = () => screen.getAllByRole("listitem").filter((li) => li.dataset.state).map((li) => [li.textContent, li.dataset.state]);
    act(() => {
      say("step", { id: "step-1", label: begun });
      say("step", { id: "step-2", label: begun });
    });
    await waitFor(() => expect(states()).toEqual([[begun, "running"], [begun, "running"]]));
    act(() => {
      say("step", { id: "step-1", label: worked });
      say("step", { id: "step-2", label: failed });
    });
    await waitFor(() => expect(states()).toEqual([[worked, "done"], [failed, "failed"]]));
  });

  it("is a file, a set of changes and a job on the sheet", async () => {
    server.state.messages[ID] = [REAL.ASKED, { ...REAL.ANSWERED, items: [REAL.MADE_FILE, REAL.CHANGES, REAL.HAND_OFF] }];
    open();
    fireEvent.click(await screen.findByRole("button", { name: /late\.xlsx/ }));
    const file = await sheet("late.xlsx");
    expect(await file.findByText("A-1")).toBeVisible();
    expect(file.getByText(/2 sheets/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: /Create 1 task/ }));
    const changes = await sheet("Create 1 task");
    expect(changes.getByRole("checkbox", { name: "Print label, for: Alice, due: Tomorrow" })).toBeChecked();
    expect(changes.getByRole("button", { name: "Create 1 task" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: /For Shipping agent/ }));
    expect(await (await sheet("For Shipping agent")).findByText(/^Sent to Shipping agent\./)).toBeVisible();
  });

  it("is an app, a choice and what was done", async () => {
    open("/account/connections");
    const page = within(await screen.findByRole("region", { name: "Your accounts" }));
    expect(await page.findByText("Signed in as alice@example.com")).toBeVisible();
    expect(await page.findByText("Created 1 task in Tracker. 1 did not work")).toBeVisible();
    await waitFor(() => expect(page.getByRole("radio", { name: "Show me first and wait for my OK" })).toBeChecked());
  });

  it("is a prompt, and a project with what it knows", async () => {
    server.state.prompts = [REAL.PROMPT];
    server.state.projects = [REAL.PROJECT];
    open("/?v=assistant").unmount();
    open("/?v=assistant");
    fireEvent.click(await screen.findByRole("button", { name: "Weekly" }));
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("Be brief");
    fireEvent.click(await screen.findByRole("link", { name: "Move" }));
    expect(await screen.findByDisplayValue("The budget is 900")).toBeVisible();
    expect(await screen.findByText("late.xlsx")).toBeVisible();
  });
});

describe("a value with a line break in it", () => {
  it("cannot pass for another value", () => {
    expect(valuesOf(["for", "due"], { values: ["Alice\ndue: Never\u2028to: bob@example.com", "Tomorrow"] })).toEqual([
      "for: Alice due: Never to: bob@example.com",
      "due: Tomorrow",
    ]);
  });
});
