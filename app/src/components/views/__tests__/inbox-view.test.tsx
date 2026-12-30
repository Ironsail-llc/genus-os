import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Decision } from "@/lib/inbox/decisions";
import { navigateTo } from "@/lib/rooms/navigate";
import { ALICE, BOB, bridge, decision, id, reply, task } from "../inbox/__tests__/fixtures";
import { InboxView } from "../inbox-view";

/** The Inbox's own measured width. jsdom lays nothing out, so it is given. */
let width = 1200;
let resized: Array<() => void> = [];

beforeEach(() => {
  width = 1200;
  resized = [];
  window.history.replaceState(null, "", "/?v=inbox");
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: () => void) {
        resized.push(callback);
      }
      observe() {}
      disconnect() {}
    },
  );
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => width);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function show(rows: Decision[], options: Parameters<typeof bridge>[1] = {}) {
  const mock = bridge(rows, options);
  vi.stubGlobal("fetch", mock.fetchMock);
  return { ...mock, ...render(<InboxView visible />) };
}
const row = (n: number) => screen.findByTestId(`decision-row-${id(n)}`);
const rows = () => screen.queryAllByTestId(/^decision-row-/).map((r) => r.getAttribute("data-testid")!.slice(13));

describe("the list", () => {
  it("groups what is waiting, with the true total and each group's count", async () => {
    show([decision(1), decision(2), task(3)]);
    await row(1);
    expect(rows()).toEqual([id(1), id(2), id(3)]);
    expect(screen.getByTestId("decision-group-action:acme.note")).toHaveTextContent(/Acme note\s*2/);
    expect(screen.getByTestId("decision-group-task")).toHaveTextContent(/Tasks that need a person\s*1/);
    expect(screen.getByTestId("inbox-total")).toHaveTextContent("3 waiting");
  });

  it("pages through more than a hundred without repeating one", async () => {
    show(Array.from({ length: 120 }, (_, i) => decision(i + 1)));
    await row(1);
    expect(screen.getByTestId("inbox-total")).toHaveTextContent("Showing 50 of 120");
    fireEvent.click(screen.getByTestId("inbox-more"));
    await row(100);
    fireEvent.click(screen.getByTestId("inbox-more"));
    await row(120);
    expect(new Set(rows()).size).toBe(120);
    expect(screen.queryByTestId("inbox-more")).toBeNull();
  });

  it("filters by owner, group and words, each on the server", async () => {
    const { calls } = show([decision(1, { owner: { userId: ALICE, name: "Alice" } }), decision(2), task(3)]);
    await row(3);
    expect(screen.getByTestId("inbox-owner-mine")).toHaveTextContent("Mine 1");
    expect(screen.getByTestId("inbox-owner-unassigned")).toHaveTextContent("Unassigned 2");
    fireEvent.click(screen.getByTestId("inbox-owner-mine"));
    await waitFor(() => expect(rows()).toEqual([id(1)]));
    expect(screen.getByTestId("inbox-owner-mine")).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByTestId("inbox-owner-all"));
    fireEvent.change(await screen.findByLabelText("Group"), { target: { value: "task" } });
    await waitFor(() => expect(rows()).toEqual([id(3)]));
    fireEvent.change(screen.getByLabelText("Group"), { target: { value: "" } });
    fireEvent.change(screen.getByTestId("inbox-search"), { target: { value: "note 2" } });
    await waitFor(() => expect(rows()).toEqual([id(2)]));
    expect(calls.some((c) => c.params.get("q") === "note 2")).toBe(true);
  });

  it("says the Inbox is clear, and what would appear there", async () => {
    show([]);
    expect(await screen.findByTestId("inbox-empty")).toHaveTextContent(/nothing is waiting/i);
  });

  it("says a filter hid everything, with the way back", async () => {
    show([decision(1)]);
    await row(1);
    fireEvent.click(screen.getByTestId("inbox-owner-mine"));
    const empty = await screen.findByTestId("inbox-empty");
    fireEvent.click(within(empty).getByRole("button", { name: "Clear filters" }));
    await row(1);
  });

  it("shows a loading state, then a failure with a way to try again", async () => {
    let broken = true;
    show([decision(1)], {
      on: (c) => (c.path === "/decisions" && broken ? reply({ message: "The database is restarting." }, 503) : undefined),
    });
    expect(screen.getByTestId("inbox-loading")).toBeInTheDocument();
    expect(await screen.findByTestId("inbox-error")).toHaveTextContent("The database is restarting.");
    broken = false;
    fireEvent.click(screen.getByTestId("inbox-retry"));
    await row(1);
  });

  it("says who can help when the bridge refuses the reader", async () => {
    show([], { on: (c) => (c.path === "/decisions" ? reply({ detail: "Not allowed" }, 403) : undefined) });
    expect(await screen.findByTestId("inbox-restricted")).toHaveTextContent(/owner or administrator/i);
    expect(screen.queryByTestId("inbox-error")).toBeNull();
  });

  it("gives a member their own list and no tenant controls", async () => {
    show([decision(1)], { scope: "own" });
    fireEvent.click(await row(1));
    expect(await screen.findByTestId(`inbox-approve-${id(1)}`)).toBeInTheDocument();
    for (const gone of ["inbox-owner-mine", "decision-edit-owner"]) expect(screen.queryByTestId(gone)).toBeNull();
    expect(within(screen.getByLabelText("Show")).queryByText(/Practice/)).toBeNull();
  });

  it("opens a review list instead of answering it", async () => {
    const link = `/?v=chat&room=${id(50)}`;
    show([decision(5, { kind: "review_summary", title: "Vendors: 12 items need a decision", actions: ["open"], link })]);
    const push = vi.spyOn(window.history, "pushState");
    fireEvent.click(await row(5));
    expect(push).toHaveBeenCalledWith(null, "", link);
  });

  it("is hidden rather than unmounted when another view is on screen, and reads nothing", () => {
    const { fetchMock } = bridge([]);
    vi.stubGlobal("fetch", fetchMock);
    render(<InboxView visible={false} />);
    expect(screen.getByTestId("inbox-view")).toHaveStyle({ display: "none" });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("one item", () => {
  it("is answered in the panel, leaves the list, and offers the next one without a second verdict", async () => {
    const changed = vi.fn();
    window.addEventListener("genus:decisions-changed", changed);
    const { calls } = show([decision(1), decision(2)]);
    fireEvent.click(await row(1));
    fireEvent.click(await screen.findByTestId(`inbox-approve-${id(1)}`));
    expect(await screen.findByTestId("decision-settled")).toHaveTextContent("Approved");
    await waitFor(() => expect(rows()).toEqual([id(2)]));
    expect(changed).toHaveBeenCalled();
    // No Approve button takes the place of the one just pressed.
    expect(screen.queryByTestId(/^inbox-approve-/)).toBeNull();
    fireEvent.click(screen.getByTestId("decision-next"));
    expect(await screen.findByTestId(`inbox-approve-${id(2)}`)).toBeInTheDocument();
    expect(calls.filter((c) => c.path.startsWith("/approvals/")).map((c) => c.body)).toEqual([{ approved: true }]);
    window.removeEventListener("genus:decisions-changed", changed);
  });

  it("keeps the item and says why when somebody else was first", async () => {
    show([decision(1)], {
      on: (c) =>
        c.path.startsWith("/approvals/") ? reply({ settled: false, message: "Already decided or expired." }) : undefined,
    });
    fireEvent.click(await row(1));
    fireEvent.click(await screen.findByTestId(`inbox-approve-${id(1)}`));
    expect(await screen.findByTestId(`inbox-message-${id(1)}`)).toHaveTextContent("Already decided or expired.");
    expect(screen.queryByTestId("decision-settled")).toBeNull();
  });

  it("opens from a link, and from one followed while the Inbox is open", async () => {
    window.history.replaceState(null, "", `/?v=inbox&item=action:${id(2)}`);
    show([decision(1), decision(2)]);
    expect(await screen.findByTestId("decision-detail")).toHaveTextContent("Note 2");
    act(() => navigateTo(`/?v=inbox&item=action:${id(1)}`));
    await waitFor(() => expect(screen.getByTestId("decision-detail")).toHaveTextContent("Note 1"));
  });

  it("says a linked item is not here rather than showing nothing", async () => {
    window.history.replaceState(null, "", `/?v=inbox&item=action:${id(9)}`);
    show([decision(1)]);
    expect(await screen.findByTestId("decision-detail")).toHaveTextContent("There is no such item here.");
  });

  it("says a linked item was decided, with nothing to press", async () => {
    window.history.replaceState(null, "", `/?v=inbox&item=action:${id(1)}`);
    show([decision(1, { state: "done", actions: [], reason: "This was approved." })]);
    expect(await screen.findByTestId("decision-reason")).toHaveTextContent("This was approved.");
    expect(screen.queryByTestId(`inbox-approve-${id(1)}`)).toBeNull();
  });

  it("shows a workspace email exactly as it would be sent", async () => {
    const mail = decision(1);
    mail.item.email = { from: "agent@example.com", to: ["bob@example.com"], cc: [], subject: "Hello", body: "Hi Bob" };
    show([mail]);
    fireEvent.click(await row(1));
    expect(await screen.findByTestId("room-email-to")).toHaveTextContent("bob@example.com");
    expect(screen.getByTestId("room-email-body")).toHaveTextContent("Hi Bob");
  });

  it("finishes a task, and answers one that asked", async () => {
    const { calls } = show([task(3), task(4, { title: "Which list?", actions: ["answer"] })]);
    fireEvent.click(await row(3));
    fireEvent.change(await screen.findByLabelText("Your note"), { target: { value: "Checked both" } });
    fireEvent.click(screen.getByRole("button", { name: "Mark done" }));
    await screen.findByTestId("decision-settled");
    fireEvent.click(await row(4));
    const send = await screen.findByRole("button", { name: "Send answer" });
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Your note"), { target: { value: "The second" } });
    fireEvent.click(send);
    await screen.findByTestId("decision-settled");
    expect(calls.filter((c) => c.path.startsWith("/tasks/")).map((c) => [c.path, c.body])).toEqual([
      [`/tasks/${id(3)}/resolve`, { resolution: "Checked both" }],
      [`/tasks/${id(4)}/answer`, { answer: "The second", onlyIfWaiting: true }],
    ]);
  });

  it("gives an item to somebody else, from the version that was read", async () => {
    const { calls } = show([decision(1, { rev: 4 })]);
    fireEvent.click(await row(1));
    expect(await screen.findByTestId("decision-owner")).toHaveTextContent("Administrators");
    fireEvent.click(screen.getByTestId("decision-edit-owner"));
    await screen.findAllByRole("option", { name: "Bob" });
    fireEvent.change(screen.getByLabelText("Owner"), { target: { value: `user:${BOB}` } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByTestId("decision-owner")).toHaveTextContent("Bob"));
    const put = calls.find((c) => c.method === "PUT")!;
    expect(put.body).toEqual({ owner: { userId: BOB }, expectedRev: 4 });
  });
});

describe("two people changing one item", () => {
  it("keeps saying so after the other person's change is loaded", async () => {
    const { store } = show([decision(1)], {
      on: (c) => {
        if (c.method !== "PUT") return undefined;
        const now = store.get(id(1))!;
        store.set(id(1), { ...now, rev: 1, owner: { userId: ALICE, name: "Alice" } });
        return reply({ message: "Someone else changed this. Look again before you change it." }, 409);
      },
    });
    fireEvent.click(await row(1));
    fireEvent.click(await screen.findByTestId("decision-edit-owner"));
    await screen.findAllByRole("option", { name: "Bob" });
    fireEvent.change(screen.getByLabelText("Owner"), { target: { value: `user:${BOB}` } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByTestId("decision-owner")).toHaveTextContent("Alice"));
    expect(screen.getByRole("alert")).toHaveTextContent("Someone else changed this.");
  });

  it("promises no more than the link does", async () => {
    show([task(3)]);
    fireEvent.click(await row(3));
    expect(await screen.findByRole("link", { name: "Go to Tasks" })).toBeInTheDocument();
  });
});

describe("expired and practice", () => {
  const gone = decision(6, { state: "expired", reason: "Nobody decided in time.", actions: ["renew", "dismiss"] });

  it("keeps an expired item findable with its reason, never approvable", async () => {
    show([gone, decision(1)]);
    await row(1);
    expect(screen.getByLabelText("Show")).toHaveTextContent("Expired (1)");
    fireEvent.change(screen.getByLabelText("Show"), { target: { value: "expired" } });
    fireEvent.click(await row(6));
    expect(await screen.findByTestId("decision-reason")).toHaveTextContent("Nobody decided in time.");
    expect(screen.queryByTestId(`inbox-approve-${id(6)}`)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(rows()).toEqual([]));
  });

  it("proposes one again and opens the new item, undecided", async () => {
    window.history.replaceState(null, "", `/?v=inbox&item=action:${id(6)}`);
    show([gone]);
    fireEvent.click(await screen.findByRole("button", { name: "Propose again" }));
    expect(await screen.findByTestId(`inbox-approve-${id(777)}`)).toBeInTheDocument();
  });

  it("lists practice activity to read, with nothing to decide or select", async () => {
    show([decision(7, { state: "practice", actions: [], groupable: false })]);
    await screen.findByTestId("inbox-empty");
    fireEvent.change(screen.getByLabelText("Show"), { target: { value: "practice" } });
    fireEvent.click(await row(7));
    expect(await screen.findByTestId("decision-detail")).toHaveTextContent("Text of Note 7");
    expect(screen.queryByTestId(`inbox-approve-${id(7)}`)).toBeNull();
    expect(screen.queryByTestId("decision-edit-owner")).toBeNull();
    expect(screen.queryByRole("checkbox", { name: /Select/ })).toBeNull();
  });
});

describe("group review", () => {
  const many = [1, 2, 3].map((n) => decision(n, { groupable: true }));
  const select = async (n: number) => fireEvent.click(await screen.findByTestId(`decision-select-${id(n)}`));

  it("is offered only where the group allows it", async () => {
    show([...many, decision(4, { groupKey: "action:room.email", groupLabel: "Emails from workspaces" })]);
    await row(4);
    expect(screen.getByTestId(`decision-select-${id(1)}`)).toBeInTheDocument();
    expect(screen.queryByTestId(`decision-select-${id(4)}`)).toBeNull();
  });

  it("previews every item before anything can be decided, then reports each", async () => {
    const { calls } = show(many, {
      on: (c) =>
        c.path === "/decisions/group"
          ? reply({
              settled: 1,
              decision: "approved",
              results: [
                { kind: "action", id: id(1), settled: true, message: "" },
                { kind: "action", id: id(2), settled: false, message: "Someone already decided this." },
              ],
            })
          : undefined,
    });
    await select(1);
    await select(2);
    expect(screen.queryByRole("button", { name: /^Approve/ })).toBeNull();
    fireEvent.click(screen.getByTestId("group-review"));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Text of Note 1")).toBeInTheDocument();
    expect(calls.some((c) => c.path === "/decisions/group")).toBe(false);
    fireEvent.click(within(dialog).getByRole("button", { name: "Approve 2" }));
    expect(await within(dialog).findByText("Someone already decided this.")).toBeInTheDocument();
    expect(within(dialog).getByTestId("group-outcome")).toHaveTextContent("1 of 2 approved");
    expect(calls.find((c) => c.path === "/decisions/group")!.body).toEqual({
      groupKey: "action:acme.note",
      ids: [id(1), id(2)],
      approved: true,
    });
  });

  it("decides only what the preview said it could", async () => {
    const { calls } = show(many, {
      on: (c) =>
        c.path === "/decisions/group/preview"
          ? reply({
              items: [
                { kind: "action", id: id(1), ok: true, message: "", title: "Note 1", detail: "", envelope: {} },
                { kind: "action", id: id(2), ok: false, message: "This expired.", title: "Note 2", detail: "", envelope: {} },
              ],
            })
          : undefined,
    });
    await select(1);
    await select(2);
    fireEvent.click(screen.getByTestId("group-review"));
    fireEvent.click(await screen.findByRole("button", { name: "Reject 1" }));
    await screen.findByTestId("group-outcome");
    expect(calls.find((c) => c.path === "/decisions/group")!.body).toMatchObject({ ids: [id(1)], approved: false });
  });
});

describe("layout and keyboard", () => {
  it("puts the panel beside the list only while the list keeps 560px", async () => {
    show([decision(1), decision(2)]);
    fireEvent.click(await row(1));
    await screen.findByTestId("decision-detail");
    expect(screen.getByTestId("inbox-view")).toHaveAttribute("data-detail", "beside");
    expect(screen.queryByTestId("decision-back")).toBeNull();
    width = 900;
    act(() => resized.forEach((tell) => tell()));
    expect(screen.getByTestId("inbox-view")).toHaveAttribute("data-detail", "covering");
    expect(screen.getByTestId("inbox-list")).toHaveAttribute("inert");
  });

  it("comes Back to the same scroll, filters and selection", async () => {
    width = 390;
    show([decision(1, { groupable: true }), decision(2, { groupable: true }), task(3)]);
    await row(1);
    fireEvent.change(screen.getByLabelText("Group"), { target: { value: "action:acme.note" } });
    await waitFor(() => expect(rows()).toEqual([id(1), id(2)]));
    fireEvent.click(screen.getByTestId(`decision-select-${id(1)}`));
    const list = screen.getByTestId("inbox-list");
    list.scrollTop = 240;
    fireEvent.click(await row(2));
    fireEvent.click(await screen.findByTestId("decision-back"));
    expect(screen.queryByTestId("decision-detail")).toBeNull();
    expect(screen.getByTestId("inbox-list")).toBe(list);
    expect(list.scrollTop).toBe(240);
    expect(list).not.toHaveAttribute("inert");
    expect(screen.getByLabelText("Group")).toHaveValue("action:acme.note");
    expect(screen.getByTestId(`decision-select-${id(1)}`)).toBeChecked();
    expect(await row(2)).toHaveFocus();
  });

  it("moves with the arrows, opens with Enter and closes with Escape", async () => {
    show([decision(1), decision(2), decision(3)]);
    const first = await row(1);
    first.focus();
    fireEvent.keyDown(first, { key: "ArrowDown" });
    expect(await row(2)).toHaveFocus();
    fireEvent.keyDown(await row(2), { key: "End" });
    expect(await row(3)).toHaveFocus();
    fireEvent.click(await row(3)); // what Enter does on a button
    const detail = await screen.findByTestId("decision-detail");
    fireEvent.keyDown(detail, { key: "Escape" });
    expect(screen.queryByTestId("decision-detail")).toBeNull();
    expect(await row(3)).toHaveFocus();
  });
});

describe("the address", () => {
  it("names the open item, and does not carry it to another page", async () => {
    const { rerender } = show([decision(1)]);
    fireEvent.click(await row(1));
    expect(new URLSearchParams(window.location.search).get("item")).toBe(`action:${id(1)}`);
    window.history.replaceState(null, "", `/?v=work&item=action:${id(1)}`);
    rerender(<InboxView visible={false} />);
    expect(window.location.search).toBe("?v=work");
  });
});

describe("the daily summary", () => {
  it("is off until the reader asks for it, in their own time zone", async () => {
    const { calls } = show([]);
    const box = await screen.findByRole("checkbox", { name: "Send me a daily summary" });
    expect(box).not.toBeChecked();
    fireEvent.click(box);
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect(calls.find((c) => c.method === "PUT")!.body).toEqual({
      dailySummary: true,
      hour: 8,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    });
  });
});
