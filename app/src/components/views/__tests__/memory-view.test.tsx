/**
 * Observe › Memory — what this tenant believes, and the one way to stop
 * believing it.
 *
 * The claims worth pinning, in the order they bite:
 *
 * * **the pager is hidden in search mode.** `GET /api/memory/facts` answers
 *   `next_cursor: null` for every `q`, and a `cursor` sent WITH a `q` is a 422
 *   ("a relevance ranking has no keyset"). A pager that stayed on screen would
 *   either do nothing or refetch page one forever.
 * * **a short page in search mode is not the end of the results.** `q` and
 *   `entity` compose — the ranking picks `limit` candidates and the entity
 *   predicate then removes some — so the page can be shorter than `limit`
 *   without meaning anything. Nothing here counts.
 * * **forget shows its consequences before it happens.** The preview is
 *   read-only and says which entities the fact is filed under, how many
 *   episodes cite it and which blocks quote the text. Working context can
 *   refresh automatically while manual copies may remain.
 * * **`blocks_scanned: false` is not "no blocks".** Under twelve characters
 *   the scan is skipped, because `strpos(content, '')` is 1 in Postgres and a
 *   stub fact reported every block on the instance. It must say "too short to
 *   check", never warn.
 * * **nothing is optimistic.** The row changes from the forget's own response,
 *   or — on a 409 — because the server said it is already inactive.
 * * **an edit is replaced from the server's reply.** `PATCH …/facts/{id}`
 *   answers with the row as stored, `operator_confirmed` included, and that is
 *   what the page renders — never what the operator typed.
 */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MemoryView, factsUrl } from "../memory-view";

interface Fact {
  id: number;
  read_stamp?: string;
  fact_text: string;
  entities: string[];
  is_active: boolean;
  valid_from: string | null;
  valid_to: string | null;
  confidence: number | null;
  source: string | null;
  created_at: string;
  superseded_by: number | null;
  operator_confirmed?: { at: string; by: string } | null;
  embedding_stale?: boolean;
  can_forget_replaced?: boolean;
}

function fact(overrides: Partial<Fact> & { id: number }): Fact {
  return {
    read_stamp: "a".repeat(64),
    fact_text: "Alice prefers tea",
    entities: ["Alice"],
    is_active: true,
    valid_from: null,
    valid_to: null,
    confidence: 0.92,
    source: "chat",
    created_at: "2026-09-15T12:00:00+00:00",
    superseded_by: null,
    operator_confirmed: null,
    ...overrides,
  };
}

const PAGE_ONE = {
  facts: [
    fact({ id: 4711 }),
    fact({ id: 4710, fact_text: "Bob works at Example Corp", entities: ["Bob", "Example Corp"] }),
    fact({
      id: 4709,
      fact_text: "Alice moved teams",
      is_active: false,
      valid_to: "2026-09-01T00:00:00+00:00",
      superseded_by: 4711,
    }),
  ],
  next_cursor: "4709",
};

const PAGE_TWO = { facts: [fact({ id: 4708, fact_text: "Bob prefers coffee" })], next_cursor: null };

const PREVIEW_WITH_BLOCKS = {
  fact: PAGE_ONE.facts[0],
  would_deactivate: [4711],
  references: {
    entities: ["Alice"],
    episodes: 3,
    blocks: ["working_context"],
    blocks_scanned: true,
  },
  already_inactive: false,
};

const requests: string[] = [];
const fetchMock = vi.fn();

/** Answers by URL, so a spec says what each route returns and nothing else. */
function respond(routes: Array<[RegExp, () => { status?: number; body: unknown }]>) {
  fetchMock.mockImplementation(async (url: string) => {
    requests.push(url);
    for (const [pattern, make] of routes) {
      if (pattern.test(url)) {
        const { status = 200, body } = make();
        return {
          ok: status >= 200 && status < 300,
          status,
          json: async () => body,
        } as Response;
      }
    }
    throw new Error(`no stub for ${url}`);
  });
}

function listOnly(body: unknown = PAGE_ONE) {
  respond([[/\/api\/memory\/facts\?/, () => ({ body })]]);
}

