/**
 * One request that acts in another organization (tenant) than the session does.
 *
 * A parent organization's Records list shows the records of those below it.
 * Opening or changing one has to happen in the organization that holds it, so
 * the proxy asks the bridge for a token acting there, exactly as the tenant
 * picker does, and sends the request with that. The bridge checks the role, the
 * account, the hierarchy and that row-level security is enforcing, and audits
 * the entry; nothing here decides. The session itself stays where it is, and
 * the token never reaches the browser.
 *
 * Server only.
 */
import { createHash } from "crypto";

import { normalizedBridgePath } from "@/lib/bridge-proxy-policy";
import { tenantClaimsFromAuthorization } from "@/lib/tenant-session";

/** What a person does with one record. Nothing else may be sent to another organization this way. */
const RECORD_PATHS = /^\/api\/(?:(?:people|companies)(?:\/.+)?|notes|tasks)$/;

/** One record is several requests, and one entry in the audit log should cover them. */
const TTL_MS = 60_000;
const MAX_KEPT = 500;
const TIMEOUT_MS = 10_000;

const kept = new Map<string, { authorization: Promise<string | null>; until: number }>();

/** For tests. */
export function forgetActingTokens(): void {
  kept.clear();
}

async function mint(bridgeUrl: string, authorization: string, organization: string): Promise<string | null> {
  const res = await fetch(new URL("/api/auth/switch-tenant", bridgeUrl), {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: authorization },
    body: JSON.stringify({ tenant: organization, below_acting: true }),
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (!res.ok) return null;
  const token = ((await res.json()) as { access_token?: unknown }).access_token;
  return typeof token === "string" && token ? `Bearer ${token}` : null;
}

/**
 * `headers` for acting in `organization`, or null when that is refused: the
 * caller must then send nothing, never the request as the session's own tenant.
 */
export async function actingHeaders(
  bridgeUrl: string,
  pathname: string,
  headers: Record<string, string>,
  organization: string,
): Promise<Record<string, string> | null> {
  const own = headers.Authorization;
  if (!own || !organization || !RECORD_PATHS.test(normalizedBridgePath(pathname) ?? "")) return null;
  if (tenantClaimsFromAuthorization(own)?.tenant === organization) return headers;

  const now = Date.now();
  for (const [key, entry] of kept) if (entry.until <= now) kept.delete(key);
  // Keyed on the session's own credential: one person's token is never another's.
  const key = createHash("sha256").update(JSON.stringify([own, organization])).digest("hex");
  let entry = kept.get(key);
  if (!entry) {
    entry = { authorization: mint(bridgeUrl, own, organization), until: now + TTL_MS };
    kept.set(key, entry);
    const oldest = kept.keys().next();
    if (kept.size > MAX_KEPT && !oldest.done) kept.delete(oldest.value);
  }
  try {
    const authorization = await entry.authorization;
    // A refusal is not remembered: the next click asks again.
    if (!authorization) kept.delete(key);
    return authorization ? { ...headers, Authorization: authorization } : null;
  } catch (err) {
    kept.delete(key);
    throw err;
  }
}
