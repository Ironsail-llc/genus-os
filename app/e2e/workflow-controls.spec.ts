/**
 * Pausing, running and rescheduling a workflow, end to end, against a bridge
 * that lives entirely in `page.route`. Nothing here reaches a real bridge.
 *
 * The mock keeps what was set, as the engine does, so the row is checked again
 * after the page was loaded anew.
 */
import { test, expect, type Page, type Route } from "@playwright/test";

const AUTOMATIONS_URL = "/?v=workflows";
const ALICE = "11111111-1111-4111-8111-111111111111";
const ORDERS = "order-flow";
const REPORT = "nightly-report";
const SHIPPED = { cron: "0 6 * * *", timezone: "America/New_York" };
const stamped = (s: { cron: string; timezone: string }) => ({
  cron: s.cron,
  timezone: s.timezone,
  stamp: `${s.cron} ${s.timezone}`,
});

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

const byAlice = () => ({ by: ALICE, by_name: "Alice", at: new Date().toISOString() });

function engine() {
  const none = { paused: null, resumed: null, waiting: { count: 0, since: null } };
  const schedule = {
    ...stamped(SHIPPED),
    next_run: "2099-01-01T11:00:00+00:00",
    managed: false,
    set: null,
    shipped: SHIPPED,
  };
  const rows: Record<string, Record<string, unknown>> = {
    [ORDERS]: { workflow_id: ORDERS, name: "Order flow", ...none, schedule: null },
    [REPORT]: { workflow_id: REPORT, name: "Nightly report", ...none, schedule },
  };
  const runs: Record<string, unknown>[] = [];
  return { rows, runs, schedule };
}

async function setupMocks(page: Page, role = "owner") {
  const { rows, runs, schedule } = engine();
  await page.route("**/api/auth/session", (route) =>
    json(route, {
      user: { name: "Alice", email: "alice@example.com" },
      role,
      expires: "2099-01-01T00:00:00.000Z",
    })
  );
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
  await page.route("**/api/bridge/api/**", (route) => {
    const { pathname } = new URL(route.request().url());
    const method = route.request().method();
    const path = pathname.split("/api/bridge/api/")[1];
    if (!path.startsWith("workflows")) {
      return json(route, { count: 0, pending: [], automations: [], workflows: [] });
    }
    // What the bridge answers anybody who is not an owner or admin.
    if (role === "member") return json(route, { detail: "tenant administrator role required" }, 403);
    if (path === "workflows") {
      return json(
        route,
        Object.keys(rows).map((workflow_id) => ({
          workflow_id,
          runs: runs.filter((run) => run.workflow_id === workflow_id).length,
          failures: 0,
          source: "workspace",
        }))
      );
    }
    if (path === "workflows/state") {
      return json(route, { workflows: Object.values(rows), you: ALICE });
    }
    const [, id, action] = path.split("/");
    const row = rows[id];
    if (action === "runs") return json(route, runs);
    if (action === "pause") row.paused = { ...byAlice(), reason: "" };
    if (action === "resume") Object.assign(row, { paused: null, resumed: byAlice() });
    if (action === "run") {
      const run = { id: "run-1", workflow_id: id, status: "completed", trigger_type: "manual" };
      const { by, by_name, at } = byAlice();
      runs.push({ ...run, started_at: at, started_by: by, started_by_name: by_name });
      return json(route, { status: "completed", run_id: "run-1" });
    }
    if (action === "schedule") {
      const set = method === "PUT";
      const body = route.request().postDataJSON();
      const now = row.schedule as ReturnType<typeof stamped>;
      if (body.written_from !== now.stamp) {
        return json(route, { detail: `the schedule is now ${now.cron} (${now.timezone})` }, 409);
      }
      row.schedule = {
        ...schedule,
        ...stamped(set ? body : SHIPPED),
        set: set ? byAlice() : null,
      };
    }
    return json(route, row);
  });
  return rows;
}

