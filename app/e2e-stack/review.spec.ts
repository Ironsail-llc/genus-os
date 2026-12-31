/**
 * A review list, against the real stack, twice: shaped like creators to rate,
 * and like orders to release. The assistant adds an item about somebody in the
 * CRM with a draft email; a person rates and approves it on the list; the draft
 * is decided once and sent once; the Inbox shows the list as one line and never
 * the draft beside it; and the decision and the email are in that person's
 * history, where whoever may not open the list learns neither its title, nor a
 * reason, nor what the email said.
 */
import { expect, test, type Page } from "@playwright/test";
import { addPerson, api, outboxCount, people, requireStack, roomLink, say, signedIn, unique } from "./stack";

requireStack();

const decision = (id: string, label: string, next_status: string, more: object = {}) => ({
  id,
  label,
  style: "secondary",
  next_status,
  requires_reason: false,
  requires_fields: [],
  approves_action: false,
  cancels_action: false,
  ...more,
});

interface Shape {
  kind: "creator" | "order";
  schema: object;
  /** Accept what the assistant suggested. */
  rate: (page: Page) => Promise<void>;
  /** The status it ends in, and what an unfinished item needs. */
  approved: string;
  needs: string;
  fields: Record<string, unknown>;
}

const accept = (page: Page, key: string) => page.getByTestId(`accept-suggestion-${key}`).click();

const SHAPES: Shape[] = [
  {
    kind: "creator",
    schema: {
      item_kind: "example.creator",
      columns: [{ key: "category", label: "Category", type: "badge", sortable: true, filterable: true }],
      statuses: [
        { id: "new", label: "Needs review", needs_decision: true },
        { id: "approved", label: "Approved", needs_decision: false },
        { id: "rejected", label: "Rejected", needs_decision: false },
      ],
      editable_fields: [
        { key: "fit_rating", label: "Fit rating", type: "number" },
        { key: "trust_rating", label: "Trust rating", type: "number" },
      ],
      actions: [
        decision("approve", "Approve", "approved", { style: "primary", approves_action: true, requires_fields: ["fit_rating", "trust_rating"] }),
        decision("reject", "Reject", "rejected", { style: "destructive", cancels_action: true, requires_reason: true }),
      ],
    },
    rate: async (page) => {
      await accept(page, "fit_rating");
      await accept(page, "trust_rating");
    },
    approved: "Approved",
    needs: "Fit rating, Trust rating",
    fields: { fit_rating: 4, trust_rating: 5 },
  },
  {
    kind: "order",
    schema: {
      item_kind: "example.order",
      columns: [{ key: "amount", label: "Amount", type: "number", sortable: true, filterable: true }],
      statuses: [
        { id: "waiting", label: "Waiting", needs_decision: true },
        { id: "released", label: "Released", needs_decision: false },
        { id: "declined", label: "Declined", needs_decision: false },
      ],
      editable_fields: [{ key: "urgency", label: "Urgency", type: "select", options: ["Low", "High"] }],
      actions: [
        decision("approve", "Release", "released", { style: "primary", approves_action: true, requires_fields: ["urgency"] }),
        decision("reject", "Decline", "declined", { style: "destructive", cancels_action: true, requires_reason: true }),
      ],
    },
    rate: (page) => accept(page, "urgency"),
    approved: "Released",
    needs: "Urgency",
    fields: { urgency: "High" },
  },
];

