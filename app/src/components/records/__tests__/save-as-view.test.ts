import { describe, expect, it } from "vitest";
import { defaultQuery, type RecordsQuery } from "@/lib/records/api";
import { viewOf } from "../save-as-view";

const ACME = { id: "22222222-2222-4222-8222-222222222222", name: "Acme Clinic" };
const people = (change: Partial<RecordsQuery> = {}) => viewOf({ ...defaultQuery("people"), ...change });
const companies = (change: Partial<RecordsQuery> = {}) => viewOf({ ...defaultQuery("companies"), ...change });
const paramsOf = (view: ReturnType<typeof viewOf>) => view.blocks[0].source!.params;

describe("a Records list as a view", () => {
  it.each([
    [{ role: "creator" }, "People: creator", [{ field: "role", op: "eq", value: "creator" }]],
    [{ company: ACME }, "People at Acme Clinic", [{ field: "company_id", op: "eq", value: ACME.id }]],
    [{ company: "none" as const }, "People with no company", [{ field: "company_id", op: "is_null", value: true }]],
    [
      { activeWithinDays: 30 },
      "People active in the last 30 days",
      [{ field: "last_activity_at", op: "gte", value: "now-30d" }],
    ],
    [
      { role: "creator", company: ACME, activeWithinDays: 7, search: " ali " },
      "People: creator at Acme Clinic active in the last 7 days matching “ali”",
      [
        { field: "role", op: "eq", value: "creator" },
        { field: "company_id", op: "eq", value: ACME.id },
        { field: "last_activity_at", op: "gte", value: "now-7d" },
      ],
    ],
  ])("keeps %o", (change, title, filters) => {
    expect(people(change).title).toBe(title);
    expect(paramsOf(people(change))?.filters).toEqual(filters);
  });

  it("keeps companies without people", () => {
    const view = companies({ withoutPeople: true });
    expect(view.title).toBe("Companies without people");
    expect(paramsOf(view)?.filters).toEqual([{ field: "people", op: "eq", value: 0 }]);
  });

  it("keeps the search as it was typed, and every order the list has", () => {
    expect(paramsOf(people({ search: " ali " }))?.search).toBe("ali");
    for (const [sort, field] of Object.entries({
      name: "name", company: "company", lastActivity: "last_activity_at", updated: "updated_at", created: "created_at",
    })) {
      expect(paramsOf(people({ sort, direction: "asc" }))?.sort).toEqual([{ field, dir: "asc" }]);
    }
    expect(paramsOf(companies({ sort: "people" }))?.sort).toEqual([{ field: "people", dir: "desc" }]);
  });

  it("shows the columns that say why a row is in the list", () => {
    expect(people({ role: "creator", activeWithinDays: 7 }).blocks[0].props?.columns).toEqual(
      expect.arrayContaining(["name", "company", "role", "last_activity_at"]),
    );
    expect(people().blocks[0].props).toBeUndefined();
  });

  it("fits a title of any length", () => {
    expect(people({ search: "x".repeat(200) }).title.length).toBeLessThanOrEqual(200);
  });
});
