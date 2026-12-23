/**
 * Editing a workflow's text from its row: the editor, the history, and the
 * version it ships with. The bridge in these tests keeps the text and its
 * versions, as the engine does (`workflow-text-fixtures.ts`).
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkflowsSection } from "../automations/workflows-section";
import type { WorkflowState } from "@/lib/automations/workflow-state";
import { ACCOUNTS, KeptWorkflow, SHIPPED_TEXT, stampOf } from "./workflow-text-fixtures";

const NOW = "2026-06-15T12:00:00+00:00";
const EARLIER = "2026-06-15T10:00:00+00:00";
const ORDERS = "order-flow";
const BASE = "/api/bridge/api/workflows";
const EDITED = SHIPPED_TEXT.replace("Take in the order.", "Take in the order, then say so.");
/** Line 12 without its colon. */
const BROKEN = EDITED.replace("message: ", "message ");

type Call = { method: string; path: string; body: unknown };

function mockBridge(flow = new KeptWorkflow(ORDERS), over: Partial<WorkflowState> = {}) {
  const calls: Call[] = [];
  const bridge = {
    flow,
    down: false,
    /** What the engine lists; it says nothing about a workflow it does not run. */
    listed: true,
    over,
    changes: () => calls.filter((call) => call.method !== "GET"),
    reads: (path: string) => calls.filter((c) => c.method === "GET" && c.path === path).length,
  };
  const reply = (body: unknown, status = 200) =>
    ({ ok: status < 400, status, json: async () => body }) as Response;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input).slice(BASE.length);
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ method, path, body });
      if (bridge.down) throw new TypeError("Failed to fetch");
      if (path === "") return reply([{ workflow_id: ORDERS, runs: 0, failures: 0 }]);
      if (path === "/state") {
        const row = {
          workflow_id: ORDERS,
          name: "Order flow",
          paused: null,
          resumed: null,
          waiting: { count: 0, since: null },
          schedule: null,
          text: flow.inList(),
          ...bridge.over,
        };
        return reply({ workflows: bridge.listed ? [row] : [], you: ACCOUNTS.Alice });
      }
      const [status, answer] = flow.answer(method, path.slice(`/${ORDERS}/text`.length), body);
      return reply(answer, status);
    })
  );
  return bridge;
}

const findRow = () => screen.findByTestId(`workflow-row-${ORDERS}`);
const button = (row: HTMLElement, name: string | RegExp) =>
  within(row).getByRole("button", { name }) as HTMLButtonElement;
const noButton = (row: HTMLElement, name: string | RegExp) =>
  expect(within(row).queryByRole("button", { name })).not.toBeInTheDocument();
const boxIn = (row: HTMLElement) =>
  within(row).getByRole("textbox", { name: `Text of ${ORDERS}` }) as HTMLTextAreaElement;
const type = (box: HTMLElement, value: string) => fireEvent.change(box, { target: { value } });

async function openEditor(name = "Edit") {
  const view = render(<WorkflowsSection visible canWrite />);
  const row = await findRow();
  fireEvent.click(await within(row).findByRole("button", { name }));
  await waitFor(() => expect(boxIn(row).value).not.toBe(""));
  return { ...view, row, box: boxIn(row) };
}