for (const shape of SHAPES) {
  test(`a list of ${shape.kind}s: the assistant adds one, a member rates and approves it, and it is sent once`, async ({ browser }) => {
    const p = people();
    const [dana, alice, carol] = [await api("dana"), await api("alice"), await api("carol")];
    const first = unique("Jane").replace(" ", "");
    const { id: person, email } = await addPerson(dana, first);
    const title = unique(`Private ${shape.kind} list`);
    const made = await dana.post("/api/rooms", { kind: "review", title, reviewSchema: shape.schema, shareWith: [p.alice.id] });
    expect(made.status).toBe(201);
    const room = made.body.id as string;
    const inbox = async () => {
      const open = (await alice.get("/api/decisions?limit=200")).body.decisions as Array<{ id: string; title: string }>;
      return { list: open.filter((d) => d.title.includes(title)).length, all: open.map((d) => d.id) };
    };
    const items = async () => (await alice.get(`/api/rooms/${room}/review/items`)).body.items as Array<{ id: string; operationActionId: string; status: string }>;
    try {
      const { page } = await signedIn(browser, "alice");
      await page.goto(roomLink(room));
      await expect(page.getByTestId("review-workspace")).toBeVisible({ timeout: 30000 });
      await say(page, `add ${shape.kind} ${first} ${email} ${person}`);
      await expect.poll(async () => (await items()).length, { timeout: 45000 }).toBe(1);
      const [item] = await items();

      // One line for the list; the draft is not a second entry.
      const before = await inbox();
      expect(before.list).toBe(1);
      expect(before.all).not.toContain(item.operationActionId);

      await page.getByTestId(`review-row-${item.id}`).click();
      await expect(page.getByTestId("review-linked-action")).toContainText(email);
      await expect(page.getByTestId("review-required")).toHaveText(`Required: ${shape.needs}.`);
      const sent = outboxCount();
      await shape.rate(page);
      await page.getByTestId("review-action-approve").click();
      await expect(page.getByTestId("review-decision-history")).toContainText(`→ ${shape.approved}`, { timeout: 30000 });

      // Decided once: the same decision again finds the item already changed.
      const read = (await alice.get(`/api/rooms/${room}/review/items/${item.id}`)).body as { item: { rev: number; fields: object }; decisions: unknown[] };
      expect(read.item.fields).toMatchObject(shape.fields);
      expect(read.decisions).toHaveLength(1);
      const again = await alice.post(`/api/rooms/${room}/review/items/${item.id}/decide`, { actionId: "approve", expectedRev: read.item.rev - 1 });
      expect(again.status).toBe(409);

      // Sent once, and both are in the history of the person, once each.
      await expect.poll(outboxCount, { timeout: 60000 }).toBe(sent + 1);
      const history = async () =>
        ((await carol.get(`/api/people/${person}/timeline`)).body.activities as Array<{ activity_type: string; title: string; snippet: string | null }>);
      await expect.poll(async () => (await history()).length, { timeout: 30000 }).toBe(2);
      const rows = await history();
      expect(rows.map((r) => r.title).sort()).toEqual(["Approved by Alice", `${shape.approved} by Alice`].sort());
      // Carol may open the person, not the list: no reader tells her what it says.
      for (const part of ["timeline", "summary", "messages", "contact-360"]) {
        const told = await carol.get(`/api/people/${person}/${part}`);
        expect(told.status, part).toBe(200);
        for (const secret of [title, `About ${shape.kind}`, "May we talk"]) expect(JSON.stringify(told.body), part).not.toContain(secret);
      }
      expect((await inbox()).list).toBe(0);
      expect((await inbox()).all).not.toContain(item.operationActionId);
      expect(outboxCount()).toBe(sent + 1);

      await page.goto(`/?v=records&type=person&id=${person}`);
      await page.getByRole("tab", { name: "History" }).click();
      const listed = (label: string) => page.getByRole("listitem").filter({ hasText: label });
      await expect(listed("Decision")).toContainText(`${shape.approved} by Alice`);
      await expect(listed("Email sent")).toContainText("Approved by Alice");
      await listed("Email sent").getByRole("link").click();
      await expect(page.getByTestId("review-item-pane")).toContainText(first, { timeout: 30000 });

      // Carol reads the history, and the link gives away nothing more.
      expect((await carol.get(`/api/rooms/${room}/review/items/${item.id}`)).status).toBe(404);
    } finally {
      await dana.post(`/api/rooms/${room}/archive`);
    }
  });
}
