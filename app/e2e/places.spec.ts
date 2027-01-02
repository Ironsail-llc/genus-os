/**
 * The five places and Admin, as each kind of person meets them: what they are
 * offered, where every earlier link lands, back and forward, and the canvas
 * beside the chat. The bridge and the session are intercepted.
 */
import { test, expect, type Page, type Route } from "@playwright/test";

const ROOM = "11111111-1111-4111-8111-111111111111";

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

async function signIn(page: Page, role: string) {
  const modelCalls: string[] = [];
  page.on("request", (request) => {
    if (/\/api\/(dashboard\/|chat\/send)/.test(request.url())) modelCalls.push(request.url());
  });
  await page.route("**/api/auth/session", (route) =>
    json(route, {
      user: { id: `u-${role}`, name: "Alice Example", email: "alice@example.com" },
      role,
      tenantId: "test-tenant",
      homeTenantId: "test-tenant",
      rootTenantId: "test-tenant",
      expires: "2099-01-01T00:00:00.000Z",
    }),
  );
  await page.route("**/api/chat/history*", (route) => json(route, { messages: [] }));
  await page.route("**/api/chat/plan/status*", (route) => json(route, { active: false, plan: null }));
  await page.route("**/api/chat/deep/status*", (route) => json(route, { active: false, deep: null }));
  await page.route("**/api/session", (route) => json(route, {}));
  await page.route("**/api/health", (route) =>
    json(route, { status: "ok", services: [{ name: "bridge", status: "healthy" }], timestamp: new Date().toISOString() }),
  );
  await page.route("**/api/actions/execute", (route) => {
    const body = route.request().postDataJSON() as { tool?: string } | null;
    return json(route, {
      data:
        body?.tool === "agent_status"
          ? {
              agents: [
                { agentId: "main", name: "Main", schedule: "hourly", status: "healthy" },
                { agentId: "helper", name: "Helper", schedule: "hourly", status: "failed" },
              ],
            }
          : { tasks: [{ id: "t1", title: "Check the order", status: "REVIEW" }] },
    });
  });
  await page.route("**/api/events/stream*", (route) =>
    route.fulfill({ status: 200, contentType: "text/event-stream", body: "event: ping\ndata: {}\n\n" }),
  );
  await page.route("**/api/bridge/**", (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace("/api/bridge", "");
    if (path === "/api/rooms") {
      return json(route, {
        rooms: [
          {
            id: ROOM, kind: "agent", title: "Weekly sales", agentId: "main", ownerUserId: `u-${role}`,
            paused: false, archived: false, unread: 2, lastActivityAt: "2099-01-01T09:00:00Z",
          },
        ],
      });
    }
    if (path.startsWith("/api/decisions") && ["viewer", "auditor"].includes(role))
      return json(route, { detail: "operator role required" }, 403);
    if (path === "/api/rooms" && role === "auditor") return json(route, { detail: "forbidden" }, 403);
    if (path === "/api/auth/me") return json(route, { id: `u-${role}`, role });
    if (path === "/api/notifications") return json(route, { notifications: [NOTE] });
    if (path === "/api/decisions") {
      return json(route, {
        decisions: [], total: 0, groups: [], scope: "tenant",
        counts: { open: 0, mine: 0, unassigned: 0, overdue: 0, expired: 0, practice: 0 },
      });
    }
    if (path === "/api/runs") {
      return json(route, [
        { id: "r1", agent_id: "helper", status: "failed", trigger_type: "cron", started_at: new Date().toISOString() },
      ]);
    }
    return json(route, { detail: "not found" }, 404);
  });
  return modelCalls;
}

const NOTE = {
  id: "11111111-0000-4000-8000-000000000001", fromAgent: "main", notificationType: "info", subject: "New edition",
  body: "", metadata: {}, readAt: null, createdAt: "2026-12-30T10:00:00Z",
};
const offered = (page: Page) => page.getByTestId("sidebar").locator('[data-testid^="nav-"]').allTextContents();
const tabs = (page: Page, place: string) =>
  page.getByRole("navigation", { name: place, exact: true }).locator('[data-testid^="tab-"]').allTextContents();