beforeEach(() => {
  requests.length = 0;
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/** The last request whose URL matched — what the view actually asked for. */
function lastRequest(pattern: RegExp): string {
  const matched = requests.filter((url) => pattern.test(url));
  return matched[matched.length - 1] ?? "";
}

/**
 * The request rule, tested where it can actually be reached.
 *
 * The page hides the pager in search mode, which means the `cursor`-with-`q`
 * guard inside the URL builder cannot be driven through the UI at all — and a
 * guard that no test can reach is the shape of every inert control this repo
 * has shipped. So the builder is exported and exercised directly.
 */
describe("factsUrl", () => {
  const base = { query: "", entity: "", active: "true" as const, limit: 50 };

  it("carries the keyset cursor when there is no query", () => {
    expect(factsUrl({ ...base, cursor: "4709" })).toContain("cursor=4709");
  });

  it("drops the cursor the moment a query is set — that pair is a 422", () => {
    const url = factsUrl({ ...base, query: "tea", cursor: "4709" });
    expect(url).toContain("q=tea");
    expect(url).not.toContain("cursor");
  });

  it("composes q with entity, and always states the active filter", () => {
    const url = factsUrl({ ...base, query: "tea", entity: "Alice", active: "all" });
    expect(url).toContain("q=tea");
    expect(url).toContain("entity=Alice");
    expect(url).toContain("active=all");
  });
});

describe("Observe › Memory", () => {
  it("renders a fact with its entities, source, confidence and dates", async () => {
    listOnly();
    render(<MemoryView role="owner" />);

    const row = await screen.findByTestId("memory-fact-4711");
    expect(row.textContent).toContain("Alice prefers tea");
    expect(within(row).getByTestId("memory-chip-4711-Alice")).toBeTruthy();
    expect(row.textContent).toContain("chat");
    expect(row.textContent).toContain("92%");
  });

  it("marks an inactive fact and links what superseded it", async () => {
    listOnly();
    render(<MemoryView role="owner" />);

    const row = await screen.findByTestId("memory-fact-4709");
    expect(within(row).getByTestId("memory-inactive-4709")).toBeTruthy();
    const link = within(row).getByTestId("memory-superseded-4709");
    expect(link.textContent).toContain("4711");
    // A fact that is already bounded has nothing left to forget.
    expect(within(row).queryByTestId("memory-forget-4709")).toBeNull();
  });

  it("defaults to the active facts and sends the filters it is showing", async () => {
    listOnly();
    render(<MemoryView role="owner" />);

    await screen.findByTestId("memory-fact-4711");
    const url = lastRequest(/memory\/facts/);
    expect(url).toContain("active=true");
    expect(url).not.toContain("q=");
    expect(url).not.toContain("cursor=");

    fireEvent.click(screen.getByTestId("memory-active-all"));
    await waitFor(() => expect(lastRequest(/memory\/facts/)).toContain("active=all"));
  });

  it("pages with the keyset cursor and appends, never replaces", async () => {
    let page = 0;
    respond([[/\/api\/memory\/facts\?/, () => ({ body: page++ === 0 ? PAGE_ONE : PAGE_TWO })]]);
    render(<MemoryView role="owner" />);

    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-load-more"));

    await screen.findByTestId("memory-fact-4708");
    expect(lastRequest(/memory\/facts/)).toContain("cursor=4709");
    // The first page is still there.
    expect(screen.getByTestId("memory-fact-4711")).toBeTruthy();
    // `next_cursor: null` ends it.
    await waitFor(() => expect(screen.queryByTestId("memory-load-more")).toBeNull());
  });

  it("hides the pager in search mode and never sends a cursor with a query", async () => {
    respond([
      [
        /\/api\/memory\/facts\?/,
        () => ({ body: /[?&]q=/.test(requests[requests.length - 1]) ? PAGE_TWO : PAGE_ONE }),
      ],
    ]);
    render(<MemoryView role="owner" />);

    await screen.findByTestId("memory-load-more");

    fireEvent.change(screen.getByTestId("memory-query"), { target: { value: "coffee" } });

    await screen.findByTestId("memory-fact-4708");
    await waitFor(() => expect(screen.queryByTestId("memory-load-more")).toBeNull());
    expect(screen.getByTestId("memory-search-note")).toBeTruthy();
    for (const url of requests.filter((u) => /[?&]q=/.test(u))) {
      expect(url).not.toContain("cursor=");
    }
  });

  it("debounces the search box — one request, not one per keystroke", async () => {
    listOnly();
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");

    const box = screen.getByTestId("memory-query");
    for (const value of ["c", "co", "cof", "coff", "coffe", "coffee"]) {
      fireEvent.change(box, { target: { value } });
    }

    await waitFor(() => expect(lastRequest(/memory\/facts/)).toContain("q=coffee"));
    // Every `q` request costs an embedding call; six keystrokes must not be six.
    expect(requests.filter((u) => /[?&]q=/.test(u))).toHaveLength(1);
  });

  it("offers a wider search instead of a pager, and composes q with entity", async () => {
    listOnly(PAGE_ONE);
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");

    fireEvent.change(screen.getByTestId("memory-query"), { target: { value: "tea" } });
    fireEvent.change(screen.getByTestId("memory-entity"), { target: { value: "Alice" } });
    await waitFor(() => expect(lastRequest(/memory\/facts/)).toContain("q=tea"));
    expect(lastRequest(/memory\/facts/)).toContain("entity=Alice");
    /*
      PAGE_ONE carries `next_cursor: "4709"`. The route does not send one in
      search mode — but if it ever did, or if a stale cursor survived the
      switch into search mode, the pager would still have to be gone, because
      following it is a 422. So this asserts the pager is hidden against a
      fixture that HAS a cursor; asserting it against a null-cursor fixture
      would pass whether the search-mode guard existed or not.
    */
    expect(screen.queryByTestId("memory-load-more")).toBeNull();
    // `limit` is the only lever a ranked page has, so the note says so and the
    // button raises it. It never says "3 of N" — a q+entity page is short for a
    // reason that has nothing to do with how many results exist.
    expect(screen.getByTestId("memory-search-note").textContent).not.toMatch(/\bof\b\s*\d/);

    fireEvent.click(screen.getByTestId("memory-widen"));
    await waitFor(() => expect(lastRequest(/memory\/facts/)).toContain("limit=200"));
  });

  it("previews a forget before it happens, and warns about the blocks that quote it", async () => {
    respond([
      [/forget\/preview/, () => ({ body: PREVIEW_WITH_BLOCKS })],
      [/\/api\/memory\/facts\?/, () => ({ body: PAGE_ONE })],
    ]);
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");

    fireEvent.click(screen.getByTestId("memory-forget-4711"));

    const card = await screen.findByTestId("memory-confirm-4711");
    expect(card.textContent).toContain("Alice prefers tea");
    expect(card.textContent).toContain("Linked generated summaries");
    expect(card.textContent).toContain("Automatic copies from the same message");
    expect(card.textContent).toContain("Independent facts stay available");
    expect(card.textContent).toContain("Earlier inputs folded into a withdrawn summary");
    expect(within(card).queryByTestId("memory-archived-inputs-4711")).toBeNull();
    expect(card.textContent).toContain("3");
    const warning = within(card).getByTestId("memory-blocks-warning-4711");
    expect(warning.textContent).toContain("working_context");
    expect(warning.textContent).toContain("refreshes generated working context");
    expect(warning.textContent).toContain("Check manual notes");
    expect(warning.textContent).not.toContain("does not edit a block");
    // Read-only: showing the preview must not have written anything.
    expect(requests.filter((u) => /\/forget$/.test(u))).toHaveLength(0);
  });

  it("shows the count of other archived inputs without their IDs or text", async () => {
    respond([
      [/forget\/preview/, () => ({
        body: {
          ...PREVIEW_WITH_BLOCKS,
          would_deactivate: [4711, 4710],
          references: { ...PREVIEW_WITH_BLOCKS.references, archived_inputs: 2 },
        },
      })],
      [/\/api\/memory\/facts\?/, () => ({ body: PAGE_ONE })],
    ]);
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-forget-4711"));
    const card = await screen.findByTestId("memory-confirm-4711");
    const note = within(card).getByTestId("memory-archived-inputs-4711");
    expect(note.textContent).toContain("At least 2 other archived inputs");
    expect(note.textContent).toContain("remain archived");
    expect(note.textContent).not.toContain("4710");
  });

  /**
   * `blocks` is non-empty here ON PURPOSE, with `blocks_scanned: false`.
   *
   * A fixture with `blocks: []` cannot tell the two guards apart: the warning
   * stays away because the list is empty, whether or not the page consults
   * `blocks_scanned` at all. The state that separates them is a scan that did
   * not happen over a list that is not empty — and there the page must say
   * "too short to check" and warn about nothing, because under twelve
   * characters `strpos(content, '')` matched every block on the instance.
   */
  it("says a short fact was not scanned rather than warning about the blocks named", async () => {
    respond([
      [
        /forget\/preview/,
        () => ({
          body: {
            fact: fact({ id: 4711, fact_text: "tea" }),
            would_deactivate: [4711],
            references: {
              entities: ["Alice"],
              episodes: 0,
              blocks: ["working_context"],
              blocks_scanned: false,
            },
            already_inactive: false,
          },
        }),
      ],
      [/\/api\/memory\/facts\?/, () => ({ body: PAGE_ONE })],
    ]);
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-forget-4711"));

    const card = await screen.findByTestId("memory-confirm-4711");
    expect(within(card).queryByTestId("memory-blocks-warning-4711")).toBeNull();
    expect(within(card).getByTestId("memory-blocks-unscanned-4711").textContent).toMatch(
      /too short/i
    );
    // And the block the server listed without having scanned for it is not
    // quoted back at the operator as if it had been found.
    expect(card.textContent).not.toContain("working_context");
  });

  it("requires a reason of 3 to 500 characters and counts it", async () => {
    respond([
      [/forget\/preview/, () => ({ body: PREVIEW_WITH_BLOCKS })],
      [/\/api\/memory\/facts\?/, () => ({ body: PAGE_ONE })],
    ]);
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-forget-4711"));
    await screen.findByTestId("memory-confirm-4711");

    const confirm = screen.getByTestId("memory-confirm-go-4711");
    expect(confirm).toBeDisabled();

    const reason = screen.getByTestId("memory-reason-4711");
    fireEvent.change(reason, { target: { value: "no" } });
    expect(confirm).toBeDisabled();
    expect(screen.getByTestId("memory-reason-count-4711").textContent).toContain("2");

    fireEvent.change(reason, { target: { value: "x".repeat(501) } });
    expect(confirm).toBeDisabled();

    fireEvent.change(reason, { target: { value: "she asked for it to be dropped" } });
    expect(confirm).not.toBeDisabled();
  });

  /**
   * The response's `valid_to` is the thing asserted, not the `inactive` pill.
   *
   * An optimistic `{...row, isActive: false}` produces that pill just as well,
   * so a test that stops there passes whether the page waits for the server or
   * guesses. `valid_to` only exists in the reply — a year away from every other
   * date in the fixture so it cannot be confused with one — and a page that
   * guessed would render no bound at all.
   */
  it("forgets with the reason and updates the row from the response, not from hope", async () => {
    const forgotten = fact({
      id: 4711,
      is_active: false,
      valid_to: "2031-03-04T13:00:00+00:00",
    });
    const posted: Array<Record<string, unknown>> = [];
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      requests.push(url);
      if (/forget\/preview/.test(url)) {
        return { ok: true, status: 200, json: async () => PREVIEW_WITH_BLOCKS } as Response;
      }
      if (/\/forget$/.test(url)) {
        posted.push(JSON.parse(String(init?.body ?? "{}")));
        return {
          ok: true,
          status: 200,
          json: async () => ({ fact: forgotten, forgotten: true }),
        } as Response;
      }
      return { ok: true, status: 200, json: async () => PAGE_ONE } as Response;
    });

    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-forget-4711"));
    await screen.findByTestId("memory-confirm-4711");
    fireEvent.change(screen.getByTestId("memory-reason-4711"), {
      target: { value: "she asked for it to be dropped" },
    });
    fireEvent.click(screen.getByTestId("memory-confirm-go-4711"));

    await waitFor(() => expect(screen.getByTestId("memory-inactive-4711")).toBeTruthy());
    expect(posted).toEqual([{ reason: "she asked for it to be dropped", read_stamp: "a".repeat(64) }]);
    expect(screen.queryByTestId("memory-confirm-4711")).toBeNull();
    // The bound the SERVER set, which only the response carries.
    const row = screen.getByTestId("memory-fact-4711");
    expect(row.textContent).toContain("bounded");
    expect(row.textContent).toContain("2031");
    // The other rows are untouched — one forget bounds one row.
    expect(screen.queryByTestId("memory-inactive-4710")).toBeNull();
    expect(screen.getByTestId("memory-fact-4710").textContent).not.toContain("bounded");
  });

  it("renders a 409 in the server's own words and marks the row inactive", async () => {
    const sentence = "that fact is already inactive; there is nothing left to forget.";
    fetchMock.mockImplementation(async (url: string) => {
      requests.push(url);
      if (/forget\/preview/.test(url)) {
        return { ok: true, status: 200, json: async () => PREVIEW_WITH_BLOCKS } as Response;
      }
      if (/\/forget$/.test(url)) {
        return { ok: false, status: 409, json: async () => ({ detail: sentence }) } as Response;
      }
      return { ok: true, status: 200, json: async () => PAGE_ONE } as Response;
    });

    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-forget-4711"));
    await screen.findByTestId("memory-confirm-4711");
    fireEvent.change(screen.getByTestId("memory-reason-4711"), {
      target: { value: "she asked for it to be dropped" },
    });
    fireEvent.click(screen.getByTestId("memory-confirm-go-4711"));

    await waitFor(() => expect(screen.getByTestId("memory-error-4711").textContent).toBe(sentence));
    // The server just said the row is inactive; the list must agree with it.
    expect(screen.getByTestId("memory-inactive-4711")).toBeTruthy();
    /*
      And the offer to do it again has to go. The card left open under an
      `inactive` pill puts two contradictory things on the screen at once —
      "this fact is bounded" and "Forget this fact" — and the only thing a
      second click can produce is a second 409.
    */
    expect(screen.queryByTestId("memory-confirm-4711")).toBeNull();
    expect(screen.queryByTestId("memory-confirm-go-4711")).toBeNull();
    expect(screen.queryByTestId("memory-forget-4711")).toBeNull();
  });

  /**
   * The client's 3–500 rule is a courtesy that saves a round trip; it is not
   * the authority. The bridge strips before it counts, rejects a non-string,
   * and may tighten again — so when the two ever disagree the server wins, and
   * the operator has to be shown WHERE it disagreed rather than a banner at
   * the top of a list. The reason field is the only thing they can change.
   */
  it("lands a 422 on the reason field", async () => {
    fetchMock.mockImplementation(async (url: string) => {
      requests.push(url);
      if (/forget\/preview/.test(url)) {
        return { ok: true, status: 200, json: async () => PREVIEW_WITH_BLOCKS } as Response;
      }
      if (/\/forget$/.test(url)) {
        return {
          ok: false,
          status: 422,
          json: async () => ({
            detail: "a reason of at least 3 characters is required to forget a fact",
          }),
        } as Response;
      }
      return { ok: true, status: 200, json: async () => PAGE_ONE } as Response;
    });

    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-forget-4711"));
    await screen.findByTestId("memory-confirm-4711");
    const reason = screen.getByTestId("memory-reason-4711");
    fireEvent.change(reason, { target: { value: "n/a" } });
    fireEvent.click(screen.getByTestId("memory-confirm-go-4711"));

    await waitFor(() => expect(screen.getByTestId("memory-error-4711")).toBeTruthy());
    expect(document.activeElement).toBe(reason);
    expect(screen.getByTestId("memory-error-4711").textContent).toContain("at least 3");
    // A refused forget is not a forget: the row stays exactly as it was.
    expect(screen.queryByTestId("memory-inactive-4711")).toBeNull();
  });

  it("says nothing matched rather than showing an empty list", async () => {
    listOnly({ facts: [], next_cursor: null });
    render(<MemoryView role="owner" />);
    expect((await screen.findByTestId("memory-empty")).textContent).toBeTruthy();
  });

  /**
   * `use-bridge-poll`'s header states the rule for the whole Helm: a 403 is the
   * bridge saying the listing belongs to an operator, and nobody must be shown
   * red for it. This view hand-rolls its fetch and has to obey it anyway — and
   * it is reachable without any bridge change, because the Helm reads
   * "operator" off the session role while `require_operator` also demands the
   * platform tenant and a human session.
   */
  it("renders a 403 as a refusal in the house style, not as a failure", async () => {
    respond([
      [
        /\/api\/memory\/facts\?/,
        () => ({ status: 403, body: { detail: "operator role required" } }),
      ],
    ]);
    render(<MemoryView role="owner" />);

    expect(await screen.findByTestId("memory-forbidden")).toBeTruthy();
    expect(screen.queryByTestId("memory-error")).toBeNull();
    expect(screen.queryByTestId("memory-empty")).toBeNull();
  });

  it("reads a refusal in the bridge's words", async () => {
    respond([
      [
        /\/api\/memory\/facts\?/,
        () => ({ status: 422, body: { detail: "limit must be between 1 and 200" } }),
      ],
    ]);
    render(<MemoryView role="owner" />);
    expect((await screen.findByTestId("memory-error")).textContent).toContain(
      "limit must be between 1 and 200"
    );
  });

  it("tells a non-operator whose screen this is, and asks the bridge nothing", async () => {
    listOnly();
    render(<MemoryView role="member" />);

    expect(await screen.findByTestId("memory-not-yours")).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
    // An auditor may read the audit trail; the memory is not theirs either.
    expect(screen.queryByTestId("memory-query")).toBeNull();
  });

  it("does not decide a role it has not been told yet", async () => {
    listOnly();
    render(<MemoryView role={undefined} roleLoading />);
    expect(screen.queryByTestId("memory-not-yours")).toBeNull();
  });

  it("touches nothing while it is not the view on screen", () => {
    listOnly();
    render(<MemoryView role="owner" visible={false} />);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("Observe › Memory › edit", () => {
  const CONFIRMED = { at: "2031-05-06T07:08:00+00:00", by: "operator:alice" };

  /** The list, plus a PATCH whose reply the spec chooses; records what was sent. */
  function withEdit(reply: () => { status?: number; body: unknown }) {
    const sent: Array<{ url: string; method?: string; body: Record<string, unknown> }> = [];
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      requests.push(url);
      if (init?.method === "PATCH") {
        sent.push({ url, method: init.method, body: JSON.parse(String(init.body ?? "{}")) });
        const { status = 200, body } = reply();
        return { ok: status >= 200 && status < 300, status, json: async () => body } as Response;
      }
      return { ok: true, status: 200, json: async () => PAGE_ONE } as Response;
    });
    return sent;
  }

  async function openEditor(id = 4711) {
    render(<MemoryView role="owner" />);
    await screen.findByTestId(`memory-fact-${id}`);
    fireEvent.click(screen.getByTestId(`memory-edit-${id}`));
    return screen.findByTestId(`memory-editor-${id}`);
  }

  it("offers Edit beside Forget on an active fact, and not on an inactive one", async () => {
    listOnly();
    render(<MemoryView role="owner" />);
    const row = await screen.findByTestId("memory-fact-4711");
    expect(within(row).getByTestId("memory-edit-4711")).toBeTruthy();
    expect(within(row).getByTestId("memory-forget-4711")).toBeTruthy();
    expect(screen.queryByTestId("memory-edit-4709")).toBeNull();
  });

  it("opens an editor prefilled with the text and the entities", async () => {
    listOnly();
    const editor = await openEditor(4710);
    expect((within(editor).getByTestId("memory-edit-text-4710") as HTMLTextAreaElement).value).toBe(
      "Bob works at Example Corp"
    );
    expect(
      (within(editor).getByTestId("memory-edit-entities-4710") as HTMLInputElement).value
    ).toBe("Bob, Example Corp");
    // The comma-separated field is rendered back as the chips it will save.
    expect(within(editor).getByTestId("memory-edit-chip-4710-Bob")).toBeTruthy();
    expect(within(editor).getByTestId("memory-edit-chip-4710-Example Corp")).toBeTruthy();
    // Editing and forgetting are not offered at once.
    expect(screen.queryByTestId("memory-forget-4710")).toBeNull();
  });

  it("renders the entities field back as chips while it is typed", async () => {
    listOnly();
    const editor = await openEditor();
    fireEvent.change(within(editor).getByTestId("memory-edit-entities-4711"), {
      target: { value: "Alice,  Tea , ,Alice" },
    });
    expect(within(editor).getByTestId("memory-edit-chip-4711-Tea")).toBeTruthy();
    // Blank entries are dropped and a repeat is one chip.
    expect(within(editor).getAllByTestId("memory-edit-chip-4711-Alice")).toHaveLength(1);
  });

  it("requires a reason of 3 to 500 characters and a text that is not empty", async () => {
    listOnly();
    const editor = await openEditor();
    const save = within(editor).getByTestId("memory-edit-save-4711");
    expect(save).toBeDisabled();

    const reason = within(editor).getByTestId("memory-edit-reason-4711");
    fireEvent.change(reason, { target: { value: "no" } });
    expect(save).toBeDisabled();
    expect(within(editor).getByTestId("memory-edit-reason-count-4711").textContent).toContain("2");

    fireEvent.change(reason, { target: { value: "x".repeat(501) } });
    expect(save).toBeDisabled();

    fireEvent.change(reason, { target: { value: "the extraction dropped a word" } });
    expect(save).not.toBeDisabled();

    // A fact cannot be edited into nothing; forget is the way to stop believing one.
    fireEvent.change(within(editor).getByTestId("memory-edit-text-4711"), {
      target: { value: "   " },
    });
    expect(save).toBeDisabled();
  });

  it("saves with PATCH and replaces the row from the server's reply", async () => {
    const stored = fact({
      id: 4711,
      fact_text: "Alice prefers green tea",
      entities: ["Alice", "Tea"],
      operator_confirmed: CONFIRMED,
    });
    const sent = withEdit(() => ({ body: { fact: stored, snapshot_id: 9 } }));
    const editor = await openEditor();

    fireEvent.change(within(editor).getByTestId("memory-edit-text-4711"), {
      target: { value: "Alice prefers green tea" },
    });
    fireEvent.change(within(editor).getByTestId("memory-edit-entities-4711"), {
      target: { value: "Alice, Tea" },
    });
    fireEvent.change(within(editor).getByTestId("memory-edit-reason-4711"), {
      target: { value: "the extraction dropped a word" },
    });
    fireEvent.click(within(editor).getByTestId("memory-edit-save-4711"));

    const badge = await screen.findByTestId("memory-confirmed-4711");
    expect(badge.textContent).toMatch(/operator-confirmed/i);
    expect(sent).toEqual([
      {
        url: "/api/bridge/api/memory/facts/4711",
        method: "PATCH",
        body: {
          fact_text: "Alice prefers green tea",
          entities: ["Alice", "Tea"],
          reason: "the extraction dropped a word",
          read_stamp: "a".repeat(64),
        },
      },
    ]);
    expect(screen.queryByTestId("memory-editor-4711")).toBeNull();
    const row = screen.getByTestId("memory-fact-4711");
    expect(row.textContent).toContain("Alice prefers green tea");
    expect(within(row).getByTestId("memory-chip-4711-Tea")).toBeTruthy();
    // One edit changes one row.
    expect(screen.queryByTestId("memory-confirmed-4710")).toBeNull();
  });

  /**
   * The reply wins over the draft. A page that rendered what was typed would
   * show "typed text" here; the server stored something else (it trims, and
   * may refuse), and only the reply knows what.
   */
  it("renders what the server stored, not what was typed", async () => {
    withEdit(() => ({
      body: {
        fact: fact({ id: 4711, fact_text: "as the server stored it", operator_confirmed: CONFIRMED }),
      },
    }));
    const editor = await openEditor();
    fireEvent.change(within(editor).getByTestId("memory-edit-text-4711"), {
      target: { value: "typed text" },
    });
    fireEvent.change(within(editor).getByTestId("memory-edit-reason-4711"), {
      target: { value: "the extraction dropped a word" },
    });
    fireEvent.click(within(editor).getByTestId("memory-edit-save-4711"));

    await screen.findByTestId("memory-confirmed-4711");
    const row = screen.getByTestId("memory-fact-4711");
    expect(row.textContent).toContain("as the server stored it");
    expect(row.textContent).not.toContain("typed text");
  });

  it("shows a 409 in the server's words and leaves the row and the editor as they were", async () => {
    const sentence = "an active fact with this text already exists";
    withEdit(() => ({ status: 409, body: { detail: sentence } }));
    const editor = await openEditor();
    fireEvent.change(within(editor).getByTestId("memory-edit-text-4711"), {
      target: { value: "Bob prefers coffee" },
    });
    fireEvent.change(within(editor).getByTestId("memory-edit-reason-4711"), {
      target: { value: "make them agree" },
    });
    fireEvent.click(within(editor).getByTestId("memory-edit-save-4711"));

    await waitFor(() => expect(screen.getByTestId("memory-error-4711").textContent).toBe(sentence));
    // Still open, with the draft, so the operator can change the text.
    const still = screen.getByTestId("memory-editor-4711");
    expect((within(still).getByTestId("memory-edit-text-4711") as HTMLTextAreaElement).value).toBe(
      "Bob prefers coffee"
    );
    expect(screen.queryByTestId("memory-confirmed-4711")).toBeNull();
  });

  it("marks the row inactive and closes the editor when the bridge says it is stale", async () => {
    const sentence = "that fact is inactive; only a fact still believed can be edited.";
    withEdit(() => ({ status: 409, body: { detail: sentence } }));
    const editor = await openEditor();
    fireEvent.change(within(editor).getByTestId("memory-edit-reason-4711"), {
      target: { value: "the extraction dropped a word" },
    });
    fireEvent.click(within(editor).getByTestId("memory-edit-save-4711"));

    await waitFor(() => expect(screen.getByTestId("memory-error-4711").textContent).toBe(sentence));
    // Forget's rule: a 409 says the page's row is stale, so the row catches up
    // and nothing offers to act on a fact that is no longer believed.
    expect(screen.getByTestId("memory-inactive-4711")).toBeTruthy();
    expect(screen.queryByTestId("memory-editor-4711")).toBeNull();
    expect(screen.queryByTestId("memory-edit-4711")).toBeNull();
    expect(screen.queryByTestId("memory-forget-4711")).toBeNull();
  });

  it("puts the operator back in the text when the text is what was refused", async () => {
    const sentence =
      "text under 15 characters would be retired by the nightly prune; say more or forget the fact";
    withEdit(() => ({ status: 422, body: { detail: sentence } }));
    const editor = await openEditor();
    const text = within(editor).getByTestId("memory-edit-text-4711");
    fireEvent.change(text, { target: { value: "Alice is CTO" } });
    fireEvent.change(within(editor).getByTestId("memory-edit-reason-4711"), {
      target: { value: "promoted" },
    });
    fireEvent.click(within(editor).getByTestId("memory-edit-save-4711"));

    await waitFor(() => expect(screen.getByTestId("memory-error-4711").textContent).toBe(sentence));
    expect(document.activeElement).toBe(text);
    expect(screen.getByTestId("memory-editor-4711")).toBeTruthy();
  });

  it("lands a duplicate-text 409 in the text field", async () => {
    withEdit(() => ({
      status: 409,
      body: { detail: "an active fact with this text already exists" },
    }));
    const editor = await openEditor();
    const text = within(editor).getByTestId("memory-edit-text-4711");
    fireEvent.change(text, { target: { value: "Bob prefers coffee" } });
    fireEvent.change(within(editor).getByTestId("memory-edit-reason-4711"), {
      target: { value: "make them agree" },
    });
    fireEvent.click(within(editor).getByTestId("memory-edit-save-4711"));

    await waitFor(() => expect(screen.getByTestId("memory-error-4711")).toBeTruthy());
    expect(document.activeElement).toBe(text);
  });

  it("lands a 422 on the reason field", async () => {
    withEdit(() => ({
      status: 422,
      body: { detail: "a reason of at least 3 characters is required to edit a fact" },
    }));
    const editor = await openEditor();
    const reason = within(editor).getByTestId("memory-edit-reason-4711");
    fireEvent.change(reason, { target: { value: "n/a" } });
    fireEvent.click(within(editor).getByTestId("memory-edit-save-4711"));

    await waitFor(() =>
      expect(screen.getByTestId("memory-error-4711").textContent).toContain("to edit a fact")
    );
    expect(document.activeElement).toBe(reason);
  });

  it("cancels without asking the bridge anything", async () => {
    const sent = withEdit(() => ({ body: {} }));
    const editor = await openEditor();
    fireEvent.change(within(editor).getByTestId("memory-edit-text-4711"), {
      target: { value: "never saved" },
    });
    fireEvent.click(within(editor).getByTestId("memory-edit-cancel-4711"));

    expect(screen.queryByTestId("memory-editor-4711")).toBeNull();
    expect(sent).toHaveLength(0);
    expect(screen.getByTestId("memory-fact-4711").textContent).toContain("Alice prefers tea");
    expect(screen.getByTestId("memory-forget-4711")).toBeTruthy();
  });

  it("holds Save, with a note, while the entities break the bridge's limits", async () => {
    listOnly();
    const editor = await openEditor();
    fireEvent.change(within(editor).getByTestId("memory-edit-reason-4711"), {
      target: { value: "the extraction dropped a word" },
    });
    const save = within(editor).getByTestId("memory-edit-save-4711");
    const entities = within(editor).getByTestId("memory-edit-entities-4711");
    expect(save).not.toBeDisabled();

    // Fifty-one names: one past the bridge's ceiling.
    fireEvent.change(entities, {
      target: { value: Array.from({ length: 51 }, (_, n) => `e${n}`).join(", ") },
    });
    expect(save).toBeDisabled();
    expect(within(editor).getByTestId("memory-edit-entities-note-4711").textContent).toContain(
      "50"
    );

    // One name over 200 characters.
    fireEvent.change(entities, { target: { value: `Alice, ${"x".repeat(201)}` } });
    expect(save).toBeDisabled();
    expect(within(editor).getByTestId("memory-edit-entities-note-4711").textContent).toContain(
      "200"
    );

    fireEvent.change(entities, { target: { value: "Alice, Tea" } });
    expect(save).not.toBeDisabled();
    expect(within(editor).queryByTestId("memory-edit-entities-note-4711")).toBeNull();
  });

  it("counts the text the way the bridge does — trimmed, at most 2000", async () => {
    listOnly();
    const editor = await openEditor();
    fireEvent.change(within(editor).getByTestId("memory-edit-reason-4711"), {
      target: { value: "the extraction dropped a word" },
    });
    const save = within(editor).getByTestId("memory-edit-save-4711");
    const text = within(editor).getByTestId("memory-edit-text-4711");

    // Exactly 2000 once trimmed: the bridge accepts it, so the page must too.
    fireEvent.change(text, { target: { value: `  ${"x".repeat(2000)}  ` } });
    expect(save).not.toBeDisabled();

    fireEvent.change(text, { target: { value: "x".repeat(2001) } });
    expect(save).toBeDisabled();
    expect(within(editor).getByTestId("memory-edit-text-note-4711").textContent).toContain(
      "at most 2000"
    );
  });

  it("treats entities that differ only in case as one", async () => {
    listOnly();
    const editor = await openEditor();
    fireEvent.change(within(editor).getByTestId("memory-edit-entities-4711"), {
      target: { value: "Alice, alice, ALICE, Tea" },
    });
    expect(within(editor).getAllByTestId(/^memory-edit-chip-4711-/)).toHaveLength(2);
    expect(within(editor).getByTestId("memory-edit-chip-4711-Alice")).toBeTruthy();
  });

  it("badges a fact the listing says an operator confirmed", async () => {
    listOnly({
      facts: [fact({ id: 4711, operator_confirmed: CONFIRMED }), fact({ id: 4710 })],
      next_cursor: null,
    });
    render(<MemoryView role="owner" />);
    const badge = await screen.findByTestId("memory-confirmed-4711");
    expect(badge.textContent).toMatch(/operator-confirmed/i);
    expect(screen.queryByTestId("memory-confirmed-4710")).toBeNull();
  });

  it("says when search still ranks a fact by its previous wording", async () => {
    listOnly({
      facts: [
        fact({ id: 4711, operator_confirmed: CONFIRMED, embedding_stale: true }),
        fact({ id: 4710, operator_confirmed: CONFIRMED, embedding_stale: false }),
      ],
      next_cursor: null,
    });
    render(<MemoryView role="owner" />);
    const note = await screen.findByTestId("memory-index-pending-4711");
    expect(note.textContent).toBe(
      "search index pending: ranked by the previous wording until re-indexed"
    );
    expect(screen.queryByTestId("memory-index-pending-4710")).toBeNull();
  });

  it("shows the pending note from an edit's own reply", async () => {
    withEdit(() => ({
      body: {
        fact: fact({
          id: 4711,
          fact_text: "Alice prefers green tea",
          operator_confirmed: CONFIRMED,
          embedding_stale: true,
        }),
      },
    }));
    const editor = await openEditor();
    fireEvent.change(within(editor).getByTestId("memory-edit-text-4711"), {
      target: { value: "Alice prefers green tea" },
    });
    fireEvent.change(within(editor).getByTestId("memory-edit-reason-4711"), {
      target: { value: "the extraction dropped a word" },
    });
    fireEvent.click(within(editor).getByTestId("memory-edit-save-4711"));
    expect(await screen.findByTestId("memory-index-pending-4711")).toBeTruthy();
    expect(screen.getByTestId("memory-confirmed-4711")).toBeTruthy();
  });
});

describe("linked summary receipts", () => {
  it("shows active insight count in preview without claiming a committed withdrawal", async () => {
    respond([
      [
        /forget\/preview/,
        () => ({
          body: {
            ...PREVIEW_WITH_BLOCKS,
            references: { ...PREVIEW_WITH_BLOCKS.references, insights: 2 },
          },
        }),
      ],
      [/\/api\/memory\/facts\?/, () => ({ body: PAGE_ONE })],
    ]);
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-forget-4711"));
    const card = await screen.findByTestId("memory-confirm-4711");
    expect(card.textContent).toContain("2 active insights");
    expect(card.textContent).toContain("even if they did not cite it");
    expect(screen.queryByTestId("memory-withdrawn-4711")).toBeNull();
    expect(screen.queryByTestId("memory-inactive-4710")).toBeNull();
  });

  it("uses a successful edit receipt to retire only loaded summaries and keeps their drafts", async () => {
    respond([
      [
        /\/api\/memory\/facts\/4711$/,
        () => ({
          body: {
            fact: fact({ id: 4711, fact_text: "Alice prefers green tea" }),
            withdrawn_summary_ids: [4710],
          },
        }),
      ],
      [/\/api\/memory\/facts\?/, () => ({ body: PAGE_ONE })],
    ]);
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-edit-4710"));
    fireEvent.change(screen.getByTestId("memory-edit-text-4710"), {
      target: { value: "Unsaved unrelated draft" },
    });
    fireEvent.change(screen.getByTestId("memory-edit-reason-4710"), {
      target: { value: "Unsent independent correction" },
    });
    expect(screen.getByTestId("memory-edit-save-4710")).not.toBeDisabled();
    fireEvent.click(screen.getByTestId("memory-edit-4711"));
    fireEvent.change(screen.getByTestId("memory-edit-text-4711"), {
      target: { value: "Alice prefers green tea" },
    });
    fireEvent.change(screen.getByTestId("memory-edit-reason-4711"), {
      target: { value: "Corrected from staff review" },
    });
    fireEvent.click(screen.getByTestId("memory-edit-save-4711"));
    await screen.findByTestId("memory-withdrawn-4711");
    expect(screen.getByTestId("memory-withdrawn-4711").textContent).toContain(
      "1 linked summary marked inactive"
    );
    expect(screen.getByTestId("memory-inactive-4710")).toBeTruthy();
    expect((screen.getByTestId("memory-edit-text-4710") as HTMLTextAreaElement).value).toBe(
      "Unsaved unrelated draft"
    );
    expect(screen.getByTestId("memory-edit-save-4710")).toBeDisabled();
    expect(screen.queryByTestId("memory-editor-4711")).toBeNull();
  });

  it("uses only a successful forget receipt and distinguishes zero from older responses", async () => {
    let outcome: Record<string, unknown> = {
      fact: fact({ id: 4711, is_active: false }),
      withdrawn_summary_ids: [],
      forgotten: true,
    };
    respond([
      [/forget\/preview/, () => ({ body: PREVIEW_WITH_BLOCKS })],
      [/\/forget$/, () => ({ body: outcome })],
      [/\/api\/memory\/facts\?/, () => ({ body: PAGE_ONE })],
    ]);
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-forget-4711"));
    await screen.findByTestId("memory-confirm-4711");
    fireEvent.change(screen.getByTestId("memory-reason-4711"), {
      target: { value: "No longer current" },
    });
    fireEvent.click(screen.getByTestId("memory-confirm-go-4711"));
    await screen.findByTestId("memory-withdrawn-4711");
    expect(screen.getByTestId("memory-withdrawn-4711").textContent).toContain(
      "No linked summaries were marked inactive"
    );
    expect(screen.queryByTestId("memory-inactive-4710")).toBeNull();

    // A fresh list clears the committed receipt. An old response has no count.
    outcome = { fact: fact({ id: 4711, is_active: false }), forgotten: true };
    fireEvent.click(screen.getByTestId("memory-active-all"));
    await waitFor(() => expect(screen.queryByTestId("memory-withdrawn-4711")).toBeNull());
  });

  it("does not infer summary retirement from an older successful forget response", async () => {
    respond([
      [/forget\/preview/, () => ({ body: PREVIEW_WITH_BLOCKS })],
      [/\/forget$/, () => ({ body: { fact: fact({ id: 4711, is_active: false }), forgotten: true } })],
      [/\/api\/memory\/facts\?/, () => ({ body: PAGE_ONE })],
    ]);
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-forget-4711"));
    await screen.findByTestId("memory-confirm-4711");
    fireEvent.change(screen.getByTestId("memory-reason-4711"), {
      target: { value: "No longer current" },
    });
    fireEvent.click(screen.getByTestId("memory-confirm-go-4711"));
    await screen.findByTestId("memory-inactive-4711");
    expect(screen.queryByTestId("memory-withdrawn-4711")).toBeNull();
    expect(screen.queryByTestId("memory-inactive-4710")).toBeNull();
  });
});

describe("linked summary receipt with an open card", () => {
  it("closes a loaded summary's stale Forget preview after a successful edit", async () => {
    respond([
      [
        /\/api\/memory\/facts\/4711$/,
        () => ({
          body: { fact: fact({ id: 4711, fact_text: "Alice prefers green tea" }), withdrawn_summary_ids: [4710] },
        }),
      ],
      [/forget\/preview/, () => ({ body: PREVIEW_WITH_BLOCKS })],
      [/\/api\/memory\/facts\?/, () => ({ body: PAGE_ONE })],
    ]);
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-forget-4710"));
    await screen.findByTestId("memory-confirm-4710");
    fireEvent.click(screen.getByTestId("memory-edit-4711"));
    fireEvent.change(screen.getByTestId("memory-edit-text-4711"), {
      target: { value: "Alice prefers green tea" },
    });
    fireEvent.change(screen.getByTestId("memory-edit-reason-4711"), {
      target: { value: "Corrected from staff review" },
    });
    fireEvent.click(screen.getByTestId("memory-edit-save-4711"));
    await screen.findByTestId("memory-inactive-4710");
    expect(screen.queryByTestId("memory-confirm-4710")).toBeNull();
    expect(screen.queryByTestId("memory-confirm-go-4710")).toBeNull();
  });

  it("closes a same-turn copy's stale Forget preview after a successful edit", async () => {
    respond([
      [
        /\/api\/memory\/facts\/4711$/,
        () => ({
          body: { fact: fact({ id: 4711, fact_text: "Alice prefers green tea" }), withdrawn_summary_ids: [], withdrawn_copy_ids: [4710] },
        }),
      ],
      [/forget\/preview/, () => ({ body: PREVIEW_WITH_BLOCKS })],
      [/\/api\/memory\/facts\?/, () => ({ body: PAGE_ONE })],
    ]);
    render(<MemoryView role="owner" />);
    await screen.findByTestId("memory-fact-4711");
    fireEvent.click(screen.getByTestId("memory-forget-4710"));
    await screen.findByTestId("memory-confirm-4710");
    fireEvent.click(screen.getByTestId("memory-edit-4711"));
    fireEvent.change(screen.getByTestId("memory-edit-text-4711"), {
      target: { value: "Alice prefers green tea" },
    });
    fireEvent.change(screen.getByTestId("memory-edit-reason-4711"), {
      target: { value: "Corrected from staff review" },
    });
    fireEvent.click(screen.getByTestId("memory-edit-save-4711"));
    await screen.findByTestId("memory-inactive-4710");
    expect(screen.getByTestId("memory-withdrawn-4711").textContent).toContain("1 linked copy");
    expect(screen.queryByTestId("memory-confirm-4710")).toBeNull();
    expect(screen.queryByTestId("memory-confirm-go-4710")).toBeNull();
  });
});

describe("Memory revision decisions", () => {
  const OLD = "a".repeat(64);
  const NEW = "b".repeat(64);
  const reply = (status: number, body: unknown) =>
    ({ ok: status >= 200 && status < 300, status, json: async () => body }) as Response;

  it("keeps an edit draft after 412 until the newer saved fact is shown and reviewed", async () => {
    let current = fact({ id: 4711 });
    const sent: Record<string, unknown>[] = [];
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (init?.method === "PATCH") {
        sent.push(JSON.parse(String(init.body)) as Record<string, unknown>);
        return sent.length === 1
          ? reply(412, { detail: "This fact changed after you read it. Review the current fact before trying again." })
          : reply(200, { fact: fact({ id: 4711, fact_text: "Alice prefers green tea", read_stamp: "c".repeat(64) }) });
      }
      if (/\/api\/memory\/facts\?/.test(url))
        return reply(200, { facts: [current], next_cursor: null });
      throw new Error(`Unexpected ${url}`);
    });
    render(<MemoryView role="owner" />);
    fireEvent.click(await screen.findByTestId("memory-edit-4711"));
    fireEvent.change(screen.getByTestId("memory-edit-text-4711"), {
      target: { value: "Alice prefers green tea" },
    });
    fireEvent.change(screen.getByTestId("memory-edit-reason-4711"), {
      target: { value: "Reviewed current wording" },
    });
    current = fact({ id: 4711, fact_text: "Alice prefers herbal tea", entities: ["Alice", "Tea"], read_stamp: NEW });
    fireEvent.click(screen.getByTestId("memory-edit-save-4711"));
    await waitFor(() => expect(screen.getByTestId("memory-error-4711")).toBeTruthy());
    expect(sent[0]).toEqual({
      fact_text: "Alice prefers green tea", entities: ["Alice"],
      reason: "Reviewed current wording", read_stamp: OLD,
    });
    expect((screen.getByTestId("memory-edit-text-4711") as HTMLTextAreaElement).value).toBe("Alice prefers green tea");
    expect((screen.getByTestId("memory-edit-reason-4711") as HTMLInputElement).value).toBe("Reviewed current wording");
    expect(screen.getByTestId("memory-edit-save-4711")).toBeDisabled();
    expect(screen.queryByRole("button", { name: /review current fact/i })).toBeNull();
    fireEvent.click(screen.getByTestId("memory-refresh"));
    await waitFor(() => expect(screen.getByTestId("memory-fact-4711").textContent).toContain("herbal tea"));
    expect(screen.getByTestId("memory-editor-4711").textContent).toContain("Current saved fact");
    expect(screen.getByTestId("memory-editor-4711").textContent).toContain("herbal tea");
    fireEvent.click(screen.getByRole("button", { name: /review current fact/i }));
    fireEvent.click(screen.getByTestId("memory-edit-save-4711"));
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[1]).toEqual({
      fact_text: "Alice prefers green tea", entities: ["Alice", "Tea"],
      reason: "Reviewed current wording", read_stamp: NEW,
    });
  });

  it.each(["connection lost", "unreadable reply"])(
    "unlocks a draft after %s and retries only with the original revision",
    async (failure) => {
      const attempts: Record<string, unknown>[] = [];
      fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => {
        if (init?.method !== "PATCH") return reply(200, PAGE_ONE);
        attempts.push(JSON.parse(String(init.body)));
        if (attempts.length > 1) return reply(412, { detail: "Review the saved fact first" });
        if (failure === "connection lost") throw new TypeError("Disconnected");
        return { ok: true, status: 200, json: async () => JSON.parse("{") } as Response;
      });
      render(<MemoryView role="owner" />);
      fireEvent.click(await screen.findByTestId("memory-edit-4711"));
      fireEvent.change(screen.getByTestId("memory-edit-text-4711"), {
        target: { value: "Alice prefers green tea" },
      });
      fireEvent.change(screen.getByTestId("memory-edit-reason-4711"), {
        target: { value: "Confirmed current choice" },
      });
      const save = screen.getByTestId("memory-edit-save-4711");
      fireEvent.click(save);
      await screen.findByTestId("memory-error-4711");
      expect(save).toBeEnabled();
      expect(screen.getByTestId("memory-edit-cancel-4711")).toBeEnabled();
      for (const field of ["text", "entities", "reason"]) {
        expect(screen.getByTestId(`memory-edit-${field}-4711`)).not.toHaveAttribute("readonly");
      }
      expect(screen.getByTestId("memory-edit-text-4711")).toHaveValue("Alice prefers green tea");
      expect(screen.getByTestId("memory-edit-reason-4711")).toHaveValue("Confirmed current choice");
      expect(attempts).toHaveLength(1);

      fireEvent.click(save);
      await screen.findByText("Review the saved fact first");
      expect(attempts[0].read_stamp).toBe(OLD);
      expect(attempts[1]).toEqual(attempts[0]);
      expect(save).toBeDisabled();
      expect(screen.getByTestId("memory-edit-cancel-4711")).toBeEnabled();
      expect(screen.getByTestId("memory-edit-text-4711")).toHaveValue("Alice prefers green tea");
    }
  );

  it("uses the previewed stamp for Forget and retains the reason across a 412", async () => {
    let current = fact({ id: 4711 });
    const sent: Record<string, unknown>[] = [];
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (/forget\/preview/.test(url)) return reply(200, { ...PREVIEW_WITH_BLOCKS, fact: current });
      if (/\/forget$/.test(url)) {
        sent.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
        return sent.length === 1
          ? reply(412, { detail: "This fact changed after you read it. Review the current fact before trying again." })
          : reply(200, { fact: fact({ id: 4711, is_active: false, read_stamp: "c".repeat(64) }), forgotten: true });
      }
      if (/\/api\/memory\/facts\?/.test(url)) return reply(200, { facts: [current], next_cursor: null });
      throw new Error(`Unexpected ${url}`);
    });
    render(<MemoryView role="owner" />);
    fireEvent.click(await screen.findByTestId("memory-forget-4711"));
    await screen.findByTestId("memory-confirm-4711");
    fireEvent.change(screen.getByTestId("memory-reason-4711"), { target: { value: "No longer current" } });
    current = fact({ id: 4711, fact_text: "Alice prefers herbal tea", read_stamp: NEW });
    fireEvent.click(screen.getByTestId("memory-confirm-go-4711"));
    await waitFor(() => expect(screen.getByTestId("memory-error-4711")).toBeTruthy());
    expect(sent).toEqual([{ reason: "No longer current", read_stamp: OLD }]);
    expect(screen.queryByTestId("memory-inactive-4711")).toBeNull();
    expect(screen.queryByTestId("memory-confirm-4711")).toBeNull();
    fireEvent.click(screen.getByTestId("memory-refresh"));
    await waitFor(() => expect(screen.getByTestId("memory-fact-4711").textContent).toContain("herbal tea"));
    fireEvent.click(screen.getByTestId("memory-forget-4711"));
    await screen.findByTestId("memory-confirm-4711");
    expect((screen.getByTestId("memory-reason-4711") as HTMLInputElement).value).toBe("No longer current");
    fireEvent.click(screen.getByTestId("memory-confirm-go-4711"));
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[1]).toEqual({ reason: "No longer current", read_stamp: NEW });
  });

  it.each([undefined, "invalid"])("never writes an unverified fact revision (%s)", async (stamp) => {
    const sent: string[] = [];
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (init?.method === "PATCH" || /\/forget$/.test(url)) sent.push(url);
      if (/forget\/preview/.test(url))
        return reply(200, { ...PREVIEW_WITH_BLOCKS, fact: fact({ id: 4711, read_stamp: stamp }) });
      return reply(200, { facts: [fact({ id: 4711, read_stamp: stamp })], next_cursor: null });
    });
    render(<MemoryView role="owner" />);
    fireEvent.click(await screen.findByTestId("memory-edit-4711"));
    fireEvent.change(screen.getByTestId("memory-edit-reason-4711"), { target: { value: "Corrected wording" } });
    expect(screen.getByTestId("memory-edit-save-4711")).toBeDisabled();
    fireEvent.click(screen.getByTestId("memory-edit-cancel-4711"));
    fireEvent.click(screen.getByTestId("memory-forget-4711"));
    await screen.findByTestId("memory-confirm-4711");
    fireEvent.change(screen.getByTestId("memory-reason-4711"), { target: { value: "Withdraw old wording" } });
    expect(screen.getByTestId("memory-confirm-go-4711")).toBeDisabled();
    expect(sent).toEqual([]);
  });
});

