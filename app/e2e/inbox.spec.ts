/**
 * The Inbox, end to end, against a bridge that lives entirely in `page.route`.
 *
 * This spec must never reach a real bridge: every act it performs settles a
 * waiting approval or answers an agent's question, and doing that on the box
 * would resume a production run.
 *
 * The mock keeps state, so the assertions are about the round trip rather than
 * a canned reply: an item the operator answers has to be gone from the NEXT
 * listing too, not merely hidden by local state. What only a real layout can
 * show is proved here as well: where the panel goes, and that Back finds the
 * list where it was.
 */
import { test, expect, type Page, type Route } from "@playwright/test";

const INBOX_URL = "/?v=inbox";

const QUESTION_ID = "11111111-1111-4111-8111-111111111111";
const APPROVAL_ID = "22222222-2222-4222-8222-222222222222";

interface Pending {
  kind: "workflow" | "question";
  id: string;
  run_id: string;
  agent_id: string;
  question: string;
  detail: string;
  options: string[];
  expires_at: string;
  created_at: string;
}

const SEED: Pending[] = [
  {
    kind: "question",
    id: QUESTION_ID,
    run_id: "abcdef12-3456-4789-8abc-def012345678",
    agent_id: "invoice-chaser",
    question: "Which vendor should I chase first?",
    detail: "",
    options: ["Alice", "Bob"],
    expires_at: "2099-01-01T13:00:00Z",
    created_at: "2026-06-15T11:30:00Z",
  },
  {
    kind: "workflow",
    id: APPROVAL_ID,
    run_id: "99887766-5544-4332-8110-aabbccddeeff",
    agent_id: "",
    question: "Send the quote to agent@example.com?",
    detail: "The draft sits on the run and has not been sent anywhere yet.",
    options: [],
    expires_at: "2099-01-01T14:00:00Z",
    created_at: "2026-06-15T11:45:00Z",
  },
];

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

/** A pending row as `GET /api/decisions` lists it. */
function decision(row: Pending) {
  const group = row.kind === "question" ? row.agent_id : "weekly-report";
  return {
    kind: row.kind,
    id: row.id,
    title: row.question,
    ref: null,
    owner: { role: "admin" },
    backup: { role: "owner" },
    dueAt: row.expires_at,
    expiresAt: row.expires_at,
    groupKey: `${row.kind}:${group}`,
    groupLabel: row.kind === "question" ? `Questions from ${group}` : "Approvals for Weekly report",
    groupable: false,
    createdAt: row.created_at,
    state: "open",
    reason: null,
    rev: 0,
    link: `/?v=inbox&item=${row.kind}:${row.id}`,
    actions: row.kind === "question" ? ["answer"] : ["approve", "reject"],
    item: row,
  };
}

interface Recorded {
  answers: Array<{ kind: string; id: string; body: Record<string, unknown> }>;
}

async function setupMocks(page: Page, seed: Pending[] = SEED): Promise<Recorded> {
  const store = new Map<string, Pending>(seed.map((row) => [row.id, { ...row }]));
  const recorded: Recorded = { answers: [] };

  // An owner session: the listing and every answer are operator-gated.
  await page.route("**/api/auth/session", (route) =>
    json(route, {
      user: { name: "Operator", email: "operator@example.com" },
      role: "owner",
      expires: "2099-01-01T00:00:00.000Z",
    })
  );

  // The shell's own background traffic, kept off the box's real services.
  await page.route("**/api/chat/history", (route) => json(route, { messages: [] }));
  await page.route("**/api/chat/plan/status", (route) => json(route, { active: false, plan: null }));
  await page.route("**/api/chat/deep/status", (route) => json(route, { active: false, deep: null }));
  await page.route("**/api/session", (route) => json(route, {}));
  await page.route("**/api/health", (route) => json(route, { status: "ok", services: [] }));
  await page.route("**/api/actions/execute", (route) =>
    json(route, { data: { agents: [] }, ok: true })
  );
  await page.route("**/api/events/stream*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      headers: { "Cache-Control": "no-cache", Connection: "keep-alive" },
      body: "event: ping\ndata: {}\n\n",
    })
  );

  await page.route("**/api/bridge/api/approvals", (route) => {
    const pending = [...store.values()];
    return json(route, { count: pending.length, waiting: pending.length, pending });
  });

  await page.route("**/api/bridge/api/decisions?*", (route) => {
    const all = [...store.values()].map(decision);
    const offset = Number(new URL(route.request().url()).searchParams.get("offset"));
    const groups = [...new Set(all.map((d) => d.groupKey))].map((key) => {
      const of = all.filter((d) => d.groupKey === key);
      return { key, label: of[0].groupLabel, count: of.length, groupable: false };
    });
    return json(route, {
      decisions: all.slice(offset, offset + 50),
      total: all.length,
      groups,
      counts: { open: all.length, mine: 0, unassigned: all.length, overdue: 0, expired: 0, practice: 0 },
      scope: "tenant",
    });
  });
  await page.route("**/api/bridge/api/decisions/item/*/*", (route) => {
    const row = store.get(new URL(route.request().url()).pathname.split("/").pop() ?? "");
    return row ? json(route, decision(row)) : json(route, { message: "There is no such item here." }, 404);
  });
  await page.route("**/api/bridge/api/decisions/settings", (route) =>
    json(route, { dailySummary: false, hour: 8, timezone: "UTC" })
  );
  await page.route("**/api/bridge/api/auth/me", (route) => json(route, { id: QUESTION_ID }));
  await page.route("**/api/bridge/api/notifications?*", (route) => json(route, { notifications: [] }));

  await page.route("**/api/bridge/api/approvals/*/*", (route) => {
    const segments = new URL(route.request().url()).pathname.split("/");
    const id = segments[segments.length - 1];
    const kind = segments[segments.length - 2];
    const body = route.request().postDataJSON() as Record<string, unknown>;
    recorded.answers.push({ kind, id, body });

    if (!store.has(id)) return json(route, { settled: false, message: "Already answered." });
    store.delete(id);

    if (kind === "question") return json(route, { settled: true, kind, id });
    return json(route, {
      settled: true,
      kind,
      id,
      decision: body.approved ? "approved" : "rejected",
    });
  });

  return recorded;
}