const rowOf = (page: Page, id: string) => page.locator(`[data-testid="workflow-row-${id}"]`);

test.describe("Workflows › pause, run and schedule", () => {
  test("a paused workflow keeps its events until it is resumed", async ({ page }) => {
    const rows = await setupMocks(page);
    await page.goto(AUTOMATIONS_URL, { waitUntil: "networkidle" });
    const row = rowOf(page, ORDERS);
    await row.getByRole("button", { name: "Pause" }).click({ timeout: 15000 });
    await expect(row).toContainText("Paused by you, just now");

    // Three events arrive; the page is opened again.
    rows[ORDERS].waiting = { count: 3, since: new Date().toISOString() };
    await page.reload({ waitUntil: "networkidle" });
    await expect(row).toContainText("Paused by you", { timeout: 15000 });
    await expect(row).toContainText("3 waiting");
    await expect(row.getByRole("button", { name: "Run now" })).toBeDisabled();
    await expect(rowOf(page, REPORT)).not.toContainText("Paused");

    await row.getByRole("button", { name: "Resume" }).click();
    await expect(row).toContainText("Resumed by you");
    rows[ORDERS].waiting = { count: 0, since: null };
    // The count follows without a refresh by hand.
    await expect(row.locator(`[data-testid="workflow-waiting-${ORDERS}"]`)).toHaveCount(0, {
      timeout: 15000,
    });
  });

  test("Run now starts a run that names the person", async ({ page }) => {
    await setupMocks(page);
    await page.goto(AUTOMATIONS_URL, { waitUntil: "networkidle" });
    const row = rowOf(page, ORDERS);
    await row.getByRole("button", { name: "Run now" }).click({ timeout: 15000 });
    await row.getByRole("button", { name: "Runs" }).click();
    await expect(row.locator('[data-testid="workflow-run-run-1"]')).toContainText("started by you");
  });

  test("another schedule holds after a reload, and the shipped one comes back", async ({ page }) => {
    await setupMocks(page);
    await page.goto(AUTOMATIONS_URL, { waitUntil: "networkidle" });
    const row = rowOf(page, REPORT);
    await row.getByRole("button", { name: "Schedule" }).click({ timeout: 15000 });
    await row.getByLabel("Cron expression").fill("30 14 * * *");
    await row.getByLabel("Time zone").fill("Europe/London");
    await row.getByRole("button", { name: "Save schedule" }).click();
    await expect(row).toContainText("02:30 PM");
    await expect(row).toContainText("Set by you");

    await page.reload({ waitUntil: "networkidle" });
    await expect(row).toContainText("Europe/London", { timeout: 15000 });
    await row.getByRole("button", { name: "Schedule" }).click();
    await row.getByRole("button", { name: "Back to the shipped schedule" }).click();
    await expect(row).not.toContainText("Set by");
    await expect(row).toContainText("06:00 AM");
  });

  test("a member gets no buttons", async ({ page }) => {
    await setupMocks(page, "member");
    await page.goto(AUTOMATIONS_URL, { waitUntil: "networkidle" });
    const section = page.locator('[data-testid="workflows-section"]');
    await expect(section).toContainText("Operator access required", { timeout: 15000 });
    await expect(section.getByRole("button")).toHaveCount(0);
  });

  test("fits a phone, with the schedule form open", async ({ page }) => {
    const rows = await setupMocks(page);
    rows[REPORT].paused = { ...byAlice(), reason: "" };
    await page.setViewportSize({ width: 390, height: 780 });
    await page.goto(AUTOMATIONS_URL, { waitUntil: "networkidle" });
    const row = rowOf(page, REPORT);
    await row.getByRole("button", { name: "Schedule" }).click({ timeout: 15000 });
    await expect(row.getByLabel("Time zone")).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    );
    expect(overflow).toBeLessThanOrEqual(0);
    const box = await row.boundingBox();
    expect(box!.x + box!.width).toBeLessThanOrEqual(390);
  });
});