describe("Memory draft across a filtered reload", () => {
  it("keeps and points to an unsent revision draft outside the current list", async () => {
    let reads = 0;
    fetchMock.mockImplementation(async (url: string) => {
      if (!/\/api\/memory\/facts\?/.test(url)) throw new Error(`Unexpected ${url}`);
      reads += 1;
      const body = reads === 2 ? { facts: [], next_cursor: null } : PAGE_ONE;
      return { ok: true, status: 200, json: async () => body } as Response;
    });
    render(<MemoryView role="owner" />);
    fireEvent.click(await screen.findByTestId("memory-edit-4711"));
    fireEvent.change(screen.getByTestId("memory-edit-text-4711"), {
      target: { value: "Alice prefers green tea" },
    });
    fireEvent.change(screen.getByTestId("memory-edit-reason-4711"), {
      target: { value: "Reviewed correction" },
    });
    fireEvent.change(screen.getByTestId("memory-query"), { target: { value: "different topic" } });
    await waitFor(() => expect(reads).toBe(2));
    expect(screen.queryByTestId("memory-editor-4711")).toBeNull();
    expect(screen.getByText(/unsaved draft is outside this list/i)).toBeTruthy();
    fireEvent.change(screen.getByTestId("memory-query"), { target: { value: "" } });
    await waitFor(() => expect(reads).toBe(3));
    expect((await screen.findByTestId("memory-edit-text-4711") as HTMLTextAreaElement).value).toBe(
      "Alice prefers green tea"
    );
  });
});

