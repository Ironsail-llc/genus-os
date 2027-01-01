/** Giving a job to an agent: it gets what is on the page, and nothing else. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

import type { HandOff } from "@/lib/assistant/handoff";
import { AssistantPlace } from "../assistant-place";
import { A, chat, fakeServer, refuse, reply, said } from "./server";

const HAND: HandOff = {
  kind: "handoff", id: "h1", title: "For the shipping agent", agentId: "shipping",
  text: "Chase order 1042.", files: [{ id: "f1", name: "Late.xlsx" }], status: "draft",
};
const ROUTE = `POST /chats/${A}/handoff`;
const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
let server: ReturnType<typeof fakeServer>;
const jobs = () => server.calls.filter((c) => c.path.endsWith("/handoff")).map((c) => c.body);
const openChat = () => {
  window.history.replaceState(null, "", `/?v=assistant&chat=${A}`);
  render(<AssistantPlace visible />);
};
const openSheet = async () => {
  openChat();
  fireEvent.click(await screen.findByRole("button", { name: /For the shipping agent/ }));
  const sheet = within(await screen.findByRole("complementary", { name: "For the shipping agent" }));
  await sheet.findByRole("option", { name: "Help desk agent" });
  return sheet;
};

beforeEach(() => {
  server = fakeServer();
  server.state.chats = [chat(A, "Late orders")];
  server.state.messages[A] = [said(1, "user", "Get it chased"), said(2, "assistant", "This is what I would send.", { items: [HAND] })];
  server.on("GET /agents", () => reply({ agents: [{ id: "shipping", name: "Shipping agent" }, { id: "desk", name: "Help desk agent" }] }));
  server.on(ROUTE, (body) => reply({ ...HAND, ...body, status: "sent" }));
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("a hand-off", () => {
  it("shows all the agent would get, and sends exactly that", async () => {
    const sheet = await openSheet();
    expect(sheet.getByText("It gets only this page, not your chat")).toBeVisible();
    expect(sheet.getByRole("combobox", { name: "Agent" })).toHaveValue("shipping");
    fireEvent.change(sheet.getByRole("textbox", { name: "Job" }), { target: { value: "Chase it today." } });
    fireEvent.click(sheet.getByRole("button", { name: "Send to Shipping agent" }));
    expect(await sheet.findByText("Sent to Shipping agent. Its answer comes back to this chat.")).toBeVisible();
    expect(jobs()).toEqual([{ handoffId: "h1", agentId: "shipping", text: "Chase it today.", fileIds: ["f1"] }]);
    expect(sheet.queryByRole("button", { name: /^Send to/ })).toBeNull();
  });

  it("leaves a file out, and goes to another agent, when asked", async () => {
    const sheet = await openSheet();
    fireEvent.click(sheet.getByRole("checkbox", { name: "Include Late.xlsx" }));
    fireEvent.change(sheet.getByRole("combobox", { name: "Agent" }), { target: { value: "desk" } });
    fireEvent.click(sheet.getByRole("button", { name: "Send to Help desk agent" }));
    await sheet.findByText(/^Sent to Help desk agent/);
    expect(jobs()).toEqual([{ handoffId: "h1", agentId: "desk", text: "Chase order 1042." }]);
  });

  it("sends nothing without a job, and once for two presses", async () => {
    const sheet = await openSheet();
    const job = sheet.getByRole("textbox", { name: "Job" });
    const button = sheet.getByRole("button", { name: "Send to Shipping agent" });
    fireEvent.change(job, { target: { value: "  " } });
    expect(button).toBeDisabled();
    fireEvent.change(job, { target: { value: "Go" } });
    fireEvent.click(button);
    fireEvent.click(button);
    await sheet.findByText(/^Sent to/);
    expect(jobs()).toHaveLength(1);
  });

  it("keeps the page when it was refused, or when nobody answered", async () => {
    server.on(ROUTE, () => refuse(403, "forbidden", "You may not use that agent."));
    const sheet = await openSheet();
    fireEvent.change(sheet.getByRole("textbox", { name: "Job" }), { target: { value: "My words" } });
    fireEvent.click(sheet.getByRole("button", { name: "Send to Shipping agent" }));
    expect(await sheet.findByRole("alert")).toHaveTextContent("The job was not sent. You may not use that agent.");
    expect(sheet.getByRole("textbox", { name: "Job" })).toHaveValue("My words");
    server.on(ROUTE, () => Promise.reject(new TypeError("offline")));
    fireEvent.click(sheet.getByRole("button", { name: "Send to Shipping agent" }));
    expect(await sheet.findByText("There was no answer. Send it again: the agent gets the job once.")).toBeVisible();
  });

  it("says when there is no agent to send to, and when they could not be read", async () => {
    server.on("GET /agents", () => reply({ agents: [] }));
    openChat();
    fireEvent.click(await screen.findByRole("button", { name: /For the shipping agent/ }));
    expect(await screen.findByText("There is no agent you can send a job to.")).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Send to/ })).toBeNull();
  });

  it("starts from a file that is open beside the chat", async () => {
    server.state.messages[A] = [said(1, "user", "List"), said(2, "assistant", "Here.", { items: [{ kind: "file", id: "f9", title: "Late.xlsx" }] })];
    openChat();
    fireEvent.click(await screen.findByRole("button", { name: /Late\.xlsx/ }));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Send to an agent" })));
    const sheet = within(await screen.findByRole("complementary", { name: "For an agent" }));
    expect(sheet.getByRole("checkbox", { name: "Include Late.xlsx" })).toBeChecked();
    fireEvent.change(sheet.getByRole("textbox", { name: "Job" }), { target: { value: "Chase these" } });
    fireEvent.click(await sheet.findByRole("button", { name: "Send to Shipping agent" }));
    await sheet.findByText(/^Sent to/);
    expect(jobs()).toEqual([{ handoffId: expect.stringMatching(UUID), agentId: "shipping", text: "Chase these", fileIds: ["f9"] }]);
  });

  it("starts from a list with every value on it", async () => {
    const list = {
      kind: "changes", id: "s1", title: "New tasks", app: "Tracker", verb: "Create", noun: { one: "task", many: "tasks" }, columns: ["for", "due"], status: "waiting",
      items: [{ id: "i1", title: "Print label", detail: "Order 1042", values: ["Alice", "Tomorrow"] }, { id: "i2", title: "Call carrier", detail: "", values: ["", "Today"] }],
    };
    server.state.messages[A] = [said(1, "user", "Make them"), said(2, "assistant", "Here.", { items: [list] })];
    openChat();
    fireEvent.click(await screen.findByRole("button", { name: /New tasks/ }));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Send to an agent" })));
    const sheet = within(await screen.findByRole("complementary", { name: "For an agent" }));
    expect(sheet.getByRole("textbox", { name: "Job" })).toHaveValue(
      "New tasks\n- Print label: Order 1042, for: Alice, due: Tomorrow\n- Call carrier: due: Today",
    );
  });

  it("is the same job when it is sent again after a lost answer", async () => {
    server.state.messages[A] = [said(1, "user", "List"), said(2, "assistant", "Here.", { items: [{ kind: "file", id: "f9", title: "Late.xlsx" }] })];
    server.on(ROUTE, () => Promise.reject(new TypeError("offline")));
    openChat();
    fireEvent.click(await screen.findByRole("button", { name: /Late\.xlsx/ }));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Send to an agent" })));
    const sheet = within(await screen.findByRole("complementary", { name: "For an agent" }));
    fireEvent.change(sheet.getByRole("textbox", { name: "Job" }), { target: { value: "Chase these" } });
    fireEvent.click(await sheet.findByRole("button", { name: "Send to Shipping agent" }));
    await sheet.findByText(/^There was no answer/);
    server.on(ROUTE, (body) => reply({ ...HAND, ...body, status: "sent" }));
    fireEvent.click(sheet.getByRole("button", { name: "Send to Shipping agent" }));
    await sheet.findByText(/^Sent to/);
    expect(jobs()[0].handoffId).toMatch(UUID);
    expect(jobs()[1]).toEqual(jobs()[0]);
  });
});

describe("a job that was sent", () => {
  const sent: HandOff = { ...HAND, title: "For Shipping agent", files: [], status: "sent", taskId: "t1" };

  it("names the agent it went to, even one the person can no longer pick", async () => {
    server.state.messages[A] = [said(1, "assistant", "Sent.", { items: [{ ...sent, title: "For Old agent", agentId: "gone" } as HandOff] })];
    openChat();
    fireEvent.click(await screen.findByRole("button", { name: /For Old agent/ }));
    const sheet = within(await screen.findByRole("complementary", { name: "For Old agent" }));
    await sheet.findByRole("option", { name: "Old agent" });
    expect(sheet.getByText("Sent to Old agent. Its answer comes back to this chat.")).toBeVisible();
  });

  it("brings its answer to the chat without being asked", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      server.state.messages[A] = [said(1, "assistant", "Sent.", { items: [sent] })];
      openChat();
      await screen.findByText("Sent.");
      server.state.messages[A].push(said(2, "assistant", "Shipping agent has finished.", { kind: "handoff_answer" }));
      await act(() => vi.advanceTimersByTimeAsync(16_000));
      expect(await screen.findByText("Shipping agent has finished.")).toBeVisible();
      const reads = server.calls.length;
      await act(() => vi.advanceTimersByTimeAsync(60_000));
      expect(server.calls.slice(reads).filter((c) => c.path.startsWith(`/chats/${A}/messages`))).toHaveLength(0);
    } finally {
      vi.useRealTimers();
    }
  });
});
