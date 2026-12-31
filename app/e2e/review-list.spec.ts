/**
 * Generic Review List workspace + 1-line Inbox rollup in a real Chromium browser:
 * - Opens a `kind: "review"` workspace and renders the 3-pane layout (List | Item | Chat).
 * - Displays AI-suggested ratings separately with 1-click Accept into human-confirmed fields.
 * - Submits a human decision via fixed button with `expectedRev` and `fieldUpdates`.
 * - Displays a single `review_summary` rollup row in Inbox that navigates directly into the room.
 */
import { test, expect, type Page, type Route } from "@playwright/test";

const ROOM = "22222222-2222-4222-8222-222222222222";
const ITEM_1 = "33333333-3333-4333-8333-333333333331";
const ITEM_2 = "33333333-3333-4333-8333-333333333332";

const REVIEW_SCHEMA = {
  item_kind: "example.candidate",
  columns: [
    { key: "category", label: "Category", type: "badge", sortable: true, filterable: true, default_visible: true },
  ],
  statuses: [
    { id: "new", label: "Needs review", needs_decision: true },
    { id: "approved", label: "Approved", needs_decision: false },
    { id: "hold", label: "Hold", needs_decision: true },
    { id: "rejected", label: "Rejected", needs_decision: false },
  ],
  editable_fields: [
    { key: "fit_rating", label: "Fit rating", type: "number" },
    { key: "trust_rating", label: "Trust rating", type: "number" },
  ],
  actions: [
    {
      id: "approve",
      label: "Approve",
      style: "primary",
      next_status: "approved",
      requires_reason: false,
      requires_fields: ["fit_rating", "trust_rating"],
      approves_action: true,
      cancels_action: false,
    },
    {
      id: "hold",
      label: "Hold",
      style: "secondary",
      next_status: "hold",
      requires_reason: false,
      requires_fields: [],
      approves_action: false,
      cancels_action: false,
    },
    {
      id: "reject",
      label: "Reject",
      style: "destructive",
      next_status: "rejected",
      requires_reason: true,
      requires_fields: [],
      approves_action: false,
      cancels_action: true,
    },
  ],
};

const SUMMARY = {
  id: ROOM,
  kind: "review",
  title: "Candidates to review",
  agentId: "main",
  paused: false,
  archived: false,
  unread: 0,
  lastActivityAt: "2026-12-30T10:00:00Z",
};

const ROOM_DETAIL = {
  ...SUMMARY,
  instructions: "Review items and approve outreach.",
  settings: { review_schema: REVIEW_SCHEMA, default_action_expiry_seconds: 604800 },
  rev: 1,
  access: "shared",
  runsAs: { userId: "u-alice", displayName: "Alice" },
  members: [
    { userId: "u-alice", displayName: "Alice", assigned: true },
    { userId: "u-bob", displayName: "Bob", assigned: false },
  ],
};

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

