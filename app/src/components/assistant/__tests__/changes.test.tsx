/** Changes the Assistant proposes: looked at, unticked, approved. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import type { ChangeSet } from "@/lib/assistant/changes";
import { AssistantPlace } from "../assistant-place";
import { CONNECTION, LEFT_OUT, MADE, NOT_DONE, REFUSED, SIGNED_OUT, UNKNOWN } from "./real-answers";
import { A, chat, fakeServer, refuse, reply, said } from "./server";

const CHANGES: ChangeSet = {
  kind: "changes",
  id: "set-1",
  title: "New tasks",
  app: "Tracker",
  account: "alice@example.com",
  verb: "Create",
  noun: { one: "task", many: "tasks" },
  columns: ["For", "Due"],
  status: "waiting",
  items: [
    { id: "i1", title: "Print label", detail: "Order 1042", values: ["Alice Example", "Tomorrow"] },
    { id: "i2", title: "Chase supplier", detail: "Order 1057", values: ["Alice Example", "Tomorrow"] },
    { id: "i3", title: "Call carrier", detail: "Order 1063", values: ["Alice Example", "Tomorrow"] },
  ],
};
const ROUTE = `POST /chats/${A}/changes/set-1`;
const done = (ids: unknown, failed?: string): ChangeSet => ({
  ...CHANGES,
  status: "done",
  items: CHANGES.items.map((item) => ({
    ...item,
    ...(item.id === failed
      ? REFUSED
      : (ids as string[]).includes(item.id) ? MADE : LEFT_OUT),
  })),
});

let server: ReturnType<typeof fakeServer>;
const openSheet = async () => {
  window.history.replaceState(null, "", `/?v=assistant&chat=${A}`);
  render(<AssistantPlace visible />);
  fireEvent.click(await screen.findByRole("button", { name: /New tasks/ }));
  return within(await screen.findByRole("complementary", { name: "New tasks" }));
};
const decisions = () => server.calls.filter((c) => c.path.includes("/changes/")).map((c) => c.body);
const hold = (set: ChangeSet) => {
  server.state.messages[A] = [said(1, "user", "Make them"), said(2, "assistant", "Here they are.", { items: [set] })];
};

beforeEach(() => {
  server = fakeServer();
  server.state.chats = [chat(A, "Late orders")];
  hold(CHANGES);
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("proposed changes", () => {
  it("say what would be done, where, and that nothing is done yet", async () => {
    const sheet = await openSheet();
    expect(sheet.getByText("For Tracker, as alice@example.com")).toBeVisible();
    expect(sheet.getAllByRole("checkbox", { checked: true })).toHaveLength(3);
    expect(sheet.getByRole("checkbox", { name: "Print label, Order 1042, For: Alice Example, Due: Tomorrow" })).toBeVisible();
    expect(sheet.getByRole("columnheader", { name: "Due" })).toBeVisible();
    expect(sheet.getByText(/Nothing is saved yet\. These will show in Tracker as created by you\./)).toBeVisible();
  });

  it("says which value is which where there is no room for columns", async () => {
    hold({ ...CHANGES, columns: ["field", "was", "now"], items: [{ id: "i1", title: "Savings", detail: "", values: ["Current", "", "no"] }] });
    const sheet = await openSheet();
    expect(sheet.getByText("field: Current")).toBeInTheDocument();
    expect(sheet.getByText("now: no")).toBeInTheDocument();
    expect(sheet.queryByText(/^was:/)).toBeNull();
    expect(sheet.getByRole("checkbox", { name: "Savings, field: Current, now: no" })).toBeVisible();
  });

  it("name no account where the app gives none", async () => {
    hold({ ...CHANGES, account: "" });
    expect((await openSheet()).getByText("For Tracker")).toBeVisible();
  });

  it("keep the further lines of a value with it", async () => {
    hold({ ...CHANGES, columns: [], items: [{ id: "i1", title: "Print label", detail: "text: Hello\n│ to: bob@example.com\nto: all@example.com", values: [] }] });
    const sheet = await openSheet();
    const further = sheet.getByText("to: bob@example.com");
    // Set apart inside its own value, where the real one stands by itself.
    expect(further.closest("[data-further]")).not.toBeNull();
    expect(sheet.getByText("to: all@example.com").closest("[data-further]")).toBeNull();
    expect(sheet.getByRole("checkbox", { name: "Print label, text: Hello to: bob@example.com, to: all@example.com" })).toBeVisible();
  });

  describe("when the sign-in has ended", () => {
    const START = "POST /api/bridge/api/connections/tracker/start";
    const tab = () => ({ opener: window as unknown, location: { assign: vi.fn() }, close: vi.fn() });
    const approve = async () => {
      server.on(ROUTE, () => reply(SIGNED_OUT, 409));
      server.on("GET /api/bridge/api/connections", () => reply({ connections: [CONNECTION, { ...CONNECTION, connector: "tracker", name: "Tracker", state: "needs_sign_in" }] }));
      const sheet = await openSheet();
      fireEvent.click(sheet.getAllByRole("checkbox")[0]);
      fireEvent.click(sheet.getByRole("button", { name: "Create 2 tasks" }));
      expect(await sheet.findByRole("alert")).toHaveTextContent(/^Nothing was done\. Sign in to Tracker again, then press Create 2 tasks again\.\s*Sign in again$/);
      return sheet;
    };

    it("sign in beside it, and the page waits with its ticks", async () => {
      const opened = tab();
      vi.stubGlobal("open", vi.fn(() => opened));
      server.on(START, () => reply({ authorizationUrl: "https://tracker.example.com/allow", expiresAt: "" }));
      const sheet = await approve();
      fireEvent.click(sheet.getByRole("button", { name: "Sign in again" }));
      await waitFor(() => expect(opened.location.assign).toHaveBeenCalledWith("https://tracker.example.com/allow"));
      // The other site has no hold on this page.
      expect(opened.opener).toBeNull();
      expect(await sheet.findByText("Sign in on the page that opened, then come back and press Create 2 tasks again.")).toBeVisible();
      expect(sheet.getAllByRole("checkbox", { checked: true })).toHaveLength(2);
      server.on(ROUTE, (body) => reply(done(body.itemIds)));
      fireEvent.click(sheet.getByRole("button", { name: "Create 2 tasks" }));
      expect(await sheet.findByText("2 tasks done in Tracker.")).toBeVisible();
      expect(sheet.queryByText(/^Sign in on the page/)).toBeNull();
    });

    it("name the button as it reads now", async () => {
      const sheet = await approve();
      fireEvent.click(sheet.getAllByRole("checkbox")[1]);
      expect(sheet.getByRole("button", { name: "Create 1 task" })).toBeEnabled();
      expect(sheet.getByRole("alert")).toHaveTextContent("then press Create 1 task again.");
    });

    it("say why when it could not start, and leave no empty page", async () => {
      const opened = tab();
      vi.stubGlobal("open", vi.fn(() => opened));
      server.on(START, () => refuse(503, "not_set_up", "Connecting apps is not set up here."));
      const sheet = await approve();
      fireEvent.click(sheet.getByRole("button", { name: "Sign in again" }));
      await waitFor(() => expect(sheet.getByRole("alert")).toHaveTextContent("Connecting apps is not set up here."));
      expect(opened.close).toHaveBeenCalled();
      expect(sheet.getByRole("button", { name: "Sign in again" })).toBeVisible();
    });
  });

  it("does only the ticked ones, and shows how each went", async () => {
    server.on(ROUTE, (body) => reply(done(body.itemIds)));
    const sheet = await openSheet();
    fireEvent.click(sheet.getByRole("checkbox", { name: /^Call carrier, Order 1063/ }));
    fireEvent.click(sheet.getByRole("button", { name: "Create 2 tasks" }));
    expect(await sheet.findByText("2 tasks done in Tracker.")).toBeVisible();
    expect(decisions()).toEqual([{ decision: "approve", itemIds: ["i1", "i2"] }]);
    expect(sheet.getAllByText("Done")).toHaveLength(2);
    expect(sheet.getByText("Left out")).toBeVisible();
    expect(sheet.queryByRole("button", { name: /Create/ })).toBeNull();
    expect(sheet.queryByRole("checkbox")).toBeNull();
  });

  it("counts one as one, and none as nothing to do", async () => {
    const sheet = await openSheet();
    const [first, second, third] = sheet.getAllByRole("checkbox");
    fireEvent.click(first);
    fireEvent.click(second);
    expect(sheet.getByRole("button", { name: "Create 1 task" })).toBeEnabled();
    fireEvent.click(third);
    expect(sheet.getByRole("button", { name: "Create 0 tasks" })).toBeDisabled();
  });

  it("approves once for two quick presses", async () => {
    let answer!: () => void;
    server.on(ROUTE, (body) => new Promise<void>((go) => (answer = go)).then(() => reply(done(body.itemIds))));
    const sheet = await openSheet();
    const button = sheet.getByRole("button", { name: "Create 3 tasks" });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(decisions()).toHaveLength(1);
    await act(async () => answer());
  });

  it("says which ones did not work, and why", async () => {
    server.on(ROUTE, (body) => reply(done(body.itemIds, "i2")));
    const sheet = await openSheet();
    fireEvent.click(sheet.getByRole("button", { name: "Create 3 tasks" }));
    expect(await sheet.findByText("The order is closed.")).toBeVisible();
    expect(sheet.getByText("2 tasks done in Tracker. Look at the other one.")).toBeVisible();
  });

  it.each([
    ["Create", [REFUSED, NOT_DONE, REFUSED], "Tracker refused all 3 tasks. Nothing was made."],
    ["Close", [REFUSED, LEFT_OUT, NOT_DONE], "Tracker refused all 2 tasks. Nothing was changed."],
    ["Create", [REFUSED, LEFT_OUT, LEFT_OUT], "Tracker refused the task. Nothing was made."],
    ["Create", [REFUSED, UNKNOWN, REFUSED], "No task is known to be done in Tracker."],
    ["Create", [UNKNOWN, UNKNOWN, UNKNOWN], "No task is known to be done in Tracker."],
  ])("say plainly when nothing was done (%s, %#)", async (verb, went, words) => {
    hold({ ...CHANGES, verb, status: "done", items: CHANGES.items.map((item, n) => ({ ...item, ...went[n] })) });
    const sheet = await openSheet();
    expect(sheet.getByText(words)).toBeVisible();
    // Only what nobody knows is for the person to look into.
    const unknown = went.filter((w) => w === UNKNOWN).length;
    expect(sheet.queryAllByText("Look at this")).toHaveLength(unknown);
    expect(sheet.queryAllByText("Not done")).toHaveLength(went.filter((w) => w.outcome === "failed").length);
  });

  it("looks again when the answer was lost, rather than asking for a second try", async () => {
    server.on(ROUTE, () => {
      hold(done(["i1", "i2", "i3"]));
      return Promise.reject(new TypeError("offline"));
    });
    const sheet = await openSheet();
    fireEvent.click(sheet.getByRole("button", { name: "Create 3 tasks" }));
    expect(await sheet.findByText("3 tasks done in Tracker.")).toBeVisible();
    expect(sheet.queryByRole("alert")).toBeNull();
  });

  it.each([
    [true, "3 tasks done in Tracker."],
    [false, "There was no answer, and nothing shows as done. Look in Tracker before you try again."],
  ])("do not say that nothing is done while the chat cannot be read (made: %s)", async (made, then) => {
    let down = false;
    server.on(`GET /chats/${A}/messages`, () => (down ? reply({}, 503) : undefined));
    server.on(ROUTE, () => {
      down = true;
      if (made) hold(done(["i1", "i2", "i3"]));
      return Promise.reject(new TypeError("offline"));
    });
    const sheet = await openSheet();
    fireEvent.click(sheet.getByRole("button", { name: "Create 3 tasks" }));
    expect(await sheet.findByRole("alert")).toHaveTextContent("There was no answer. Nobody knows yet whether this was done; looking again.");
    expect(sheet.getByRole("button", { name: "Create 3 tasks" })).toBeDisabled();
    // Opened again, it is still not asked for twice.
    fireEvent.click(sheet.getByRole("button", { name: /Close/ }));
    fireEvent.click(await screen.findByRole("button", { name: /New tasks/ }));
    const again = within(await screen.findByRole("complementary", { name: "New tasks" }));
    expect(again.getByRole("button", { name: "Create 3 tasks" })).toBeDisabled();
    down = false;
    expect(await again.findByText(then, undefined, { timeout: 4_000 })).toBeVisible();
    expect(decisions()).toHaveLength(1);
  });

  it("says why it was refused and leaves the ticks as they were", async () => {
    server.on(ROUTE, () => refuse(409, "not_connected", "Sign in to Tracker first."));
    const sheet = await openSheet();
    fireEvent.click(sheet.getAllByRole("checkbox")[0]);
    fireEvent.click(sheet.getByRole("button", { name: "Create 2 tasks" }));
    expect(await sheet.findByRole("alert")).toHaveTextContent("Nothing was done. Sign in to Tracker first.");
    expect(sheet.getAllByRole("checkbox", { checked: true })).toHaveLength(2);
  });

  it("does not say that one is not done when nobody knows", async () => {
    hold({ ...CHANGES, status: "done", items: [{ ...CHANGES.items[0], ...UNKNOWN, error: "No word came back." }] });
    const sheet = await openSheet();
    expect(sheet.getByText("No word came back.")).toBeVisible();
    expect(sheet.queryByText("Not done")).toBeNull();
    expect(sheet.getByText("Look at this")).toBeVisible();
    expect(sheet.getByText("No task is known to be done in Tracker.")).toBeVisible();
  });

  it("are left alone while they are being made, then shown as they went", async () => {
    server.on(ROUTE, () => {
      const running: ChangeSet = { ...CHANGES, status: "running", items: CHANGES.items.map((i, n) => (n ? i : { ...i, ...MADE })) };
      hold(running);
      return reply(running);
    });
    const sheet = await openSheet();
    fireEvent.click(sheet.getByRole("button", { name: "Create 3 tasks" }));
    expect(await sheet.findByText("Working on it")).toBeVisible();
    expect(sheet.getByText("Done")).toBeVisible();
    expect(sheet.getAllByText("Being made")).toHaveLength(2);
    expect(sheet.queryByRole("checkbox")).toBeNull();
    expect(sheet.queryByRole("button", { name: /Create|Cancel|Ask for a change/ })).toBeNull();
    hold(done(["i1", "i2", "i3"]));
    expect(await sheet.findByText("3 tasks done in Tracker.", undefined, { timeout: 4_000 })).toBeVisible();
  });

  it("are not offered again by an older copy of the chat", async () => {
    // So does the reply, from a server that was not yet done.
    server.on(ROUTE, () => reply(CHANGES));
    const sheet = await openSheet();
    fireEvent.click(sheet.getByRole("button", { name: "Create 3 tasks" }));
    await sheet.findByText("Working on it");
    const reads = () => server.calls.filter((c) => c.path === `/chats/${A}/messages`).length;
    const before = reads();
    await waitFor(() => expect(reads()).toBeGreaterThan(before + 1), { timeout: 6_000 });
    expect(sheet.getByText("Working on it")).toBeVisible();
    expect(sheet.queryByRole("button", { name: "Create 3 tasks" })).toBeNull();
    hold(done(["i1", "i2", "i3"]));
    expect(await sheet.findByText("3 tasks done in Tracker.", undefined, { timeout: 4_000 })).toBeVisible();
  }, 15_000);

  it("say what they are when nothing would be made", async () => {
    hold({ ...CHANGES, title: "Delete 3 tasks", verb: "Delete" });
    window.history.replaceState(null, "", `/?v=assistant&chat=${A}`);
    render(<AssistantPlace visible />);
    fireEvent.click(await screen.findByRole("button", { name: /Delete 3 tasks/ }));
    const sheet = within(await screen.findByRole("complementary", { name: "Delete 3 tasks" }));
    expect(sheet.getByText(/Nothing is done yet\. This will be done in Tracker as you\./)).toBeVisible();
  });

  it("can be turned down", async () => {
    server.on(ROUTE, () => reply({ ...CHANGES, status: "cancelled" }));
    const sheet = await openSheet();
    fireEvent.click(sheet.getByRole("button", { name: "Cancel" }));
    expect(await sheet.findByText("Cancelled. Nothing was done.")).toBeVisible();
    expect(decisions()).toEqual([{ decision: "cancel" }]);
  });

  it("opens by itself when it has just been proposed", async () => {
    server.state.messages[A] = [said(1, "user", "Make them")];
    server.state.running[A] = true;
    window.history.replaceState(null, "", `/?v=assistant&chat=${A}`);
    render(<AssistantPlace visible />);
    await waitFor(() => expect(server.answers(A)).toHaveLength(1));
    act(() => server.finish(A, said(2, "assistant", "Here they are.", { items: [CHANGES] })));
    expect(await screen.findByRole("complementary", { name: "New tasks" })).toBeInTheDocument();
  });
});
