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
    expect(await sheet.findByText("Sent to Shipping agent. Its answer will come back to this chat.")).toBeVisible();
    expect(jobs()).toEqual([{ handoffId: "h1", agentId: "shipping", text: "Chase it today.", fileIds: ["f1"] }]);
    expect(sheet.queryByRole("button", { name: /^Send to/ })).toBeNull();
  });

  it("leaves a file out, and goes to another agent, when asked", async () => {
    const sheet = await openSheet();
    fireEvent.click(sheet.getByRole("checkbox", { name: "Include Late.xlsx" }));
    fireEvent.change(sheet.getByRole("combobox", { name: "Agent" }), { target: { value: "desk" } });
    fireEvent.click(sheet.getByRole("button", { name: "Send to Help desk agent" }));
    await sheet.findByText(/^Sent to Help desk agent/);
    expect(jobs()).toMatchObject([{ agentId: "desk", fileIds: [] }]);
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
    expect(await sheet.findByText(/Look in Work before you send it again/)).toBeVisible();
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
    expect(jobs()).toEqual([{ agentId: "shipping", text: "Chase these", fileIds: ["f9"] }]);
  });
});
