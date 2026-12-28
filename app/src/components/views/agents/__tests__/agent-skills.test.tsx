import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
  it("labels the active version and only offers older content for restore", async () => {
    const now = { stamp: "active", at: CURRENT.updated_at, actor: "Sam", reason: "Updated", text: CURRENT.text };
    respond({ [`GET ${BASE}/local-guide/history`]: { body: { history: [
      now, { ...now, stamp: "before", text: "Previous instructions." },
    ] } } });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.click(await screen.findByTestId("agent-skill-history-toggle"));
    expect(await screen.findByTestId("agent-skill-version-active")).toHaveTextContent("in use");
    expect(screen.getAllByText("Compare")).toHaveLength(1);
  });

  it("keeps the text and reason stable while a save is in flight", async () => {
    respond();
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    const editor = await screen.findByTestId("agent-skill-text");
    const reason = screen.getByTestId("agent-skill-reason");
    fireEvent.change(editor, { target: { value: "New guidance." } });
    fireEvent.change(reason, { target: { value: "Reviewed" } });
    const previousFetch = globalThis.fetch;
    let finish!: (res: Response) => void;
    vi.stubGlobal("fetch", vi.fn().mockImplementation((url, init) => init?.method === "PUT"
      ? new Promise<Response>((resolve) => { finish = resolve; })
      : previousFetch(url, init)));
    fireEvent.click(screen.getByTestId("agent-skill-save"));
    expect(editor).toBeDisabled();
    expect(reason).toBeDisabled();
    finish(new Response(JSON.stringify({ ...CURRENT, text: "New guidance.", read_stamp: "stamp-2" })));
    await screen.findByTestId("agent-skill-saved");
    expect(editor).toBeEnabled();
    expect(reason).toBeEnabled();
  });

  it.each([
    { body: { ...CURRENT, name: "elsewhere", text: "New guidance.", read_stamp: "stamp-2" } },
    { body: { ...CURRENT, read_stamp: "stamp-2" } },
    { body: { ...CURRENT, text: "New guidance." } },
    { status: 504, body: { detail: "Timeout" } },
  ])("requires reconciliation for an uncertain save (%#)", async (response) => {
    respond({ [`PUT ${BASE}/local-guide`]: response });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    const editor = await screen.findByTestId("agent-skill-text");
    fireEvent.change(editor, { target: { value: "New guidance." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    fireEvent.click(screen.getByTestId("agent-skill-save"));
    await screen.findByText("Reload current skill");
    expect(editor).toHaveValue("New guidance.");
    expect(screen.getByTestId("agent-skill-save")).toBeDisabled();
    expect(screen.queryByTestId("agent-skill-saved")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText("Reload current skill"));
    await waitFor(() => expect(screen.getByTestId("agent-skill-save")).toBeEnabled());
    expect(editor).toHaveValue("New guidance.");
  });

  it.each(["timeout", "unreadable conflict"])("keeps a newer edit visible after uncertain %s and reload", async (failure) => {
    let current = CURRENT;
    let puts = 0;
    let gets = 0;
    respond({
      [`GET ${BASE}/local-guide`]: () => {
        gets += 1;
        return failure === "unreadable conflict" && gets === 2
          ? { status: 503, body: { detail: "Unavailable" } }
          : { body: current };
      },
      [`PUT ${BASE}/local-guide`]: () => {
        puts += 1;
        if (puts === 1) {
          current = { ...CURRENT, text: "Another operator's guidance.", read_stamp: "stamp-2" };
          return failure === "timeout" ? { status: 504, body: { detail: "Timeout" } } : { status: 409, body: { detail: "Changed" } };
        }
        return { body: { ...current, text: "My draft.", read_stamp: "stamp-3" } };
      },
    });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    const editor = await screen.findByTestId("agent-skill-text");
    fireEvent.change(editor, { target: { value: "My draft." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    fireEvent.click(screen.getByTestId("agent-skill-save"));
    await screen.findByText("Reload current skill");
    fireEvent.click(screen.getByText("Reload current skill"));
    expect(await screen.findByTestId("agent-skill-changed")).toHaveTextContent("Another operator's guidance.");
    expect(editor).toHaveValue("My draft.");
    expect(screen.getByTestId("agent-skill-save")).toBeDisabled();
    expect(puts).toBe(1);
    fireEvent.click(screen.getByText("Use latest version as the base for my draft"));
    fireEvent.click(screen.getByTestId("agent-skill-save"));
    await screen.findByTestId("agent-skill-saved");
    expect(calls.filter((call) => call.method === "PUT")[1].body?.read_stamp).toBe("stamp-2");
  });

  it("recognizes an uncertain restore that landed when reloaded", async () => {
    let current = CURRENT;
    respond({
      [`GET ${BASE}/local-guide`]: () => ({ body: current }),
      [`PUT ${BASE}/local-guide`]: () => {
        current = { ...CURRENT, text: "Earlier guidance.", read_stamp: "stamp-2" };
        return { status: 504, body: { detail: "Timeout" } };
      },
    });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    await screen.findByTestId("agent-skill-text");
    fireEvent.click(screen.getByTestId("agent-skill-history-toggle"));
    fireEvent.click(await screen.findByText("Compare"));
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Revert after review" } });
    fireEvent.click(screen.getByTestId("agent-skill-restore"));
    fireEvent.click(await screen.findByText("Reload current skill"));
    expect(await screen.findByTestId("agent-skill-saved")).toHaveTextContent(/current skill matches/i);
    expect(screen.queryByTestId("agent-skill-changed")).not.toBeInTheDocument();
    expect(screen.getByTestId("agent-skill-text")).toHaveValue("Earlier guidance.");
    expect(screen.getByTestId("agent-skill-save")).toBeDisabled();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(1);
  });

  it("recognizes a saved draft after an uncertain response", async () => {
    let current = CURRENT;
    respond({
      [`GET ${BASE}/local-guide`]: () => ({ body: current }),
      [`PUT ${BASE}/local-guide`]: (body) => {
        current = { ...CURRENT, text: body?.text ?? "", read_stamp: "stamp-2" };
        return { status: 504, body: { detail: "Timeout" } };
      },
    });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "My draft." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    fireEvent.click(screen.getByTestId("agent-skill-save"));
    fireEvent.click(await screen.findByText("Reload current skill"));
    expect(await screen.findByTestId("agent-skill-saved")).toHaveTextContent(/current skill matches/i);
    expect(screen.getByTestId("agent-skill-text")).toHaveValue("My draft.");
    expect(screen.getByTestId("agent-skill-save")).toBeDisabled();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(1);
  });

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

  it("keeps an unsaved draft when restore is cancelled, then restores only with consent", async () => {
    respond({ [`PUT ${BASE}/local-guide`]: () => ({ body: { ...CURRENT, text: "Earlier guidance.", read_stamp: "stamp-2" } }) });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "My unsaved draft." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Restore after review" } });
    fireEvent.click(screen.getByTestId("agent-skill-history-toggle"));
    fireEvent.click(await screen.findByText("Compare"));
    fireEvent.click(screen.getByTestId("agent-skill-restore"));
    expect(screen.getByTestId("agent-skill-restore-confirm")).toHaveAttribute("role", "group");
    expect(screen.getByTestId("agent-skill-restore-cancel")).toHaveFocus();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(0);
    fireEvent.click(screen.getByTestId("agent-skill-restore-cancel"));
    expect(screen.getByTestId("agent-skill-text")).toHaveValue("My unsaved draft.");
    expect(screen.getByTestId("agent-skill-reason")).toHaveValue("Restore after review");
    expect(screen.getByTestId("agent-skill-diff")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("agent-skill-restore"));
    fireEvent.click(screen.getByTestId("agent-skill-restore-continue"));
    await screen.findByTestId("agent-skill-saved");
    expect(calls.find((call) => call.method === "PUT")?.body).toEqual({
      restored_from: "old", read_stamp: "stamp-1", reason: "Restore after review",
    });
  });

  it("keeps an unsaved draft when changing skills is cancelled", async () => {
    respond();
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "My unsaved draft." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    fireEvent.click(screen.getByText("shared-guide"));
    expect(screen.getByTestId("agent-skill-switch-confirm")).toHaveAttribute("role", "group");
    expect(screen.getByTestId("agent-skill-switch-cancel")).toHaveFocus();
    fireEvent.click(screen.getByTestId("agent-skill-switch-cancel"));
    expect(screen.getByTestId("agent-skill-text")).toHaveValue("My unsaved draft.");
    expect(screen.getByTestId("agent-skill-reason")).toHaveValue("Reviewed");
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(0);
    fireEvent.click(screen.getByText("shared-guide"));
    fireEvent.click(screen.getByTestId("agent-skill-switch-continue"));
    expect(await screen.findByText("Packaged guidance.")).toBeInTheDocument();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(0);
  });

  it("keeps an uncertain write available for reconciliation when a skill switch is cancelled", async () => {
    respond({ [`PUT ${BASE}/local-guide`]: { status: 504, body: { detail: "Timeout" } } });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "My unsaved draft." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    fireEvent.click(screen.getByTestId("agent-skill-save"));
    await screen.findByText("Reload current skill");
    fireEvent.click(screen.getByText("shared-guide"));
    expect(screen.getByTestId("agent-skill-switch-confirm")).toHaveTextContent("may have succeeded");
    fireEvent.click(screen.getByTestId("agent-skill-switch-cancel"));
    expect(screen.getByTestId("agent-skill-text")).toHaveValue("My unsaved draft.");
    expect(screen.getByTestId("agent-skill-reason")).toHaveValue("Reviewed");
    expect(screen.getByText("Reload current skill")).toBeInTheDocument();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(1);
  });

  async function compareDraft() {
    respond({ [`PUT ${BASE}/local-guide`]: { body: { ...CURRENT, text: "My draft.", read_stamp: "stamp-2" } } });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "My draft." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    fireEvent.click(screen.getByTestId("agent-skill-history-toggle"));
    fireEvent.click(await screen.findByText("Compare"));
  }

  it.each(["switch", "restore"])("dismisses the %s prompt when the draft is discarded", async (action) => {
    await compareDraft();
    fireEvent.click(action === "switch" ? screen.getByText("shared-guide") : screen.getByTestId("agent-skill-restore"));
    const prompt = `agent-skill-${action}-confirm`;
    expect(screen.getByTestId(prompt)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Discard changes"));
    expect(screen.queryByTestId(prompt)).not.toBeInTheDocument();
    expect(screen.getByTestId("agent-skill-text")).toHaveValue(CURRENT.text);
    expect(screen.getByTestId("agent-skill-reason")).toHaveValue("Reviewed");
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(0);
  });

  it("asks about only the most recent action on a draft", async () => {
    await compareDraft();
    fireEvent.click(screen.getByText("shared-guide"));
    expect(screen.getByTestId("agent-skill-switch-confirm")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("agent-skill-restore"));
    expect(screen.getByTestId("agent-skill-restore-cancel")).toHaveFocus();
    expect(screen.queryByTestId("agent-skill-switch-confirm")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText("shared-guide"));
    expect(screen.getByTestId("agent-skill-switch-cancel")).toHaveFocus();
    expect(screen.queryByTestId("agent-skill-restore-confirm")).not.toBeInTheDocument();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(0);
  });

  it("stops offering to discard a draft once the save is confirmed", async () => {
    await compareDraft();
    fireEvent.click(screen.getByText("shared-guide"));
    expect(screen.getByTestId("agent-skill-switch-confirm")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("agent-skill-save"));
    await screen.findByTestId("agent-skill-saved");
    expect(screen.queryByTestId("agent-skill-switch-confirm")).not.toBeInTheDocument();
    expect(screen.getByTestId("agent-skill-text")).toHaveValue("My draft.");
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(1);
  });

  it("does not act on a restore confirmation after the draft changes", async () => {
    respond();
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "My draft." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    fireEvent.click(screen.getByTestId("agent-skill-history-toggle"));
    fireEvent.click(await screen.findByText("Compare"));
    fireEvent.click(screen.getByTestId("agent-skill-restore"));
    expect(screen.getByTestId("agent-skill-restore-confirm")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Different reason" } });
    const continueButton = screen.queryByTestId("agent-skill-restore-continue");
    if (continueButton) expect(continueButton).toBeDisabled();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(0);
  });

  it("invalidates restore confirmation when a newer skill revision appears", async () => {
    let current = CURRENT;
    respond({
      [`GET ${BASE}/local-guide`]: () => ({ body: current }),
      [`PUT ${BASE}/local-guide`]: () => {
        current = { ...CURRENT, text: "Someone else's edit.", read_stamp: "stamp-2" };
        return { status: 409, body: { detail: "Changed" } };
      },
    });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "My draft." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    fireEvent.click(screen.getByTestId("agent-skill-history-toggle"));
    fireEvent.click(await screen.findByText("Compare"));
    fireEvent.click(screen.getByTestId("agent-skill-restore"));
    fireEvent.click(screen.getByTestId("agent-skill-save"));
    await screen.findByTestId("agent-skill-changed");
    expect(screen.getByTestId("agent-skill-restore-continue")).toBeDisabled();
    fireEvent.click(screen.getByTestId("agent-skill-restore-continue"));
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(1);
  });

  it("invalidates restore confirmation when a different version is selected", async () => {
    respond({ [`GET ${BASE}/local-guide/history`]: { body: { history: [
      { stamp: "old", at: "2026-11-01T10:00:00Z", actor: "Alice", reason: "Initial", text: "Earlier guidance." },
      { stamp: "older", at: "2026-10-01T10:00:00Z", actor: "Alice", reason: "Earlier", text: "Oldest guidance." },
    ] } } });
    render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "My draft." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    fireEvent.click(screen.getByTestId("agent-skill-history-toggle"));
    await waitFor(() => expect(screen.getAllByText("Compare")).toHaveLength(2));
    fireEvent.click(screen.getAllByText("Compare")[0]);
    fireEvent.click(screen.getByTestId("agent-skill-restore"));
    expect(screen.getByTestId("agent-skill-restore-confirm")).toBeInTheDocument();
    fireEvent.click(screen.getAllByText("Compare")[1]);
    expect(screen.queryByTestId("agent-skill-restore-confirm")).not.toBeInTheDocument();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(0);
  });

  it("cannot save a selected skill to another agent after the agent changes", async () => {
    respond();
    const view = render(<AgentSkills agentId="example-agent" />);
    fireEvent.click(await screen.findByText("local-guide"));
    fireEvent.change(await screen.findByTestId("agent-skill-text"), { target: { value: "My unsaved draft." } });
    fireEvent.change(screen.getByTestId("agent-skill-reason"), { target: { value: "Reviewed" } });
    view.rerender(<AgentSkills agentId="another-agent" />);
    expect(screen.queryByTestId("agent-skill-save")).not.toBeInTheDocument();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(0);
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
