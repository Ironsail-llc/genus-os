"use client";

import { useCallback, useEffect, useMemo, useSyncExternalStore } from "react";
import {
  LEGACY_VIEWS,
  places,
  settingsPages,
  type PlaceId,
  type SettingsPageId,
  type TabId,
} from "@/components/layout/nav-config";
import { isLogSince } from "@/lib/observe/log-since";
import { isRoomId } from "@/lib/rooms/room-id";

/**
 * Where the Helm is lives in the query string (`?v=<place>&tab=<tab>`), so a
 * reload or a shared link lands on the same screen and back/forward work.
 *
 * Deliberately hand-rolled on `history` + `popstate` rather than
 * next/navigation: the Helm is a single client shell (no App Router routes per
 * view), and this keeps the shell renderable in jsdom without a router
 * provider, which is how every existing test mounts it.
 *
 * The address bar is the only state. Every caller of `useViewRoute` reads it,
 * so a view that calls the hook itself always agrees with the shell.
 */

export const DEFAULT_PLACE: PlaceId = "chat";
export const DEFAULT_SETTINGS_PAGE: SettingsPageId = settingsPages[0].id;

export interface ViewRoute {
  place: PlaceId;
  /** Absent when the link names none: the place opens on its first tab. */
  tab?: TabId;
  settingsPage: SettingsPageId;
  /** The workspace (room) that is open: `?v=work&room={id}`. */
  room?: string;
  /** The run whose details are open: `?v=admin&tab=runs&run={id}`. */
  run?: string;
  /** The Assistant chat that is open: `?v=assistant&chat={id}`. */
  chat?: string;
  /** The Assistant project that is open: `?v=assistant&project={id}`. */
  project?: string;
  /** The Assistant's page of the person's own accounts, which has an address of its own. */
  accounts?: true;
  /** A saved view for the canvas: `?v=chat&view={id}`. The shell opens it and takes it out of the address. */
  view?: string;
  /** A search handed to Logs: `?v=admin&tab=logs&q={query}`. */
  query?: string;
  /**
   * The window that search opens on (`&since=`), a relative age or an
   * ISO-8601 timestamp as the bridge reads them. Only with a query.
   */
  since?: string;
}

export const ACCOUNTS_PATH = "/account/connections";
/** Where an app sends the browser back to after a sign-in. Your accounts opens, and puts its own address here. */
export const SIGN_IN_RETURN_PATH = "/connections/callback";
const inAccountsNow = () => [ACCOUNTS_PATH, SIGN_IN_RETURN_PATH].includes(window.location.pathname);

const VIEW_PARAM = "v";
const TAB_PARAM = "tab";
const SETTINGS_PARAM = "s";
const ROOM_PARAM = "room";
const RUN_PARAM = "run";
const CHAT_PARAM = "chat";
const PROJECT_PARAM = "project";
const CANVAS_VIEW_PARAM = "view";
const QUERY_PARAM = "q";
const SINCE_PARAM = "since";

/**
 * The parameters that name an open record, and the place that reads them.
 * They are kept while a link is being tidied and dropped on leaving, so no
 * record of one place follows somebody into another.
 */
const RECORD_PARAMS: Readonly<Record<string, readonly PlaceId[]>> = {
  task: ["work"],
  view: ["work", "chat"],
  item: ["work", "inbox"],
  type: ["records"],
  id: ["records"],
  agent: ["agents"],
};

const RUN_ID = /^[\w-]{1,64}$/;
/**
 * Announces an address changed from code the way the browser announces Back, so
 * a view that reads the address itself needs to listen for one event only.
 */
const announce = () => window.dispatchEvent(new PopStateEvent("popstate"));

function toParams(search: string): URLSearchParams {
  return new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
}

/** Unknown values fall back to the default rather than showing a blank shell. */
export function parseViewRoute(search: string): ViewRoute {
  const params = toParams(search);
  const rawView = params.get(VIEW_PARAM) ?? "";
  const legacy = Object.hasOwn(LEGACY_VIEWS, rawView) ? LEGACY_VIEWS[rawView] : undefined;
  let place = legacy?.place ?? places.find((p) => p.id === rawView)?.id ?? DEFAULT_PLACE;

  const rawTab = legacy?.tab ?? params.get(TAB_PARAM);
  let tab = places.find((p) => p.id === place)?.tabs.find((t) => t.id === rawTab)?.id;

  // A workspace opens in Work. It used to open on Chat, and every link a tool
  // or a stored message carries still says so.
  const rawRoom = params.get(ROOM_PARAM);
  const roomPlace = place === "chat" || (place === "work" && (!tab || tab === "workspaces"));
  const room = roomPlace && isRoomId(rawRoom) ? rawRoom : undefined;
  if (room) {
    place = "work";
    tab = "workspaces";
  }

  const rawRun = params.get(RUN_PARAM) ?? "";
  const run = place === "admin" && (!tab || tab === "runs") && RUN_ID.test(rawRun) ? rawRun : undefined;
  if (run) tab = "runs";

  const idOf = (name: string) => {
    const value = place === "assistant" ? params.get(name) : null;
    return isRoomId(value) ? value : undefined;
  };
  const chat = idOf(CHAT_PARAM);
  const project = chat ? undefined : idOf(PROJECT_PARAM);

  const view = (place === "chat" && params.get(CANVAS_VIEW_PARAM)) || undefined;

  const rawSettings = params.get(SETTINGS_PARAM);
  const settingsPage =
    tab === "settings"
      ? (legacy?.settingsPage ?? settingsPages.find((p) => p.id === rawSettings)?.id ?? DEFAULT_SETTINGS_PAGE)
      : DEFAULT_SETTINGS_PAGE;

  // Only Logs reads a search, and only a non-empty one.
  const query = (tab === "logs" && params.get(QUERY_PARAM)) || undefined;
  const rawSince = params.get(SINCE_PARAM);
  const since = query && rawSince && isLogSince(rawSince) ? rawSince : undefined;

  return {
    place,
    ...(tab && { tab }),
    settingsPage,
    ...(room && { room }),
    ...(run && { run }),
    ...(chat && { chat }),
    ...(project && { project }),
    ...(view && { view }),
    ...(query && { query }),
    ...(since && { since }),
  };
}

