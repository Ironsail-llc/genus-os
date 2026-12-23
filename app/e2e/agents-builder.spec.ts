/**
 * The agent builder, end to end, against a bridge that lives entirely in
 * `page.route` — this spec must never reach a real one, because every act it
 * performs writes or deletes a manifest on the box.
 *
 * The mock keeps state, so the assertions are about the round trip and not
 * about a canned reply: the agent this spec creates has to appear in the next
 * listing, carry the cron it was later given, and be gone after it is retired.
 */
import { test, expect, type Page, type Route } from "@playwright/test";

const AGENTS_URL = "/?v=agents";

interface Manifest {
  id: string;
  name: string;
  description: string;
  version: string;
  department: string;
  cron: string;
  timezone: string;
  enabled: boolean;
  delivery: string;
  model: string;
}

const SEED: Manifest = {
  id: "invoice-chaser",
  name: "Invoice Chaser",
  description: "Chases unpaid invoices every weekday morning.",
  version: "2026-09-01",
  department: "crm",
  cron: "0 9 * * 1-5",
  timezone: "UTC",
  enabled: true,
  delivery: "announce",
  model: "openrouter/openai/gpt-5.4",
};

const MODELS = {
  models: [
    {
      id: "openrouter/openai/gpt-5.4",
      provider: "openrouter",
      context_window: 400000,
      supports_thinking: true,
      supports_tools: true,
      source: "registry",
    },
    {
      id: "anthropic/claude-sonnet-4.6",
      provider: "anthropic",
      context_window: 200000,
      supports_thinking: true,
      supports_tools: true,
      source: "registry",
    },
  ],
};

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

interface Recorded {
  patches: Array<Record<string, unknown>>;
  deletes: Array<Record<string, unknown>>;
  creates: Array<Record<string, unknown>>;
}

async function setupMocks(page: Page): Promise<Recorded> {
  const store = new Map<string, Manifest>([[SEED.id, { ...SEED }]]);
  const recorded: Recorded = { patches: [], deletes: [], creates: [] };

  // An owner session: everything this spec does is operator-gated.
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

  await page.route("**/api/bridge/api/models", (route) => json(route, MODELS));

  // The two-segment routes — enable, disable, run — before the one-segment
  // ones, because a later `page.route` takes precedence in Playwright and
  // `/agent-manifests/*` would otherwise swallow `/agent-manifests/x/run`.
  await page.route("**/api/bridge/api/agent-manifests", (route) => {
    if (route.request().method() === "POST") {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      recorded.creates.push(body);
      const id = String(body.id ?? "")
        || String(body.name ?? "")
          .trim()
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, "-")
          .replace(/^-+|-+$/g, "");
      store.set(id, {
        id,
        name: String(body.name ?? ""),
        description: String(body.description ?? ""),
        version: "2026-09-14",
        department: "",
        cron: String(body.cron ?? ""),
        timezone: String(body.timezone ?? ""),
        enabled: true,
        delivery: String(body.delivery_mode ?? "none"),
        model: String(body.model ?? ""),
      });
      return json(
        route,
        { id, manifest: { id }, warnings: [], reconcile: { applied: true } },
        201
      );
    }
    return json(route, {
      agents: [...store.values()].sort((a, b) => a.id.localeCompare(b.id)),
      broken: [{ id: "night-sweep", filename: "night-sweep.yaml", error_type: "ScannerError" }],
      count: store.size,
    });
  });

  await page.route("**/api/bridge/api/agent-manifests/*/*", (route) => {
    const path = new URL(route.request().url()).pathname;
    const id = path.split("/").slice(-2)[0];
    const agent = store.get(id);
    if (!agent) return json(route, { detail: "no such agent" }, 404);
    if (path.endsWith("/run")) return json(route, { id, triggered: { run_id: "r-e2e" } });
    agent.enabled = path.endsWith("/enable");
    return json(route, { id, manifest: {}, warnings: [], reconcile: { applied: true } });
  });

  await page.route("**/api/bridge/api/agent-manifests/*", (route) => {
    const method = route.request().method();
    const path = new URL(route.request().url()).pathname;
    const id = path.split("/").pop() as string;

    if (id === "validate") {
      return json(route, { ok: true, errors: [], warnings: [] });
    }

    const agent = store.get(id);
    if (!agent) return json(route, { detail: "no such agent" }, 404);

    if (method === "PATCH") {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      recorded.patches.push(body);
      if (typeof body.cron === "string") agent.cron = body.cron;
      if (typeof body.timezone === "string") agent.timezone = body.timezone;
      if (typeof body.name === "string") agent.name = body.name;
      agent.version = "2026-09-14b";
      return json(route, {
        id,
        manifest: { ...agent, version: agent.version },
        warnings: [],
        pre_existing: [],
        reconcile: { applied: true },
      });
    }

    if (method === "DELETE") {
      recorded.deletes.push(route.request().postDataJSON() as Record<string, unknown>);
      store.delete(id);
      return json(route, { id, retired: true, reconcile: { applied: true } });
    }

    return json(route, {
      manifest: {
        id: agent.id,
        name: agent.name,
        description: agent.description,
        version: agent.version,
        instruction_file: `agents/${agent.id}.md`,
        model: { primary: agent.model, fallbacks: [] },
        schedule: { cron: agent.cron, timezone: agent.timezone, enabled: agent.enabled },
        delivery: { mode: agent.delivery, channel: "", to: "" },
        tools_allowed: [],
      },
      yaml: `id: ${agent.id}\nname: ${agent.name}\n`,
      instructions: "Do the job named above.",
      validation: { ok: true, errors: [], warnings: [] },
    });
  });

  return recorded;
}

