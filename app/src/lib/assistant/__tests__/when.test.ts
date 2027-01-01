import { describe, expect, it } from "vitest";

import { groupChats, when } from "../when";
import type { Chat } from "../types";

const now = new Date(2030, 4, 15, 12, 0); // a Wednesday
const at = (day: number, hour = 9) => new Date(2030, 4, day, hour).toISOString();
const chat = (id: string, last: string, extra: Partial<Chat> = {}): Chat => ({
  id, title: id, project_id: null, archived_at: null, last_message_at: last, ...extra,
});

describe("when", () => {
  it("says it the way a person would", () => {
    expect(when(at(15), now)).toBe("Today");
    expect(when(at(14, 23), now)).toBe("Yesterday");
    expect(when(at(13), now)).toBe("Monday");
    expect(when(at(2), now)).toBe(new Date(2030, 4, 2).toLocaleDateString(undefined, { day: "numeric", month: "short" }));
    expect(when(new Date(2028, 0, 3).toISOString(), now)).toContain("2028");
    expect(when("nonsense", now)).toBe("");
  });
});

describe("groupChats", () => {
  it("is today's and earlier ones, newest first, without project or archived chats", () => {
    const groups = groupChats(
      [
        chat("old", at(3)),
        chat("early", at(15, 8)),
        chat("late", at(15, 11)),
        chat("in-project", at(15), { project_id: "p" }),
        chat("gone", at(15), { archived_at: at(15) }),
      ],
      now,
    );
    expect(groups.map((g) => [g.label, g.chats.map((c) => c.id)])).toEqual([
      ["Today", ["late", "early"]],
      ["Earlier", ["old"]],
    ]);
  });

  it("leaves out a group with nothing in it", () => {
    expect(groupChats([], now)).toEqual([]);
  });
});
