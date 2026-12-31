/**
 * "Show me people at Acme", against the real stack: the assistant calls
 * `view_show`, the view opens by itself with the records the person may see,
 * "only creators" changes the same view in place, and what they do there is
 * kept. In the main conversation, in a workspace and on a phone; as a member
 * and as a viewer, who can change nothing.
 *
 * The dry run's agents name no view tool (scripts/dev/rooms_stack/agents):
 * the engine itself offers them on a dashboard turn.
 */
import { expect, test, type Locator, type Page } from "@playwright/test";
import { addPerson, api, requireStack, roomLink, say, signedIn, unique } from "./stack";

requireStack();

interface World {
  company: string;
  /** Jane's record. */
  jane: string;
}

/** A company with a creator, Jane, and an owner, Sam; and somebody elsewhere. */
async function world(): Promise<World> {
  const company = unique("Acme");
  const dana = await api("dana");
  const made = await dana.post("/api/companies", { name: company });
  expect(made.status).toBeLessThan(300);
  const companyId = made.body.id as string;
  const { id: jane } = await addPerson(dana, "Jane", companyId, "creator");
  await addPerson(dana, "Sam", companyId, "owner");
  await addPerson(dana, "Kim");
  return { company, jane };
}

const row = (view: Locator, name: string) => view.getByRole("row").filter({ hasText: name });

/** Ask, and the view opens by itself with that company's people; then narrow it in place. */
async function askAndNarrow(page: Page, view: Locator, company: string, where: { main?: boolean }, between?: () => Promise<void>) {
  await say(page, `show me people at ${company}`, where);
  await expect(view.getByRole("heading", { name: `People at ${company}` }).first()).toBeVisible({ timeout: 45000 });
  await expect(row(view, "Jane Example")).toBeVisible();
  await expect(row(view, "Sam Example")).toBeVisible();
  await expect(row(view, "Kim Example")).toHaveCount(0);
  await between?.();
  await say(page, "only creators", where);
  await expect(row(view, "Sam Example")).toHaveCount(0, { timeout: 45000 });
  await expect(row(view, "Jane Example")).toBeVisible();
  await expect(view.getByRole("button", { name: /^Remove filter: Role is creator$/i })).toBeVisible();
}

test("a member asks in the chat, narrows the view, edits a record in it and keeps it", async ({ browser }) => {
  const { company, jane } = await world();
  const { page } = await signedIn(browser, "alice");
  await page.goto("/?v=chat");
  const canvas = page.getByTestId("canvas-panel");
  await askAndNarrow(page, canvas, company, { main: true });

  await canvas.getByRole("checkbox", { name: "Select Jane Example" }).check();
  await expect(canvas.getByTestId("selection-bar")).toContainText("1");
  await row(canvas, "Jane Example").hover();
  await row(canvas, "Jane Example").getByRole("button", { name: "Edit city" }).click();
  await canvas.getByRole("textbox", { name: "City" }).fill("Springfield");
  await canvas.getByRole("button", { name: "Save", exact: true }).click();
  await expect(row(canvas, "Jane Example")).toContainText("Springfield");
  const alice = await api("alice");
  expect((await alice.get(`/api/people/${jane}`)).body).toMatchObject({ city: "Springfield" });

  const name = unique("Creators");
  await canvas.getByRole("button", { name: "Save view" }).click();
  await page.getByRole("dialog").getByLabel("Name").fill(name);
  await page.getByRole("dialog").getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);

  await page.goto("/?v=work&tab=views");
  await page.getByText(name).first().click();
  const saved = page.getByTestId("view-pane");
  await expect(row(saved, "Jane Example")).toContainText("Springfield", { timeout: 30000 });
  await expect(row(saved, "Sam Example")).toHaveCount(0);
});

