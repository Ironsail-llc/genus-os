/**
 * The operator's standing instructions for one agent, against the shapes the
 * bridge's `/api/agent-manifests/{id}/operator-instructions` routes return.
 *
 * What these hold down:
 *
 * * the text loads, counts its characters against the engine's limit, and
 *   says the change applies from the agent's next run;
 * * Save sends the text and which one it was written from, and nobody's name:
 *   the bridge names the operator, not the browser;
 * * a refusal from the engine is shown as its own sentence;
 * * when somebody else saved while the panel was open, what was typed stays,
 *   and the page says who it was and offers their text;
 * * History names who saved each version and when, shows what restoring it
 *   would change, and Restore is a normal save of that version's text;
 * * a text nobody saved here is said to be changed outside Genus, before any
 *   save, and never carries the last person's name;
 * * in the agent panel the shipped instructions are labelled read-only and the
 *   standing instructions sit beside them.
 */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AgentManifests } from "../agent-manifests";
import { StandingInstructions } from "../standing-instructions";

const BASE = "/api/bridge/api/agent-manifests/invoice-chaser/operator-instructions";

const CURRENT = {
  id: "invoice-chaser",
  text: "Copy Bob on every reply.\nSign off as the team.",
  updated_at: "2026-12-01T10:00:00+00:00",
  read_stamp: "a1b2c3d4e5f6",
};

const HISTORY = {
  history: [
    {
      stamp: "20261201T100000.000000Z",
      actor: "alice",
      at: "2026-12-01T10:00:00+00:00",
      chars: CURRENT.text.length,
    },
    {
      stamp: "20261120T090000.000000Z",
      actor: "bob",
      at: "2026-11-20T09:00:00+00:00",
      chars: 31,
    },
  ],
};

const OLDER = {
  stamp: "20261120T090000.000000Z",
  actor: "bob",
  at: "2026-11-20T09:00:00+00:00",
  text: "Copy Bob on every reply.\nNever chase on a Friday.",
};

interface Reply {
  status?: number;
  body: unknown;
}

type Route = Reply | ((body: unknown) => Reply);

interface Call {
  url: string;
  method: string;
  body: Record<string, unknown> | undefined;
}

const calls: Call[] = [];

