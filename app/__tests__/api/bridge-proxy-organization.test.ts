/**
 * A record in an organization below the one acted in: the proxy asks the bridge
 * for a token acting there and sends that one request with it. The bridge
 * decides; what matters here is that a refusal sends nothing, least of all the
 * request as the session's own organization.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

const { bridgeAuthHeaders } = vi.hoisted(() => ({ bridgeAuthHeaders: vi.fn() }));
vi.mock("@/lib/bridge-auth", () => ({ bridgeAuthHeaders }));

const mockFetch = vi.fn();
vi.stubGlobal("fetch", mockFetch);

import { GET, PATCH } from "@/app/api/bridge/[...path]/route";
import { forgetActingTokens } from "@/lib/bridge/acting-headers";

const bearer = (tid: string, sub = "u-alice") =>
  `Bearer h.${Buffer.from(JSON.stringify({ sub, tid })).toString("base64url")}.s`;
const PARENT = bearer("acme-parent");
const PERSON = "api/people/11111111-2222-4333-8444-555555555555";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
let switching: () => Response;

function ask(path: string, organization?: string, method = "GET") {
  const req = new NextRequest(`http://localhost:3004/api/bridge/${path}`, {
    method,
    body: method === "GET" ? undefined : "{}",
    headers: organization === undefined ? {} : { "x-genus-organization": organization },
  });
  const context = { params: Promise.resolve({ path: path.split("/") }) };
  return method === "GET" ? GET(req, context) : PATCH(req, context);
}
const sent = () =>
  mockFetch.mock.calls.map(([url, init]) => ({
    path: new URL(String(url)).pathname,
    authorization: init.headers.Authorization,
    body: init.body,
  }));

beforeEach(() => {
  forgetActingTokens();
  bridgeAuthHeaders.mockResolvedValue({ Authorization: PARENT });
  switching = () => json({ access_token: "acting-token" });
  mockFetch.mockReset();
  mockFetch.mockImplementation(async (url: string) =>
    String(url).endsWith("/api/auth/switch-tenant") ? switching() : json({ ok: true }),
  );
});

describe("a request for another organization's record", () => {
  it("is sent with a token acting there, asked for no further than below the one acted in", async () => {
    expect((await ask(PERSON, "acme-child-a", "PATCH")).status).toBe(200);
    const [entry, request] = sent();
    expect(entry).toMatchObject({ path: "/api/auth/switch-tenant", authorization: PARENT });
    expect(JSON.parse(entry.body)).toEqual({ tenant: "acme-child-a", below_acting: true });
    expect(request).toMatchObject({ path: `/${PERSON}`, authorization: "Bearer acting-token" });
  });

  it("never reaches the bridge as the session's own organization when that is refused", async () => {
    switching = () => json({ error: "tenant not accessible" }, 403);
    const res = await ask(PERSON, "acme-child-b", "PATCH");
    expect(res.status).toBe(403);
    expect(sent().map((c) => c.path)).toEqual(["/api/auth/switch-tenant"]);
    // Not remembered: allowed a moment later, it works.
    switching = () => json({ access_token: "acting-token" });
    expect((await ask(PERSON, "acme-child-b")).status).toBe(200);
  });

  it("enters once for a record's several requests, and once more for another person", async () => {
    await Promise.all([ask(PERSON, "acme-child-a"), ask(`${PERSON}/tasks`, "acme-child-a")]);
    expect(sent().filter((c) => c.path.endsWith("switch-tenant"))).toHaveLength(1);
    bridgeAuthHeaders.mockResolvedValue({ Authorization: bearer("acme-parent", "u-bob") });
    await ask(PERSON, "acme-child-a");
    expect(sent().filter((c) => c.path.endsWith("switch-tenant"))).toHaveLength(2);
  });

  it("needs no other token for the organization already acted in", async () => {
    await ask(PERSON, "acme-parent");
    expect(sent()).toMatchObject([{ path: `/${PERSON}`, authorization: PARENT }]);
  });

  it.each([
    "api/settings",
    "api/secrets",
    "api/peoples",
    "api/tasks/1/approve",
    "api/people/../settings",
    "api/people/%2e%2e/settings",
  ])("is refused for %s, which is not a record", async (path) => {
    expect((await ask(path, "acme-child-a")).status).toBe(403);
    expect(sent()).toEqual([]);
  });

  it.each(["", "%", " "])("is refused when it names no organization (%j)", async (organization) => {
    expect((await ask(PERSON, organization)).status).toBe(403);
    expect(sent()).toEqual([]);
  });

  it("is refused without a session", async () => {
    bridgeAuthHeaders.mockResolvedValue({});
    expect((await ask(PERSON, "acme-child-a")).status).toBe(403);
    expect(sent()).toEqual([]);
  });

  it("reads an organization id that is not plain text", async () => {
    await ask(PERSON, encodeURIComponent("acmé"));
    expect(JSON.parse(sent()[0].body).tenant).toBe("acmé");
  });
});

it("leaves every other request as it was", async () => {
  await ask("api/settings");
  expect(sent()).toMatchObject([{ path: "/api/settings", authorization: PARENT }]);
});
