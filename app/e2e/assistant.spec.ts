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

  await page.route("**/api/auth/session", (route) =>
    json(route, {
      user: { id: "u-alice", name: "Alice Example", email: "alice@example.com" },
      role: "member", tenantId: "test-tenant", homeTenantId: "test-tenant", rootTenantId: "test-tenant",
      expires: "2099-01-01T00:00:00.000Z",
    }),
  );
  await page.route("**/api/events/stream*", (route) => events(route, ["ping", {}]));
  await page.route("**/api/health", (route) => json(route, { status: "ok", services: [] }));
  await page.route("**/api/bridge/**", (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const [, kind, id, rest] = url.pathname.replace("/api/bridge/api/assistant", "").split("/");
    if (!url.pathname.includes("/api/assistant/")) return json(route, {}, 404);
    if (kind === "projects") return json(route, { projects: [{ id: PROJECT, name: "Handbook", instructions: "Be brief." }] });
    if (kind === "prompts") return json(route, { prompts: [] });
    if (kind === "chats" && !id && request.method() === "POST") {
      const made = { ...chats[0], id: NEW, title: "" };
      chats.unshift(made);
      messages[NEW] = [];
      return json(route, made, 201);
    }
    if (kind === "chats" && !id) return json(route, { chats: url.searchParams.has("projectId") ? [] : chats, hasMore: false });
    const chat = chats.find((c) => c.id === id);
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
