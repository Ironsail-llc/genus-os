import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const session = vi.hoisted(() => ({
  role: "member" as string | undefined,
  status: "authenticated",
  tenantId: undefined as string | undefined,
}));
vi.mock("next-auth/react", () => ({
  useSession: () => ({ data: session.role ? { role: session.role, tenantId: session.tenantId } : null, status: session.status }),
}));
vi.mock("@/components/views/knowledge-view", () => ({
  KnowledgeView: ({ visible, role }: { visible: boolean; role?: string }) =>
    visible ? <div data-testid="knowledge">{`knowledge for ${role}`}</div> : null,
}));

import { RecordsView } from "../records-view";

/** The three things a person does here, each settled before the next. */
const userEvent = {
  click: async (el: Element) => {
    if (el instanceof HTMLElement) el.focus();
    // A tab opens on mouse down, everything else on click.
    if (el.getAttribute("role") === "tab") await act(async () => void fireEvent.mouseDown(el, { button: 0 }));
    await act(async () => void fireEvent.click(el));
  },
  type: async (el: Element, value: string) => act(async () => void fireEvent.change(el, { target: { value } })),
  selectOptions: async (el: Element, value: string) => act(async () => void fireEvent.change(el, { target: { value } })),
};

const ALICE = "11111111-2222-4333-8444-555555555555";
const BOB = "22222222-2222-4333-8444-555555555555";
const ACME = "66666666-7777-4888-8999-000000000000";
const STAMP = "2026-01-02T03:04:05.678901+00:00";

const person = (id: string, firstName: string, more: Record<string, unknown> = {}) => ({
  id,
  name: { firstName, lastName: "Example" },
  emails: { primaryEmail: `${firstName.toLowerCase()}@example.com` },
  phones: { primaryPhoneNumber: "" },
  jobTitle: "",
  city: "",
  company: null,
  linkedinUrl: "",
  doNotContact: false,
  updatedAt: STAMP,
  createdAt: STAMP,
  affiliations: [],
  lastActivityAt: null,
  possibleDuplicate: false,
  ...more,
});
const company = (more: Record<string, unknown> = {}) => ({
  id: ACME,
  name: "Acme Clinic",
  domainName: "acme.example.com",
  employees: 12,
  address: "Example Building",
  linkedinUrl: "",
  parentCompanyId: null,
  updatedAt: STAMP,
  createdAt: STAMP,
  peopleCount: 1,
  parentName: null,
  possibleDuplicate: false,
  ...more,
});

type Reply = { status?: number; body: unknown };
let replies: Record<string, Reply | ((url: URL, init?: RequestInit) => Reply)>;
let calls: { method: string; path: string; query: URLSearchParams; body: Record<string, unknown> | null; org: string | null }[];

