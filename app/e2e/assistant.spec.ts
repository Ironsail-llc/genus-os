/**
 * The Assistant, as one person meets it: a question and its answer, two chats
 * that stay apart, the list, a project, and a phone. The bridge and the session
 * are intercepted.
 */
import { test, expect, type Page, type Route } from "@playwright/test";

const ORDERS = "aaaaaaaa-1111-4111-8111-111111111111";
const PRICES = "bbbbbbbb-1111-4111-8111-111111111111";
const NEW = "cccccccc-1111-4111-8111-111111111111";
const PROJECT = "dddddddd-1111-4111-8111-111111111111";

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
const events = (route: Route, ...all: Array<[string, unknown]>) =>
  route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    body: all.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join(""),
  });

/** The dashboard's own streamed routes; the bridge has others that end the same way. */
const own = (what: string) => (url: URL) => new RegExp(`^/api/assistant/chats/[^/]+/${what}$`).test(url.pathname);

interface Said {
  id: number;
  role: "user" | "assistant";
  content: string;
  failed?: "model_unavailable" | "error";
}

async function open(page: Page, path: string) {
  const chats = [
    { id: ORDERS, title: "Late orders", projectId: null, archived: false, lastMessageAt: new Date().toISOString() },
    { id: PRICES, title: "Price sheet", projectId: null, archived: false, lastMessageAt: "2020-01-01T09:00:00Z" },
  ];
  const messages: Record<string, Said[]> = {
    [ORDERS]: [{ id: 1, role: "user", content: "Which orders are late?" }, { id: 2, role: "assistant", content: "**Three** are late." }],
    [PRICES]: [{ id: 3, role: "user", content: "What does ink cost?" }, { id: 4, role: "assistant", content: "Twelve." }],
  };
  let asked: Said | null = null;
  const prompts: Array<{ id: string; title: string; body: string }> = [];
  let connected = false;
  const tracker = () => ({
    connector: "tracker", name: "Tracker", state: connected ? "connected" : "not_connected",
    accountLabel: connected ? "alice@example.com" : null, scopes: [], connectedAt: null,
  });

  await page.route("**/api/auth/session", (route) =>
    json(route, {
      user: { id: "u-alice", name: "Alice Example", email: "alice@example.com" },
      role: "member", tenantId: "test-tenant", homeTenantId: "test-tenant", rootTenantId: "test-tenant",
      expires: "2099-01-01T00:00:00.000Z",
    }),
  );
  await page.route("**/api/events/stream*", (route) => events(route, ["ping", {}]));
  await page.route("**/api/health", (route) => json(route, { status: "ok", services: [] }));
  const projects = [{ id: PROJECT, name: "Handbook", instructions: "Be brief." }];
  await page.route("**/api/bridge/**", (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const [, kind, id, rest] = url.pathname.replace("/api/bridge/api/assistant", "").split("/");
    if (url.pathname.endsWith("/api/connections/callback")) {
      connected = url.searchParams.get("code") === "c1" && url.searchParams.get("state") === "s1";
      return connected
        ? json(route, { connection: tracker() })
        : json(route, { detail: { error: "sign_in_refused", message: "That sign-in has expired. Start again." } }, 400);
    }
    if (url.pathname.endsWith("/api/connections")) return json(route, { connections: [tracker()] });
    if (!url.pathname.includes("/api/assistant/")) return json(route, {}, 404);
    if (kind === "projects" && request.method() === "POST") {
      projects.push({ id: "cccccccc-3333-4333-8333-333333333333", name: (request.postDataJSON() as { name: string }).name, instructions: "" });
      return json(route, projects.at(-1), 201);
    }
    if (kind === "projects") return json(route, { projects });
    if (kind === "prompts" && request.method() === "POST") {
      const made = { id: "p1", ...(request.postDataJSON() as { title: string; body: string }) };
      prompts.push(made);
      return json(route, made, 201);
    }
    if (kind === "prompts") return json(route, { prompts });
    if (kind === "preferences") return json(route, { instructions: "", confirmChanges: true });
    if (kind === "activity") return json(route, { activity: [] });
    if (kind === "chats" && !id && request.method() === "POST") {
      const made = { ...chats[0], id: NEW, title: "" };
      chats.unshift(made);
      messages[NEW] = [];
      return json(route, made, 201);
    }
    if (kind === "chats" && !id) return json(route, { chats: url.searchParams.has("projectId") ? [] : chats, hasMore: false });
    const chat = chats.find((c) => c.id === id);
    if (chat && request.method() === "DELETE") {
      chats.splice(chats.indexOf(chat), 1);
      return route.fulfill({ status: 204 });
    }
    return chat
      ? json(route, rest === "messages" ? { messages: messages[id], hasMore: false } : chat)
      : json(route, { detail: { error: "not_found", message: "That is not here.", field: null } }, 404);
  });
  await page.route(own("messages"), (route) => {
    const id = new URL(route.request().url()).pathname.split("/")[4];
    asked = { id: 10, role: "user", content: (route.request().postDataJSON() as { content: string }).content };
    messages[id].push(asked);
    return events(route, ["turn", { chatId: id, message: asked }]);
  });
  await page.route(own("stream"), (route) => {
    if (!asked) return events(route, ["idle", {}]);
    const id = new URL(route.request().url()).pathname.split("/")[4];
    const message = asked;
    asked = null;
    messages[id].push({ id: 11, role: "assistant", content: "Order 1042 is late." });
    return events(
      route,
      ["turn", { chatId: id, message }],
      ["delta", { text: "Order 1042 " }],
      ["delta", { text: "is late." }],
      ["done", { text: "Order 1042 is late.", status: "completed", messageId: 11 }],
    );
  });
  await page.goto(path);
}