const plain = (labels: string[]) => labels.map((label) => label.replace(/\d+$/, ""));
const title = (page: Page) => page.getByTestId("header-title").filter({ visible: true });

test.describe("places by role", () => {
  for (const role of ["owner", "admin"]) {
    test(`an ${role} has every place, with the system screens under Admin`, async ({ page }) => {
      await signIn(page, role);
      await page.goto("/", { waitUntil: "networkidle" });
      await expect(page.getByTestId("nav-admin")).toBeVisible();
      expect(plain(await offered(page))).toEqual(["Assistant", "Agent chat", "Inbox", "Work", "Records", "Agents", "Admin"]);

      await page.getByTestId("nav-admin").click();
      await expect(page.getByTestId("tab-settings")).toBeVisible();
      expect(await tabs(page, "Admin")).toEqual([
        "Runs", "Fleet", "Memory", "Audit", "Logs", "Health", "Settings",
      ]);
      await page.getByTestId("nav-records").click();
      await expect(page.getByTestId("tab-knowledge")).toBeVisible();
      await page.getByTestId("nav-work").click();
      await expect(page.getByTestId("tab-views")).toBeVisible();
      expect(plain(await tabs(page, "Work"))).toEqual(["Workspaces", "Tasks", "Goals", "Sales", "Saved views"]);
    });
  }

  for (const role of ["member", "viewer"]) {
    test(`a ${role} is offered no system screen, and the app asks for nothing they are refused`, async ({ page }) => {
      const refused: string[] = [];
      page.on("request", (request) => {
        const { pathname } = new URL(request.url());
        if (role === "viewer" && pathname.startsWith("/api/bridge/api/decisions")) refused.push(pathname);
        if (/^\/api\/bridge\/api\/(agent-manifests|models|runs|fleet|automations|installed-agents|plugins|health\/system|audit|settings)\b/.test(pathname))
          refused.push(pathname);
      });
      await signIn(page, role);
      await page.goto("/", { waitUntil: "networkidle" });
      await expect(page.getByTestId("nav-records")).toBeVisible();
      // A viewer may write nothing, so the Assistant is not theirs to use.
      const own = role === "viewer" ? [] : ["Assistant"];
      expect(plain(await offered(page))).toEqual([...own, "Agent chat", "Inbox", "Work", "Records", "Agents"]);
      for (const place of ["inbox", "work", "records", "agents"]) await page.getByTestId(`nav-${place}`).click();
      await expect(page.getByTestId("agents-view")).toBeVisible();
      // Only an owner or admin can approve a task, so nobody else is told to.
      await expect(page.getByTestId("badge-work")).toHaveCount(0);
      await page.getByTestId("nav-inbox").click();
      await expect(page.getByTestId("inbox-notifications")).toContainText("New edition");
      await expect(page.getByTestId("inbox-search")).toHaveCount(role === "viewer" ? 0 : 1);
      await expect(page.getByTestId("inbox-restricted")).toHaveCount(0);
      // One tab is no choice, so no bar is drawn.
      expect(await tabs(page, "Agents")).toEqual([]);
      await page.waitForLoadState("networkidle");
      await page.goto("/?v=admin", { waitUntil: "networkidle" });
      await expect(page.getByTestId("place-no-access")).toContainText("You don't have access to this");
      expect(refused).toEqual([]);

      await page.keyboard.press("ControlOrMeta+k");
      await page.getByTestId("command-input").fill("settings");
      await expect(page.getByText("No matching commands.")).toBeVisible();
    });
  }

  test("an auditor also has Audit and Logs, and no Settings", async ({ page }) => {
    await signIn(page, "auditor");
    await page.goto("/?v=admin", { waitUntil: "networkidle" });
    await expect(page.getByTestId("tab-audit")).toBeVisible();
    await expect(page.getByTestId("tab-logs")).toBeVisible();
    await expect(page.getByTestId("tab-settings")).toHaveCount(0);
    // Workspaces refuse an auditor: Work is the tasks, with no choice of tabs.
    await page.getByTestId("nav-work").click();
    await expect(page.getByTestId("work-tasks")).toBeVisible();
    expect(await tabs(page, "Work")).toEqual([]);
  });

  test("a member following a link to an owner's screen is told so", async ({ page }) => {
    await signIn(page, "member");
    await page.goto("/?v=goals", { waitUntil: "networkidle" });
    await expect(page.getByTestId("work-no-access")).toContainText("You don't have access to this");
    await page.getByTestId("nav-records").click();
    await expect(page.getByTestId("tab-people")).toHaveAttribute("aria-current", "page");
    expect(await tabs(page, "Records")).toEqual(["People", "Companies"]);
  });

  test("each place draws one tab bar and one title", async ({ page }) => {
    await signIn(page, "owner");
    await page.goto("/", { waitUntil: "networkidle" });
    for (const [place, name] of [["work", "Work"], ["records", "Records"], ["agents", "Agents"], ["admin", "Admin"]]) {
      await page.getByTestId(`nav-${place}`).click();
      await expect(page.locator('[data-testid^="tab-"][aria-current="page"]').filter({ visible: true })).toHaveCount(1, { timeout: 15000 });
      await expect(title(page)).toHaveText(name);
      // A screen keeps its heading for a screen reader; only the header draws one.
      await expect(page.locator('[data-testid="page-header"] h2:not(.sr-only)').filter({ visible: true })).toHaveCount(0);
    }
  });
});

