/**
 * Links into the dashboard are also built on the server (a workspace's link,
 * the setup wizard's last step) and stay in stored messages for good. Every
 * `/?v=` the Python code writes must still land on a real place.
 */
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { LEGACY_VIEWS, places } from "@/components/layout/nav-config";
import { parseViewRoute } from "@/hooks/use-view-route";

const REPO = path.resolve(__dirname, "../../..");
const ROOM = "11111111-1111-4111-8111-111111111111";

function* pythonFiles(dir: string): Generator<string> {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (["node_modules", "__pycache__", "tests", ".venv"].includes(entry.name)) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) yield* pythonFiles(full);
    else if (entry.name.endsWith(".py")) yield full;
  }
}

function serverLinks(): string[] {
  const found = new Set<string>();
  for (const root of ["robothor", "crm"]) {
    for (const file of pythonFiles(path.join(REPO, root))) {
      for (const match of readFileSync(file, "utf8").matchAll(/["'(]\/(\?v=[^"')\s]*)/g)) found.add(match[1]);
    }
  }
  return [...found];
}

describe("dashboard links built on the server", () => {
  it("all name a place that exists, now or before", () => {
    const links = serverLinks();
    expect(links.length).toBeGreaterThan(0);
    for (const link of links) {
      const view = new URLSearchParams(link).get("v") ?? "";
      expect(places.some((p) => p.id === view) || view in LEGACY_VIEWS, link).toBe(true);
    }
  });

  it("open a workspace in Work", () => {
    const room = serverLinks().filter((link) => link.includes("room="));
    expect(room.length).toBeGreaterThan(0);
    for (const link of room) {
      expect(parseViewRoute(link.replace(/room=.*$/, `room=${ROOM}`))).toMatchObject({ place: "work", room: ROOM });
    }
  });
});