beforeEach(() => {
  session.role = "member";
  session.status = "authenticated";
  session.tenantId = undefined;
  calls = [];
  replies = {
    "GET /people/page": {
      body: {
        people: [
          person(ALICE, "Alice", {
            doNotContact: true,
            possibleDuplicate: true,
            affiliations: [{ companyId: ACME, companyName: "Acme Clinic", role: "owner" }],
          }),
          person(BOB, "Bob"),
        ],
        total: 120,
        offset: 0,
        limit: 50,
        hasMore: true,
      },
    },
    "GET /companies/page": { body: { companies: [company()], total: 1, offset: 0, limit: 50, hasMore: false } },
    "GET /affiliations/roles": { body: { roles: [{ role: "owner", count: 3 }] } },
    [`GET /people/${ALICE}`]: { body: person(ALICE, "Alice", { doNotContact: true, city: "Springfield" }) },
    [`GET /people/${BOB}`]: { body: person(BOB, "Bob") },
    [`GET /people/${ALICE}/duplicates`]: { body: { duplicates: [{ id: BOB, name: "Bob Example", reasons: ["email"] }] } },
    [`GET /people/${ALICE}/affiliations`]: {
      body: {
        affiliations: [
          { id: "a1", personId: ALICE, companyId: ACME, companyName: "Acme Clinic", role: "owner", isActive: true, since: STAMP },
        ],
        total: 1,
      },
    },
    [`GET /people/${ALICE}/tasks`]: { body: { tasks: [{ id: BOB, title: "Call back", status: "TODO", due_at: null }] } },
    [`GET /people/${ALICE}/notes`]: { body: { notes: [{ id: "n1", title: "Met at a fair", body: "Asked for prices", updated_at: STAMP }] } },
    [`GET /people/${ALICE}/timeline`]: {
      body: { limited: true, activities: [{ id: 1, activity_type: "email", occurred_at: STAMP, title: "Welcome", snippet: "Hi there", direction: "outbound" }] },
    },
    [`GET /people/${ALICE}/messages`]: {
      body: { messages: [{ id: "m1", channel: "email", direction: "inbound", subject: "Question", body_text: "How much?", occurred_at: STAMP }] },
    },
    [`GET /companies/${ACME}/structure`]: {
      body: { company: company(), parent: null, parentChain: [], children: [], affiliations: [], identifiers: [] },
    },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, init?: RequestInit) => {
      const url = new URL(String(input), "http://localhost");
      const path = url.pathname.replace("/api/bridge/api", "");
      const method = init?.method ?? "GET";
      calls.push({ method, path, query: url.searchParams, body: init?.body ? JSON.parse(String(init.body)) : null, org: new Headers(init?.headers).get("x-genus-organization") });
      const found = replies[`${method} ${path}`] ?? { body: { duplicates: [], affiliations: [], tasks: [], notes: [], activities: [], messages: [] } };
      const { status = 200, body } = typeof found === "function" ? found(url, init) : found;
      return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    }),
  );
  window.history.replaceState(null, "", "/?v=records");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

const last = (path: string, method = "GET") => calls.filter((c) => c.path === path && c.method === method).at(-1);
const openAlice = async () => {
  await userEvent.click(await screen.findByRole("button", { name: "Alice Example" }));
  return screen.findByRole("complementary", { name: "Alice Example" });
};
/** jsdom has no layout, so the measured width is whatever the test says. */
function measure(width: number) {
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(width);
}

