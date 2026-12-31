/**
 * A view in the chat: drawn on the canvas, worked in by hand, changed in place
 * by the assistant. The bridge is a stand-in; see the note in
 * playwright.config.ts.
 */
import { test, expect, type Page } from "@playwright/test";

const STATUS = [
  { value: "TODO", label: "To do" },
  { value: "IN_PROGRESS", label: "In progress" },
  { value: "DONE", label: "Done" },
];
const NAMES = ["Draft the quarterly summary", "Call the supplier", "Review the new contract", "Book the venue", "Update the price list"];

const LINKED = "22222222-2222-4222-8222-222222222222";

interface Task { id: string; title: string; status: string; owner: string; due_at: string; rev: number }

async function setup(page: Page) {
  const tasks: Task[] = Array.from({ length: 30 }, (_, i) => ({
    id: `t${i}`,
    title: `${NAMES[i % NAMES.length]} ${i + 1}`,
    status: STATUS[i % 2].value,
    owner: "sample-agent",
    due_at: `2026-03-${String((i % 28) + 1).padStart(2, "0")}T00:00:00+00:00`,
    rev: 1,
  }));
  const sent: { chat: Record<string, unknown>[]; actions: Record<string, unknown>[] } = { chat: [], actions: [] };
  let rev = 1;
  const params = () => ({
    filters: rev > 1 ? [{ field: "status", op: "eq", value: "IN_PROGRESS" }] : [],
    sort: [], search: "", limit: 50, offset: 0,
  });
  const view = () => ({
    id: "v1", title: rev > 1 ? "Tasks in progress" : "All tasks", visibility: "private", state: "draft", rev,
    ownerId: "u", ownerName: "Sample", mine: true, canEdit: true, canSave: true,
    createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-01T00:00:00Z", link: "",
    spec: {
      version: 1, title: "All tasks",
      blocks: [
        { id: "b2", component: "render_metric_card", source: { name: "tasks", params: params() }, props: { title: "Tasks" } },
        { id: "b1", component: "render_data_table", source: { name: "tasks", params: params() }, props: {} },
      ],
    },
  });
  const json = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });

  await page.route("**/api/chat/history*", (r) => r.fulfill(json({ messages: [] })));
  await page.route("**/api/chat/plan/status*", (r) => r.fulfill(json({ active: false, plan: null })));
  await page.route("**/api/chat/deep/status*", (r) => r.fulfill(json({ active: false, deep: null })));
  await page.route("**/api/health", (r) => r.fulfill(json({ status: "ok", services: [], timestamp: "2026-01-01T00:00:00Z" })));
  await page.route("**/api/actions/execute", (r) => r.fulfill(json({ data: { tasks: [], agents: [] } })));
  await page.route("**/api/events/stream*", (r) => r.abort());
  await page.route("**/api/chat/send", (r) => {
    sent.chat.push(r.request().postDataJSON());
    if (sent.chat.length > 1) rev = 2;
    const events = [
      ["view", { view_id: "v1", rev, title: view().title }],
      ["done", { text: "Here they are." }],
    ];
    return r.fulfill({ status: 200, contentType: "text/event-stream", body: events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join("") });
  });
  await page.route("**/api/bridge/api/views/" + LINKED, (r) => r.fulfill(json(view())));
  await page.route("**/api/bridge/api/views/v1", (r) => r.fulfill(json(view())));
  await page.route("**/api/bridge/api/views/action", (r) => {
    const body = r.request().postDataJSON();
    sent.actions.push(body);
    const task = tasks.find((t) => t.id === body.target.id)!;
    if (body.action === "task.complete") task.status = "DONE";
    else Object.assign(task, body.input);
    task.rev++;
    return r.fulfill(json({ ok: true, target: body.target, message: "Saved" }));
  });
  await page.route("**/api/bridge/api/views/query", (r) => {
    const { params: p } = r.request().postDataJSON();
    const rows = tasks.filter((t) =>
      (p.filters ?? []).every((f: { field: keyof Task; value: unknown }) => t[f.field] === f.value) &&
      t.title.toLowerCase().includes((p.search ?? "").toLowerCase()));
    return r.fulfill(json({
      source: "tasks",
      columns: [
        { key: "title", label: "Title", type: "text", sortable: true, filterable: true, edit: { action: "task.update", input: "title" } },
        { key: "status", label: "Status", type: "badge", sortable: true, filterable: true, options: STATUS },
        { key: "owner", label: "Owner", type: "text", sortable: true, filterable: true },
        { key: "due_at", label: "Due", type: "date", sortable: true, filterable: true },
      ],
      defaultColumns: ["title", "status", "owner", "due_at"], titleField: "title", dateField: "due_at", total: rows.length,
      rows: rows.map((t) => ({ ref: { type: "task", id: t.id }, rev: t.rev, cells: { ...t } })),
      actions: [
        { id: "task.complete", label: "Complete", style: "primary", when: { field: "status", in: ["TODO", "IN_PROGRESS"] },
          input: [{ key: "note", label: "Note", type: "text", required: false, clearable: true, multiline: true }],
          confirm: { title: "Complete this task?", body: "It moves to Done.", button: "Complete" } },
        { id: "task.update", label: "Edit", style: "secondary", when: null, confirm: null,
          input: [{ key: "title", label: "Title", type: "text", required: false, clearable: false, multiline: false }] },
      ],
    }));
  });
  return sent;
}