describe("Memory pending revision write", () => {
  it("freezes only the submitted editor until its reply and keeps its draft on refusal", async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    let attempts = 0;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (init?.method === "PATCH" && url.endsWith("/4711")) {
        attempts += 1;
        await pending;
        return { ok: false, status: 422, json: async () => ({ detail: "Revise the reason" }) } as Response;
      }
      return { ok: true, status: 200, json: async () => PAGE_ONE } as Response;
    });
    render(<MemoryView role="owner" />);
    fireEvent.click(await screen.findByTestId("memory-edit-4711"));
    fireEvent.change(screen.getByTestId("memory-edit-reason-4711"), {
      target: { value: "Review before saving" },
    });
    fireEvent.click(screen.getByTestId("memory-edit-save-4711"));
    expect(screen.getByTestId("memory-edit-save-4711")).toBeDisabled();
    expect(screen.getByTestId("memory-edit-cancel-4711")).toBeDisabled();
    for (const field of ["text", "entities", "reason"]) {
      expect((screen.getByTestId(`memory-edit-${field}-4711`) as HTMLInputElement).readOnly).toBe(true);
    }
    fireEvent.click(screen.getByTestId("memory-edit-save-4711"));
    expect(attempts).toBe(1);
    fireEvent.click(screen.getByTestId("memory-edit-4710"));
    expect(screen.getByTestId("memory-editor-4710")).toBeTruthy();
    release();
    await waitFor(() => expect(screen.getByTestId("memory-error-4711")).toBeTruthy());
    expect((screen.getByTestId("memory-edit-reason-4711") as HTMLInputElement).value).toBe("Review before saving");
    expect(screen.getByTestId("memory-edit-cancel-4711")).not.toBeDisabled();
    expect(screen.getByTestId("memory-editor-4710")).toBeTruthy();
  });
});