describe("RecordsView list", () => {
  it("asks the server for people and shows how many there are in all", async () => {
    render(<RecordsView visible />);
    expect(await screen.findByRole("button", { name: "Alice Example" })).toBeInTheDocument();
    expect(screen.getByText("1 to 2 of 120")).toBeInTheDocument();
    const row = screen.getByRole("button", { name: "Alice Example" }).closest("tr")!;
    expect(within(row).getByText("Do not contact")).toBeInTheDocument();
    expect(within(row).getByText("Possible duplicate")).toBeInTheDocument();
  });

  it("asks for nothing while it is hidden", () => {
    render(<RecordsView visible={false} />);
    expect(calls).toEqual([]);
  });

  it("filters, sorts and pages on the server, and a new filter starts at page one", async () => {
    render(<RecordsView visible />);
    await screen.findByRole("button", { name: "Alice Example" });
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    await waitFor(() => expect(last("/people/page")?.query.get("offset")).toBe("50"));
    await userEvent.selectOptions(await screen.findByLabelText("Role"), "owner");
    await waitFor(() => expect(last("/people/page")?.query.get("role")).toBe("owner"));
    expect(last("/people/page")?.query.get("offset")).toBe("0");
    await userEvent.selectOptions(screen.getByLabelText("Company"), "none");
    await userEvent.selectOptions(screen.getByLabelText("Activity"), "30");
    await userEvent.click(screen.getByRole("button", { name: /^Name/ }));
    await userEvent.type(screen.getByLabelText("Search people"), "al");
    await waitFor(() => expect(last("/people/page")?.query.get("search")).toBe("al"));
    const asked = Object.fromEntries(last("/people/page")!.query);
    expect(asked).toMatchObject({ unaffiliated: "true", activeWithinDays: "30", sort: "name", direction: "asc" });
  });

  it("says what to do when nothing matches, and when the list cannot load", async () => {
    replies["GET /people/page"] = { body: { people: [], total: 0, offset: 0, limit: 50, hasMore: false } };
    const { unmount } = render(<RecordsView visible />);
    expect(await screen.findByText("No people yet")).toBeInTheDocument();
    unmount();
    replies["GET /people/page"] = { status: 500, body: { error: "x" } };
    render(<RecordsView visible />);
    expect(await screen.findByText("People could not be loaded")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("says so when the account has no access", async () => {
    replies["GET /people/page"] = { status: 403, body: { error: "insufficient scope" } };
    render(<RecordsView visible />);
    expect(await screen.findByText("You do not have access to people")).toBeInTheDocument();
  });

  it("keeps the list as a saved view and opens it in Work", async () => {
    const made = "33333333-2222-4333-8444-555555555555";
    replies["POST /views"] = { status: 201, body: { id: made } };
    render(<RecordsView visible />);
    await userEvent.click(await screen.findByRole("button", { name: "Save as view" }));
    await waitFor(() => expect(window.location.search).toBe(`?v=work&tab=views&view=${made}`));
    const [block] = (last("/views", "POST")!.body!.spec as { blocks: { source: unknown }[] }).blocks;
    expect(block.source).toEqual({ name: "people", params: { sort: [{ field: "updated_at", dir: "desc" }] } });
  });

  it("keeps a searched list as a view that says what it holds", async () => {
    replies["POST /views"] = { status: 201, body: { id: "33333333-2222-4333-8444-555555555555" } };
    render(<RecordsView visible />);
    await userEvent.type(await screen.findByRole("searchbox"), "ali");
    await userEvent.click(screen.getByRole("button", { name: "Save as view" }));
    await waitFor(() => expect(last("/views", "POST")).toBeTruthy());
    const spec = last("/views", "POST")!.body!.spec as { title: string; blocks: { source: { params: object } }[] };
    expect(spec.title).toBe("People matching “ali”");
    expect(spec.blocks[0].source.params).toMatchObject({ search: "ali" });
  });

  it("offers no view to a reader", async () => {
    session.role = "viewer";
    render(<RecordsView visible />);
    await screen.findByRole("button", { name: "Alice Example" });
    expect(screen.queryByRole("button", { name: "Save as view" })).toBeNull();
  });

  it("draws the place's own tab bar, once, with the open tab marked", async () => {
    render(<RecordsView visible />);
    const bar = await screen.findByRole("navigation", { name: "Records" });
    expect(within(bar).getAllByRole("button").map((b) => b.textContent)).toEqual(["People", "Companies"]);
    expect(within(bar).getByTestId("tab-people")).toHaveAttribute("aria-current", "page");
    expect(screen.queryByTestId("page-header")).toBeNull();
  });
});

describe("RecordsView record", () => {
  it("opens the record a link names, and the link of a record that is opened", async () => {
    window.history.replaceState(null, "", `/?v=records&type=person&id=${ALICE}`);
    render(<RecordsView visible />);
    const panel = await screen.findByRole("complementary", { name: "Alice Example" });
    expect(await within(panel).findByText("Springfield")).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
    expect(window.location.search).toBe("?v=records&tab=people");
    await openAlice();
    expect(window.location.search).toBe(`?v=records&type=person&id=${ALICE}`);
    act(() => window.history.replaceState(null, "", `/?v=records&type=company&id=${ACME}`));
    act(() => void window.dispatchEvent(new PopStateEvent("popstate")));
    expect(await screen.findByRole("complementary", { name: "Acme Clinic" })).toBeInTheDocument();
    expect(screen.getByTestId("tab-companies")).toHaveAttribute("aria-current", "page");
  });

  it("shows facts, companies, tasks, notes, history and messages", async () => {
    render(<RecordsView visible />);
    const panel = await openAlice();
    expect(await within(panel).findByText("Call back")).toBeInTheDocument();
    expect(await within(panel).findByText("Met at a fair")).toBeInTheDocument();
    expect(await within(panel).findByRole("button", { name: "Acme Clinic" })).toBeInTheDocument();
    expect(within(panel).getByText("Do not contact")).toBeInTheDocument();
    expect(await within(panel).findByText("This may be the same person as")).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Bob Example" })).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("tab", { name: "History" }));
    expect(await within(panel).findByText("Welcome")).toBeInTheDocument();
    expect(within(panel).getByText(/Private chats and agent runs are shown to admins only/)).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("tab", { name: "Messages" }));
    expect(await within(panel).findByText("How much?")).toBeInTheDocument();
    expect(calls.some((c) => /\/(runs|memory)$/.test(c.path))).toBe(false);
  });

  it("shows a decision as a decision, not a note, and links to its item on the review list", async () => {
    replies[`GET /people/${ALICE}/timeline`] = {
      body: {
        activities: [
          {
            id: 2,
            activity_type: "note",
            occurred_at: STAMP,
            title: "Approved by Bob",
            source_table: "room_review_decisions",
            source_id: "d1",
            metadata: { room_id: ACME, item_id: BOB },
          },
          {
            id: 3,
            activity_type: "email",
            direction: "outbound",
            occurred_at: STAMP,
            title: "Approved by Alice",
            source_table: "operation_actions",
            source_id: "o1:p1",
            metadata: { room_id: ACME },
          },
        ],
      },
    };
    render(<RecordsView visible />);
    const panel = await openAlice();
    await userEvent.click(within(panel).getByRole("tab", { name: "History" }));
    const link = await within(panel).findByRole("link", { name: "Approved by Bob" });
    expect(link).toHaveAttribute("href", `?v=work&room=${ACME}&item=${BOB}`);
    const row = link.closest("li")!;
    expect(within(row).getByText("Decision")).toBeInTheDocument();
    expect(within(row).queryByText("Note")).toBeNull();
    const email = within(panel).getByRole("link", { name: "Approved by Alice" });
    expect(email).toHaveAttribute("href", `?v=work&room=${ACME}`);
    expect(within(email.closest("li")!).getByText("Email sent")).toBeInTheDocument();
  });

  it("does not open a web address that is not a web address", async () => {
    replies[`GET /people/${ALICE}`] = { body: person(ALICE, "Alice", { linkedinUrl: "javascript:alert(1)" }) };
    render(<RecordsView visible />);
    const panel = await openAlice();
    expect(await within(panel).findByText("javascript:alert(1)")).toBeInTheDocument();
    expect(within(panel).queryByRole("link", { name: /javascript/ })).toBeNull();
  });

  it("says so when the record is gone", async () => {
    replies[`GET /people/${ALICE}`] = { status: 404, body: { error: "person not found" } };
    window.history.replaceState(null, "", `/?v=records&type=person&id=${ALICE}`);
    render(<RecordsView visible />);
    expect(await screen.findByText("This record is not here")).toBeInTheDocument();
  });

  it("sits beside the list only when the list keeps 560px, and Back keeps the list as it was", async () => {
    measure(900);
    render(<RecordsView visible />);
    await userEvent.type(await screen.findByLabelText("Search people"), "ali");
    const list = await screen.findByTestId("records-list");
    const panel = await openAlice();
    expect(list).not.toBeVisible();
    expect(list).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Back" }));
    expect(list).toBeVisible();
    expect(screen.getByLabelText("Search people")).toHaveValue("ali");
    expect(screen.getByRole("button", { name: "Alice Example" })).toHaveFocus();
  });

  it("gives a record the whole screen on a phone", async () => {
    measure(390);
    render(<RecordsView visible />);
    const panel = await openAlice();
    const tabs = () => screen.queryByRole("navigation", { name: "Records" });
    expect(tabs()).toBeNull();
    await userEvent.click(within(panel).getByRole("button", { name: "Back" }));
    expect(tabs()).toBeInTheDocument();
  });

  it("keeps the list in view when there is room", async () => {
    measure(1200);
    render(<RecordsView visible />);
    const panel = await openAlice();
    expect(screen.getByTestId("records-list")).toBeVisible();
    expect(within(panel).queryByRole("button", { name: "Back" })).toBeNull();
  });
});

describe("RecordsView changes", () => {
  it("sends only what changed, with the copy it was made on", async () => {
    replies[`PATCH /people/${ALICE}`] = { body: { success: true } };
    render(<RecordsView visible />);
    const panel = await openAlice();
    await userEvent.click(await within(panel).findByRole("button", { name: "Edit" }));
    const form = await screen.findByRole("dialog");
    fireEvent.change(within(form).getByLabelText("City"), { target: { value: "Shelbyville" } });
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(last(`/people/${ALICE}`, "PATCH")?.body).toEqual({ city: "Shelbyville", expectedUpdatedAt: STAMP });
  });

  it("puts the server's reason beside its field and keeps what was typed", async () => {
    replies[`PATCH /people/${ALICE}`] = { status: 422, body: { error: "x", fields: { email: "Enter a full email address." } } };
    render(<RecordsView visible />);
    const panel = await openAlice();
    await userEvent.click(await within(panel).findByRole("button", { name: "Edit" }));
    const email = within(await screen.findByRole("dialog")).getByLabelText("Email");
    fireEvent.change(email, { target: { value: "nope" } });
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Enter a full email address.")).toBeInTheDocument();
    expect(email).toHaveValue("nope");
    expect(email).toHaveAttribute("aria-invalid", "true");
  });

  it("shows what someone else changed and saves over it only when told to", async () => {
    const newer = "2026-02-02T00:00:00+00:00";
    replies[`PATCH /people/${ALICE}`] = (_url, init) =>
      JSON.parse(String(init?.body)).expectedUpdatedAt === newer
        ? { body: { success: true } }
        : { status: 409, body: { error: "changed", current: person(ALICE, "Alice", { city: "Ogdenville", updatedAt: newer }) } };
    render(<RecordsView visible />);
    const panel = await openAlice();
    await userEvent.click(await within(panel).findByRole("button", { name: "Edit" }));
    const form = await screen.findByRole("dialog");
    fireEvent.change(within(form).getByLabelText("City"), { target: { value: "Shelbyville" } });
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    expect(await within(form).findByText(/Someone else changed this record/)).toBeInTheDocument();
    expect(within(form).getByText("City is now Ogdenville.")).toBeInTheDocument();
    expect(within(form).getByLabelText("City")).toHaveValue("Shelbyville");
    await userEvent.click(within(form).getByRole("button", { name: "Save my changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(last(`/people/${ALICE}`, "PATCH")?.body).toEqual({ city: "Shelbyville", expectedUpdatedAt: newer });
  });

  it("adds a person and opens them", async () => {
    replies["POST /people"] = { body: { id: BOB } };
    render(<RecordsView visible />);
    await userEvent.click(await screen.findByRole("button", { name: "Add person" }));
    const form = await screen.findByRole("dialog");
    await userEvent.click(within(form).getByRole("button", { name: "Add person" }));
    expect(await within(form).findByText("Enter a first name.")).toBeInTheDocument();
    expect(last("/people", "POST")).toBeUndefined();
    await userEvent.type(within(form).getByLabelText("First name"), "Bob");
    await userEvent.click(within(form).getByRole("button", { name: "Add person" }));
    expect(await screen.findByRole("complementary", { name: "Bob Example" })).toBeInTheDocument();
    expect(last("/people", "POST")?.body).toMatchObject({ firstName: "Bob" });
  });

  it("adds a company", async () => {
    replies["POST /companies"] = { status: 201, body: { id: ACME, name: "Acme Clinic" } };
    window.history.replaceState(null, "", "/?v=records&tab=companies");
    render(<RecordsView visible />);
    await userEvent.click(await screen.findByRole("button", { name: "Add company" }));
    const form = await screen.findByRole("dialog");
    await userEvent.type(within(form).getByLabelText("Name"), "Acme Clinic");
    await userEvent.click(within(form).getByRole("button", { name: "Add company" }));
    expect(await screen.findByRole("complementary", { name: "Acme Clinic" })).toBeInTheDocument();
  });

  it("adds a task and a note to the person", async () => {
    replies["POST /tasks"] = { body: { id: "t" } };
    replies["POST /notes"] = { body: { id: "n" } };
    render(<RecordsView visible />);
    const panel = await openAlice();
    await userEvent.click(await within(panel).findByRole("button", { name: "Add task" }));
    await userEvent.type(await screen.findByLabelText("Title"), "Send prices");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Add task" }));
    await waitFor(() => expect(last("/tasks", "POST")?.body).toMatchObject({ title: "Send prices", personId: ALICE }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await userEvent.click(within(panel).getByRole("button", { name: "Add note" }));
    await userEvent.type(await screen.findByLabelText("Title"), "Likes email");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Add note" }));
    await waitFor(() => expect(last("/notes", "POST")?.body).toMatchObject({ title: "Likes email", personId: ALICE }));
  });

  it("links the person to a company with a role", async () => {
    replies[`POST /people/${ALICE}/affiliations`] = { body: { id: "a2" } };
    render(<RecordsView visible />);
    const panel = await openAlice();
    await userEvent.click(await within(panel).findByRole("button", { name: "Link to a company" }));
    const form = await screen.findByRole("dialog");
    await userEvent.type(within(form).getByLabelText("Find a company"), "acme");
    await userEvent.click(await within(form).findByRole("button", { name: /Acme Clinic/ }));
    await userEvent.type(within(form).getByLabelText("Role at the company"), "Owner");
    await userEvent.click(within(form).getByRole("button", { name: "Link" }));
    await waitFor(() =>
      expect(last(`/people/${ALICE}/affiliations`, "POST")?.body).toEqual({ companyId: ACME, role: "Owner" }),
    );
  });
});

describe("RecordsView by role", () => {
  it.each(["viewer", "auditor", undefined])("%s reads and is offered no change", async (role) => {
    session.role = role;
    render(<RecordsView visible />);
    const panel = await openAlice();
    await within(panel).findByText("Call back");
    for (const name of ["Add person", "Edit", "Add task", "Add note", "Link to a company", "End link"]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
  });

  it.each(["viewer", "member"])("%s has no Knowledge tab", async (role) => {
    session.role = role;
    render(<RecordsView visible />);
    await screen.findByRole("button", { name: "Alice Example" });
    expect(screen.queryByTestId("tab-knowledge")).toBeNull();
  });

  it("an admin opens Knowledge, which keeps its own gate", async () => {
    session.role = "admin";
    render(<RecordsView visible />);
    await userEvent.click(screen.getByTestId("tab-knowledge"));
    expect(await screen.findByText("knowledge for admin")).toBeInTheDocument();
    expect(window.location.search).toBe("?v=records&tab=knowledge");
  });
});

describe("RecordsView at a parent organization", () => {
  const org = (id: string, name: string) => ({ id, name, kind: "local" });
  const PARENT = org("acme-parent", "Acme Group");
  const NORTH = org("acme-north", "Acme North");
  const SOUTH = org("acme-south", "Acme South");
  const page = (more: Record<string, unknown> = {}) => ({
    people: [
      person(ALICE, "Alice", { organization: NORTH, company: { id: ACME, name: "Acme Clinic" } }),
      person(BOB, "Bob", { organization: PARENT }),
    ],
    total: 2,
    offset: 0,
    limit: 50,
    hasMore: false,
    organizations: [PARENT, NORTH, SOUTH],
    unreadable: [],
    ...more,
  });
  const about = (path: string) => calls.filter((c) => c.path.startsWith(path));

  beforeEach(() => {
    session.role = "owner";
    session.tenantId = PARENT.id;
    replies["GET /people/page"] = { body: page() };
    replies["GET /companies/page"] = {
      body: { companies: [company({ organization: NORTH })], total: 1, offset: 0, limit: 50, hasMore: false, organizations: [PARENT, NORTH, SOUTH], unreadable: [] },
    };
    replies[`GET /people/${ALICE}`] = { body: person(ALICE, "Alice", { organization: NORTH }) };
  });

  it("names each row's organization apart from the company the person works for", async () => {
    render(<RecordsView visible />);
    const row = (await screen.findByRole("button", { name: "Alice Example" })).closest("tr")!;
    expect(last("/people/page")?.query.get("includeBelow")).toBe("true");
    const heads = screen.getAllByRole("columnheader").map((h) => h.textContent);
    expect(heads.slice(0, 3)).toEqual(["Name", "Organization", "Company"]);
    expect(within(row).getAllByTitle("Organization: Acme North").length).toBeGreaterThan(0);
    expect(within(row).getAllByText("Acme Clinic").length).toBeGreaterThan(0);
  });

  it("narrows to one organization, and lets go of a company of another", async () => {
    render(<RecordsView visible />);
    await userEvent.selectOptions(await screen.findByLabelText("Company"), "pick");
    await userEvent.click(await within(await screen.findByRole("dialog")).findByRole("button", { name: /Acme Clinic/ }));
    await waitFor(() => expect(last("/people/page")?.query.get("companyId")).toBe(ACME));
    await userEvent.selectOptions(screen.getByLabelText("Organization"), SOUTH.id);
    await waitFor(() => expect(last("/people/page")?.query.get("organization")).toBe(SOUTH.id));
    expect(last("/people/page")?.query.has("companyId")).toBe(false);
    expect(last("/affiliations/roles")?.query.get("organization")).toBe(SOUTH.id);
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.getByLabelText("Organization")).toHaveValue("");
  });

  it("opens, reads and changes a record in its own organization, and says so", async () => {
    replies[`PATCH /people/${ALICE}`] = { body: { success: true } };
    replies["POST /notes"] = { body: { id: "n" } };
    render(<RecordsView visible />);
    const panel = await openAlice();
    expect(window.location.search).toBe(`?v=records&type=person&id=${ALICE}&org=${NORTH.id}`);
    expect(within(panel).getByTitle("Organization: Acme North")).toBeInTheDocument();
    expect(await within(panel).findByText("Changes you make here are saved in that organization.")).toBeInTheDocument();
    // A task opens in the organization acted in, which does not hold this one.
    expect(await within(panel).findByText("Call back")).toBeInTheDocument();
    expect(within(panel).queryByRole("link", { name: "Call back" })).toBeNull();

    await userEvent.click(within(panel).getByRole("button", { name: "Add note" }));
    await userEvent.type(await screen.findByLabelText("Title"), "Likes email");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Add note" }));
    await waitFor(() => expect(last("/notes", "POST")?.org).toBe(NORTH.id));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    await userEvent.click(within(panel).getByRole("button", { name: "Edit" }));
    await userEvent.type(await screen.findByLabelText("City"), "Shelbyville");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(last(`/people/${ALICE}`, "PATCH")).toBeTruthy());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // Companies to link are looked for where the person is.
    await userEvent.click(within(panel).getByRole("button", { name: "Link to a company" }));
    await waitFor(() => expect(last("/companies/page")?.org).toBe(NORTH.id));
    expect(last("/companies/page")?.query.has("includeBelow")).toBe(false);

    expect(about(`/people/${ALICE}`).length).toBeGreaterThan(5);
    expect(about(`/people/${ALICE}`).every((c) => c.org === NORTH.id)).toBe(true);
  });

  it("opens its own records as before", async () => {
    render(<RecordsView visible />);
    await userEvent.click(await screen.findByRole("button", { name: "Bob Example" }));
    expect(window.location.search).toBe(`?v=records&type=person&id=${BOB}`);
    await waitFor(() => expect(about(`/people/${BOB}`).length).toBeGreaterThan(0));
    expect(about(`/people/${BOB}`).every((c) => c.org === null)).toBe(true);
  });

  it("opens a link that names the organization acted in as an ordinary one", async () => {
    session.tenantId = NORTH.id;
    window.history.replaceState(null, "", `/?v=records&type=person&id=${ALICE}&org=${NORTH.id}`);
    render(<RecordsView visible />);
    await screen.findByRole("complementary", { name: "Alice Example" });
    expect(about(`/people/${ALICE}`).every((c) => c.org === null)).toBe(true);
  });

  it("says why a record cannot be opened when switching is off", async () => {
    replies[`GET /people/${ALICE}`] = { status: 403, body: { error: "organization not accessible" } };
    render(<RecordsView visible />);
    await userEvent.click(await screen.findByRole("button", { name: "Alice Example" }));
    expect(await screen.findByText("Records of Acme North cannot be opened from here")).toBeInTheDocument();
  });

  it("shows the rest when one organization cannot be read, and names it", async () => {
    replies["GET /people/page"] = { body: page({ unreadable: [SOUTH] }) };
    render(<RecordsView visible />);
    expect(await screen.findByRole("button", { name: "Alice Example" })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Acme South could not be read, so its people are missing from this list and its total.",
    );
  });

  it("says where pages end when the list is longer than they reach", async () => {
    replies["GET /people/page"] = { body: page({ total: 20000, offset: 9950, depthLimit: 10000 }) };
    render(<RecordsView visible />);
    expect(await screen.findByText(/Pages reach the first 10,000/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
  });

  it("adds to its own organization unless another is chosen", async () => {
    replies["POST /people"] = { body: { id: ALICE } };
    render(<RecordsView visible />);
    await screen.findByRole("button", { name: "Alice Example" });
    const add = async (organization?: string) => {
      await userEvent.click(screen.getByRole("button", { name: "Add person" }));
      const form = await screen.findByRole("dialog");
      if (organization) await userEvent.selectOptions(within(form).getByLabelText(/Organization/), organization);
      await userEvent.type(within(form).getByLabelText("First name"), "Alice");
      await userEvent.click(within(form).getByRole("button", { name: "Add person" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    };
    await add();
    expect(last("/people", "POST")?.org).toBeNull();
    await add(NORTH.id);
    expect(last("/people", "POST")?.org).toBe(NORTH.id);
    expect(window.location.search).toContain(`org=${NORTH.id}`);
  });

  it("saves a view of its own records only, and says so for a list of several", async () => {
    replies["POST /views"] = { status: 201, body: { id: BOB } };
    render(<RecordsView visible />);
    await screen.findByRole("button", { name: "Alice Example" });
    await userEvent.click(screen.getByRole("button", { name: "Save as view" }));
    expect(screen.getByRole("alert")).toHaveTextContent("A view shows one organization's records.");
    expect(last("/views", "POST")).toBeUndefined();
    await userEvent.selectOptions(screen.getByLabelText("Organization"), PARENT.id);
    await userEvent.click(screen.getByRole("button", { name: "Save as view" }));
    await waitFor(() => expect(last("/views", "POST")).toBeTruthy());
  });

  it("shows none of this to an organization with nothing below it", async () => {
    replies["GET /people/page"] = {
      body: page({ people: [person(BOB, "Bob", { organization: PARENT })], organizations: [PARENT] }),
    };
    render(<RecordsView visible />);
    await userEvent.click(await screen.findByRole("button", { name: "Bob Example" }));
    await screen.findByRole("complementary", { name: "Bob Example" });
    expect(screen.queryByLabelText("Organization")).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "Organization" })).toBeNull();
    expect(screen.queryByTitle(/^Organization:/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Add person" }));
    expect(screen.queryByLabelText(/Organization/)).toBeNull();
  });
});
