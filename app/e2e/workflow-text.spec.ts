/**
 * Editing a workflow's text, end to end, against a bridge that lives entirely
 * in `page.route`. It keeps the text and its versions as the engine does (the
 * stand-in of the page's unit tests), so what was saved is there after a reload.
 */
import { test, expect, type Page, type Route } from "@playwright/test";

import {
  ACCOUNTS,
  KeptWorkflow,
  SHIPPED_TEXT,
} from "../src/components/views/__tests__/workflow-text-fixtures";

const AUTOMATIONS_URL = "/?v=workflows";
const ORDERS = "order-flow";
const EDITED = SHIPPED_TEXT.replace("Take in the order.", "Take in the order, then say so.");

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

async function setupMocks(page: Page, flow: KeptWorkflow) {
  await page.route("**/api/auth/session", (route) =>
    json(route, {
      user: { name: "Alice", email: "alice@example.com" },
      role: "owner",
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
    const request = route.request();
    const path = new URL(request.url()).pathname.split("/api/bridge/api/")[1];
    if (path === "workflows") {
      return json(route, [{ workflow_id: ORDERS, runs: 0, failures: 0, source: "workspace" }]);
    }
    if (path === "workflows/state") {
      const row = {
        workflow_id: ORDERS,
        name: "Order flow",
        paused: null,
        resumed: null,
        waiting: { count: 0, since: null },
        schedule: null,
        text: flow.inList(),
      };
      return json(route, { workflows: [row], you: ACCOUNTS.Alice });
    }
    if (path.startsWith(`workflows/${ORDERS}/text`)) {
      const below = path.slice(`workflows/${ORDERS}/text`.length);
      const [status, body] = flow.answer(request.method(), below, request.postDataJSON() ?? {});
      return json(route, body, status);
    }
    return json(route, { count: 0, pending: [], automations: [], workflows: [] });
  });
}

async function openRow(page: Page) {
  await page.goto(AUTOMATIONS_URL, { waitUntil: "networkidle" });
  const row = page.locator(`[data-testid="workflow-row-${ORDERS}"]`);
  await expect(row.getByRole("button", { name: "Edit" })).toBeVisible({ timeout: 15000 });
  return { row, box: row.getByRole("textbox", { name: `Text of ${ORDERS}` }) };
}

test.describe("Workflows › the text", () => {
  test("a step gets another message, and the first version comes back", async ({ page }) => {
    const flow = new KeptWorkflow(ORDERS);
    await setupMocks(page, flow);
    const { row, box } = await openRow(page);
    await row.getByRole("button", { name: "Edit" }).click();
    await expect(box).toHaveValue(SHIPPED_TEXT);
    await box.fill(EDITED);
    await row.getByRole("button", { name: "Save" }).click();
    await expect(row).toContainText("Edited by you, just now");
    await expect(row).toContainText("The next run uses it.");
    // To the last space and line end.
    expect(flow.text).toBe(EDITED);

    await page.reload({ waitUntil: "networkidle" });
    await row.getByRole("button", { name: "Edit" }).click({ timeout: 15000 });
    await expect(box).toHaveValue(EDITED);
    await row.getByRole("button", { name: "History" }).click();
    const versions = row.locator(`[data-testid^="workflow-text-${ORDERS}-version-"]`);
    await expect(versions).toHaveCount(2);
    await expect(versions.first()).toContainText("Alice");
    await versions.last().getByRole("button", { name: "Compare" }).click();
    const diff = row.locator(`[data-testid="workflow-text-${ORDERS}-diff"]`);
    await expect(diff.locator('[data-kind="removed"]')).toContainText("then say so");
    await row.getByRole("button", { name: "Restore this version" }).click();
    await expect(box).toHaveValue(SHIPPED_TEXT);
    await expect(row).not.toContainText("Edited by");
  });

  test("a line without its colon is gone to, however far down, and can be put right", async ({
    page,
  }) => {
    const steps = Array.from(
      { length: 120 },
      (_, n) => `  - id: step_${n + 1}\n    type: tool\n    tool: list_tasks\n`
    );
    const long = SHIPPED_TEXT.trimEnd() + "\n" + steps.join("");
    const flow = new KeptWorkflow(ORDERS, long);
    await setupMocks(page, flow);
    const { row, box } = await openRow(page);
    await row.getByRole("button", { name: "Edit" }).click();
    await expect(box).toHaveValue(long);

    // Take the colon of "tool: list_tasks" of step 100 away, as a person would.
    const colon = long.indexOf("tool: list_tasks", long.indexOf("step_100")) + "tool:".length;
    await box.evaluate((area: HTMLTextAreaElement, at) => {
      area.focus();
      area.setSelectionRange(at, at);
    }, colon);
    await page.keyboard.press("Backspace");
    await box.evaluate((area) => area.scrollTo(0, 0));
    await row.getByRole("button", { name: "Save" }).click();
    const line = long.slice(0, colon).split("\n").length;
    await expect(row.getByRole("alert")).toContainText(`line ${line}: `);
    expect(flow.text).toBe(long);

    // The line is in sight, beside its number, and what is typed lands at its start.
    const marked = row.locator(`[data-testid="workflow-text-${ORDERS}-line"]`);
    await expect(marked).toHaveText(String(line));
    // Not merely at the right place: also not cut off by the column it is in.
    await expect(marked).toBeInViewport({ ratio: 1 });
    const scrolled = (area: Element) => area.scrollTop;
    const numbers = row.locator(`[data-testid="workflow-text-${ORDERS}-numbers"]`);
    expect(await numbers.evaluate(scrolled)).toBe(await box.evaluate(scrolled));
    await page.keyboard.type("#");
    await row.getByRole("button", { name: "Save" }).click();
    await expect(row).toContainText("Edited by you");
    await expect(row.getByRole("alert")).toHaveCount(0);
    expect(flow.text.split("\n")[line - 1]).toBe("#    tool list_tasks");
  });

  test("what was typed outlasts a lost connection and somebody else's save", async ({ page }) => {
    const flow = new KeptWorkflow(ORDERS);
    await setupMocks(page, flow);
    const { row, box } = await openRow(page);
    await row.getByRole("button", { name: "Edit" }).click();
    await expect(box).toHaveValue(SHIPPED_TEXT);
    await box.fill(EDITED);
    const save = row.getByRole("button", { name: "Save" });
    const url = `**/api/bridge/api/workflows/${ORDERS}/text`;
    await page.route(url, (route) => route.abort(), { times: 1 });
    await save.click();
    await expect(row.getByRole("alert")).toContainText("could not reach the bridge");
    await expect(box).toHaveValue(EDITED);

    flow.save("Bob", SHIPPED_TEXT.replace("Order flow", "Orders"));
    await save.click();
    await expect(row).toContainText("Bob changed this workflow");
    await expect(row).toContainText("what you typed is still in the box");
    await row.getByRole("button", { name: "Show the new text" }).click();
    const diff = row.locator(`[data-testid="workflow-text-${ORDERS}-newer"]`);
    await expect(diff).toContainText("name: Orders");
    await expect(box).toHaveValue(EDITED);
    await save.click();
    await expect(row).toContainText("Edited by you");
    expect(flow.text).toBe(EDITED);
  });

  test("an update's newer version is shown beside the edit, and can be used", async ({ page }) => {
    const newer = SHIPPED_TEXT.replace("Takes in an order.", "Takes in an order and its lines.");
    const flow = new KeptWorkflow(ORDERS).save("Bob", EDITED).update(newer);
    await setupMocks(page, flow);
    const { row } = await openRow(page);
    await expect(row).toContainText("Edited by Bob");
    await expect(row).toContainText("An update brought a newer shipped version");
    await row.getByRole("button", { name: "Compare with the shipped version" }).click();
    const diff = row.locator(`[data-testid="workflow-text-${ORDERS}-shipped-diff"]`);
    await expect(diff).toContainText("Takes in an order and its lines.");
    await row.getByRole("button", { name: "Use the shipped version" }).click();
    await expect(row).toContainText("The next run uses the shipped version.");
    await expect(row).not.toContainText("Edited by");
    expect(flow.text).toBe(newer);
  });

  test("fits a phone, with a long line, a comparison and the history open", async ({ page }) => {
    const wide = SHIPPED_TEXT.replace("Take in the order.", `Take in ${"the order and ".repeat(40)}`);
    const flow = new KeptWorkflow(ORDERS)
      .save("Alice", wide, "The clerk wants every one of the orders of the day taken in at once.")
      .update(SHIPPED_TEXT.replace("Order flow", "Orders"));
    await setupMocks(page, flow);
    await page.setViewportSize({ width: 390, height: 780 });
    const { row, box } = await openRow(page);
    await row.getByRole("button", { name: "Edit" }).click();
    await row.getByRole("button", { name: "Compare with the shipped version" }).click();
    await row.getByRole("button", { name: "History" }).click();
    await expect(box).toHaveValue(wide);
    await expect(row).toContainText("The clerk wants every one");
    const shipped = row.locator(`[data-testid^="workflow-text-${ORDERS}-version-"]`).last();
    const [title, compare] = await Promise.all([
      shipped.locator("span").first().boundingBox(),
      shipped.getByRole("button", { name: "Compare" }).boundingBox(),
    ]);
    expect(compare!.x).toBeGreaterThanOrEqual(title!.x + title!.width);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    );
    expect(overflow).toBeLessThanOrEqual(0);
    const edge = await row.boundingBox();
    expect(edge!.x + edge!.width).toBeLessThanOrEqual(390);
    for (const inside of [box, ...(await row.getByRole("button").all())]) {
      const part = await inside.boundingBox();
      expect(part!.x + part!.width).toBeLessThanOrEqual(edge!.x + edge!.width);
    }
  });
});