test("a question becomes a chat, with its answer, that a reload keeps", async ({ page }) => {
  await open(page, "/?v=assistant");
  await expect(page.getByRole("heading", { name: "What do you need done, Alice?" })).toBeVisible();
  await page.getByRole("textbox", { name: "Message" }).fill("Which one is late?");
  await page.keyboard.press("Enter");
  await expect(page.getByText("Order 1042 is late.")).toHaveCount(1);
  await expect(page).toHaveURL(new RegExp(`v=assistant&chat=${NEW}`));
  await expect(page.getByRole("textbox", { name: "Message" })).toBeFocused();
  await page.reload();
  await expect(page.getByText("Order 1042 is late.")).toHaveCount(1);
});

for (const width of [1440, 390]) {
  test(`a model that is down is said, and the answer is asked for again in its place, at ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await open(page, "/?v=assistant");
    await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();
    const down = "The AI model is not answering right now. Your question is saved. Try again in a few minutes.";
    const question: Said = { id: 1, role: "user", content: "Which orders are late?" };
    let answer: Said = { id: 2, role: "assistant", content: down, failed: "model_unavailable" };
    let asked = 0;
    await page.route(`**/api/bridge/api/assistant/chats/${ORDERS}/messages*`, (route) => json(route, { messages: [question, answer], hasMore: false }));
    await page.route(own("messages/2/retry"), (route) => {
      asked += 1;
      return events(route, ["turn", { chatId: ORDERS, message: question, replaces: 2 }]);
    });
    await page.route(own("stream"), (route) => {
      if (!asked || !answer.failed) return events(route, ["idle", {}]);
      answer = { id: 2, role: "assistant", content: "Order 1042 is late." };
      return events(
        route,
        ["turn", { chatId: ORDERS, message: question, replaces: 2 }],
        ["model_waiting", { event: "model_waiting", seconds: 1 }],
        ["delta", { text: answer.content }],
        ["done", { text: answer.content, status: "completed", messageId: 2 }],
      );
    });
    await page.goto(`/?v=assistant&chat=${ORDERS}`);
    const notice = page.getByRole("alert").filter({ hasText: down });
    await expect(notice).toBeVisible();
    await notice.getByRole("button", { name: "Ask again" }).click();
    await expect(page.getByText("Order 1042 is late.")).toHaveCount(1);
    await expect(page.getByText(down)).toHaveCount(0);
    await expect(page.getByText(question.content)).toHaveCount(1);
    await page.reload();
    await expect(page.getByText("Order 1042 is late.")).toHaveCount(1);
    await expect(page.getByRole("button", { name: "Ask again" })).toHaveCount(0);
    expect(asked).toBe(1);
  });
}

test("two chats stay apart, and Back returns to the first", async ({ page }) => {
  await open(page, `/?v=assistant&chat=${ORDERS}`);
  await expect(page.getByText("Which orders are late?")).toBeVisible();
  await page.getByRole("link", { name: "Price sheet" }).click();
  await expect(page.getByText("What does ink cost?")).toBeVisible();
  await expect(page.getByText("Which orders are late?")).toHaveCount(0);
  await page.goBack();
  await expect(page.getByText("Which orders are late?")).toBeVisible();
});

test("the Assistant comes first, and Agent chat is where Chat was", async ({ page }) => {
  await open(page, "/?v=assistant");
  const places = page.locator('[data-testid^="nav-"]');
  await expect(places.nth(0)).toHaveText("Assistant");
  await expect(places.nth(1)).toHaveText("Agent chat");
  await places.nth(1).click();
  await expect(page).toHaveURL(/v=chat/);
});

test("a chat that is not there says so", async ({ page }) => {
  await open(page, `/?v=assistant&chat=${NEW}`);
  await expect(page.getByRole("heading", { name: "This chat is not here" })).toBeVisible();
});

test("on a phone the list opens over the chat, and nothing runs off the side", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, `/?v=assistant&chat=${ORDERS}`);
  await expect(page.getByRole("heading", { name: "Late orders" })).toBeVisible();
  await page.getByRole("button", { name: "Your chats" }).click();
  await page.getByRole("link", { name: "Handbook" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "How to work here" })).toHaveValue("Be brief.");
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
});

for (const width of [1440, 390]) {
  test.describe(`at ${width}px`, () => {
    test.use({ viewport: { width, height: 844 } });

    test("coming back from an app finishes the sign-in and leaves nothing of it behind", async ({ page }) => {
      const asked: string[] = [];
      page.on("request", (request) => {
        const referrer = request.headers().referer ?? "";
        expect(referrer).not.toContain("code=");
        if (request.url().includes("code=c1")) asked.push(new URL(request.url()).pathname);
      });
      await open(page, "/connections/callback?state=s1&code=c1");
      await expect(page.getByText("Tracker is connected.")).toBeVisible();
      await expect(page.getByText("Signed in as alice@example.com")).toBeVisible();
      expect(new URL(page.url()).pathname + new URL(page.url()).search).toBe("/account/connections");
      // The page itself, and the one call that finishes it.
      expect(asked).toEqual(["/connections/callback", "/api/bridge/api/connections/callback"]);
      await page.reload();
      await expect(page.getByRole("heading", { name: "Your accounts" })).toBeVisible();
      expect(asked).toHaveLength(2);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
    });

    test("deleting the open chat asks first, then leads to the opening screen", async ({ page }) => {
      await open(page, `/?v=assistant&chat=${ORDERS}`);
      await expect(page.getByText("Which orders are late?")).toBeVisible();
      if (width < 500) await page.getByRole("button", { name: "Your chats" }).click();
      await page.getByRole("link", { name: "Late orders" }).hover();
      await page.getByRole("button", { name: "Options for Late orders" }).click();
      await page.getByRole("menuitem", { name: "Delete" }).click();
      const ask = page.getByRole("alertdialog", { name: "Delete Late orders?" });
      await expect(ask.getByText("This cannot be undone.")).toBeVisible();
      await ask.getByRole("button", { name: "Delete" }).click();
      await expect(page.getByRole("heading", { name: "What do you need done, Alice?" })).toBeVisible();
      await expect(page).toHaveURL(/\?v=assistant$/);
      if (width < 500) await page.getByRole("button", { name: "Your chats" }).click();
      await expect(page.getByRole("link", { name: "Price sheet" })).toBeVisible();
      await expect(page.getByRole("link", { name: "Late orders" })).toHaveCount(0);
    });

    test("a project made with Enter opens, and asks for no second name", async ({ page }) => {
      await open(page, "/?v=assistant");
      if (width < 500) await page.getByRole("button", { name: "Your chats" }).click();
      await page.getByRole("button", { name: "New project" }).click();
      await page.getByRole("textbox", { name: "Project name" }).fill("Stock take");
      await page.keyboard.press("Enter");
      await expect(page.getByRole("heading", { level: 1, name: "Stock take" })).toBeVisible();
      if (width < 500) await page.getByRole("button", { name: "Your chats" }).click();
      await expect(page.getByRole("link", { name: "Stock take" })).toBeVisible();
      await expect(page.getByRole("textbox", { name: "Project name" })).toHaveCount(0);
    });

    test("a prompt is saved, offered, and put in the message box", async ({ page }) => {
      await open(page, "/?v=assistant");
      await page.getByRole("button", { name: "Saved prompts" }).click();
      await page.getByRole("button", { name: "New prompt" }).click();
      await page.getByRole("textbox", { name: "Name" }).fill("Chase it");
      await page.getByRole("textbox", { name: "What it puts in the message box" }).fill("Chase this");
      await page.getByRole("button", { name: "Save" }).click();
      await page.getByRole("button", { name: "Close" }).click();
      await page.getByRole("button", { name: "Chase it", exact: true }).click();
      await expect(page.getByRole("textbox", { name: "Message" })).toHaveValue("Chase this");
      await expect(page.getByRole("textbox", { name: "Message" })).toBeFocused();
    });
  });
}