const at = (page: Page, id: string) => page.locator(`[data-testid="${id}"]`);

/** Nothing may widen the document: that is what breaks a phone. */
async function expectNoSidewaysScroll(page: Page) {
  const metrics = await page.evaluate(() => ({
    docScroll: document.documentElement.scrollWidth,
    inner: window.innerWidth,
  }));
  expect(metrics.docScroll).toBeLessThanOrEqual(metrics.inner);
}

test.describe("Inbox › deciding in place", () => {
  test("answers a question and approves an approval, and the badge empties", async ({ page }) => {
    const recorded = await setupMocks(page);
    await page.goto(INBOX_URL, { waitUntil: "networkidle" });

    await expect(at(page, `decision-row-${QUESTION_ID}`)).toBeVisible({ timeout: 15000 });
    await expect(at(page, "decision-group-question:invoice-chaser")).toContainText("Questions from invoice-chaser");
    await expect(at(page, "badge-inbox")).toHaveText("2");

    // By keyboard: focus the first row, open it with Enter.
    await at(page, `decision-row-${QUESTION_ID}`).focus();
    await page.keyboard.press("Enter");
    await expect(at(page, `inbox-kind-${QUESTION_ID}`)).toHaveText("Question");
    await expect(at(page, `inbox-who-${QUESTION_ID}`)).toHaveText("invoice-chaser");
    await expect(at(page, `inbox-run-id-${QUESTION_ID}`)).toHaveText("abcdef12");

    // The option the operator clicked is the answer that is sent.
    await at(page, `inbox-option-${QUESTION_ID}-1`).click();
    await expect(at(page, "decision-settled")).toContainText("Answered");
    await expect(at(page, `decision-row-${QUESTION_ID}`)).toHaveCount(0);
    await expect(at(page, "badge-inbox")).toHaveText("1");

    // The next item is offered, focused, and opened with Enter.
    await expect(at(page, "decision-next")).toBeFocused();
    await page.keyboard.press("Enter");
    await at(page, `inbox-note-${APPROVAL_ID}`).fill("Figures check out.");
    await at(page, `inbox-approve-${APPROVAL_ID}`).click();
    await expect(at(page, `decision-row-${APPROVAL_ID}`)).toHaveCount(0);

    expect(recorded.answers).toEqual([
      { kind: "question", id: QUESTION_ID, body: { answer: "Bob" } },
      { kind: "workflow", id: APPROVAL_ID, body: { approved: true, note: "Figures check out." } },
    ]);
    await expect(at(page, "badge-inbox")).toHaveCount(0);
    await expect(at(page, "inbox-empty")).toContainText("Nothing is waiting on you");
  });

  test("keeps the list usable beside the panel, or covers it", async ({ page }) => {
    await setupMocks(page);
    for (const width of [1800, 1440, 1100, 820]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(`${INBOX_URL}&item=workflow:${APPROVAL_ID}`, { waitUntil: "networkidle" });
      await expect(at(page, "decision-detail")).toBeVisible({ timeout: 15000 });
      const placed = await at(page, "inbox-view").getAttribute("data-detail");
      const list = await at(page, "inbox-list").boundingBox();
      if (placed === "beside") expect(list?.width ?? 0).toBeGreaterThanOrEqual(560);
      else await expect(at(page, "decision-back")).toBeVisible();
      if (width === 1800) expect(placed).toBe("beside");
      if (width === 820) expect(placed).toBe("covering");
      await expectNoSidewaysScroll(page);
    }
  });

  test("on a phone, Back returns to the same place in the list", async ({ page }) => {
    const many = Array.from({ length: 40 }, (_, i) => ({
      ...SEED[1],
      id: `${String(i + 1).padStart(8, "0")}-0000-4000-8000-000000000000`,
      question: `Approve draft ${i + 1}?`,
    }));
    await setupMocks(page, many);
    await page.setViewportSize({ width: 390, height: 780 });
    await page.goto(INBOX_URL, { waitUntil: "networkidle" });

    const row = at(page, `decision-row-${many[30].id}`);
    await row.scrollIntoViewIfNeeded({ timeout: 15000 });
    const scroll = () => at(page, "inbox-list").evaluate((el) => el.scrollTop);
    const before = await scroll();
    expect(before).toBeGreaterThan(200);
    await row.click();

    await expect(at(page, `inbox-approve-${many[30].id}`)).toBeVisible();
    await expect(at(page, `inbox-note-${many[30].id}`)).toBeVisible();
    await expectNoSidewaysScroll(page);
    await expect(at(page, "badge-inbox")).toHaveText("40");

    await at(page, "decision-back").click();
    await expect(at(page, "decision-detail")).toHaveCount(0);
    expect(await scroll()).toBe(before);
    await expect(row).toBeFocused();
  });
});
