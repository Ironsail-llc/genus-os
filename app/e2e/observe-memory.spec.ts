/**
 * Observe › Memory, end to end, with every bridge route intercepted — this
 * spec must never reach a real bridge, because the act under test bounds a
 * fact on a live instance's memory.
 *
 * The two assertions that matter: the forget is PREVIEWED before it happens
 * and the preview names the always-in-context blocks that quote the text (an
 * agent carrying one keeps repeating the fact after it is forgotten, which is
 * the single thing an operator most needs to know before pressing the button),
 * and the row afterwards is the row the SERVER returned — not a row this page
 * decided would be right.
 */
import { test, expect, type Page, type Route } from "@playwright/test";

const MEMORY_URL = "/?v=memory";

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

const ACTIVE_FACT = {
  read_stamp: "a".repeat(64),
  id: 4711,
  fact_text: "Alice prefers tea",
  entities: ["Alice"],
  is_active: true,
  valid_from: null,
  valid_to: null,
  confidence: 0.92,
  source: "chat",
  created_at: "2099-01-01T09:00:00+00:00",
  superseded_by: null,
};

const OTHER_FACT = {
  ...ACTIVE_FACT,
  read_stamp: "b".repeat(64),
  id: 4710,
  fact_text: "Bob works at Example Corp",
  entities: ["Bob", "Example Corp"],
};

const EDITED_FACT = {
  ...ACTIVE_FACT,
  read_stamp: "c".repeat(64),
  fact_text: "Alice prefers green tea",
  entities: ["Alice", "Tea"],
  operator_confirmed: { at: "2099-01-01T11:00:00+00:00", by: "operator:alice" },
};

interface Recorded {
  previews: string[];
  forgets: Array<{ url: string; body: Record<string, unknown> }>;
  edits: Array<{ url: string; method: string; body: Record<string, unknown> }>;
}

async function setupMocks(page: Page): Promise<Recorded> {
  const recorded: Recorded = { previews: [], forgets: [], edits: [] };

  await page.route("**/api/auth/session", (route) =>
    json(route, {
      user: { name: "Operator", email: "operator@example.com" },
      role: "owner",
      expires: "2099-01-01T00:00:00.000Z",
    })
  );
  await page.route("**/api/chat/history", (route) => json(route, { messages: [] }));
  await page.route("**/api/chat/plan/status", (route) => json(route, { active: false, plan: null }));
  await page.route("**/api/chat/deep/status", (route) => json(route, { active: false, deep: null }));
  await page.route("**/api/session", (route) => json(route, {}));
  await page.route("**/api/health", (route) => json(route, { status: "ok", services: [] }));
  await page.route("**/api/events/stream*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      headers: { "Cache-Control": "no-cache", Connection: "keep-alive" },
      body: "event: ping\ndata: {}\n\n",
    })
  );

  // Registered FIRST so it matches LAST: nothing addressed at the bridge can
  // fall through to a real one.
  await page.route("**/api/bridge/**", (route) =>
    json(route, { detail: "this route is not intercepted by the spec" }, 503)
  );

  await page.route(/\/api\/bridge\/api\/memory\/facts\/\d+\/forget\/preview$/, (route) => {
    recorded.previews.push(route.request().url());
    return json(route, {
      fact: ACTIVE_FACT,
      would_deactivate: [4711],
      references: {
        entities: ["Alice"],
        episodes: 3,
        blocks: ["working_context"],
        blocks_scanned: true,
      },
      already_inactive: false,
    });
  });

  await page.route(/\/api\/bridge\/api\/memory\/facts\/\d+\/forget$/, (route) => {
    recorded.forgets.push({
      url: route.request().url(),
      body: (route.request().postDataJSON() ?? {}) as Record<string, unknown>,
    });
    return json(route, {
      fact: { ...ACTIVE_FACT, read_stamp: "e".repeat(64), is_active: false, valid_to: "2099-01-01T10:00:00+00:00" },
      forgotten: true,
    });
  });

  await page.route(/\/api\/bridge\/api\/memory\/facts\/\d+$/, (route) => {
    recorded.edits.push({
      url: route.request().url(),
      method: route.request().method(),
      body: (route.request().postDataJSON() ?? {}) as Record<string, unknown>,
    });
    return json(route, { fact: EDITED_FACT, snapshot_id: 9 });
  });

  await page.route(/\/api\/bridge\/api\/memory\/facts\?/, (route) =>
    json(route, {
      facts: [
        recorded.forgets.length
          ? { ...ACTIVE_FACT, read_stamp: "e".repeat(64), is_active: false, valid_to: "2099-01-01T10:00:00+00:00" }
          : ACTIVE_FACT,
        OTHER_FACT,
      ],
      next_cursor: null,
    })
  );

  return recorded;
}