/**
 * Renders a route back into a query string. `currentSearch`, when given, is
 * preserved, so unrelated parameters survive navigation.
 */
export function formatViewRoute(route: ViewRoute, currentSearch = ""): string {
  const params = toParams(currentSearch);
  const write = (name: string, value: string | undefined) =>
    value ? params.set(name, value) : params.delete(name);

  params.set(VIEW_PARAM, route.place);
  // A workspace's link is `?v=work&room=`: the room already says which tab.
  write(TAB_PARAM, route.room ? undefined : route.tab);
  write(SETTINGS_PARAM, route.tab === "settings" ? route.settingsPage : undefined);
  write(ROOM_PARAM, route.room);
  write(RUN_PARAM, route.run);
  write(CHAT_PARAM, route.chat);
  write(PROJECT_PARAM, route.project);
  write(QUERY_PARAM, route.query);
  write(SINCE_PARAM, route.query ? route.since : undefined);
  for (const [name, owners] of Object.entries(RECORD_PARAMS)) {
    if (!owners.includes(route.place)) params.delete(name);
  }
  return `?${params.toString()}`;
}

/** The link to Logs with `query` prefilled and run (over `since`), for an `href`. */
export function logsLink(query: string, since?: string): string {
  return formatViewRoute({ place: "admin", tab: "logs", settingsPage: DEFAULT_SETTINGS_PAGE, query, since });
}

/** What a navigation opens besides the place and the tab. */
export type RouteExtra = Partial<Pick<ViewRoute, "settingsPage" | "room" | "run" | "chat" | "project" | "accounts" | "query" | "since">>;

export interface ViewRouteApi extends ViewRoute {
  navigate: (place: PlaceId, tab?: TabId, extra?: RouteExtra) => void;
  /** Open a workspace in Work, or (null) go back to the main conversation. */
  openRoom: (roomId: string | null) => void;
  /** Open Logs with `query` prefilled and run, over `since` when given. */
  openLogs: (query: string, since?: string) => void;
}

const ACCOUNTS_ROUTE: ViewRoute = { place: "assistant", settingsPage: DEFAULT_SETTINGS_PAGE, accounts: true };

function subscribe(onChange: () => void): () => void {
  window.addEventListener("popstate", onChange);
  return () => window.removeEventListener("popstate", onChange);
}

/** The query, or the path where that says it all. */
const readAddress = () => (inAccountsNow() ? ACCOUNTS_PATH : window.location.search);
// The server cannot see the query string and renders the default; the real
// address is adopted right after hydration, so the two renders agree.
const readServerAddress = () => "";

function go(next: ViewRoute) {
  const { pathname } = window.location;
  const inAccounts = inAccountsNow();
  if (next.accounts) {
    if (inAccounts) return;
    window.history.pushState(null, "", ACCOUNTS_PATH);
    return announce();
  }
  const params = toParams(inAccounts ? "" : window.location.search);
  // Somebody going somewhere leaves the record they had open.
  for (const name of Object.keys(RECORD_PARAMS)) params.delete(name);
  const search = formatViewRoute(next, params.toString());
  // Re-selecting where you already are must not stack a history entry —
  // otherwise Back does nothing visible for several presses.
  if (!inAccounts && search === window.location.search) return;
  window.history.pushState(null, "", `${inAccounts ? "/" : pathname}${search}`);
  announce();
}

export function useViewRoute(): ViewRouteApi {
  const address = useSyncExternalStore(subscribe, readAddress, readServerAddress);
  const route = useMemo(() => (address === ACCOUNTS_PATH ? ACCOUNTS_ROUTE : parseViewRoute(address)), [address]);

  // A link carrying an unknown or old view is rewritten to where it actually
  // landed, so the old address does not survive a copy or a reload. A bare URL
  // is left alone — nothing to correct there.
  useEffect(() => {
    if (inAccountsNow()) return;
    const current = window.location.search;
    const params = toParams(current);
    if (!params.has(VIEW_PARAM) && !params.has(ROOM_PARAM)) return;
    const canonical = formatViewRoute(parseViewRoute(current), current);
    // Compared as parameters: another encoding of the same link is not a wrong link.
    if (canonical !== `?${params.toString()}`) {
      window.history.replaceState(window.history.state, "", `${window.location.pathname}${canonical}`);
      announce();
    }
  }, [address]);

  const navigate = useCallback((place: PlaceId, tab?: TabId, extra: RouteExtra = {}) => {
    go({ settingsPage: DEFAULT_SETTINGS_PAGE, ...extra, place, ...(tab && { tab }) });
  }, []);

  const openRoom = useCallback(
    (roomId: string | null) =>
      roomId && isRoomId(roomId) ? navigate("work", "workspaces", { room: roomId }) : navigate("chat"),
    [navigate],
  );

  const openLogs = useCallback(
    (query: string, since?: string) => navigate("admin", "logs", { query, since }),
    [navigate],
  );

  return { ...route, navigate, openRoom, openLogs };
}