async function setupReviewMocks(page: Page) {
  let item1 = {
    id: ITEM_1,
    roomId: ROOM,
    externalKey: "cand-1",
    itemKind: "example.candidate",
    title: "Dr. Jane Example",
    subtitle: "Example · @drjane",
    status: "new",
    needsDecision: true,
    priorityScore: 84,
    fields: { category: "alpha" } as Record<string, unknown>,
    suggestedFields: { fit_rating: 80, trust_rating: 95 },
    sections: [
      { kind: "metrics", title: "Metrics", items: [{ label: "Score", value: "84" }] },
      { kind: "evidence_links", title: "Verified posts", links: [{ label: "Post #1", url: "https://example.com/p/1" }] },
      {
        kind: "draft_email",
        title: "Outreach draft",
        from: "agent@example.com",
        reply_to: "bob@example.com",
        to: ["jane@example.com"],
        subject: "Partnership inquiry",
        body: "Hello Dr. Jane, we enjoyed your recent post.",
      },
    ],
    crmPersonId: null,
    crmCompanyId: null,
    operationActionId: "act-1",
    rev: 1,
    decidedBy: null as string | null,
    decidedAt: null as string | null,
    createdAt: "2026-12-30T09:00:00Z",
    updatedAt: "2026-12-30T09:00:00Z",
  };

  let item2 = {
    ...item1,
    id: ITEM_2,
    externalKey: "cand-2",
    title: "Alex Sample",
    subtitle: "Example · @alex",
    priorityScore: 72,
    suggestedFields: { fit_rating: 70, trust_rating: 85 },
  };

  let linkedAction = {
    id: "act-1",
    kind: "outreach.email",
    status: "review",
    payload: {
      sender: "agent@example.com",
      reply_to: "bob@example.com",
      recipient: ["jane@example.com"],
      subject: "Partnership inquiry",
      body: "Hello Dr. Jane, we enjoyed your recent post.",
    },
    expiresAt: "2027-01-06T10:00:00Z",
    createdAt: "2026-12-30T09:00:00Z",
  };

  const decisions: Array<Record<string, unknown>> = [];
  const decidePayloads: Array<Record<string, unknown>> = [];
  const bulkPayloads: Array<Record<string, unknown>> = [];

  await page.route("**/api/bridge/api/agent-manifests", (route) => json(route, { agents: [], default_agent: "main" }));
  await page.route("**/api/chat/plan/status*", (route) => json(route, { active: false }));
  await page.route("**/api/chat/deep/status*", (route) => json(route, { active: false }));
  await page.route("**/api/session", (route) => json(route, { user: { id: "u-bob", name: "Bob", role: "member" } }));
  await page.route("**/api/dashboard/welcome", (route) => json(route, { html: "<div>Welcome</div>", type: "html" }));
  await page.route("**/api/dashboard/generate", (route) => route.fulfill({ status: 204, body: "" }));
  await page.route("**/api/health", (route) => json(route, { status: "healthy", agents: {} }));
  await page.route("**/api/events/stream*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      headers: { "Cache-Control": "no-cache", Connection: "keep-alive" },
      body: "event: sync\ndata: {}\n\n",
    }),
  );
  await page.route("**/api/chat/history*", (route) => json(route, { messages: [], hasMore: false }));
  await page.route("**/api/auth/session", (route) =>
    json(route, {
      user: { name: "Bob", email: "bob@example.com" },
      role: "owner",
      expires: "2099-01-01T00:00:00.000Z",
    }),
  );
  await page.route("**/api/bridge/api/decisions?*", (route) => {
    const remaining = item1.needsDecision ? 2 : 1;
    const link = `/?v=work&room=${ROOM}`;
    return json(route, {
      decisions: [
        {
          kind: "review_summary", id: ROOM, ref: { type: "workspace", id: ROOM }, link, actions: ["open"], state: "open",
          title: `Candidates to review: ${remaining} ${remaining === 1 ? "item needs" : "items need"} a decision`,
          owner: { role: "admin" }, backup: { role: "owner" }, dueAt: null, expiresAt: null,
          groupKey: "review_summary", groupLabel: "Review lists", groupable: false,
          createdAt: "2026-12-30T10:00:00Z", reason: null, rev: 0,
          item: { kind: "review_summary", id: ROOM, room_id: ROOM, pending_count: remaining, link },
        },
      ],
      total: 1,
      groups: [{ key: "review_summary", label: "Review lists", count: 1, groupable: false }],
      counts: { open: 1, mine: 0, unassigned: 0, overdue: 0, expired: 0, practice: 0 },
      scope: "own",
    });
  });

  await page.route("**/api/bridge/api/rooms**", (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace("/api/bridge/api/rooms", "");
    const method = route.request().method();

    if (path === "") return json(route, { rooms: [SUMMARY] });
    if (path === `/${ROOM}`) return json(route, ROOM_DETAIL);
    if (path === `/${ROOM}/read` && method === "POST") return json(route, { ok: true });
    if (path === `/${ROOM}/review/views` && method === "GET") return json(route, { views: [] });
    if (path === `/${ROOM}/review/items` && method === "GET") return json(route, { items: [item1, item2], count: 2 });
    if (path === `/${ROOM}/review/items/${ITEM_1}` && method === "GET") {
      return json(route, { item: item1, decisions, linkedAction });
    }
    if (path === `/${ROOM}/review/items/${ITEM_2}` && method === "GET") {
      return json(route, { item: item2, decisions: [], linkedAction: null });
    }
    if (path === `/${ROOM}/review/items/bulk-decide` && method === "POST") {
      const payload = JSON.parse(route.request().postData() || "{}");
      bulkPayloads.push(payload);
      const decided: Array<Record<string, unknown>> = [];
      for (const entry of payload.items || []) {
        if (entry.itemId === ITEM_1) {
          item1 = { ...item1, status: "hold", rev: item1.rev + 1 };
          decided.push({ item: item1, decision: { id: "bdec-1", itemId: ITEM_1, actionId: payload.actionId } });
        } else if (entry.itemId === ITEM_2) {
          item2 = { ...item2, status: "hold", rev: item2.rev + 1 };
          decided.push({ item: item2, decision: { id: "bdec-2", itemId: ITEM_2, actionId: payload.actionId } });
        }
      }
      return json(route, { decided, conflicts: [], errors: [] });
    }
    if (path === `/${ROOM}/review/items/${ITEM_1}/decide` && method === "POST") {
      const payload = JSON.parse(route.request().postData() || "{}");
      decidePayloads.push(payload);
      item1 = {
        ...item1,
        status: "approved",
        needsDecision: false,
        rev: item1.rev + 1,
        fields: { ...item1.fields, ...(payload.fields || {}) },
        decidedBy: "u-bob",
        decidedAt: "2026-12-30T10:05:00Z",
      };
      linkedAction = { ...linkedAction, status: "approved" };
      const rec = {
        id: "dec-1",
        itemId: ITEM_1,
        itemRev: 1,
        actionId: payload.actionId,
        fromStatus: "new",
        toStatus: "approved",
        decidedBy: "u-bob",
        reason: payload.reason || "",
        fieldChanges: payload.fields || {},
        createdAt: "2026-12-30T10:05:00Z",
      };
      decisions.unshift(rec);
      return json(route, { item: item1, decision: rec });
    }
    return json(route, { error: "Not found" }, 404);
  });

  return { decidePayloads, bulkPayloads };
}