test.describe("Observe › Memory", () => {
  test("previews a forget, warns about the blocks, and bounds the fact", async ({ page }) => {
    const recorded = await setupMocks(page);
    await page.goto(MEMORY_URL, { waitUntil: "networkidle" });

    await expect(page.locator('[data-testid="memory-view"]')).toBeVisible({ timeout: 15000 });
    await expect(page.locator('[data-testid="memory-fact-4711"]')).toContainText(
      "Alice prefers tea"
    );

    await page.locator('[data-testid="memory-forget-4711"]').click();

    const card = page.locator('[data-testid="memory-confirm-4711"]');
    await expect(card).toBeVisible();
    await expect(page.locator('[data-testid="memory-blocks-warning-4711"]')).toContainText(
      "working_context"
    );
    // The preview writes nothing, and nothing has been forgotten yet.
    expect(recorded.previews).toHaveLength(1);
    expect(recorded.forgets).toHaveLength(0);

    // No reason, no forget.
    await expect(page.locator('[data-testid="memory-confirm-go-4711"]')).toBeDisabled();

    await page
      .locator('[data-testid="memory-reason-4711"]')
      .fill("she asked for this to be dropped");
    await page.locator('[data-testid="memory-confirm-go-4711"]').click();

    await expect(page.locator('[data-testid="memory-inactive-4711"]')).toBeVisible();
    await expect(card).toHaveCount(0);
    // One forget bounds one row.
    await expect(page.locator('[data-testid="memory-inactive-4710"]')).toHaveCount(0);

    expect(recorded.forgets).toHaveLength(1);
    expect(recorded.forgets[0].body).toEqual({
      reason: "she asked for this to be dropped",
      read_stamp: ACTIVE_FACT.read_stamp,
    });
  });

  test("keeps the whole forget flow usable on a 390 px screen", async ({ page }) => {
    await setupMocks(page);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(MEMORY_URL, { waitUntil: "networkidle" });

    await expect(page.locator('[data-testid="memory-view"]')).toBeVisible({ timeout: 15000 });
    await page.locator('[data-testid="memory-forget-4711"]').click();
    await expect(page.locator('[data-testid="memory-reason-4711"]')).toBeVisible();
    await expect(page.locator('[data-testid="memory-confirm-go-4711"]')).toBeVisible();

    const worst = await page.evaluate(() => {
      let overflow = 0;
      let el: Element | null = document.querySelector('[data-testid="memory-view"]');
      while (el) {
        overflow = Math.max(overflow, el.scrollWidth - el.clientWidth);
        el = el.parentElement;
      }
      return overflow;
    });
    expect(worst).toBeLessThanOrEqual(1);
  });

  test("edits a fact with a reason and shows it operator-confirmed", async ({ page }) => {
    const recorded = await setupMocks(page);
    await page.goto(MEMORY_URL, { waitUntil: "networkidle" });

    await expect(page.locator('[data-testid="memory-fact-4711"]')).toBeVisible({
      timeout: 15000,
    });
    await page.locator('[data-testid="memory-edit-4711"]').click();

    const editor = page.locator('[data-testid="memory-editor-4711"]');
    await expect(editor).toBeVisible();
    await expect(page.locator('[data-testid="memory-edit-text-4711"]')).toHaveValue(
      "Alice prefers tea"
    );
    await page.locator('[data-testid="memory-edit-text-4711"]').fill("Alice prefers green tea");
    await page.locator('[data-testid="memory-edit-entities-4711"]').fill("Alice, Tea");
    await expect(page.locator('[data-testid="memory-edit-chip-4711-Tea"]')).toBeVisible();
    // No reason, no save.
    await expect(page.locator('[data-testid="memory-edit-save-4711"]')).toBeDisabled();
    await page.locator('[data-testid="memory-edit-reason-4711"]').fill("the extraction dropped a word");
    await page.locator('[data-testid="memory-edit-save-4711"]').click();

    await expect(page.locator('[data-testid="memory-confirmed-4711"]')).toBeVisible();
    await expect(editor).toHaveCount(0);
    await expect(page.locator('[data-testid="memory-fact-4711"]')).toContainText(
      "Alice prefers green tea"
    );

    expect(recorded.edits).toHaveLength(1);
    expect(recorded.edits[0].method).toBe("PATCH");
    expect(recorded.edits[0].body).toEqual({
      fact_text: "Alice prefers green tea",
      entities: ["Alice", "Tea"],
      reason: "the extraction dropped a word",
      read_stamp: ACTIVE_FACT.read_stamp,
    });
  });

  test("requires review of a newer fact before retrying a saved draft", async ({ page }) => {
    const recorded = await setupMocks(page);
    const newer = { ...ACTIVE_FACT, fact_text: "Alice prefers herbal tea", read_stamp: "d".repeat(64) };
    await page.route(/\/api\/bridge\/api\/memory\/facts\?/, (route) =>
      json(route, { facts: [recorded.edits.length ? newer : ACTIVE_FACT], next_cursor: null })
    );
    await page.route(/\/api\/bridge\/api\/memory\/facts\/4711$/, (route) => {
      recorded.edits.push({
        url: route.request().url(),
        method: route.request().method(),
        body: route.request().postDataJSON(),
      });
      if (recorded.edits.length === 1) {
        return json(route, { detail: "This fact changed after you read it." }, 412);
      }
      return json(route, { fact: EDITED_FACT, snapshot_id: 10, withdrawn_summary_ids: [] });
    });
    await page.goto(MEMORY_URL, { waitUntil: "networkidle" });
    await page.getByTestId("memory-edit-4711").click();
    const text = page.getByTestId("memory-edit-text-4711");
    const reason = page.getByTestId("memory-edit-reason-4711");
    const save = page.getByTestId("memory-edit-save-4711");
    await text.fill(EDITED_FACT.fact_text);
    await page.getByTestId("memory-edit-entities-4711").fill("Alice, Tea");
    await reason.fill("Confirmed the current preference");
    await save.click();
    await expect(page.getByTestId("memory-error-4711")).toContainText("changed after you read");
    await expect(save).toBeDisabled();
    await page.getByTestId("memory-refresh").click();
    await expect(page.getByTestId("memory-editor-4711")).toContainText(newer.fact_text);
    await expect(text).toHaveValue(EDITED_FACT.fact_text);
    await expect(reason).toHaveValue("Confirmed the current preference");
    await expect(save).toBeDisabled();
    await page.getByRole("button", { name: "Review current fact" }).click();
    await save.click();
    await expect(page.getByTestId("memory-confirmed-4711")).toBeVisible();
    await expect(page.getByTestId("memory-editor-4711")).toHaveCount(0);
    expect(recorded.edits.map((edit) => edit.body.read_stamp)).toEqual([
      ACTIVE_FACT.read_stamp,
      newer.read_stamp,
    ]);
    expect(recorded.edits[1].body).toEqual({
      ...recorded.edits[0].body,
      read_stamp: newer.read_stamp,
    });
  });

  test("keeps the editor usable on a 390 px screen", async ({ page }) => {
    await setupMocks(page);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(MEMORY_URL, { waitUntil: "networkidle" });

    await expect(page.locator('[data-testid="memory-view"]')).toBeVisible({ timeout: 15000 });
    await page.locator('[data-testid="memory-edit-4711"]').click();
    await expect(page.locator('[data-testid="memory-edit-reason-4711"]')).toBeVisible();
    await expect(page.locator('[data-testid="memory-edit-save-4711"]')).toBeVisible();

    const worst = await page.evaluate(() => {
      let overflow = 0;
      let el: Element | null = document.querySelector('[data-testid="memory-view"]');
      while (el) {
        overflow = Math.max(overflow, el.scrollWidth - el.clientWidth);
        el = el.parentElement;
      }
      return overflow;
    });
    expect(worst).toBeLessThanOrEqual(1);
  });
});