test.describe("addresses", () => {
  for (const [old, address, name] of [
    ["?v=dashboard", "?v=chat", "Agent chat"],
    ["?v=tasks", "?v=work&tab=tasks", "Work"],
    ["?v=knowledge", "?v=records&tab=knowledge", "Records"],
    ["?v=workflows", "?v=agents&tab=automations", "Agents"],
    ["?v=fleet", "?v=admin&tab=fleet", "Admin"],
    ["?v=settings&s=flags", "?v=admin&s=flags&tab=settings", "Admin"],
    [`?v=chat&room=${ROOM}`, `?v=work&room=${ROOM}`, "Work"],
    ["?v=no-such-place", "", "Agent chat"],
  ]) {
    test(`${old} lands on ${name}`, async ({ page }) => {
      await signIn(page, "owner");
      await page.goto(`/${old}`, { waitUntil: "networkidle" });
      await expect(title(page)).toHaveText(name);
      if (address) await expect.poll(() => new URL(page.url()).search).toBe(address);
    });
  }

  test("back and forward follow places and tabs", async ({ page }) => {
    await signIn(page, "owner");
    await page.goto("/", { waitUntil: "networkidle" });
    await page.getByTestId("nav-work").click();
    await page.getByTestId("tab-tasks").click();
    await page.getByTestId("nav-agents").click();
    await expect(title(page)).toHaveText("Agents");
    await page.goBack();
    await expect(page.getByTestId("tab-tasks")).toHaveAttribute("aria-current", "page");
    await page.goBack();
    await expect(page.getByTestId("tab-workspaces")).toHaveAttribute("aria-current", "page");
    await page.goBack();
    await expect(title(page)).toHaveText("Agent chat");
    await page.goForward();
    await page.goForward();
    await expect(page.getByTestId("tab-tasks")).toHaveAttribute("aria-current", "page");
  });
});

