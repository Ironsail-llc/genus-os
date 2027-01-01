"use client";

/** The person's own sign-ins to other apps, and when the Assistant asks before it changes something. */
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { useAppQueryClient } from "@/lib/query/query-client";
import { ASSISTANT_API, call, list } from "./api";

const CONNECTIONS_API = "/api/bridge/api/connections";

export interface Connection {
  connector: string;
  name: string;
  state: "connected" | "needs_sign_in" | "not_connected" | "not_offered";
  /** Who the person is in that app. */
  accountLabel: string | null;
  scopes: string[];
  connectedAt: string | null;
}

export interface Preferences {
  instructions: string;
  confirmChanges: boolean;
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

/** Starts a sign-in; answers with the app's own page, which sends the browser back to `/account/connections`. */
export const startSignIn = (connector: string) =>
  call<{ authorizationUrl: string }>(connectorUrl(connector, "/start"), { method: "POST" });

/** `revoked`: the app confirmed it ended the sign-in. The sign-in is gone here either way. */
export const disconnect = (connector: string) => call<{ revoked: boolean }>(connectorUrl(connector), { method: "DELETE" });

const RETURNED = ["state", "code", "iss", "error"];

/** What an app sent the browser back with; null when this is an ordinary visit. */
export function returnedFrom(search: string): URLSearchParams | null {
  const params = new URLSearchParams(search);
  if (!params.has("state")) return null;
  return new URLSearchParams([...params].filter(([name]) => RETURNED.includes(name)));
}

export const finishSignIn = async (returned: URLSearchParams) =>
  (await call<{ connection: Connection }>(`${CONNECTIONS_API}/callback?${returned}`)).connection;

export const usePreferences = (active: boolean) =>
  useQuery(
    { queryKey: PREFERENCES, queryFn: ({ signal }) => call<Preferences>(`${ASSISTANT_API}/preferences`, { signal }), enabled: active },
    useAppQueryClient(),
  );

/** Shown at once, and put back when it was not kept. */
export async function changePreferences(client: QueryClient, changes: Partial<Preferences>) {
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
