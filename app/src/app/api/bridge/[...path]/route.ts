import { NextRequest, NextResponse } from "next/server";

import { actingHeaders } from "@/lib/bridge/acting-headers";
import { ORGANIZATION_HEADER } from "@/lib/bridge/organization";
import { bridgeAuthHeaders } from "@/lib/bridge-auth";
import { isDeniedBridgePath } from "@/lib/bridge-proxy-policy";
import { forgetChatAgentListings } from "@/lib/chat/agent-guard";
import { getServiceUrl } from "@/lib/services/registry";
const BRIDGE_URL = getServiceUrl("bridge") || "http://localhost:9100";

/** The organization a request names, "" for one that cannot be read, null for none. */
function namedOrganization(req: NextRequest): string | null {
  const value = req.headers.get(ORGANIZATION_HEADER);
  if (value === null) return null;
  try {
    return decodeURIComponent(value).trim();
  } catch {
    return "";
  }
}

function changesChatAgents(pathname: string): boolean {
  return /\/api\/(agent-manifests|agents)(\/|$)/.test(pathname);
}

async function proxy(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  const { path } = await context.params;
  const base = new URL(BRIDGE_URL);
  const pathStr = path.join("/");
  const target = new URL(
    pathStr.replace(/^\/+/, ""),
    base.origin + base.pathname.replace(/\/?$/, "/")
  );
  if (target.origin !== base.origin) {
    return new NextResponse("Bad gateway path", { status: 502 });
  }
  if (isDeniedBridgePath(target.pathname)) {
    // 404, not 403: the browser is told this proxy has no such route, rather
    // than that there is a secret here it may not have.
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }
  target.search = req.nextUrl.search;

  try {
    let identity: Record<string, string> | null = await bridgeAuthHeaders();
    const organization = namedOrganization(req);
    if (organization !== null) {
      identity = await actingHeaders(BRIDGE_URL, target.pathname, identity, organization);
      if (!identity) {
        return NextResponse.json({ error: "organization not accessible" }, { status: 403 });
      }
    }
    const headers: Record<string, string> = {
      "Content-Type": req.headers.get("content-type") || "application/json",
      ...identity,
    };
    // A conditional read is the browser's to make: the bridge tags a reply that
    // only changes on restart (the settings schema) and answers a matching tag
    // with a bodiless 304, which only saves anything if the tag gets there.
    const ifNoneMatch = req.headers.get("if-none-match");
    if (ifNoneMatch) headers["If-None-Match"] = ifNoneMatch;

    // Every method but GET and HEAD may carry a body, and DELETE does: retiring
    // an agent sends its confirmation there. An empty one is sent as none.
    const body =
      req.method === "GET" || req.method === "HEAD" ? undefined : (await req.text()) || undefined;

    const res = await fetch(target.toString(), {
      method: req.method,
      headers,
      body,
      signal: AbortSignal.timeout(30000),
    });

    // The chat's agent guard caches who may address which agent; a change to
    // a manifest or an agent made here must not wait out that cache.
    if (req.method !== "GET" && changesChatAgents(target.pathname)) forgetChatAgentListings();

    // The two headers that make a revalidation work, carried back as the
    // bridge sent them; anything untagged stays `no-store`.
    const caching = (): Record<string, string> => {
      const out: Record<string, string> = {
        "Cache-Control": res.headers.get("cache-control") || "no-store",
      };
      const etag = res.headers.get("etag");
      if (etag) out.ETag = etag;
      return out;
    };

    // A 304 has no body by definition. Rebuilding it as JSON (or as text with
    // an empty body) throws, and the browser would be told the bridge is down.
    if (res.status === 304) {
      return new NextResponse(null, { status: 304, headers: caching() });
    }

    // Neither has a 204: a deletion that worked.
    if (res.status === 204) return new NextResponse(null, { status: 204 });

    const contentType = res.headers.get("content-type") || "";
    if (contentType.includes("json")) {
      return NextResponse.json(await res.json(), {
        status: res.status,
        headers: caching(),
      });
    }

    // A non-JSON reply is rebuilt rather than streamed, so the headers that
    // decide what the BROWSER does with it have to be carried across by hand.
    // `/api/audit/events.csv` is served as an attachment named
    // `audit-<tenant>-<date>.csv`; without these two the export opened as a
    // wall of text in a tab instead of saving as a file, on a route whose
    // entire purpose is handing an auditor a file.
    //
    // An allowlist, not the whole header set: `Set-Cookie` and the bridge's own
    // auth headers have no business crossing back into the browser.
    const passed = new Headers();
    for (const name of ["content-type", "content-disposition"]) {
      const value = res.headers.get(name);
      if (value) passed.set(name, value);
    }
    // Forwarding the bridge's own Content-Type is what makes the download work;
    // it also means this same-origin path now renders whatever type the bridge
    // names, to a browser that can navigate here directly. Nothing echoes a
    // caller-influenced type today. One header keeps it that way.
    passed.set("x-content-type-options", "nosniff");
    return new NextResponse(await res.text(), { status: res.status, headers: passed });
  } catch {
    return NextResponse.json(
      { error: "Bridge service unavailable" },
      { status: 502 }
    );
  }
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const PATCH = proxy;
export const DELETE = proxy;