test("a viewer sees the same rows and can change nothing", async ({ browser }) => {
  const { company, jane } = await world();
  const { page } = await signedIn(browser, "vera");
  await page.goto("/?v=chat");
  const canvas = page.getByTestId("canvas-panel");
  await askAndNarrow(page, canvas, company, { main: true });
  await row(canvas, "Jane Example").hover();
  await expect(canvas.getByRole("button", { name: /^Edit / })).toHaveCount(0);
  await expect(canvas.getByRole("button", { name: /^(Save|Edit) (view|a copy|changes)$/ })).toHaveCount(0);

  const vera = await api("vera");
  const query = { source: "people", params: { filters: [{ field: "company", op: "eq", value: company }] } };
  const read = await vera.post("/api/views/query", query);
  const found = (read.body.rows as Array<{ ref: { type: string; id: string }; rev: number }>).find((r) => r.ref.id === jane)!;
  const edit = { action: "person.edit", target: found.ref, expectedRev: found.rev, input: { city: "Nowhere" } };
  expect((await vera.post("/api/views/action", edit)).status).toBe(403);
});

for (const [size, viewport] of [["beside the conversation", undefined], ["over it on a phone", { width: 390, height: 844 }]] as const)
  test(`in a workspace the view opens ${size}`, async ({ browser }) => {
  const { company } = await world();
  const alice = await api("alice");
  const id = (await alice.post("/api/rooms", { kind: "agent", title: unique("Outreach") })).body.id as string;
  try {
    const { page } = await signedIn(browser, "alice", viewport);
    await page.goto(roomLink(id));
    const shown = page.getByTestId("room-shown-view");
    const back = shown.getByRole("button", { name: "Back to the conversation" });
    await askAndNarrow(page, shown, company, {}, async () => {
      await expect(back).toHaveCount(viewport ? 1 : 0);
      if (viewport) await back.click();
    });
    await expect(page.getByTestId("canvas-panel").locator("visible=true")).toHaveCount(0);
  } finally {
    await alice.post(`/api/rooms/${id}/archive`);
  }
});

test("on a phone the view takes the screen, and the chat is one tap away", async ({ browser }) => {
  const { company } = await world();
  const { page } = await signedIn(browser, "alice", { width: 390, height: 844 });
  await page.goto("/?v=chat");
  const pane = page.getByTestId("view-pane");
  await askAndNarrow(page, pane, company, { main: true }, async () => {
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await page.getByTestId("chat-face-chat").click();
  });
});

test("a board counts every match, and loads the rest on request", async ({ browser }) => {
  const word = unique("Relabel").replace(" ", "-");
  const alice = await api("alice");
  const made = [];
  for (let n = 0; n < 60; n++) {
    made.push(await alice.post("/api/tasks", { title: `${word} box ${n + 1}`, status: n < 45 ? "TODO" : "IN_PROGRESS" }));
  }
  expect(made.filter((m) => m.status >= 300)).toEqual([]);
  const title = unique("Boxes");
  const source = { name: "tasks", params: { filters: [], search: word, limit: 50 } };
  const spec = { title, blocks: [{ id: "board", component: "render_task_board", source, props: { split: "status" } }] };
  const kept = await alice.post("/api/views", { title, spec, visibility: "private" });
  expect(kept.status, JSON.stringify(kept.body)).toBe(201);
  try {
    for (const size of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
      const { context, page } = await signedIn(browser, "alice", size);
      await page.goto("/?v=work&tab=views");
      await page.getByText(title).first().click();
      const board = page.getByTestId("view-pane").getByTestId("live-board");
      const lane = (name: string) => board.getByRole("region", { name, exact: true }).getByRole("heading");
      await expect(board.getByRole("status")).toHaveText("50 of 60 loaded", { timeout: 30000 });
      await expect(lane("To do")).toHaveText(/45$/);
      await expect(lane("In progress")).toHaveText(/15$/);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
      await board.getByRole("button", { name: "Load more" }).scrollIntoViewIfNeeded();
      await page.screenshot({ path: test.info().outputPath(`board-${size.width}.png`) });
      await board.getByRole("button", { name: "Load more" }).click();
      await expect(board.getByRole("button", { name: "Load more" })).toHaveCount(0);
      await expect(board.getByRole("article")).toHaveCount(60);
      await expect(lane("To do")).toHaveText(/45$/);
      await context.close();
    }
  } finally {
    for (const { body } of made) await alice.call("DELETE", `/api/tasks/${body.id}`);
  }
});
