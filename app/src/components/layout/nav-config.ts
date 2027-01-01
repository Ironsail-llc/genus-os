import {
  Activity,
  Bot,
  Brain,
  Building2,
  Database,
  FileText,
  Flag,
  Handshake,
  HeartPulse,
  Inbox,
  KeyRound,
  Layers,
  LayoutList,
  ListTodo,
  MessageSquare,
  Palette,
  Plug,
  Puzzle,
  Radio,
  ScrollText,
  Settings,
  ShieldCheck,
  SlidersHorizontal,
  Sparkle,
  Store,
  Target,
  UserCog,
  Users,
  Workflow,
  type LucideIcon,
} from "lucide-react";

/**
 * One description of the Helm's navigation: the Assistant, which is the
 * person's own, then the agents' side: five places (Agent chat, Inbox, Work,
 * Records, Agents) and Admin, each with its tabs. The sidebar, the phone tab
 * bar, every place's tab strip, the ⌘K palette and the `?v=` router all read
 * this, so they cannot drift.
 */

export type PlaceId = "assistant" | "chat" | "inbox" | "work" | "records" | "agents" | "admin";

export type TabId =
  | "workspaces"
  | "tasks"
  | "goals"
  | "sales"
  | "views"
  | "people"
  | "companies"
  | "knowledge"
  | "team"
  | "automations"
  | "marketplace"
  | "org"
  | "runs"
  | "fleet"
  | "memory"
  | "audit"
  | "logs"
  | "health"
  | "settings";

export type SettingsPageId =
  | "providers"
  | "channels"
  | "users"
  | "secrets"
  | "config"
  | "flags"
  | "plugins"
  | "appearance";

export interface PlaceTab {
  /** Unique across every place: also the `tab-<id>` test id and the palette command id. */
  id: TabId;
  label: string;
  icon: LucideIcon;
  /**
   * Who is offered this tab; absent, everyone. "parent" is an operator whose
   * account has child tenants; "root" is an operator of the installation's own
   * tenant, at home, the only one the bridge shows what belongs to all of it.
   *
   * UX only. This authorizes NOTHING: the bridge checks the caller's role on
   * every one of these routes, and a member who types `?v=admin&tab=memory`
   * gets a refusal from the server, not from this file.
   */
  requires?: "operator" | "audit" | "parent" | "root";
}

export interface Place {
  id: PlaceId;
  label: string;
  /** One line under the page title. */
  description: string;
  icon: LucideIcon;
  /** Empty for a place that is one screen. */
  tabs: PlaceTab[];
}

/** What the nav knows about the account besides its role. UX only. */
export interface NavContext {
  /**
   * An owner or admin, at home, whose tenant has child tenants: the command
   * centre's audience (`useHasChildTenants`). The bridge refuses everyone else
   * on `GET /api/org/overview` whatever this says.
   */
  hasChildTenants?: boolean;
  /** False once the workspaces list answered 404: nothing serves workspaces here. */
  workspacesServed?: boolean;
  /** The installation's own tenant, at home (`isRootAtHome`). */
  rootAtHome?: boolean;
}

/** Mirrors crm/bridge/routers/controls.py::OPERATOR_ROLES. */
const OPERATOR_ROLES = new Set(["owner", "admin"]);

export function isOperatorRole(role: string | null | undefined): boolean {
  return OPERATOR_ROLES.has(role ?? "");
}

/**
 * Mirrors `crm/bridge/routers/_operator.py::AUDIT_ROLES` — the operator roles
 * plus `auditor`.
 *
 * `auditor` reads the record of what was done and who widened which guardrail
 * (`GET /api/audit/*`, `GET /api/controls/audit`) and nothing else. It is
 * deliberately NOT an operator: Memory and the journald source of Logs stay
 * shut to it, because the journal carries every value every process printed —
 * a far wider surface than a record of decisions — and a memory forget is a
 * write. The organization's Datadog logs, scoped and masked by the bridge, are
 * a read an auditor may make.
 */
const AUDIT_ROLES = new Set([...OPERATOR_ROLES, "auditor"]);

export function isAuditReaderRole(role: string | null | undefined): boolean {
  return AUDIT_ROLES.has(role ?? "");
}

export interface SettingsPage {
  id: SettingsPageId;
  label: string;
  /** What will live here once the page is filled in by a later task. */
  description: string;
  group: string;
  icon: LucideIcon;
}