async function say(page: Page, text: string) {
  const send = page.getByTestId("send-button");
  // The shell draws its desktop layout first and then a phone's, with a new
  // message box. On a slow machine the text can land in the first one.
  await expect(async () => {
    await page.getByTestId("chat-input").fill("");
    await page.getByTestId("chat-input").fill(text);
    await expect(send).toBeEnabled({ timeout: 1_000 });
  }).toPass();
  await send.click();
}

const noSideScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

test("a view beside the chat is worked in and changed in place", async ({ page }) => {
  const sent = await setup(page);
  await page.goto("/");
  await say(page, "show my tasks");
  const canvas = page.getByTestId("canvas-panel");
  await expect(canvas.getByTestId("view-pane")).toBeVisible({ timeout: 20_000 });

  // The chat leaves the canvas too little for both, so details cover the list.
  await canvas.getByRole("checkbox", { name: "Select Call the supplier 2", exact: true }).check();
  const blocks = canvas.getByTestId("view-blocks");
  await blocks.evaluate((el) => { el.scrollTop = 300; });
  const before = await blocks.evaluate((el) => el.scrollTop);
  expect(before).toBeGreaterThan(0);
  await page.screenshot({ path: test.info().outputPath("wide-list.png") });
  await canvas.getByRole("button", { name: /^Book the venue 9$/ }).click();
  await expect(canvas.getByTestId("record-panel")).toHaveAttribute("data-covering", "true");
  await page.screenshot({ path: test.info().outputPath("wide-detail.png") });
  await canvas.getByRole("button", { name: "Back" }).click();
  await expect(canvas.getByTestId("record-panel")).toHaveCount(0);
  expect(await blocks.evaluate((el) => el.scrollTop)).toBe(before);
  await expect(canvas.getByRole("checkbox", { name: "Select Call the supplier 2", exact: true })).toBeChecked();

  // The next message says what is selected, and the view changes where it is.
  await say(page, "only what is in progress");
  await expect(canvas.getByRole("heading", { name: "Tasks in progress" })).toBeVisible();
  await expect(canvas.getByRole("button", { name: "Remove filter: Status is In progress" })).toBeVisible();
  expect(sent.chat[1].ui_context).toEqual({ place: "chat", viewId: "v1", selection: [{ type: "task", id: "t1" }] });

  // An action asks first, in the server's words, and the list is read again.
  await canvas.getByTestId("selection-bar").getByRole("button", { name: "Complete" }).click();
  await expect(page.getByRole("dialog")).toContainText("Complete this task?");
  await page.screenshot({ path: test.info().outputPath("wide-confirm.png") });
  expect(sent.actions).toHaveLength(0);
  await page.getByRole("dialog").getByRole("button", { name: "Complete" }).click();
  await expect(canvas.getByRole("button", { name: "Call the supplier 2", exact: true })).toHaveCount(0);
  expect(sent.actions).toEqual([{ action: "task.complete", target: { type: "task", id: "t1" }, input: {}, expectedRev: 1 }]);
});

test("details stand beside the list when there is room", async ({ page }) => {
  await page.setViewportSize({ width: 1800, height: 1000 });
  await setup(page);
  await page.goto("/");
  await say(page, "show my tasks");
  const canvas = page.getByTestId("canvas-panel");
  await canvas.getByRole("button", { name: "Draft the quarterly summary 1", exact: true }).click({ timeout: 20_000 });
  await expect(canvas.getByTestId("record-panel")).toHaveAttribute("data-covering", "false");
  const list = await canvas.getByTestId("view-blocks").boundingBox();
  expect(list!.width).toBeGreaterThanOrEqual(560);
  await page.screenshot({ path: test.info().outputPath("beside.png") });
});

test("on a phone the view takes the screen, and Chat goes back", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await setup(page);
  await page.goto("/");
  await say(page, "show my tasks");
  const pane = page.getByTestId("view-pane");
  await expect(pane.getByRole("button", { name: "Call the supplier 2", exact: true })).toBeVisible({ timeout: 20_000 });
  await page.getByTestId("chat-face-chat").click();
  await page.getByTestId("shown-view").click();
  await expect(pane).toBeVisible();
  await page.screenshot({ path: test.info().outputPath("phone-list.png") });
  expect(await noSideScroll(page)).toBe(true);
  await pane.getByRole("button", { name: "Call the supplier 2", exact: true }).click();
  await expect(pane.getByTestId("record-panel")).toHaveAttribute("data-covering", "true");
  await page.screenshot({ path: test.info().outputPath("phone-detail.png") });
  await pane.getByRole("button", { name: "Back" }).click();
  await expect(pane.getByRole("button", { name: "Call the supplier 2", exact: true })).toBeVisible();
});

for (const width of [1440, 390]) {
  test(`a link opens its view at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await setup(page);
    await page.goto(`/?v=chat&view=${LINKED}`);
    await expect(page.getByTestId("view-pane").getByRole("heading", { name: "All tasks" })).toBeVisible({ timeout: 20_000 });
    expect(new URL(page.url()).searchParams.has("view")).toBe(false);
  });
}