test.describe("Review List workspace — 3-pane flow & Inbox rollup", () => {
  test("opens 3-pane workspace, accepts suggested fields, decides with rev lock, and shows Inbox rollup", async ({ page }) => {
    const { decidePayloads } = await setupReviewMocks(page);

    await page.goto(`/?v=work&room=${ROOM}&item=${ITEM_2}`, { waitUntil: "networkidle" });
    await expect(page.getByTestId(`review-row-${ITEM_2}`)).toHaveAttribute("aria-selected", "true", { timeout: 15000 });
    await page.goto(`/?v=work&room=${ROOM}`, { waitUntil: "networkidle" });

    const workspace = page.locator('[data-testid="review-workspace"]');
    await expect(workspace).toBeVisible({ timeout: 15000 });
    await expect(workspace.getByTestId(`review-row-${ITEM_1}`)).toBeVisible();
    await expect(workspace.getByRole("heading", { name: "Dr. Jane Example" })).toBeVisible();
    await expect(page.locator('[data-testid="review-section-draft"]')).toContainText("Partnership inquiry");
    await expect(page.locator('[data-testid="review-linked-action"]')).toContainText("Partnership inquiry");

    // Accept both AI-suggested ratings into human-confirmed inputs
    const acceptButtons = workspace.getByRole("button", { name: /^Accept\b/i });
    const count = await acceptButtons.count();
    expect(count).toBeGreaterThanOrEqual(2);
    for (let i = 0; i < count; i++) {
      await acceptButtons.nth(0).click();
    }

    // Click Approve fixed decision button
    await workspace.getByRole("button", { name: /^Approve$/ }).click();
    await expect.poll(() => decidePayloads.length).toBe(1);
    expect(decidePayloads[0]).toMatchObject({
      actionId: "approve",
      expectedRev: 1,
      fields: { fit_rating: 80, trust_rating: 95 },
    });

    // Navigate to Inbox and confirm the one line leads back to the workspace
    await page.goto("/?v=inbox", { waitUntil: "networkidle" });
    await expect(page.getByText(/Candidates to review: 1 item needs a decision/i)).toBeVisible({ timeout: 15000 });
    await expect(page.getByTestId("badge-inbox")).toHaveText("1");
    await page.getByTestId(`decision-row-${ROOM}`).click();
    await expect(page).toHaveURL(new RegExp(`room=${ROOM}`));
    await expect(page.locator('[data-testid="review-workspace"]')).toBeVisible({ timeout: 15000 });
  });

  test("bulk selects items, opens side-by-side compare, runs bulk hold, and toggles board view", async ({ page }) => {
    const { bulkPayloads } = await setupReviewMocks(page);

    await page.goto(`/?v=work&room=${ROOM}&item=${ITEM_2}`, { waitUntil: "networkidle" });
    await expect(page.getByTestId(`review-row-${ITEM_2}`)).toHaveAttribute("aria-selected", "true", { timeout: 15000 });
    await page.goto(`/?v=work&room=${ROOM}`, { waitUntil: "networkidle" });
    const workspace = page.locator('[data-testid="review-workspace"]');
    await expect(workspace).toBeVisible({ timeout: 15000 });

    // Select both rows via checkboxes -> bulk bar appears with Compare (2)
    await workspace.getByTestId(`review-check-${ITEM_1}`).check();
    await workspace.getByTestId(`review-check-${ITEM_2}`).check();
    await expect(workspace.getByTestId("review-bulk-bar")).toBeVisible();
    await expect(workspace.getByTestId("review-bulk-compare")).toBeVisible();

    // Open side-by-side compare pane and verify both columns render
    await workspace.getByTestId("review-bulk-compare").click();
    await expect(workspace.getByTestId("review-compare-pane")).toBeVisible();
    await expect(workspace.getByTestId(`review-compare-col-${ITEM_1}`)).toBeVisible();
    await expect(workspace.getByTestId(`review-compare-col-${ITEM_2}`)).toBeVisible();
    await workspace.getByTestId("review-compare-close").click();

    // Execute Bulk Hold across both selected items
    await workspace.getByTestId("review-bulk-action-hold").click();
    await expect.poll(() => bulkPayloads.length).toBe(1);
    expect(bulkPayloads[0]).toMatchObject({ actionId: "hold" });

    // Switch to Board view and confirm status columns & card open
    await workspace.getByTestId("review-mode-board").click();
    await expect(workspace.getByTestId("review-board-pane")).toBeVisible();
    await expect(workspace.getByTestId("review-board-col-hold")).toBeVisible();
    await workspace.getByTestId(`review-board-open-${ITEM_1}`).click();
    await expect(workspace.getByTestId("review-item-pane")).toBeVisible();
  });
});