export const settingsPages: SettingsPage[] = [
  {
    id: "providers",
    label: "Providers",
    group: "Connections",
    icon: Plug,
    description:
      "Model providers and API keys — which vendor serves each tier, the fallback order, and the spend guardrails around them.",
  },
  {
    id: "channels",
    label: "Channels",
    group: "Connections",
    icon: Radio,
    description:
      "Where the operator and the agents talk: Telegram, email, the web chat, and the delivery policy for each of them.",
  },
  {
    id: "users",
    label: "Users & roles",
    group: "Access",
    icon: UserCog,
    description:
      "People with access to this instance, the role each one holds, and the invitations still outstanding.",
  },
  {
    id: "secrets",
    label: "Secrets",
    group: "Access",
    icon: KeyRound,
    description:
      "Credentials: which exist, where each sits, when it last changed, and which service reads it. Values are never shown.",
  },
  {
    id: "config",
    label: "Config",
    group: "Platform",
    icon: SlidersHorizontal,
    description:
      "Instance configuration: workspace paths, tenant defaults, schedules, and the engine limits that shape every run.",
  },
  {
    id: "flags",
    label: "Flags",
    group: "Platform",
    icon: Flag,
    description:
      "Platform controls and their rollout state — off, observe, or enforce — with the reason recorded for each change.",
  },
  {
    id: "plugins",
    label: "Plugins",
    group: "Platform",
    icon: Puzzle,
    description:
      "Installed plugins and the tools each one contributes, with the version and source of every package.",
  },
  {
    id: "appearance",
    label: "Appearance",
    group: "Personal",
    icon: Palette,
    description:
      "Theme and density for this browser. These are personal preferences, not instance settings.",
  },
];

export const places: Place[] = [
  {
    id: "assistant",
    label: "Assistant",
    description: "Your own chats, which only you can open",
    icon: Sparkle,
    tabs: [],
  },
  {
    // The id stays `chat`: every stored link says `?v=chat`.
    id: "chat",
    label: "Agent chat",
    description: "Ask, and see the answer beside it",
    icon: MessageSquare,
    tabs: [],
  },
  {
    id: "inbox",
    label: "Inbox",
    description: "Everything that needs you, in one place",
    icon: Inbox,
    tabs: [],
  },
  {
    id: "work",
    label: "Work",
    description: "Workspaces, tasks and goals, yours and shared",
    icon: Layers,
    tabs: [
      { id: "workspaces", label: "Workspaces", icon: Layers },
      { id: "tasks", label: "Tasks", icon: ListTodo },
      { id: "goals", label: "Goals", icon: Target, requires: "operator" },
      { id: "sales", label: "Sales", icon: Handshake, requires: "operator" },
      { id: "views", label: "Saved views", icon: LayoutList },
    ],
  },
  {
    id: "records",
    label: "Records",
    description: "People, companies and what your team knows",
    icon: Database,
    tabs: [
      { id: "people", label: "People", icon: Users },
      { id: "companies", label: "Companies", icon: Building2 },
      { id: "knowledge", label: "Knowledge", icon: FileText, requires: "operator" },
    ],
  },
  {
    id: "agents",
    label: "Agents",
    description: "Who works here and what they are doing",
    icon: Bot,
    tabs: [
      { id: "team", label: "Team", icon: Bot },
      { id: "automations", label: "Automations", icon: Workflow, requires: "operator" },
      { id: "marketplace", label: "Marketplace", icon: Store, requires: "root" },
    ],
  },
  {
    id: "admin",
    label: "Admin",
    description: "System screens and settings",
    icon: ShieldCheck,
    tabs: [
      // Only for a parent tenant's owner or admin, at home: one card per company.
      { id: "org", label: "Command centre", icon: Building2, requires: "parent" },
      { id: "runs", label: "Runs", icon: Activity, requires: "operator" },
      { id: "fleet", label: "Fleet", icon: Users, requires: "operator" },
      { id: "memory", label: "Memory", icon: Brain, requires: "operator" },
      { id: "audit", label: "Audit", icon: ScrollText, requires: "audit" },
      { id: "logs", label: "Logs", icon: FileText, requires: "audit" },
      { id: "health", label: "Health", icon: HeartPulse, requires: "root" },
      { id: "settings", label: "Settings", icon: Settings, requires: "operator" },
    ],
  },
];

function isTabVisible(tab: PlaceTab, role: string | null | undefined, context: NavContext): boolean {
  // An auditor reads the record of what was done; the bridge refuses them both of these.
  if (tab.id === "workspaces") return role !== "auditor" && context.workspacesServed !== false;
  if (tab.id === "views") return role !== "auditor";
  if (tab.requires === "parent") return isOperatorRole(role) && Boolean(context.hasChildTenants);
  if (tab.requires === "root") return isOperatorRole(role) && Boolean(context.rootAtHome);
  if (tab.requires === "operator") return isOperatorRole(role);
  if (tab.requires === "audit") return isAuditReaderRole(role);
  return true;
}

