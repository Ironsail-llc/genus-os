import { afterEach, describe, expect, it, vi } from "vitest";

import { openRecord, parseRecordHref, recordHref, type RecordRef } from "../ref";

const ID = "11111111-2222-4333-8444-555555555555";

const LINKS: [RecordRef, string][] = [
  [{ type: "person", id: ID }, `?v=records&type=person&id=${ID}`],
  [{ type: "company", id: ID }, `?v=records&type=company&id=${ID}`],
  [{ type: "person", id: ID, org: "acme child&v=chat" }, `?v=records&type=person&id=${ID}&org=acme%20child%26v%3Dchat`],
  [{ type: "task", id: ID }, `?v=work&tab=tasks&task=${ID}`],
  [{ type: "workspace", id: ID }, `?v=work&room=${ID}`],
  [{ type: "decision", id: `approval:${ID}` }, `?v=inbox&item=approval:${ID}`],
  [{ type: "agent", id: "daily-digest" }, "?v=agents&agent=daily-digest"],
  [{ type: "run", id: ID }, `?v=admin&tab=runs&run=${ID}`],
  [{ type: "review_item", id: `${ID}:item-7` }, `?v=work&room=${ID}&item=item-7`],
];

afterEach(() => window.history.replaceState(null, "", "/"));

describe("recordHref and parseRecordHref", () => {
  it.each(LINKS)("%o has one link, and the link reads back as the same record", (ref, href) => {
    expect(recordHref(ref)).toBe(href);
    expect(parseRecordHref(href)).toEqual(ref);
  });

  it("escapes an id, and reads it back whole", () => {
    const ref: RecordRef = { type: "agent", id: "a&v=chat#x y" };
    expect(recordHref(ref)).not.toContain("&v=chat");
    expect(parseRecordHref(recordHref(ref))).toEqual(ref);
  });

  it.each([
    "",
    "?v=records",
    "?v=records&type=person",
    "?v=records&type=person&id=not-an-id",
    "?v=records&type=secret&id=" + ID,
    `?v=chat&type=person&id=${ID}`,
    "?v=inbox&item=nokind",
    "?v=agents&agent=",
    "?v=agents&agent=" + "x".repeat(300),
  ])("%s names no record", (href) => {
    expect(parseRecordHref(href)).toBeNull();
  });

  it("refuses to build a link for an id that could not be read back", () => {
    expect(() => recordHref({ type: "person", id: "nope" })).toThrow();
    expect(() => recordHref({ type: "review_item", id: "no-room" })).toThrow();
  });
});

describe("openRecord", () => {
  it("adds one history entry and tells the page", () => {
    const heard = vi.fn();
    window.addEventListener("popstate", heard);
    const before = window.history.length;
    openRecord({ type: "person", id: ID });
    openRecord({ type: "person", id: ID });
    window.removeEventListener("popstate", heard);
    expect(window.location.search).toBe(`?v=records&type=person&id=${ID}`);
    expect(window.history.length).toBe(before + 1);
    expect(heard).toHaveBeenCalled();
  });
});