describe("Superseded original one-time Forget", () => {
  const oldStamp = "a".repeat(64);
  const nextStamp = "b".repeat(64);
  const archived = fact({ id: 4709, fact_text: "Copper workshop crates were stored in bay four",
    is_active: false, superseded_by: 4711, valid_to: "2026-01-02T12:00:00Z",
    read_stamp: oldStamp, can_forget_replaced: true });
  const summary = fact({ id: 4711, fact_text: "Copper workshop crate location summary" });
  const preview = { fact: archived, replaced: true, already_inactive: false,
    would_deactivate: [4709, 4711], references: { entities: [], episodes: 1, insights: 1,
      archived_inputs: 2, blocks: [], blocks_scanned: true } };

  it("offers Forget alone for an explicitly eligible stamped original", async () => {
    respond([[/\/api\/memory\/facts\?/, () => ({ body: { facts: /active=all/.test(requests[requests.length - 1] ?? "") ? [archived] : [], next_cursor: null } })]]);
    render(<MemoryView role="owner" />);
    fireEvent.click(screen.getByTestId("memory-active-all"));
    const row = await screen.findByTestId("memory-fact-4709");
    expect(within(row).getByTestId("memory-forget-4709")).toBeTruthy();
    expect(within(row).queryByTestId("memory-edit-4709")).toBeNull();
  });

  it.each([
    ["omitted", { can_forget_replaced: undefined }],
    ["false", { can_forget_replaced: false }],
    ["without successor", { superseded_by: null }],
    ["without verified stamp", { read_stamp: undefined }],
  ])("keeps an inactive original unchanged when the flag is %s", async (_name, change) => {
    respond([[/\/api\/memory\/facts\?/, () => ({ body: { facts: /active=all/.test(requests[requests.length - 1] ?? "") ? [{ ...archived, ...change }] : [], next_cursor: null } })]]);
    render(<MemoryView role="owner" />);
    fireEvent.click(screen.getByTestId("memory-active-all"));
    const row = await screen.findByTestId("memory-fact-4709");
    expect(within(row).queryByTestId("memory-forget-4709")).toBeNull();
    expect(within(row).queryByTestId("memory-edit-4709")).toBeNull();
  });

  it("previews archived siblings accurately, then removes the action on a verified receipt", async () => {
    const posts: Record<string, unknown>[] = [];
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (/forget\/preview/.test(url)) return { ok: true, status: 200, json: async () => preview } as Response;
      if (/\/forget$/.test(url)) {
        posts.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
        return { ok: true, status: 200, json: async () => ({ fact: { ...archived, read_stamp: nextStamp,
          can_forget_replaced: false }, forgotten: true, withdrawn_summary_ids: [4711] }) } as Response;
      }
      return { ok: true, status: 200, json: async () => ({ facts: /active=all/.test(url) ? [summary, archived] : [summary], next_cursor: null }) } as Response;
    });
    render(<MemoryView role="owner" />);
    fireEvent.click(screen.getByTestId("memory-active-all"));
    fireEvent.click((await screen.findByTestId("memory-forget-4709")));
    const card = await screen.findByTestId("memory-confirm-4709");
    expect(card.textContent).toContain("2 other archived inputs");
    expect(card.textContent).toContain("existing end date");
    expect(card.textContent).not.toContain("gives it an end date");
    expect(card.textContent).not.toContain("4708");
    fireEvent.change(within(card).getByTestId("memory-reason-4709"), { target: { value: "Superseded source was wrong" } });
    fireEvent.click(within(card).getByTestId("memory-confirm-go-4709"));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toEqual({ reason: "Superseded source was wrong", read_stamp: oldStamp });
    await waitFor(() => expect(screen.queryByTestId("memory-confirm-4709")).toBeNull());
    expect(screen.queryByTestId("memory-forget-4709")).toBeNull();
    expect(screen.queryByTestId("memory-edit-4709")).toBeNull();
    expect(screen.getByTestId("memory-inactive-4711")).toBeTruthy();
    expect(screen.getByTestId("memory-withdrawn-4709").textContent).toContain("1 linked summary");
  });

  it.each([
    [412, true, "changed after you read"],
    [409, false, "already inactive"],
  ])("preserves the one-time action only after a %s conflict", async (status, remains, detail) => {
    fetchMock.mockImplementation(async (url: string) => {
      if (/forget\/preview/.test(url)) return { ok: true, status: 200, json: async () => preview } as Response;
      if (/\/forget$/.test(url)) return { ok: false, status, json: async () => ({ detail }) } as Response;
      return { ok: true, status: 200, json: async () => ({ facts: /active=all/.test(url) ? [archived] : [], next_cursor: null }) } as Response;
    });
    render(<MemoryView role="owner" />);
    fireEvent.click(screen.getByTestId("memory-active-all"));
    fireEvent.click(await screen.findByTestId("memory-forget-4709"));
    const card = await screen.findByTestId("memory-confirm-4709");
    fireEvent.change(within(card).getByTestId("memory-reason-4709"), { target: { value: "This archived source was wrong" } });
    fireEvent.click(within(card).getByTestId("memory-confirm-go-4709"));
    await waitFor(() => expect(screen.getByTestId("memory-error-4709").textContent).toContain(
      status === 412 ? "Refresh and open a new Forget preview" : detail
    ));
    expect(screen.queryByTestId("memory-confirm-4709")).toBeNull();
    expect(Boolean(screen.queryByTestId("memory-forget-4709"))).toBe(remains);
  });
});
