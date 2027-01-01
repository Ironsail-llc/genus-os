"use client";

/** The person's own sign-ins to other apps, and when the Assistant asks before it changes something. */
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { ACCOUNTS_PATH, SIGN_IN_RETURN_PATH } from "@/hooks/use-view-route";
import { useAppQueryClient } from "@/lib/query/query-client";
import { ASSISTANT_API, AssistantError, call, list } from "./api";

const CONNECTIONS_API = "/api/bridge/api/connections";

export interface Connection {
  connector: string;
  name: string;
  /** What the app is for, in the words of whoever set it up here; may be empty. */
  description: string;
  state: "connected" | "needs_sign_in" | "not_connected" | "not_offered";
  /** Who the person is in that app. */
  accountLabel: string | null;
  scopes: string[];
  connectedAt: string | null;
}

export interface Preferences {
  instructions: string;
  confirmChanges: boolean;
  /** The instance's own line under the message box; empty for none. Not the person's to change. */
  note: string;
}

const CONNECTIONS = ["assistant", "connections"] as const;
const PREFERENCES = ["assistant", "preferences"] as const;

export const useConnections = (active: boolean) =>
  useQuery(
    { queryKey: CONNECTIONS, queryFn: ({ signal }) => list<Connection>(CONNECTIONS_API, "connections", signal), enabled: active },
    useAppQueryClient(),
  );
export const refreshConnections = (client: QueryClient) => client.invalidateQueries({ queryKey: CONNECTIONS });

const connectorUrl = (connector: string, rest = "") => `${CONNECTIONS_API}/${encodeURIComponent(connector)}${rest}`;

/** Starts a sign-in; answers with the app's own page, which sends the browser back to `/connections/callback`. */
export const startSignIn = (connector: string) =>
  call<{ authorizationUrl: string }>(connectorUrl(connector, "/start"), { method: "POST" });

/** The page where the person signs in to an app they know by its name. */
export async function signInPage(name: string): Promise<string> {
  const named = (await list<Connection>(CONNECTIONS_API, "connections")).filter((app) => app.name === name);
  const app = named.find((a) => a.state !== "connected") ?? named[0];
  if (!app) throw new AssistantError(CONNECTIONS_API, 404, `${name} is not offered here any more.`);
  return (await startSignIn(app.connector)).authorizationUrl;
}

/** `revoked`: the app confirmed it ended the sign-in. The sign-in is gone here either way. */
export const disconnect = (connector: string) => call<{ revoked: boolean }>(connectorUrl(connector), { method: "DELETE" });

const RETURNED = ["state", "code", "iss", "error"];

/**
 * What an app sent the browser back with; null when this is an ordinary visit.
 * It is taken out of the address and the history before anything else happens.
 */
export function takeReturned(): URLSearchParams | null {
  const { pathname, search } = window.location;
  if (pathname !== SIGN_IN_RETURN_PATH) return null;
  window.history.replaceState(window.history.state, "", ACCOUNTS_PATH);
  const returned = [...new URLSearchParams(search)].filter(([name]) => RETURNED.includes(name));
  return returned.length ? new URLSearchParams(returned) : null;
}

export const finishSignIn = async (returned: URLSearchParams) =>
  (await call<{ connection: Connection }>(`${CONNECTIONS_API}/callback?${returned}`)).connection;

export const usePreferences = (active: boolean) =>
  useQuery(
    { queryKey: PREFERENCES, queryFn: ({ signal }) => call<Preferences>(`${ASSISTANT_API}/preferences`, { signal }), enabled: active, staleTime: 30_000 },
    useAppQueryClient(),
  );

/** Shown at once, and put back when it was not kept. */
export async function changePreferences(client: QueryClient, changes: Partial<Omit<Preferences, "note">>) {
  await client.cancelQueries({ queryKey: PREFERENCES });
  const before = client.getQueryData<Preferences>(PREFERENCES);
  client.setQueryData<Preferences>(PREFERENCES, (held) => held && { ...held, ...changes });
  try {
    client.setQueryData(PREFERENCES, await call<Preferences>(`${ASSISTANT_API}/preferences`, { method: "PATCH", body: changes }));
  } catch (error) {
    client.setQueryData(PREFERENCES, before);
    throw error;
  }
}
