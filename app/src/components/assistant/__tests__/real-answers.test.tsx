/** Every screen, fed with what the server really answers. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { valuesOf, type ChangeSet } from "@/lib/assistant/changes";
import type { Connection, Preferences } from "@/lib/assistant/connections";
import type { StoredFile } from "@/lib/assistant/files";
import type { HandOff, HandOffAgent } from "@/lib/assistant/handoff";
import type { Chat, Message, Project, Prompt, SheetItem, Step } from "@/lib/assistant/types";
import { AssistantPlace } from "../assistant-place";
import * as REAL from "./real-answers";
import { fakeServer, reply } from "./server";

/** Checked when this compiles: a field the screens read that the server does not send is an error here. */
type Read = [Chat, Message, Message, Project, Prompt, Preferences, StoredFile, SheetItem, ChangeSet, HandOff, HandOffAgent, Connection, Step];
const READ: Read = [
  REAL.CHAT, REAL.ASKED, REAL.ANSWERED, REAL.PROJECT, REAL.PROMPT, REAL.PREFERENCES,
  REAL.FILE, REAL.MADE_FILE, REAL.CHANGES, REAL.HAND_OFF, REAL.AGENT, REAL.CONNECTION, REAL.STEPS[0][0],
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

  it.each(REAL.STEPS)("is a step that says how it went: $label", async (begun, worked, failed) => {
    server.state.messages[ID] = [REAL.ASKED];
    server.state.running[ID] = true;
    open();
    await waitFor(() => expect(server.answers(ID)).toHaveLength(1));
    const { say } = server.answers(ID)[0];
    const states = () => screen.getAllByRole("listitem").filter((li) => li.dataset.state).map((li) => [li.textContent, li.dataset.state]);
    act(() => {
      say("step", begun);
      say("step", { ...begun, id: "step-2" });
    });
    await waitFor(() => expect(states()).toEqual([[begun.label, "running"], [begun.label, "running"]]));
    act(() => {
      say("step", worked);
      say("step", { ...failed, id: "step-2" });
    });
    await waitFor(() => expect(states()).toEqual([[worked.label, "done"], [failed.label, "failed"]]));
  });

  it("is the steps of an answer that is opened again", async () => {
    server.state.messages[ID] = [REAL.ASKED, REAL.ANSWERED_WITH_STEPS];
    open();
    expect((await screen.findByText("Looked at tasks")).closest("li")!.dataset.state).toBe("done");
    expect(screen.getByText("Could not use Tracker").closest("li")!.dataset.state).toBe("failed");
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
    expect(changes.getByText("For Tracker, as alice@example.com")).toBeVisible();
    expect(changes.getByRole("checkbox", { name: "Print label, for: Alice, due: Tomorrow" })).toBeChecked();
    expect(changes.getByRole("button", { name: "Create 1 task" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: /For Shipping agent/ }));
    expect(await (await sheet("For Shipping agent")).findByText(/^Sent to Shipping agent\./)).toBeVisible();
  });

  it("is an app, a choice and what was done", async () => {
    open("/account/connections");
    const page = within(await screen.findByRole("region", { name: "Your accounts" }));
    expect(await page.findByText("Signed in as alice@example.com")).toBeVisible();
    expect(page.getByText("Your own notes.")).toBeVisible();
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

describe("the instance's own line", () => {
  const LINE = REAL.PREFERENCES.note;
  it.each([["the opening screen", "/?v=assistant"], ["a chat", `/?v=assistant&chat=${ID}`], ["a project", `/?v=assistant&project=${REAL.PROJECT.id}`]])(
    "is under the message box of %s, and told with it",
    async (_, address) => {
      server.state.projects = [REAL.PROJECT];
      open(address);
      expect(await screen.findByText(LINE)).toBeVisible();
      expect(screen.getByRole("textbox", { name: "Message" })).toHaveAccessibleDescription(LINE);
    },
  );

  it("is not there when the instance has none, nor lost when a choice is saved", async () => {
    let note = "";
    server.on("GET /preferences", () => reply({ ...REAL.PREFERENCES, note }));
    const view = open("/?v=assistant");
    await waitFor(() => expect(server.calls.some((c) => c.path === "/preferences")).toBe(true));
    await act(async () => {});
    expect(screen.getByRole("textbox", { name: "Message" })).not.toHaveAttribute("aria-describedby");
    view.unmount();
    note = LINE;
    open("/?v=assistant");
    expect(await screen.findByText(LINE)).toBeVisible();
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
