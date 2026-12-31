/**
 * What the main agent is told about workspaces (H1 and the workspace rules),
 * alongside the canvas markers it already knows. Asserted as properties of the
 * prompt, not its exact wording.
 */
import { describe, expect, it } from "vitest";

import { getVisualCanvasPrompt, getWorkspaceRulesPrompt } from "../system-prompt";

const prompt = getVisualCanvasPrompt({ workspaces: true });

describe("getVisualCanvasPrompt without workspaces", () => {
  it("says nothing about workspaces or room tools where they are not served", () => {
    for (const bare of [getVisualCanvasPrompt(), getVisualCanvasPrompt({ workspaces: false })]) {
      expect(bare).toContain("[DASHBOARD:");
      expect(bare).not.toMatch(/workspace/i);
      expect(bare).not.toMatch(/room_/);
    }
  });
});

describe("getVisualCanvasPrompt and views", () => {
  it("sends records to a view, changes it in place, and saves only when asked", () => {
    const bare = getVisualCanvasPrompt();
    expect(bare).toMatch(/view_show/);
    expect(bare).toMatch(/view_update with the same view_id/);
    expect(bare).toMatch(/ask to save or keep it, call view_save, and only then/);
  });
});

describe("getVisualCanvasPrompt with workspaces", () => {
  it("keeps the canvas markers it has always described", () => {
    expect(prompt).toContain("[DASHBOARD:");
    expect(prompt).toContain("[RENDER:");
  });

  it("tells the agent to link workspaces with markdown links to the room route", () => {
    expect(prompt).toMatch(/workspace/i);
    expect(prompt).toContain("/?v=work&room=");
    expect(prompt).toMatch(/markdown link/i);
  });

  it("says markers are stripped on reload, so a workspace is never linked by a marker", () => {
    expect(prompt).toMatch(/never .*marker/i);
    expect(prompt).toMatch(/reload/i);
  });

  it("names room_publish_edition for report visuals inside a workspace", () => {
    expect(prompt).toContain("room_publish_edition");
  });

  it("asks the agent to restate and confirm before creating a workspace", () => {
    expect(prompt).toMatch(/restate/i);
    expect(prompt).toMatch(/confirm/i);
    expect(prompt).toContain("room_create");
  });

  it("forbids describing a workspace the tools did not return", () => {
    expect(prompt).toMatch(/never describe a workspace/i);
    expect(prompt).toContain("room_list");
  });

  it("keeps the user-facing name: workspaces, not rooms", () => {
    const prose = prompt.replace(/room_[a-z_]+/g, "").replace(/[?&]room=/g, "");
    expect(prose).not.toMatch(/\broom\b/i);
  });
});

describe("getWorkspaceRulesPrompt", () => {
  it("is the workspace rules alone, for a session that already has the canvas prompt", () => {
    const rules = getWorkspaceRulesPrompt();
    expect(rules).toContain("room_publish_edition");
    expect(rules).not.toContain("[DASHBOARD:");
    expect(prompt).toContain(rules);
  });
});
