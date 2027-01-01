/**
 * The invitation refusal through the real Auth.js core.
 *
 * Auth.js decides which errors reach the sign-in page by name; everything it
 * does not list becomes `Configuration`. This drives the whole callback so an
 * upgrade that changes that list fails here, not on someone's first sign-in.
 */

import NextAuth from "next-auth";
import { NextRequest } from "next/server";
import Credentials from "next-auth/providers/credentials";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { authConfig } from "@/lib/auth";

const ORIGIN = "https://genus.example";

beforeEach(() => {
  vi.stubEnv("GENUS_BRIDGE_SSO_SECRET", "dashboard-shared-secret");
  vi.stubEnv("AUTH_URL", "");
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

it("sends an uninvited person back to /signin with the invitation code", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      Response.json(
        { error: "account not eligible for SSO", code: "invitation_required" },
        { status: 403 },
      ),
    ),
  );
  const { handlers } = NextAuth({
    ...authConfig,
    secret: "test-secret-at-least-32-characters-long",
    logger: { error: () => undefined },
    providers: [
      Credentials({
        id: "cloudflare-access",
        credentials: {},
        authorize: () => ({
          id: "u1",
          cfClaims: {
            issuer: "https://team.example.com",
            subject: "subject-1",
            email: "alice@example.com",
            display_name: "Alice",
            email_verified: true as const,
          },
        }),
      }),
    ],
  });

  const csrf = await handlers.GET(new NextRequest(`${ORIGIN}/api/auth/csrf`));
  const { csrfToken } = (await csrf.json()) as { csrfToken: string };
  const cookie = csrf.headers
    .getSetCookie()
    .map((c) => c.split(";")[0])
    .join("; ");
  const response = await handlers.POST(
    new NextRequest(`${ORIGIN}/api/auth/callback/cloudflare-access`, {
      method: "POST",
      headers: { cookie, "content-type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ csrfToken }),
    }),
  );

  const location = new URL(response.headers.get("location") ?? "", ORIGIN);
  expect(location.pathname).toBe("/signin");
  expect(Object.fromEntries(location.searchParams)).toEqual({
    error: "CredentialsSignin",
    code: "invitation_required",
  });
});
