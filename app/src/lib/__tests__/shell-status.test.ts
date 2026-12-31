/** One count of tasks to review, and one line about how things are, for every place that says so. */
import { describe, expect, it } from "vitest";
import type { Task } from "@/hooks/use-tasks";
import { systemStatus, tasksToReview } from "../shell-status";

const task = (status: string, requiresHuman = false) => ({ status, requiresHuman }) as Task;

describe("tasksToReview", () => {
  const tasks = [task("REVIEW"), task("REVIEW"), task("REVIEW", true), task("TODO")];
  it("leaves out what an operator's Inbox already counts", () => {
    expect(tasksToReview(tasks, "owner")).toBe(2);
    expect(tasksToReview(tasks, "admin")).toBe(2);
  });
  it("counts every one for a member, whose Inbox has none of them", () => {
    expect(tasksToReview(tasks, "member")).toBe(3);
  });
});

describe("systemStatus", () => {
  const fine = { services: 0, agents: 0, known: true, failed: false };
  it.each([
    [fine, "All good", "good"],
    [{ ...fine, services: 1 }, "1 service needs a look", "look"],
    [{ ...fine, services: 2, agents: 3 }, "2 services need a look", "look"],
    [{ ...fine, agents: 1 }, "1 agent needs a look", "look"],
    [{ ...fine, agents: 2 }, "2 agents need a look", "look"],
    [{ ...fine, known: false }, "Checking", "unknown"],
    [{ ...fine, failed: true }, "Status not known", "unknown"],
  ] as const)("%j reads %s", (now, text, tone) => {
    expect(systemStatus(now)).toEqual({ text, tone });
  });
});