async function openHistory(row: HTMLElement) {
  fireEvent.click(button(row, "History"));
  return within(row).findAllByTestId(new RegExp(`^workflow-text-${ORDERS}-version-`));
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.setSystemTime(new Date(NOW));
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("editing a workflow", () => {
  it("saves exactly what was typed, and the row says who edited it", async () => {
    const bridge = mockBridge();
    const { row, box } = await openEditor();
    expect(box.value).toBe(SHIPPED_TEXT);
    expect(button(row, "Save").disabled).toBe(true);
    expect(row).not.toHaveTextContent(/Edited by/);

    const listed = bridge.reads("/state");
    const typed = `${EDITED}# a note \t\n\n`;
    type(box, typed);
    fireEvent.click(button(row, "Save"));
    await waitFor(() => expect(row).toHaveTextContent("Edited by you, just now"));
    expect(bridge.changes()).toEqual([
      {
        method: "PUT",
        path: `/${ORDERS}/text`,
        body: { text: typed, read_stamp: stampOf(SHIPPED_TEXT) },
      },
    ]);
    expect(row).toHaveTextContent(/Saved\. The next run uses it/);
    expect(box.value).toBe(typed);
    expect(button(row, "Save").disabled).toBe(true);
    // A text can bring another schedule, or lift a hold: the row is read again.
    expect(bridge.reads("/state")).toBeGreaterThan(listed);
  });

  it("shows a refusal at the text, with its line, and keeps what was typed", async () => {
    const bridge = mockBridge(new KeptWorkflow(ORDERS).save("Alice", EDITED));
    const { row, box } = await openEditor();
    type(box, BROKEN);
    fireEvent.click(button(row, "Save"));

    const alert = await within(row).findByRole("alert");
    expect(alert).toHaveTextContent(/line 12: /);
    expect(box).toHaveAttribute("aria-invalid", "true");
    expect(box).toHaveAccessibleDescription(/line 12: /);
    expect(box.value).toBe(BROKEN);
    expect(within(row).getByTestId(`workflow-text-${ORDERS}-line`)).toHaveTextContent(/^12$/);
    await waitFor(() => expect(box.selectionStart).toBe(BROKEN.indexOf("    message")));
    expect(box).toHaveFocus();
    expect(bridge.flow.text).toBe(EDITED);

    type(box, SHIPPED_TEXT.replace("Take in", "Read"));
    fireEvent.click(button(row, "Save"));
    await waitFor(() => expect(within(row).queryByRole("alert")).not.toBeInTheDocument());
    expect(box).not.toHaveAttribute("aria-invalid", "true");
    expect(bridge.flow.text).toContain("Read the order.");
  });

  it("takes the refusal away with the text it is about", async () => {
    mockBridge();
    const { row, box } = await openEditor();
    type(box, BROKEN);
    fireEvent.click(button(row, "Save"));
    await within(row).findByRole("alert");
    fireEvent.click(button(row, "Discard changes"));
    expect(box.value).toBe(SHIPPED_TEXT);
    expect(within(row).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("numbers the lines", async () => {
    mockBridge();
    const { row, box } = await openEditor();
    const numbers = within(row).getByTestId(`workflow-text-${ORDERS}-numbers`);
    expect(numbers.textContent?.trim().split("\n")).toHaveLength(14);
    type(box, "id: order-flow\nname: Order flow");
    expect(numbers.textContent?.trim().split("\n")).toEqual(["1", "2"]);
  });

  it("does not save more than the engine takes", async () => {
    mockBridge();
    const { row, box } = await openEditor();
    type(box, "#".repeat(200_001));
    expect(row).toHaveTextContent("200,001 / 200,000");
    expect(button(row, "Save").disabled).toBe(true);
  });

  it("lists what there is to know about a text that runs all the same", async () => {
    const flow = new KeptWorkflow(ORDERS);
    flow.problems = ["The step 'ask' needs the agent 'example-agent', which does not exist."];
    mockBridge(flow);
    const { row } = await openEditor();
    expect(within(row).getByRole("listitem")).toHaveTextContent(flow.problems[0]);
    expect(within(row).queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("what was typed", () => {
  it("stays when the bridge cannot be reached", async () => {
    const bridge = mockBridge();
    const { row, box } = await openEditor();
    type(box, EDITED);
    bridge.down = true;
    fireEvent.click(button(row, "Save"));
    expect(await within(row).findByRole("alert")).toHaveTextContent(/could not reach the bridge/);
    expect(box.value).toBe(EDITED);
    bridge.down = false;
    fireEvent.click(button(row, "Save"));
    await waitFor(() => expect(bridge.flow.text).toBe(EDITED));
  });

  it("stays when the editor is closed, and the row says that it is not saved", async () => {
    mockBridge();
    const { row, box } = await openEditor();
    type(box, EDITED);
    fireEvent.click(button(row, "Edit"));
    expect(within(row).queryByRole("textbox")).not.toBeInTheDocument();
    expect(row).toHaveTextContent(/not saved/);
    fireEvent.click(button(row, "Edit"));
    expect(boxIn(row).value).toBe(EDITED);
  });

  it("stays when the page does not know for a while who is signed in, or what the engine runs", async () => {
    const bridge = mockBridge();
    const { row, box, rerender } = await openEditor();
    type(box, EDITED);
    rerender(<WorkflowsSection visible canWrite={false} />);
    noButton(row, "Edit");
    expect(boxIn(row).value).toBe(EDITED);

    bridge.listed = false;
    rerender(<WorkflowsSection visible canWrite refreshed={1} />);
    await waitFor(() => expect(bridge.reads("/state")).toBeGreaterThan(1));
    expect(boxIn(row).value).toBe(EDITED);
  });

  it("stays when somebody else saved meanwhile, and the page shows what a save would undo", async () => {
    const bridge = mockBridge();
    const { row, box } = await openEditor();
    type(box, EDITED);
    const theirs = SHIPPED_TEXT.replace("Order flow", "Orders");
    bridge.flow.save("Bob", theirs, "", NOW);
    fireEvent.click(button(row, "Save"));

    const said = await within(row).findByTestId(`workflow-text-${ORDERS}-changed`);
    expect(said).toHaveTextContent(/^Bob changed this workflow .*2026.* Nothing was saved/);
    expect(said).toHaveTextContent(/what you typed is still in the box/);
    expect(box.value).toBe(EDITED);
    await waitFor(() => expect(row).toHaveTextContent("Edited by Bob, just now"));

    fireEvent.click(button(row, "Show the new text"));
    const diff = within(row).getByTestId(`workflow-text-${ORDERS}-newer`);
    expect(diff.querySelector('[data-kind="removed"]')).toHaveTextContent("name: Orders");
    expect(within(diff).getByText("name: Order flow")).toHaveAttribute("data-kind", "added");
    expect(box.value).toBe(EDITED);

    // Their text stays in sight when something else is opened, which reads it again.
    const reads = bridge.reads(`/${ORDERS}/text`);
    fireEvent.click(button(row, "Compare with the shipped version"));
    await within(row).findByTestId(`workflow-text-${ORDERS}-shipped-diff`);
    await waitFor(() => expect(bridge.reads(`/${ORDERS}/text`)).toBeGreaterThan(reads));
    expect(diff).toBeInTheDocument();
    noButton(row, "Show the new text");
    expect(box.value).toBe(EDITED);

    fireEvent.click(button(row, "Save"));
    await waitFor(() => expect(bridge.flow.text).toBe(EDITED));
    expect(said).not.toBeInTheDocument();
    expect(bridge.flow.rows().map((version) => version.actor)).toEqual(["Alice", "Bob", ""]);
  });

  it.each([
    ["never edited", new KeptWorkflow(ORDERS)],
    ["back on the shipped version", new KeptWorkflow(ORDERS).save("Bob", EDITED).save("Bob", SHIPPED_TEXT)],
  ])("stays when an update brought another text meanwhile, of a workflow %s", async (_, flow) => {
    const bridge = mockBridge(flow);
    const { row, box } = await openEditor();
    type(box, EDITED);
    bridge.flow.update(`${SHIPPED_TEXT}# newer\n`);
    fireEvent.click(button(row, "Save"));
    const said = await within(row).findByTestId(`workflow-text-${ORDERS}-changed`);
    expect(said).toHaveTextContent(/^An update changed this workflow, after you opened it here\./);
    expect(box.value).toBe(EDITED);
  });
});

describe("the history", () => {
  it("says for each version who saved it, when and why", async () => {
    const flow = new KeptWorkflow(ORDERS)
      .save("Bob", EDITED, "", EARLIER)
      .save("Alice", `${EDITED}# told\n`, "The clerk wants to be told.", EARLIER)
      .save("Bob", SHIPPED_TEXT, "", EARLIER);
    flow.edit = "id: order-flow\n# by hand\n";
    mockBridge(flow);
    const { row } = await openEditor();
    expect(row).toHaveTextContent("Changed outside Genus");

    const rows = await openHistory(row);
    const words = rows.map((version) => version.textContent);
    expect(words).toHaveLength(5);
    expect(words[0]).toMatch(/^Changed outside Genus · .*2026.*in use/);
    expect(words[1]).toMatch(/^Bob went back to the shipped version · .*2026/);
    expect(words[2]).toMatch(/^Alice · .*2026.*The clerk wants to be told\./);
    expect(words[3]).toMatch(/^Bob · .*2026/);
    expect(words[4]).toMatch(/^The shipped version · .*2026/);
    // The one in use has nothing to be compared with.
    noButton(rows[0], "Compare");
    expect(button(rows[1], "Compare")).toBeEnabled();
  });

  it("does not compare the version in use with itself", async () => {
    mockBridge(new KeptWorkflow(ORDERS).save("Bob", EDITED));
    const { row } = await openEditor();
    const rows = await openHistory(row);
    expect(rows[0]).toHaveTextContent("in use");
    noButton(rows[0], "Compare");
    expect(rows[1]).not.toHaveTextContent("in use");
  });

  it("is empty for a workflow nobody ever changed", async () => {
    mockBridge();
    const { row } = await openEditor();
    fireEvent.click(button(row, "History"));
    expect(await within(row).findByText("No saved versions yet.")).toBeInTheDocument();
  });

  it("shows what restoring a version would change, and then restores it", async () => {
    const flow = new KeptWorkflow(ORDERS).save("Bob", EDITED).save("Bob", `${EDITED}# more\n`);
    const bridge = mockBridge(flow);
    const { row, box } = await openEditor();
    const [, , first] = await openHistory(row);
    fireEvent.click(button(first, "Compare"));

    const diff = await within(row).findByTestId(`workflow-text-${ORDERS}-diff`);
    expect(within(diff).getByText("# more")).toHaveAttribute("data-kind", "removed");
    expect(within(diff).getByText(/message: Take in the order\.$/)).toHaveAttribute(
      "data-kind",
      "added"
    );
    expect(bridge.changes()).toEqual([]);

    fireEvent.click(button(row, "Restore this version"));
    await waitFor(() => expect(box.value).toBe(SHIPPED_TEXT));
    expect(bridge.changes()).toEqual([
      {
        method: "POST",
        path: `/${ORDERS}/text/restore`,
        body: { version: flow.versions.at(-1)?.stamp, read_stamp: stampOf(`${EDITED}# more\n`) },
      },
    ]);
    expect(row).toHaveTextContent(/Restored\. The next run uses it/);
    await waitFor(() => expect(row).not.toHaveTextContent(/Edited by/));
    const rows = await within(row).findAllByTestId(new RegExp(`^workflow-text-${ORDERS}-version-`));
    expect(rows).toHaveLength(4);
  });

  it("says why a version can no longer be used, and marks no line of another text", async () => {
    const flow = new KeptWorkflow(ORDERS).save("Bob", BROKEN).save("Bob", EDITED);
    mockBridge(flow);
    const { row, box } = await openEditor();
    const [, broken] = await openHistory(row);
    fireEvent.click(button(broken, "Compare"));
    fireEvent.click(await within(row).findByRole("button", { name: "Restore this version" }));
    expect(await within(row).findByRole("alert")).toHaveTextContent(/line 12: /);
    expect(within(row).queryByTestId(`workflow-text-${ORDERS}-line`)).not.toBeInTheDocument();
    expect(box).not.toHaveAttribute("aria-invalid", "true");
    expect(box.value).toBe(EDITED);
    expect(flow.text).toBe(EDITED);
  });
});

describe("the shipped version", () => {
  const COMPARE = "Compare with the shipped version";
  const newer = SHIPPED_TEXT.replace("Takes in an order.", "Takes in an order and its lines.");

  it("is offered to compare where the workflow was edited, and only there", async () => {
    mockBridge();
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    await within(row).findByRole("button", { name: "Edit" });
    noButton(row, COMPARE);
  });

  it("is named when an update brought a newer one under the edit, which stays in use", async () => {
    const flow = new KeptWorkflow(ORDERS).save("Bob", EDITED, "", EARLIER).update(newer);
    const bridge = mockBridge(flow);
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    await waitFor(() => expect(row).toHaveTextContent("Edited by Bob, 2 hours ago"));
    expect(row).toHaveTextContent(/An update brought a newer shipped version/);

    fireEvent.click(button(row, COMPARE));
    const diff = await within(row).findByTestId(`workflow-text-${ORDERS}-shipped-diff`);
    expect(diff.querySelector('[data-kind="removed"]')).toHaveTextContent("Takes in an order.");
    expect(diff).toHaveTextContent("Takes in an order and its lines.");
    // To compare is not to edit, and changes nothing.
    expect(within(row).queryByRole("textbox")).not.toBeInTheDocument();
    expect(bridge.changes()).toEqual([]);
  });

  it("is still named when a version from before the update is put back", async () => {
    const flow = new KeptWorkflow(ORDERS).save("Bob", EDITED).update(newer);
    mockBridge(flow);
    const { row, box } = await openEditor();
    const [, first] = await openHistory(row);
    fireEvent.click(button(first, "Compare"));
    fireEvent.click(await within(row).findByRole("button", { name: "Restore this version" }));
    await waitFor(() => expect(box.value).toBe(SHIPPED_TEXT));
    await waitFor(() => expect(row).toHaveTextContent(/Edited by you/));
    expect(row).toHaveTextContent(/An update brought a newer shipped version/);
  });

  it("is the newest one, also when it came while the text was open and something is typed", async () => {
    const bridge = mockBridge(new KeptWorkflow(ORDERS).save("Bob", EDITED));
    const { row, box } = await openEditor();
    type(box, `${EDITED}# mine`);
    bridge.flow.update(newer);
    fireEvent.click(button(row, COMPARE));
    const diff = await within(row).findByTestId(`workflow-text-${ORDERS}-shipped-diff`);
    await waitFor(() => expect(diff).toHaveTextContent("Takes in an order and its lines."));
    expect(boxIn(row).value).toBe(`${EDITED}# mine`);
  });

  it("is used again once it was seen what that changes", async () => {
    const bridge = mockBridge(new KeptWorkflow(ORDERS).save("Bob", EDITED));
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    fireEvent.click(await within(row).findByRole("button", { name: COMPARE }));
    fireEvent.click(await within(row).findByRole("button", { name: "Use the shipped version" }));

    await waitFor(() => expect(row).not.toHaveTextContent(/Edited by/));
    expect(row).toHaveTextContent(/The next run uses the shipped version/);
    noButton(row, COMPARE);
    noButton(row, "Use the shipped version");
    expect(bridge.changes()).toEqual([
      { method: "DELETE", path: `/${ORDERS}/text`, body: { read_stamp: stampOf(EDITED) } },
    ]);
    expect(bridge.flow.rows()[0]).toMatchObject({ actor: "Alice", shipped: true });

    // Another edit later does not open the comparison again by itself.
    fireEvent.click(button(row, "Edit"));
    await waitFor(() => expect(boxIn(row).value).toBe(SHIPPED_TEXT));
    type(boxIn(row), EDITED);
    fireEvent.click(button(row, "Save"));
    expect(await within(row).findByRole("button", { name: COMPARE })).toHaveAttribute(
      "aria-expanded",
      "false"
    );
    expect(within(row).queryByTestId(`workflow-text-${ORDERS}-shipped-diff`)).toBeNull();
  });

  it("says that it is used again, also beside the open text", async () => {
    mockBridge(new KeptWorkflow(ORDERS).save("Bob", EDITED));
    const { row, box } = await openEditor();
    fireEvent.click(button(row, COMPARE));
    fireEvent.click(await within(row).findByRole("button", { name: "Use the shipped version" }));
    await waitFor(() => expect(box.value).toBe(SHIPPED_TEXT));
    // What is still read after that does not take the sentence away.
    await act(() => new Promise((resolve) => setTimeout(resolve, 100)));
    expect(row).toHaveTextContent(/The next run uses the shipped version/);
  });

  it("says that nothing differs when somebody went back to it meanwhile", async () => {
    const bridge = mockBridge(new KeptWorkflow(ORDERS).save("Bob", EDITED));
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    const compare = await within(row).findByRole("button", { name: COMPARE });
    bridge.flow.save("Bob", SHIPPED_TEXT);
    fireEvent.click(compare);
    const diff = await within(row).findByTestId(`workflow-text-${ORDERS}-shipped-diff`);
    expect(diff).toHaveTextContent("No difference.");
    noButton(row, "Use the shipped version");
  });

  it("does not take the place of a text somebody saved meanwhile", async () => {
    const bridge = mockBridge(new KeptWorkflow(ORDERS).save("Bob", EDITED));
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    fireEvent.click(await within(row).findByRole("button", { name: COMPARE }));
    const use = await within(row).findByRole("button", { name: "Use the shipped version" });
    bridge.flow.save("Bob", `${EDITED}# more\n`);
    fireEvent.click(use);
    const said = await within(row).findByTestId(`workflow-text-${ORDERS}-changed`);
    expect(said).toHaveTextContent(/^Bob changed this workflow/);
    expect(said).not.toHaveTextContent(/typed/);
    expect(bridge.flow.text).toContain("# more");

    fireEvent.click(button(row, "Show the new text"));
    expect(within(row).getByTestId(`workflow-text-${ORDERS}-shipped-diff`)).toHaveTextContent(
      "# more"
    );
    fireEvent.click(button(row, "Use the shipped version"));
    await waitFor(() => expect(bridge.flow.text).toBe(SHIPPED_TEXT));
  });
});

describe("a saved text that no longer loads", () => {
  function held() {
    const flow = new KeptWorkflow(ORDERS).save("Bob", BROKEN);
    flow.error = { msg: "line 12: could not find expected ':'", line: 12 };
    const reason = "the saved text does not load: line 12: could not find expected ':'";
    return mockBridge(flow, { paused: { by: "", by_name: "", at: "", reason } });
  }

  it("holds the workflow until the text is put right: Edit, not Resume", async () => {
    held();
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    await waitFor(() => expect(row).toHaveTextContent(/does not load: line 12/));
    expect(row).toHaveTextContent(
      "Nothing starts it until its text is put right. Events that arrive wait and run after that."
    );
    noButton(row, "Resume");
    expect(button(row, "Edit")).toBeEnabled();
  });

  it("says why in the row of a workflow that somebody paused as well", async () => {
    const paused = { by: ACCOUNTS.Bob, by_name: "Bob", at: EARLIER, reason: "" };
    held().over = { paused };
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    await waitFor(() => expect(row).toHaveTextContent("Paused by Bob, 2 hours ago"));
    expect(row).toHaveTextContent(/line 12: could not find expected ':'\./);
    noButton(row, "Resume");
  });

  it("opens in the editor at the line, with the reason, and goes on once it is right", async () => {
    const bridge = held();
    const { row, box } = await openEditor();
    expect(box.value).toBe(BROKEN);
    expect(within(row).getByRole("alert")).toHaveTextContent(/line 12: /);
    expect(within(row).getByTestId(`workflow-text-${ORDERS}-line`)).toHaveTextContent(/^12$/);

    type(box, EDITED);
    bridge.over = {};
    fireEvent.click(button(row, "Save"));
    await waitFor(() => expect(within(row).queryByRole("alert")).not.toBeInTheDocument());
    await waitFor(() => expect(row).not.toHaveTextContent(/Held/));
  });
});

describe("a workflow that cannot be changed here", () => {
  it("shows its text and why, and offers no change", async () => {
    const flow = new KeptWorkflow(ORDERS).save("Bob", EDITED);
    flow.locked = "the deployment sets this workflow, so it cannot be changed here";
    const bridge = mockBridge(flow);
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    fireEvent.click(await within(row).findByRole("button", { name: "Show text" }));
    noButton(row, "Edit");
    await waitFor(() => expect(boxIn(row).value).toBe(EDITED));
    expect(boxIn(row)).toHaveAttribute("readonly");
    expect(row).toHaveTextContent(`Read only: ${flow.locked}.`);
    noButton(row, "Save");

    const [, first] = await openHistory(row);
    fireEvent.click(button(first, "Compare"));
    await within(row).findByTestId(`workflow-text-${ORDERS}-diff`);
    noButton(row, "Restore this version");
    fireEvent.click(button(row, "Compare with the shipped version"));
    await within(row).findByTestId(`workflow-text-${ORDERS}-shipped-diff`);
    noButton(row, "Use the shipped version");
    expect(bridge.changes()).toEqual([]);
  });
});

describe("a text the engine cannot give", () => {
  it("is said to be so where the deployment has the workflow, in place of an empty box", async () => {
    const flow = new KeptWorkflow(ORDERS, "");
    flow.locked = "the deployment sets this workflow, so it cannot be changed here";
    mockBridge(flow);
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    fireEvent.click(await within(row).findByRole("button", { name: "Show text" }));
    expect(await within(row).findByText("Its text cannot be shown here.")).toBeInTheDocument();
    expect(row).toHaveTextContent(flow.locked);
    expect(within(row).queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("has no time where its file cannot be read", async () => {
    const edited = { by: "", by_name: "", at: "", reason: "" };
    const error = { msg: "its file could not be read (PermissionError)", line: null };
    mockBridge(undefined, { text: { edited, newer_shipped: false, error, locked: "" } });
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    expect(await within(row).findByText("Changed outside Genus")).toBeInTheDocument();
  });
});

describe("who sees it", () => {
  it("a member sees none of it, and nothing of it is asked for", async () => {
    const bridge = mockBridge(new KeptWorkflow(ORDERS).save("Bob", EDITED));
    render(<WorkflowsSection visible canWrite={false} />);
    const row = await findRow();
    expect(within(row).queryAllByRole("button")).toEqual([]);
    expect(row).not.toHaveTextContent(/Bob/);
    expect(bridge.reads(`/${ORDERS}/text`)).toBe(0);
  });

  it("an engine that keeps no texts yet offers none", async () => {
    mockBridge(undefined, { text: undefined });
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    await within(row).findByRole("button", { name: "Pause" });
    noButton(row, /Edit|text/);
  });
});

describe("the schedule of an edited workflow", () => {
  const FROM_TEXT = { cron: "0 6 * * *", timezone: "UTC" };
  const schedule = {
    cron: "30 14 * * *",
    timezone: "UTC",
    stamp: "30 14 * * * UTC",
    next_run: null,
    managed: false,
    set: { by: ACCOUNTS.Alice, by_name: "Alice", at: NOW },
    shipped: FROM_TEXT,
  };

  it.each([
    ["edited", new KeptWorkflow(ORDERS).save("Bob", EDITED), /In its text: At 06:00 AM/, "Back to the schedule in its text"],
    ["not edited", new KeptWorkflow(ORDERS), /Shipped with: At 06:00 AM/, "Back to the shipped schedule"],
  ])("goes back to the one in the text in use: %s", async (_, flow, words, back) => {
    mockBridge(flow, { schedule });
    render(<WorkflowsSection visible canWrite />);
    const row = await findRow();
    fireEvent.click(await within(row).findByRole("button", { name: "Schedule" }));
    expect(row).toHaveTextContent(words);
    expect(button(row, back)).toBeEnabled();
  });
});
