import { describe, it, expect } from "vitest";
import {
  VITAL_VIEW_IDS,
  defaultTab,
  isAuditReaderRole,
  isOperatorRole,
  navCommands,
  places,
  settingsPages,
  visiblePlaces,
  type NavContext,
  type PlaceId,
} from "../nav-config";

const ids = (role?: string, context?: NavContext) => visiblePlaces(role, context).map((p) => p.id);
const tabs = (place: PlaceId, role?: string, context?: NavContext) =>
  visiblePlaces(role, context)
    .find((p) => p.id === place)
    ?.tabs.map((t) => t.id) ?? [];

describe("places", () => {
  it("is the Assistant, five places, then Admin", () => {
    expect(places.map((p) => p.label)).toEqual(["Assistant", "Agent chat", "Inbox", "Work", "Records", "Agents", "Admin"]);
  });

  it("gives every tab in the app a unique id, a label and an icon", () => {
    const all = places.flatMap((p) => p.tabs);
    expect(new Set(all.map((t) => t.id)).size).toBe(all.length);
    for (const tab of all) {
      expect(tab.label).toBeTruthy();
      expect(tab.icon).toBeTruthy();
    }
  });

  it("shows an owner and an admin everything", () => {
    const home = { rootAtHome: true };
    for (const role of ["owner", "admin"]) {
      expect(ids(role)).toEqual(["assistant", "chat", "inbox", "work", "records", "agents", "admin"]);
      expect(tabs("work", role)).toEqual(["workspaces", "tasks", "goals", "sales", "views"]);
      expect(tabs("records", role)).toEqual(["people", "companies", "knowledge"]);
      expect(tabs("agents", role, home)).toEqual(["team", "automations", "marketplace"]);
      expect(tabs("admin", role, home)).toEqual(["runs", "fleet", "memory", "audit", "logs", "health", "settings"]);
    }
  });

  // `/api/health/system` and `/api/installed-agents` answer only the root tenant's operator, at home.
  it("keeps the whole installation's health and installs to its own operator", () => {
    expect(tabs("admin", "owner")).toEqual(["runs", "fleet", "memory", "audit", "logs", "settings"]);
    expect(tabs("agents", "owner")).toEqual(["team", "automations"]);
    expect(tabs("agents", "member", { rootAtHome: true })).toEqual(["team"]);
  });

  it("offers the Assistant to everyone who may write in it", () => {
    for (const role of ["owner", "admin", "member", "user", undefined]) expect(ids(role)).toContain("assistant");
    for (const role of ["viewer", "auditor"]) {
      expect(ids(role)).not.toContain("assistant");
      expect(navCommands(role).map((c) => c.id)).not.toContain("assistant");
    }
  });

  it("gives a member, a viewer and an unknown role the shared screens and no operator one", () => {
    for (const role of ["member", "viewer", undefined]) {
      // The bridge refuses them every system screen, so the place is not there at all.
      expect(ids(role, { rootAtHome: true }).filter((id) => id !== "assistant")).toEqual(["chat", "inbox", "work", "records", "agents"]);
      expect(tabs("work", role)).toEqual(["workspaces", "tasks", "views"]);
      expect(tabs("records", role)).toEqual(["people", "companies"]);
      expect(tabs("agents", role)).toEqual(["team"]);
    }
  });

  it("shows an auditor Audit and Logs only, and opens on the first", () => {
    expect(tabs("admin", "auditor", { rootAtHome: true })).toEqual(["audit", "logs"]);
    expect(defaultTab("admin", "auditor")).toBe("audit");
    // Workspaces and saved views refuse an auditor, so Work opens on the tasks.
    expect(tabs("work", "auditor")).toEqual(["tasks"]);
    expect(defaultTab("work", "auditor")).toBe("tasks");
  });

  it("offers the command centre only to an operator whose account has child tenants", () => {
    expect(tabs("admin", "owner", { hasChildTenants: true })[0]).toBe("org");
    expect(tabs("admin", "admin", { hasChildTenants: true })).toContain("org");
    expect(tabs("admin", "owner", { hasChildTenants: false })).not.toContain("org");
    expect(tabs("admin", "member", { hasChildTenants: true })).not.toContain("org");
    expect(tabs("admin", "auditor", { hasChildTenants: true })).not.toContain("org");
  });

  it("drops the Workspaces tab where nothing serves workspaces", () => {
    expect(tabs("work", "owner", { workspacesServed: false })).toEqual(["tasks", "goals", "sales", "views"]);
  });
});

describe("defaultTab", () => {
  it("is the place's first tab this person may open", () => {
    expect(defaultTab("work", "member")).toBe("workspaces");
    expect(defaultTab("work", "member", { workspacesServed: false })).toBe("tasks");
    expect(defaultTab("agents", "viewer")).toBe("team");
    expect(defaultTab("records", "member")).toBe("people");
    expect(defaultTab("chat", "owner")).toBeUndefined();
  });

  it("does not depend on the child-tenant answer, which arrives late", () => {
    expect(defaultTab("admin", "owner")).toBe("runs");
    expect(defaultTab("admin", "owner", { hasChildTenants: true })).toBe("runs");
  });
});

describe("navCommands", () => {
  it("names a tab by its place, and expands Settings into its pages", () => {
    const labels = navCommands("owner").map((c) => c.label);
    expect(labels).toEqual(expect.arrayContaining(["Go to Assistant", "Go to Agent chat"]));
    expect(labels).toContain("Go to Work \u203a Tasks");
    expect(labels).toContain("Go to Settings \u203a Flags");
    expect(labels).not.toContain("Go to Admin \u203a Settings");
  });

  it("offers a person only what the places offer them", () => {
    const member = navCommands("member").map((c) => c.id);
    expect(member).toContain("tasks");
    for (const id of ["runs", "fleet", "health", "automations", "marketplace", "goals", "sales", "knowledge", "memory", "audit", "logs", "settings-users"]) {
      expect(member).not.toContain(id);
    }
  });
});

describe("roles", () => {
  it("treats owner and admin as operators", () => {
    expect(isOperatorRole("owner")).toBe(true);
    expect(isOperatorRole("admin")).toBe(true);
    expect(isOperatorRole("viewer")).toBe(false);
    expect(isOperatorRole(undefined)).toBe(false);
  });

  /** Mirrors `crm/bridge/routers/_operator.py::AUDIT_ROLES`. */
  it("treats the auditor as an audit reader and not an operator", () => {
    expect(isAuditReaderRole("auditor")).toBe(true);
    expect(isAuditReaderRole("owner")).toBe(true);
    expect(isAuditReaderRole("member")).toBe(false);
    expect(isAuditReaderRole(undefined)).toBe(false);
    expect(isOperatorRole("auditor")).toBe(false);
  });
});

describe("settingsPages", () => {
  it("describes what lives on every page", () => {
    expect(settingsPages.map((p) => p.label)).toEqual([
      "Providers",
      "Channels",
      "Users & roles",
      "Secrets",
      "Config",
      "Flags",
      "Plugins",
      "Appearance",
    ]);
    for (const page of settingsPages) expect(page.description.length).toBeGreaterThan(10);
  });
});

describe("the views a page-speed report may name", () => {
  it("covers places, their tabs, and links from before the places", () => {
    for (const view of ["assistant", "chat", "work", "work-tasks", "admin-logs", "tasks", "dashboard"]) {
      expect(VITAL_VIEW_IDS.has(view)).toBe(true);
    }
    expect(VITAL_VIEW_IDS.has("made-up")).toBe(false);
  });
});