test.describe("chat and its canvas", () => {
  for (const width of [390, 820, 1440]) {
    test(`the page the server sends is the page the browser draws, at ${width}px`, async ({ page }) => {
      const problems: string[] = [];
      page.on("pageerror", (error) => problems.push(error.message));
      page.on("console", (message) => {
        if (message.type() === "error" && /hydrat|Minified React error/i.test(message.text())) problems.push(message.text());
      });
      await page.setViewportSize({ width, height: 844 });
      await signIn(page, "owner");
      for (const address of ["/", "/?v=work", "/?v=records"]) await page.goto(address, { waitUntil: "networkidle" });
      expect(problems).toEqual([]);
    });
  }

  test("a phone opens Chat on the same Today as the desktop", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await signIn(page, "owner");
    await page.goto("/", { waitUntil: "networkidle" });
    const landing = page.getByTestId("chat-landing");
    await expect(landing).toContainText("What needs you today");
    await expect(landing.getByTestId("today-needs-you")).toContainText("1 task to review");
    await expect(landing.getByTestId("today-workspaces")).toContainText("Weekly sales");
    await expect(landing.getByTestId("today-agents")).toContainText("Helper");
    await expect(page.getByTestId("today")).toHaveCount(1);
    // Read from its top, not from where a conversation would end.
    await expect(page.getByTestId("today-greeting")).toBeInViewport();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: test.info().outputPath("phone.png") });
  });

  test("a workspace opened by its link takes no focus; one opened from the list puts it on the way back", async ({ page }) => {
    await signIn(page, "owner");
    await page.goto(`/?v=work&room=${ROOM}`, { waitUntil: "networkidle" });
    const back = page.getByRole("button", { name: "Back to workspaces" });
    await expect(back).toBeVisible();
    await expect(back).not.toBeFocused();
    await back.click();
    await page.getByTestId(`workspace-${ROOM}`).press("Enter");
    await expect(back).toBeFocused();
  });

  test("opens on Today without a model call, and leads to what it lists", async ({ page }) => {
    const modelCalls = await signIn(page, "owner");
    await page.goto("/", { waitUntil: "networkidle" });
    await expect(page.getByTestId("today-needs-you")).toContainText("1 task to review");
    await expect(page.getByTestId("today-workspaces")).toContainText("Weekly sales");
    await expect(page.getByTestId("today-agents")).toContainText("Helper");
    expect(modelCalls).toEqual([]);

    // The canvas is a container a view can measure, and never scrolls sideways.
    const canvas = page.getByTestId("canvas-panel");
    expect(await canvas.evaluate((el) => getComputedStyle(el).containerType)).toBe("inline-size");
    expect(await canvas.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);

    await page.getByTestId("today-workspaces").getByText("Weekly sales").click();
    await expect(title(page)).toHaveText("Work");
  });

  test("what is typed survives collapsing the canvas and visiting another place", async ({ page }) => {
    await signIn(page, "owner");
    await page.goto("/", { waitUntil: "networkidle" });
    await page.getByTestId("chat-input").fill("half a thought");
    await page.getByTestId("canvas-rail-toggle").click();
    await expect(page.getByTestId("canvas-panel")).toHaveCount(0);
    await page.getByTestId("nav-agents").click();
    await page.getByTestId("nav-chat").click();
    await expect(page.getByTestId("chat-input")).toHaveValue("half a thought");
  });
});

test.describe("agents", () => {
  for (const [width, beside] of [[1700, true], [1280, false]] as const) {
    test(`an agent's activity sits ${beside ? "beside" : "over"} the team at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await signIn(page, "owner");
      await page.goto("/?v=agents", { waitUntil: "networkidle" });
      await page.getByTestId("agent-activity-helper").click();
      const panel = page.getByTestId("detail-panel");
      await expect(panel.getByTestId("agent-run-r1")).toBeVisible();
      await expect(page.getByTestId("agent-activity-helper")).toBeVisible({ visible: beside });

      await panel.getByRole("button", { name: "Back" }).click();
      await expect(page.getByTestId("agent-activity-helper")).toBeFocused();
    });
  }
});

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("every place is one tap away, and nothing scrolls sideways", async ({ page }) => {
    await signIn(page, "owner");
    await page.goto("/", { waitUntil: "networkidle" });
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    for (const place of ["inbox", "work", "records", "agents", "admin", "chat"]) {
      await page.getByTestId(`mobile-tab-${place}`).click();
      await expect(page.getByTestId(`mobile-tab-${place}`)).toHaveAttribute("aria-current", "page");
      expect(await overflow(), place).toBeLessThanOrEqual(0);
    }
  });

  test("the chat and the canvas take turns at full width", async ({ page }) => {
    await signIn(page, "member");
    await page.goto("/", { waitUntil: "networkidle" });
    await page.getByTestId("chat-input").fill("half a thought");
    await page.getByTestId("chat-face-canvas").click();
    await expect(page.getByTestId("today-panel")).toBeVisible();
    expect((await page.getByTestId("canvas-panel").boundingBox())!.width).toBe(390);
    await expect(page.getByTestId("chat-input")).not.toBeVisible();
    await page.getByTestId("chat-face-chat").click();
    await expect(page.getByTestId("chat-input")).toHaveValue("half a thought");
  });
});