test.describe("Agents › the builder", () => {
  test("creates an agent from three fields, schedules it, then retires it", async ({ page }) => {
    const recorded = await setupMocks(page);
    await page.goto(AGENTS_URL, { waitUntil: "networkidle" });

    // The manifest list, and the bucket of files the engine could not read.
    await expect(page.locator('[data-testid="agent-row-invoice-chaser"]')).toBeVisible({
      timeout: 15000,
    });
    await expect(page.locator('[data-testid="agent-manifests-broken"]')).toContainText(
      "night-sweep.yaml"
    );

    // Three fields, and the id the bridge is about to derive.
    await page.locator('[data-testid="agent-new"]').click();
    await page.locator('[data-testid="agent-field-name"]').fill("Vendor Follow Up");
    await expect(page.locator('[data-testid="agent-derived-id"]')).toContainText(
      "vendor-follow-up"
    );
    await page.locator('[data-testid="agent-field-job"]').fill("Chase vendors who have gone quiet.");
    await page
      .locator('[data-testid="agent-field-instructions"]')
      .fill("Write to any vendor silent for a week.");
    await page.locator('[data-testid="agent-create"]').click();

    await expect(page.locator('[data-testid="agent-panel-result"]')).toContainText(
      "vendor-follow-up"
    );
    expect(recorded.creates).toEqual([
      {
        name: "Vendor Follow Up",
        description: "Chase vendors who have gone quiet.",
        instructions: "Write to any vendor silent for a week.",
      },
    ]);

    // It is in the list, on the bridge's own answer and not on local state.
    await page.locator('[data-testid="agent-cancel"]').click();
    await expect(page.locator('[data-testid="agent-row-vendor-follow-up"]')).toBeVisible();

    // Advanced: give it a schedule, and read back what that cron means.
    await page.locator('[data-testid="agent-open-vendor-follow-up"]').click();
    await expect(page.locator('[data-testid="agent-field-name"]')).toHaveValue("Vendor Follow Up");
    await page.locator('[data-testid="agent-advanced-toggle"]').click();

    // Six fields is what `cron-parser` takes and what the engine's
    // CronTrigger.from_crontab refuses. The preview must not encourage it.
    await page.locator('[data-testid="agent-field-cron"]').fill("* * * * * *");
    await expect(page.locator('[data-testid="agent-cron-preview"]')).toContainText(
      "not a valid schedule"
    );
    await expect(page.locator('[data-testid="agent-cron-next"]')).toHaveCount(0);

    await page.locator('[data-testid="agent-field-cron"]').fill("0 9 * * 1-5");
    await expect(page.locator('[data-testid="agent-cron-preview"]')).toContainText("Monday");
    // No zone chosen yet, so no instant is owed — the engine's own zone is not
    // something this page can read.
    await expect(page.locator('[data-testid="agent-cron-next"]')).toHaveCount(0);
    await expect(page.locator('[data-testid="agent-cron-zone-note"]')).toBeVisible();
    await page.locator('[data-testid="agent-field-timezone"]').selectOption("UTC");
    await expect(page.locator('[data-testid="agent-cron-next"]')).toContainText("UTC");
    await page.locator('[data-testid="agent-save"]').click();

    await expect(page.locator('[data-testid="agent-panel-result"]')).toContainText("2026-09-14b");
    // Only what changed, with the change note the bridge writes to the changelog.
    expect(recorded.patches).toEqual([
      { cron: "0 9 * * 1-5", timezone: "UTC", change: "Edited via the Helm agent builder" },
    ]);
    await page.locator('[data-testid="agent-cancel"]').click();
    await expect(page.locator('[data-testid="agent-row-vendor-follow-up"]')).toContainText(
      "0 9 * * 1-5"
    );

    // Retire: the confirmation is the agent's own id, typed into a real input.
    await page.locator('[data-testid="agent-retire-vendor-follow-up"]').click();
    const confirm = page.locator('[data-testid="agent-retire-confirm-vendor-follow-up"]');
    await expect(confirm).toBeDisabled();
    await page
      .locator('[data-testid="agent-retire-input-vendor-follow-up"]')
      .fill("vendor-follow-up");
    await expect(confirm).toBeEnabled();
    await confirm.click();

    await expect(page.locator('[data-testid="agent-row-vendor-follow-up"]')).toHaveCount(0);
    expect(recorded.deletes).toEqual([{ confirm: "vendor-follow-up" }]);
    await expect(page.locator('[data-testid="agent-manifests-notice"]')).toContainText("retired");
  });

  test("stays usable at phone width", async ({ page }) => {
    await setupMocks(page);
    await page.setViewportSize({ width: 390, height: 780 });
    await page.goto(AGENTS_URL, { waitUntil: "networkidle" });

    const row = page.locator('[data-testid="agent-row-invoice-chaser"]');
    await expect(row).toBeVisible({ timeout: 15000 });

    // The table has actually collapsed into stacked cards here.
    const firstCell = row.locator("> *").first();
    expect(await firstCell.evaluate((el) => getComputedStyle(el).display)).toBe("flex");
    expect(await row.evaluate((el) => getComputedStyle(el).display)).toBe("block");

    // The panel is reachable and the page does not scroll sideways with it open.
    await page.locator('[data-testid="agent-new"]').click();
    await expect(page.locator('[data-testid="agent-panel"]')).toBeVisible();
    await page.locator('[data-testid="agent-advanced-toggle"]').click();
    await expect(page.locator('[data-testid="agent-advanced"]')).toBeVisible();

    // The panel is a full-screen sheet here, not an inline card: the brief asks
    // for it twice, and a fifteen-input drawer inlined into a 390px column is
    // the thing it is asking not to happen.
    const panel = page.locator('[data-testid="agent-panel"]');
    expect(await panel.evaluate((el) => getComputedStyle(el).position)).toBe("fixed");
    const box = await panel.boundingBox();
    expect(box?.width).toBeGreaterThanOrEqual(389);
    expect(box?.height).toBeGreaterThanOrEqual(779);

    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    );
    expect(overflow).toBeLessThanOrEqual(1);

    await page.setViewportSize({ width: 1440, height: 900 });
    expect(await firstCell.evaluate((el) => getComputedStyle(el).display)).toBe("table-cell");
    // And an inline card again above the breakpoint.
    expect(await panel.evaluate((el) => getComputedStyle(el).position)).toBe("static");
  });
  test("saves standing instructions and restores an earlier version", async ({ page }) => {
    await setupMocks(page);
    // The operator's fragment, kept by the mock: every save is a version.
    const versions: Array<{ stamp: string; actor: string; at: string; text: string }> = [
      {
        stamp: "20261120T090000.000000Z",
        actor: "alice",
        at: "2026-11-20T09:00:00+00:00",
        text: "Copy Bob on every reply.",
      },
    ];
    const saves: Array<Record<string, unknown>> = [];
    const base = "**/api/bridge/api/agent-manifests/invoice-chaser/operator-instructions";
    await page.route(base, (route) => {
      if (route.request().method() === "PUT") {
        const body = route.request().postDataJSON() as { text: string; read_stamp: string };
        if (body.read_stamp !== versions[0].stamp) {
          return json(route, { detail: "these standing instructions changed" }, 409);
        }
        saves.push(body);
        const stamp = `20261221T10000${versions.length}.000000Z`;
        versions.unshift({ stamp, actor: "operator", at: "2026-12-21T10:00:00+00:00", text: body.text });
      }
      const { text, at, stamp, actor } = versions[0];
      return json(route, {
        id: "invoice-chaser",
        text,
        updated_at: at,
        read_stamp: stamp,
        last_change: { stamp, actor, at, chars: text.length },
      });
    });
    await page.route(`${base}/history`, (route) =>
      json(route, {
        history: versions.map(({ text, ...entry }) => ({ ...entry, chars: text.length })),
      })
    );
    await page.route(`${base}/history/*`, (route) => {
      const stamp = new URL(route.request().url()).pathname.split("/").pop();
      const version = versions.find((entry) => entry.stamp === stamp);
      return version ? json(route, version) : json(route, { detail: "no such version" }, 404);
    });

    await page.goto(AGENTS_URL, { waitUntil: "networkidle" });
    await page.locator('[data-testid="agent-open-invoice-chaser"]').click({ timeout: 15000 });

    const text = page.locator('[data-testid="standing-instructions-text"]');
    await expect(text).toHaveValue("Copy Bob on every reply.");
    await expect(page.locator('[data-testid="standing-instructions-note"]')).toContainText(
      "next run"
    );
    await text.fill("Copy Bob on every reply.\nNever chase on a Friday.");
    await page.locator('[data-testid="standing-instructions-save"]').click();
    await expect(page.locator('[data-testid="standing-instructions-saved"]')).toBeVisible();

    await page.locator('[data-testid="standing-instructions-history-toggle"]').click();
    const older = page.locator('[data-testid="standing-instructions-version-20261120T090000.000000Z"]');
    await expect(older).toContainText("alice");
    await older.getByRole("button", { name: /compare/i }).click();
    await expect(page.locator('[data-testid="standing-instructions-diff"]')).toContainText(
      "Never chase on a Friday."
    );
    await page.locator('[data-testid="standing-instructions-restore"]').click();
    await expect(text).toHaveValue("Copy Bob on every reply.");
    expect(saves).toEqual([
      {
        text: "Copy Bob on every reply.\nNever chase on a Friday.",
        read_stamp: "20261120T090000.000000Z",
      },
      {
        text: "Copy Bob on every reply.",
        restored_from: "20261120T090000.000000Z",
        read_stamp: "20261221T100001.000000Z",
      },
    ]);

    // Somebody corrects the agent in the chat while this panel is open.
    versions.unshift({
      stamp: "20261222T090000.000000Z",
      actor: "bob",
      at: "2026-12-22T09:00:00+00:00",
      text: "Never chase on a Friday.",
    });
    await text.fill("Sign off as the team.");
    await page.locator('[data-testid="standing-instructions-save"]').click();
    const said = page.locator('[data-testid="standing-instructions-changed"]');
    await expect(said).toContainText("bob");
    await expect(text).toHaveValue("Sign off as the team.");
    expect(saves).toHaveLength(2);
    await page.locator('[data-testid="standing-instructions-show-new"]').click();
    await expect(page.locator('[data-testid="standing-instructions-newer"]')).toContainText(
      "Never chase on a Friday."
    );
    await page.locator('[data-testid="standing-instructions-save"]').click();
    await expect(said).toHaveCount(0);
    expect(versions[0].text).toBe("Sign off as the team.");
  });
});
