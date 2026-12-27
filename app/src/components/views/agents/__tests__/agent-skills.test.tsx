import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AgentSkills } from "../agent-skills";

const BASE = "/api/bridge/api/agent-manifests/example-agent/skills";
const LIST = {
  id: "example-agent",
  pinned: false,
  skills: [
    { name: "local-guide", description: "An instance guide", source: "instance", editable: true, shadows_bundled: false },
    { name: "shared-guide", description: "A packaged guide", source: "plugin", editable: false, shadows_bundled: false },
  ],
};
const CURRENT = { ...LIST.skills[0], text: "Current guidance.", read_stamp: "stamp-1", updated_at: "2026-12-01T10:00:00Z" };
const calls: { url: string; method: string; body?: Record<string, string> }[] = [];

type Reply = { status?: number; body: unknown };
type Route = Reply | ((body?: Record<string, string>) => Reply);

function respond(routes: Record<string, Route> = {}) {
  const table: Record<string, Route> = {
    [`GET ${BASE}`]: { body: LIST },
    [`GET ${BASE}/local-guide`]: { body: CURRENT },
    [`GET ${BASE}/shared-guide`]: { body: { ...LIST.skills[1], text: "Packaged guidance.", read_stamp: "package", updated_at: null } },
    [`GET ${BASE}/local-guide/history`]: { body: { history: [{ stamp: "old", at: "2026-11-01T10:00:00Z", actor: "Alice", reason: "Initial guidance", text: "Earlier guidance." }] } },
    ...routes,
  };
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, string> : undefined;
    calls.push({ url, method, body });
    const route = table[`${method} ${url}`];
    const answer = typeof route === "function" ? route(body) : route ?? { status: 404, body: { detail: "Missing" } };
    const status = answer.status ?? 200;
    return { ok: status < 400, status, json: async () => answer.body } as Response;
  }));
}

afterEach(() => { calls.length = 0; vi.unstubAllGlobals(); });

describe("AgentSkills", () => {
  it("lists scoped skills and marks packaged sources read-only", async () => {
    respond();
    render(<AgentSkills agentId="example-agent" />);
    expect(await screen.findByText("local-guide")).toBeInTheDocument();
    fireEvent.click(screen.getByText("shared-guide"));
    expect(await screen.findByText("Packaged guidance.")).toBeInTheDocument();
    expect(screen.getByTestId("agent-skill-source")).toHaveTextContent(/plugin.*read-only/i);
    expect(screen.queryByTestId("agent-skill-save")).not.toBeInTheDocument();
    expect(screen.getByTestId("agent-skills-shared-note")).toHaveTextContent(/other agents/i);
  });

  it("saves instance text with reason and read stamp", async () => {
    respond({ [`PUT ${BASE}/local-guide`]: (body) => ({ body: { ...CURRENT, text: body?.text, read_stamp: "stamp-2" } }) });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "Revised guidance." } });
    expect(screen.getByTestId("agent-skill-save")).toBeDisabled();
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed by operator" } });
    fireEvent.click(screen.getByTestId("agent-skill-save"));
    await screen.findByTestId("agent-skill-saved");
    expect(calls.find((call) => call.method === "PUT")?.body).toEqual({ text: "Revised guidance.", read_stamp: "stamp-1", reason: "Reviewed by operator" });
  });

  it("retains a draft on stale save and requires review before retry", async () => {
    let current = CURRENT;
    respond({
      [`GET ${BASE}/local-guide`]: () => ({ body: current }),
      [`PUT ${BASE}/local-guide`]: () => { current = { ...CURRENT, text: "Someone else's edit.", read_stamp: "stamp-2" }; return { status: 409, body: { detail: "Changed" } }; },
    });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "My draft." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    fireEvent.click(screen.getByTestId("agent-skill-save"));
    expect(await screen.findByTestId("agent-skill-changed")).toHaveTextContent("Someone else's edit.");
    expect(screen.getByTestId("agent-skill-text")).toHaveValue("My draft.");
    expect(screen.getByTestId("agent-skill-save")).toBeDisabled();
  });

  it("restores a history snapshot with a new reason and current stamp", async () => {
    respond({ [`PUT ${BASE}/local-guide`]: () => ({ body: { ...CURRENT, text: "Earlier guidance.", read_stamp: "stamp-2" } }) });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    await screen.findByTestId("agent-skill-text");
    fireEvent.click(screen.getByTestId("agent-skill-history-toggle"));
    fireEvent.click(await screen.findByText("Compare"));
    expect(screen.getByTestId("agent-skill-diff")).toHaveTextContent("Earlier guidance.");
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Revert after review" } });
    fireEvent.click(screen.getByTestId("agent-skill-restore"));
    await screen.findByTestId("agent-skill-saved");
    expect(calls.find((call) => call.method === "PUT")?.body).toEqual({ restored_from: "old", read_stamp: "stamp-1", reason: "Revert after review" });
  });

  it("keeps writes disabled when detail cannot be read", async () => {
    respond({ [`GET ${BASE}/local-guide`]: { status: 503, body: { detail: "Unavailable" } } });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    expect(await screen.findByTestId("agent-skill-error")).toHaveTextContent("Unavailable");
    expect(screen.queryByTestId("agent-skill-save")).not.toBeInTheDocument();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(0);
  });

  it("locks further writes when a successful response cannot confirm the saved text", async () => {
    respond({ [`PUT ${BASE}/local-guide`]: { body: { ok: true } } });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "A revised rule." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    fireEvent.click(screen.getByTestId("agent-skill-save"));
    expect(await screen.findByTestId("agent-skill-error")).toHaveTextContent(/could not be verified/i);
    expect(screen.getByTestId("agent-skill-text")).toHaveValue("A revised rule.");
    expect(screen.getByTestId("agent-skill-save")).toBeDisabled();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(1);
  });

  it("requires nonempty text and a reason within the service limits", async () => {
    respond();
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "   " } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    expect(screen.getByTestId("agent-skill-save")).toBeDisabled();
    fireEvent.change(screen.getByTestId("agent-skill-text"), { target: { value: "x".repeat(10_001) } });
    expect(screen.getByTestId("agent-skill-save")).toBeDisabled();
    expect(screen.getByTestId("agent-skill-count")).toHaveTextContent("10,001 / 10,000");
  });
});