function installFetch(routes: Record<string, Route> = {}) {
  const table: Record<string, Route> = {
    [`GET ${BASE}`]: { body: CURRENT },
    [`GET ${BASE}/history`]: { body: HISTORY },
    [`GET ${BASE}/history/${OLDER.stamp}`]: { body: OLDER },
    ...routes,
  };
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : undefined;
    calls.push({ url, method, body });
    const route = table[`${method} ${url}`];
    if (!route) {
      return {
        ok: false,
        status: 404,
        json: async () => ({ detail: `no route for ${method} ${url}` }),
      } as Response;
    }
    const reply = typeof route === "function" ? route(body) : route;
    const status = reply.status ?? 200;
    return { ok: status < 400, status, json: async () => reply.body } as Response;
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

afterEach(() => {
  calls.length = 0;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function renderStanding(routes: Record<string, Route> = {}) {
  installFetch(routes);
  render(<StandingInstructions agentId="invoice-chaser" />);
  await waitFor(() =>
    expect(screen.getByTestId("standing-instructions-text")).toHaveValue(CURRENT.text)
  );
}

function puts(): Call[] {
  return calls.filter((call) => call.method === "PUT" && call.url === BASE);
}

describe("StandingInstructions", () => {
  it("marks the instructions in use and offers restore only for earlier versions", async () => {
    await renderStanding();
    fireEvent.click(screen.getByTestId("standing-instructions-history-toggle"));
    const latest = await screen.findByTestId(`standing-instructions-version-${HISTORY.history[0].stamp}`);
    expect(latest).toHaveTextContent("in use");
    expect(within(latest).queryByRole("button", { name: /compare/i })).not.toBeInTheDocument();
    const previous = screen.getByTestId(`standing-instructions-version-${OLDER.stamp}`);
    expect(within(previous).getByRole("button", { name: /compare/i })).toBeEnabled();
  });

  it("shows the current version as saved for later while a pinned release ignores it", async () => {
    await renderStanding({ [`GET ${BASE}`]: { body: { ...CURRENT, pinned: true } } });
    fireEvent.click(screen.getByTestId("standing-instructions-history-toggle"));
    const latest = await screen.findByTestId(`standing-instructions-version-${HISTORY.history[0].stamp}`);
    expect(latest).toHaveTextContent("saved for later");
    expect(latest).not.toHaveTextContent("in use");
    expect(within(latest).queryByRole("button")).not.toBeInTheDocument();
    const previous = screen.getByTestId(`standing-instructions-version-${OLDER.stamp}`);
    expect(within(previous).getByRole("button", { name: /compare/i })).toBeEnabled();
  });

  it("loads the text, counts it against the limit and says when it applies", async () => {
    await renderStanding();
    expect(screen.getByTestId("standing-instructions-count")).toHaveTextContent(
      `${CURRENT.text.length} / 20,000`
    );
    expect(screen.getByTestId("standing-instructions-note")).toHaveTextContent(
      /next run/i
    );
  });

  it("offers Save only once the text has changed", async () => {
    await renderStanding();
    expect(screen.getByTestId("standing-instructions-save")).toBeDisabled();
    fireEvent.change(screen.getByTestId("standing-instructions-text"), {
      target: { value: "Copy Bob on every reply." },
    });
    expect(screen.getByTestId("standing-instructions-save")).toBeEnabled();
  });

  it("saves the text with the one it was written from, and says it was saved", async () => {
    await renderStanding({
      [`PUT ${BASE}`]: (body) => ({
        body: { ...CURRENT, text: (body as { text: string }).text },
      }),
    });
    fireEvent.change(screen.getByTestId("standing-instructions-text"), {
      target: { value: "Copy Bob on every reply." },
    });
    fireEvent.click(screen.getByTestId("standing-instructions-save"));

    await screen.findByTestId("standing-instructions-saved");
    expect(puts()).toHaveLength(1);
    expect(puts()[0].body).toEqual({
      text: "Copy Bob on every reply.",
      read_stamp: CURRENT.read_stamp,
    });
  });

  it("writes the next save from the text the last one left", async () => {
    await renderStanding({
      [`PUT ${BASE}`]: (body) => {
        const { text } = body as { text: string };
        return { body: { ...CURRENT, text, read_stamp: `after ${text}` } };
      },
    });
    for (const value of ["First.", "Second."]) {
      fireEvent.change(screen.getByTestId("standing-instructions-text"), { target: { value } });
      fireEvent.click(screen.getByTestId("standing-instructions-save"));
      await screen.findByTestId("standing-instructions-saved");
    }
    expect(puts().map((call) => call.body?.read_stamp)).toEqual([
      CURRENT.read_stamp,
      "after First.",
    ]);
  });

  /** The panel is open; then `actor` saves something else. */
  function savedMeanwhile(actor: string): Record<string, Route> {
    const theirs = {
      ...CURRENT,
      text: "Never chase on a Friday.",
      read_stamp: "f6e5d4c3b2a1",
      updated_at: "2026-12-02T15:30:00+00:00",
      last_change: {
        stamp: "20261202T153000.000000Z",
        actor,
        at: "2026-12-02T15:30:00+00:00",
        chars: 24,
      },
    };
    let opened = false;
    return {
      [`GET ${BASE}`]: () => {
        const body = opened ? theirs : CURRENT;
        opened = true;
        return { body };
      },
      [`PUT ${BASE}`]: (body) => {
        const { text, read_stamp } = body as { text: string; read_stamp: string };
        return read_stamp === theirs.read_stamp
          ? { body: { ...theirs, text, read_stamp: "0123456789ab", last_change: undefined } }
          : { status: 409, body: { detail: "these standing instructions changed" } };
      },
    };
  }

  it("keeps what was typed when somebody saved meanwhile, says who and shows their text", async () => {
    await renderStanding(savedMeanwhile("Carol"));
    fireEvent.change(screen.getByTestId("standing-instructions-text"), {
      target: { value: "Mine." },
    });
    fireEvent.click(screen.getByTestId("standing-instructions-save"));

    const said = await screen.findByTestId("standing-instructions-changed");
    expect(said).toHaveTextContent(/Carol changed .*2026/);
    expect(said).toHaveTextContent(/nothing was saved/i);
    expect(screen.queryByTestId("standing-instructions-saved")).not.toBeInTheDocument();
    expect(screen.getByTestId("standing-instructions-text")).toHaveValue("Mine.");
    expect(screen.queryByText("Never chase on a Friday.")).not.toBeInTheDocument();

    // Pressed again without looking, it still does not take Carol's text away.
    fireEvent.click(screen.getByTestId("standing-instructions-save"));
    await waitFor(() => expect(puts()).toHaveLength(2));
    expect(puts()[1].body?.read_stamp).toBe(CURRENT.read_stamp);

    fireEvent.click(await screen.findByTestId("standing-instructions-show-new"));
    expect(screen.getByTestId("standing-instructions-newer")).toHaveTextContent(
      "Never chase on a Friday."
    );
    expect(screen.getByTestId("standing-instructions-text")).toHaveValue("Mine.");

    // Seen, it can be written over: History keeps it.
    fireEvent.click(screen.getByTestId("standing-instructions-save"));
    await screen.findByTestId("standing-instructions-saved");
    expect(puts()[2].body).toEqual({ text: "Mine.", read_stamp: "f6e5d4c3b2a1" });
    expect(screen.queryByTestId("standing-instructions-changed")).not.toBeInTheDocument();
  });

  it("does not claim a restore when another editor already saved that text", async () => {
    let reads = 0;
    await renderStanding({
      [`GET ${BASE}`]: () => ({
        body: ++reads === 1 ? CURRENT : { ...CURRENT, text: OLDER.text, read_stamp: "updated" },
      }),
      [`PUT ${BASE}`]: { status: 409, body: { detail: "instructions changed" } },
    });
    fireEvent.click(screen.getByTestId("standing-instructions-history-toggle"));
    const row = await screen.findByTestId(`standing-instructions-version-${OLDER.stamp}`);
    fireEvent.click(within(row).getByRole("button", { name: /compare/i }));
    fireEvent.click(await screen.findByTestId("standing-instructions-restore"));
    const notice = await screen.findByTestId("standing-instructions-saved");
    expect(notice).toHaveTextContent("already saved");
    expect(notice).not.toHaveTextContent("Restored");
    expect(screen.getByTestId("standing-instructions-text")).toHaveValue(OLDER.text);
    expect(puts()).toHaveLength(1);
  });

  it("disables restore when the current instructions are unreadable", async () => {
    await renderStanding({ [`GET ${BASE}`]: { body: { ...CURRENT, readable: false } } });
    fireEvent.click(screen.getByTestId("standing-instructions-history-toggle"));
    const row = await screen.findByTestId(`standing-instructions-version-${OLDER.stamp}`);
    fireEvent.click(within(row).getByRole("button", { name: /compare/i }));
    expect(await screen.findByTestId("standing-instructions-restore")).toBeDisabled();
    expect(puts()).toHaveLength(0);
  });

  it("does not restore over what somebody saved meanwhile either", async () => {
    await renderStanding(savedMeanwhile("Carol"));
    fireEvent.click(screen.getByTestId("standing-instructions-history-toggle"));
    const row = await screen.findByTestId(`standing-instructions-version-${OLDER.stamp}`);
    fireEvent.click(within(row).getByRole("button", { name: /compare/i }));
    fireEvent.click(await screen.findByTestId("standing-instructions-restore"));

    expect(await screen.findByTestId("standing-instructions-changed")).toHaveTextContent("Carol");
    expect(screen.getByTestId("standing-instructions-text")).toHaveValue(CURRENT.text);

    // Nothing was typed, so the box takes the new text, and what a restore would change follows.
    fireEvent.click(screen.getByTestId("standing-instructions-show-new"));
    expect(screen.getByTestId("standing-instructions-text")).toHaveValue(
      "Never chase on a Friday."
    );
    expect(screen.getByTestId("standing-instructions-diff")).not.toHaveTextContent(
      "Sign off as the team."
    );
    fireEvent.click(screen.getByTestId("standing-instructions-restore"));
    await waitFor(() =>
      expect(screen.getByTestId("standing-instructions-text")).toHaveValue(OLDER.text)
    );
  });

  it("names nobody when the text was changed outside Genus meanwhile", async () => {
    await renderStanding(savedMeanwhile(""));
    fireEvent.change(screen.getByTestId("standing-instructions-text"), {
      target: { value: "Mine." },
    });
    fireEvent.click(screen.getByTestId("standing-instructions-save"));

    expect(await screen.findByTestId("standing-instructions-changed")).toHaveTextContent(
      /changed outside Genus/i
    );
  });

  it("will not save more than the limit", async () => {
    await renderStanding();
    fireEvent.change(screen.getByTestId("standing-instructions-text"), {
      target: { value: "x".repeat(20_001) },
    });
    expect(screen.getByTestId("standing-instructions-save")).toBeDisabled();
    expect(screen.getByTestId("standing-instructions-count")).toHaveTextContent(
      "20,001 / 20,000"
    );
  });

  it("shows the engine's own sentence when it refuses a save", async () => {
    const refusal =
      "these standing instructions would make the agent's prompt too long for the engine's limit";
    await renderStanding({ [`PUT ${BASE}`]: { status: 422, body: { detail: refusal } } });
    fireEvent.change(screen.getByTestId("standing-instructions-text"), {
      target: { value: "Longer." },
    });
    fireEvent.click(screen.getByTestId("standing-instructions-save"));

    expect(await screen.findByTestId("standing-instructions-error")).toHaveTextContent(refusal);
  });

  it("lists who saved each version and when", async () => {
    await renderStanding();
    fireEvent.click(screen.getByTestId("standing-instructions-history-toggle"));

    const rows = await screen.findAllByTestId(/^standing-instructions-version-/);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("alice");
    expect(rows[1]).toHaveTextContent("bob");
    expect(rows[1]).toHaveTextContent(/2026/);
  });

  it("says there was nothing yet before the first save, and restores to that", async () => {
    const before = {
      stamp: "20261101T080000.000000Z",
      actor: "",
      at: "2026-11-01T08:00:00+00:00",
      nothing_yet: true,
    };
    const byHand = { ...before, stamp: "20261110T080000.000000Z", nothing_yet: false };
    await renderStanding({
      [`GET ${BASE}/history`]: {
        body: {
          history: [
            ...HISTORY.history,
            { ...byHand, chars: 12 },
            { ...before, chars: 0 },
          ],
        },
      },
      [`GET ${BASE}/history/${before.stamp}`]: { body: { ...before, text: "" } },
      [`PUT ${BASE}`]: (body) => ({
        body: { ...CURRENT, text: (body as { text: string }).text },
      }),
    });
    fireEvent.click(screen.getByTestId("standing-instructions-history-toggle"));

    const row = await screen.findByTestId(`standing-instructions-version-${before.stamp}`);
    expect(row).toHaveTextContent(/^Nothing yet/);
    expect(row).not.toHaveTextContent(/edited/i);
    expect(
      screen.getByTestId(`standing-instructions-version-${byHand.stamp}`)
    ).toHaveTextContent(/^Changed outside Genus/);

    fireEvent.click(within(row).getByRole("button", { name: /compare/i }));
    await screen.findByTestId("standing-instructions-diff");
    fireEvent.click(screen.getByTestId("standing-instructions-restore"));
    await waitFor(() =>
      expect(screen.getByTestId("standing-instructions-text")).toHaveValue("")
    );
    expect(puts()[0].body).toMatchObject({ text: "", restored_from: before.stamp });
  });

  it("says so when the text in force was changed outside Genus, before any save", async () => {
    const outside = {
      stamp: "",
      actor: "",
      at: "2026-12-05T12:00:00+00:00",
      chars: CURRENT.text.length,
    };
    await renderStanding({
      [`GET ${BASE}`]: {
        body: { ...CURRENT, updated_at: outside.at, last_change: outside },
      },
      [`GET ${BASE}/history`]: { body: { history: [outside, ...HISTORY.history] } },
    });
    const panel = screen.getByTestId("standing-instructions");
    expect(panel).toHaveTextContent(/Changed outside Genus .*2026/);
    expect(panel).not.toHaveTextContent(/last saved/i);

    fireEvent.click(screen.getByTestId("standing-instructions-history-toggle"));
    const row = await screen.findByTestId("standing-instructions-version-now");
    expect(row).toHaveTextContent(/^Changed outside Genus · .*2026/);
    // It is what is in the box: there is nothing to compare or restore it from.
    expect(within(row).queryByRole("button")).not.toBeInTheDocument();
    expect(screen.getAllByTestId(/^standing-instructions-version-/)).toHaveLength(3);
  });

  it("names nobody and no time for a text that was removed outside Genus", async () => {
    const removed = { stamp: "", actor: "", at: "", chars: 0 };
    await renderStanding({
      [`GET ${BASE}`]: { body: { ...CURRENT, updated_at: null, last_change: removed } },
      [`GET ${BASE}/history`]: { body: { history: [removed, ...HISTORY.history] } },
    });
    expect(screen.getByTestId("standing-instructions")).toHaveTextContent("Changed outside Genus");

    fireEvent.click(screen.getByTestId("standing-instructions-history-toggle"));
    expect(await screen.findByTestId("standing-instructions-version-now")).toHaveTextContent(
      /^Changed outside Genus · 0 characters/
    );
  });

  it("says who saved last when the text is somebody's", async () => {
    await renderStanding({
      [`GET ${BASE}`]: { body: { ...CURRENT, last_change: HISTORY.history[0] } },
    });
    const panel = screen.getByTestId("standing-instructions");
    expect(panel).toHaveTextContent(/Last saved .*2026/);
    expect(panel).not.toHaveTextContent(/outside/i);
  });

  it("shows what restoring a version would change, then restores it as a save", async () => {
    await renderStanding({
      [`PUT ${BASE}`]: (body) => ({
        body: { ...CURRENT, text: (body as { text: string }).text },
      }),
    });
    fireEvent.click(screen.getByTestId("standing-instructions-history-toggle"));
    const row = await screen.findByTestId(`standing-instructions-version-${OLDER.stamp}`);
    fireEvent.click(within(row).getByRole("button", { name: /compare/i }));

    const diff = await screen.findByTestId("standing-instructions-diff");
    expect(within(diff).getByText("Never chase on a Friday.")).toHaveAttribute(
      "data-kind",
      "added"
    );
    expect(within(diff).getByText("Sign off as the team.")).toHaveAttribute(
      "data-kind",
      "removed"
    );

    fireEvent.click(screen.getByTestId("standing-instructions-restore"));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0].body).toEqual({
      text: OLDER.text,
      restored_from: OLDER.stamp,
      read_stamp: CURRENT.read_stamp,
    });
    await waitFor(() =>
      expect(screen.getByTestId("standing-instructions-text")).toHaveValue(OLDER.text)
    );
  });
});

describe("StandingInstructions — what was typed and not saved", () => {
  it("stays through a restore, which is shown as a change of the text in force", async () => {
    await renderStanding({
      [`PUT ${BASE}`]: (body) => ({
        body: { ...CURRENT, text: (body as { text: string }).text },
      }),
    });
    fireEvent.change(screen.getByTestId("standing-instructions-text"), {
      target: { value: "Mine." },
    });
    fireEvent.click(screen.getByTestId("standing-instructions-history-toggle"));
    const row = await screen.findByTestId(`standing-instructions-version-${OLDER.stamp}`);
    fireEvent.click(within(row).getByRole("button", { name: /compare/i }));
    const diff = await screen.findByTestId("standing-instructions-diff");
    expect(diff).not.toHaveTextContent("Mine.");
    expect(diff).toHaveTextContent("Sign off as the team.");

    fireEvent.click(screen.getByTestId("standing-instructions-restore"));
    expect(await screen.findByTestId("standing-instructions-saved")).toHaveTextContent(
      /^Restored\. .*still in the box/
    );
    const box = screen.getByTestId("standing-instructions-text");
    expect(box).toHaveValue("Mine.");

    // The way to the restored text, and back.
    fireEvent.click(screen.getByRole("button", { name: "Discard changes" }));
    expect(box).toHaveValue(OLDER.text);
    fireEvent.click(screen.getByRole("button", { name: "Put the changes back" }));
    expect(box).toHaveValue("Mine.");
  });
});

describe("StandingInstructions — agents the file does not reach", () => {
  it("says a pinned agent does not use them yet, instead of promising the next run", async () => {
    await renderStanding({
      [`GET ${BASE}`]: { body: { ...CURRENT, pinned: true } },
      [`PUT ${BASE}`]: (body) => ({
        body: { ...CURRENT, text: (body as { text: string }).text, pinned: true },
      }),
    });
    const note = screen.getByTestId("standing-instructions-note");
    expect(note).toHaveTextContent(/pinned release/i);
    expect(note).not.toHaveTextContent(/next run/i);

    fireEvent.change(screen.getByTestId("standing-instructions-text"), {
      target: { value: "Copy Bob on every reply." },
    });
    fireEvent.click(screen.getByTestId("standing-instructions-save"));

    const saved = await screen.findByTestId("standing-instructions-saved");
    expect(saved).not.toHaveTextContent(/next run/i);
  });

  it("says when the file cannot be read and offers no save", async () => {
    installFetch({
      [`GET ${BASE}`]: {
        body: {
          id: "invoice-chaser",
          text: "",
          updated_at: null,
          readable: false,
          reason: "the folder holding it is a link the engine does not follow",
          pinned: false,
        },
      },
    });
    render(<StandingInstructions agentId="invoice-chaser" />);

    expect(await screen.findByTestId("standing-instructions-unreadable")).toHaveTextContent(
      "a link the engine does not follow"
    );
    expect(screen.getByTestId("standing-instructions-text")).toBeDisabled();
    expect(screen.getByTestId("standing-instructions-save")).toBeDisabled();
  });
});

describe("AgentManifests — the edit panel", () => {
  const MANIFESTS = {
    agents: [
      {
        id: "invoice-chaser",
        name: "Invoice Chaser",
        description: "Chases unpaid invoices.",
        version: "2026-09-01",
        department: "crm",
        cron: "",
        timezone: "",
        enabled: true,
        delivery: "none",
        model: "",
      },
    ],
    broken: [],
    count: 1,
  };
  const DETAIL = {
    manifest: {
      id: "invoice-chaser",
      name: "Invoice Chaser",
      instruction_file: "brain/agents/invoice-chaser.md",
    },
    yaml: "id: invoice-chaser\n",
    instructions: "Chase every invoice past thirty days.",
    operator_instructions: CURRENT.text,
    validation: { ok: true, errors: [], warnings: [] },
  };

  it("labels the shipped instructions read-only and puts the standing ones beside them", async () => {
    installFetch({
      "GET /api/bridge/api/agent-manifests": { body: MANIFESTS },
      "GET /api/bridge/api/models": { body: { models: [] } },
      "GET /api/bridge/api/agent-manifests/invoice-chaser": { body: DETAIL },
    });
    render(<AgentManifests role="owner" roleLoading={false} />);
    fireEvent.click(await screen.findByTestId("agent-open-invoice-chaser"));

    expect(await screen.findByText(/instructions the agent ships with/i)).toBeInTheDocument();
    expect(screen.getByTestId("agent-field-instructions")).toHaveAttribute("readonly");
    await waitFor(() =>
      expect(screen.getByTestId("standing-instructions-text")).toHaveValue(CURRENT.text)
    );
  });

  it("offers no standing instructions while creating an agent", async () => {
    installFetch({
      "GET /api/bridge/api/agent-manifests": { body: MANIFESTS },
      "GET /api/bridge/api/models": { body: { models: [] } },
    });
    render(<AgentManifests role="owner" roleLoading={false} />);
    await screen.findByTestId("agent-row-invoice-chaser");
    fireEvent.click(screen.getByTestId("agent-new"));
    await screen.findByTestId("agent-panel");

    expect(screen.queryByTestId("standing-instructions")).not.toBeInTheDocument();
  });
});
