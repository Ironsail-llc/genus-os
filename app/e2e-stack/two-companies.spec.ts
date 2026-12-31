/**
 * Two companies, one holding the other, against the real stack: with an id in
 * hand, neither reads the other's record, view, review item or draft, nor
 * changes them. A person of the holding reaches the child only by switching in.
 */
import { expect, test, type Browser } from "@playwright/test";
import { addPerson, api, people, requireStack, roomLink, say, signedIn, unique } from "./stack";

requireStack();

type Api = Awaited<ReturnType<typeof api>>;

const SCHEMA = {
  item_kind: "example.creator",
  columns: [{ key: "category", label: "Category", type: "badge", sortable: true, filterable: true }],
  statuses: [
    { id: "new", label: "Needs review", needs_decision: true },
    { id: "approved", label: "Approved", needs_decision: false },
  ],
  editable_fields: [],
  actions: [
    { id: "approve", label: "Approve", style: "primary", next_status: "approved", requires_reason: false, requires_fields: [], approves_action: true, cancels_action: false },
  ],
};

interface Held {
  room: string;
  /** Path of each thing, readable by its own company. */
  reads: Record<string, string>;
  person: string;
  item: string;
}

type List = { room: string; item: string; action: string };

/** One of everything in the company of `as`, with its review list. */
async function fill(as: Api, { room, item, action }: List, person: string): Promise<Held> {
  const spec = { version: 1, title: "People", blocks: [{ id: "b1", component: "render_data_table", props: {}, source: { name: "people", params: {} } }] };
  const view = await as.post("/api/views", { spec, title: unique("People"), visibility: "shared" });
  expect(view.status).toBe(201);
  return {
    room,
    person,
    item,
    reads: {
      record: `/api/people/${person}`,
      history: `/api/people/${person}/timeline`,
      view: `/api/views/${view.body.id}`,
      list: `/api/rooms/${room}/review/items`,
      "review item": `/api/rooms/${room}/review/items/${item}`,
      decision: `/api/decisions/item/action/${action}`,
    },
  };
}

/** A review list in Dana's company with one item, added in its conversation. */
async function companyList(browser: Browser, dana: Api, first: string, person: { id: string; email: string }): Promise<List> {
  const made = await dana.post("/api/rooms", { kind: "review", title: unique("To review"), reviewSchema: SCHEMA });
  expect(made.status, JSON.stringify(made.body)).toBe(201);
  const room = made.body.id as string;
  const { context, page } = await signedIn(browser, "dana");
  await page.goto(roomLink(room));
  await say(page, `add creator ${first} ${person.email} ${person.id}`);
  const items = async () => (await dana.get(`/api/rooms/${room}/review/items`)).body.items as Array<{ id: string; operationActionId: string }>;
  await expect.poll(async () => (await items()).length, { timeout: 45000 }).toBe(1);
  await context.close();
  const [item] = await items();
  return { room, item: item.id, action: item.operationActionId };
}

/** Nothing of `held` is told to `other`: not there, and nothing in it. */
async function closedTo(other: Api, held: Held, whose: string) {
  for (const [what, path] of Object.entries(held.reads)) {
    const answer = await other.get(path);
    if (answer.status === 200) expect(answer.body.activities, `${whose} ${what}`).toEqual([]);
    else expect(answer.status, `${whose} ${what}`).toBe(404);
  }
  const found = await other.post("/api/views/query", { source: "people", params: { filters: [{ field: "id", op: "in", value: [held.person] }] } });
  expect(found.body.rows, `${whose} record in a view`).toEqual([]);
  const target = { type: "person", id: held.person };
  const edited = await other.post("/api/views/action", { action: "person.edit", target, expectedRev: 1, input: { city: "Nowhere" } });
  expect(edited.status, `edit of ${whose} record`).toBe(404);
  const decided = await other.post(`/api/rooms/${held.room}/review/items/${held.item}/decide`, { actionId: "approve", expectedRev: 1 });
  expect(decided.status, `decision on ${whose} item`).toBe(404);
}

test("neither company reads or changes the other's by id", async ({ browser }) => {
  const [owen, hal, dana, alice] = [await api("owen"), await api("hal"), await api("dana"), await api("alice")];
  const holding = await fill(owen, people().holdingList, (await addPerson(owen, "Kim")).id);
  const first = unique("Jane").replace(" ", "");
  const jane = await addPerson(dana, first);
  const company = await fill(dana, await companyList(browser, dana, first, jane), jane.id);
  try {
    for (const [own, held] of [[owen, holding], [dana, company]] as const)
      for (const [what, path] of Object.entries(held.reads)) expect((await own.get(path)).status, `their own ${what}`).toBe(200);
    await closedTo(owen, company, "the company's");
    await closedTo(hal, company, "the company's");
    await closedTo(dana, holding, "the holding's");
    await closedTo(alice, holding, "the holding's");
  } finally {
    await dana.post(`/api/rooms/${company.room}/archive`);
  }
});