/**
 * Whether anything can wait on a holder of `role`. A viewer's or an auditor's
 * Inbox is their own notifications alone: the bridge refuses them the list.
 */
export function hasDecisions(role: string | null | undefined): boolean {
  return role !== "viewer" && role !== "auditor";
}

/**
 * The places a holder of `role` is offered, with the tabs they are offered in
 * them. A place whose every tab is somebody else's is left out. UX only — see
 * `PlaceTab.requires`.
 */
export function visiblePlaces(role: string | null | undefined, context: NavContext = {}): Place[] {
  return places
    .map((place) => ({ ...place, tabs: place.tabs.filter((tab) => isTabVisible(tab, role, context)) }))
    .filter((place, i) => places[i].tabs.length === 0 || place.tabs.length > 0)
    // The bridge lets these roles write nothing, and a chat they cannot write in is no use to them.
    .filter((place) => place.id !== "assistant" || (role !== "viewer" && role !== "auditor"));
}

/** Whether a holder of `role` is offered this tab: a link to one that refuses them helps nobody. */
export function offersTab(place: PlaceId, tab: TabId, role: string | null | undefined, context: NavContext = {}): boolean {
  return visiblePlaces(role, context).some((p) => p.id === place && p.tabs.some((t) => t.id === tab));
}

/**
 * The tab a place opens on when the link names none. Never the command centre:
 * whether to offer it is known only after a request, and a screen must not
 * change under somebody who is already reading it.
 */
export function defaultTab(
  place: PlaceId,
  role: string | null | undefined,
  context: NavContext = {},
): TabId | undefined {
  return visiblePlaces(role, context)
    .find((p) => p.id === place)
    ?.tabs.find((tab) => tab.requires !== "parent")?.id;
}

export interface NavCommand {
  id: string;
  label: string;
  icon: LucideIcon;
  place: PlaceId;
  tab?: TabId;
  settingsPage?: SettingsPageId;
}

/** Everywhere the ⌘K palette can go: what the places offer, with Settings opened into its pages. */
export function navCommands(role: string | null | undefined, context: NavContext = {}): NavCommand[] {
  return visiblePlaces(role, context).flatMap((place): NavCommand[] => {
    if (place.tabs.length === 0) {
      return [{ id: place.id, label: `Go to ${place.label}`, icon: place.icon, place: place.id }];
    }
    return place.tabs.flatMap((tab): NavCommand[] =>
      tab.id === "settings"
        ? settingsPages.map((page) => ({
            id: `settings-${page.id}`,
            label: `Go to Settings \u203a ${page.label}`,
            icon: page.icon,
            place: place.id,
            tab: tab.id,
            settingsPage: page.id,
          }))
        : [
            {
              id: tab.id,
              label: `Go to ${place.label} \u203a ${tab.label}`,
              icon: tab.icon,
              place: place.id,
              tab: tab.id,
            },
          ],
    );
  });
}

/**
 * Every view that had its own `?v=` before the places, and where it lives now.
 * Bookmarks, stored messages and links built on the server keep working; the
 * router rewrites them to the new link. Entries are never removed.
 */
export const LEGACY_VIEWS: Readonly<
  Record<string, { place: PlaceId; tab?: TabId; settingsPage?: SettingsPageId }>
> = {
  dashboard: { place: "chat" },
  canvas: { place: "chat" },
  tasks: { place: "work", tab: "tasks" },
  goals: { place: "work", tab: "goals" },
  sales: { place: "work", tab: "sales" },
  knowledge: { place: "records", tab: "knowledge" },
  workflows: { place: "agents", tab: "automations" },
  marketplace: { place: "agents", tab: "marketplace" },
  org: { place: "admin", tab: "org" },
  runs: { place: "admin", tab: "runs" },
  fleet: { place: "admin", tab: "fleet" },
  memory: { place: "admin", tab: "memory" },
  audit: { place: "admin", tab: "audit" },
  logs: { place: "admin", tab: "logs" },
  health: { place: "admin", tab: "health" },
  settings: { place: "admin", tab: "settings" },
  controls: { place: "admin", tab: "settings", settingsPage: "flags" },
};

/**
 * The views a web-vitals report may name: a place, `<place>-<tab>`, or an old
 * view id when the metric was taken before the address was rewritten.
 */
export const VITAL_VIEW_IDS: ReadonlySet<string> = new Set([
  ...places.flatMap((place) => [place.id, ...place.tabs.map((tab) => `${place.id}-${tab.id}`)]),
  ...Object.keys(LEGACY_VIEWS),
]);
