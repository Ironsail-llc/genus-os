/**
 * The sign-in page renders the password form from the BRIDGE's live answer.
 *
 * It used to read `GENUS_LOCAL_LOGIN` out of this process's environment, fixed
 * at boot. The first-run wizard turns local login on for the INSTANCE — in
 * config.yaml, which the dashboard does not read — so an operator who had just
 * created their account, restarted the dashboard, and come here still found a
 * page with nothing on it until someone also set an environment variable.
 *
 * `GET /api/auth/methods` is public and is the endpoint that already exists to
 * answer "which sign-in methods does this instance offer".
 */

import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

let requestHeaders = new Headers();
vi.mock("next/headers", () => ({
  headers: async () => requestHeaders,
}));
vi.mock("next/navigation", () => ({
  redirect: vi.fn(),
}));
vi.mock("@/lib/auth", () => ({
  oidcProviderConfigured: () => false,
  signIn: vi.fn(),
}));
vi.mock("@/lib/services/registry", () => ({
  getServiceUrl: () => "http://bridge.test:9100",
}));
vi.mock("@/components/local-signin-form", () => ({
  LocalSignInForm: () => <form data-testid="local-form" />,
}));

const SignInPage = (await import("@/app/signin/page")).default;

function stubMethods(payload: unknown, ok = true) {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        ({ ok, status: ok ? 200 : 404, json: async () => payload }) as Response,
    ),
  );
}

async function renderPage() {
  const element = await SignInPage({
    searchParams: Promise.resolve({}),
  } as Parameters<typeof SignInPage>[0]);
  render(element);
}

describe("the sign-in page", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it("renders the password form when the bridge offers local login", async () => {
    // Deliberately with the env var UNSET: the whole point is that the boot
    // constant is no longer what decides.
    vi.stubEnv("GENUS_LOCAL_LOGIN", "");
    stubMethods({ local: true, oidc: [], cloudflare_access: false });

    await renderPage();

    expect(screen.getByTestId("local-form")).toBeInTheDocument();
  });

  it("renders no password form when the bridge does not offer it", async () => {
    // Even with the env var set — the bridge is the authority, and a form over
    // a route that 404s helps nobody.
    vi.stubEnv("GENUS_LOCAL_LOGIN", "true");
    stubMethods({ local: false, oidc: [], cloudflare_access: false });

    await renderPage();

    expect(screen.queryByTestId("local-form")).not.toBeInTheDocument();
  });

  it("renders no password form when the bridge cannot be reached", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("connection refused");
      }),
    );

    await renderPage();

    expect(screen.queryByTestId("local-form")).not.toBeInTheDocument();
  });

  it("explains a refused sign-in instead of showing a bare failure", async () => {
    stubMethods({ local: false, oidc: ["https://idp.example.com"], cloudflare_access: false });

    const element = await SignInPage({
      searchParams: Promise.resolve({ error: "Configuration" }),
    } as Parameters<typeof SignInPage>[0]);
    render(element);

    // Auth.js uses `Configuration` for server faults too, so the copy must
    // offer the account as a possible cause without asserting it.
    expect(screen.getByText(/ask your administrator/i)).toBeInTheDocument();
    expect(screen.getByText(/may not be set up/i)).toBeInTheDocument();
    expect(screen.getByText(/fails for everyone/i)).toBeInTheDocument();
    expect(screen.queryByText(/not set up for sign-in yet/i)).not.toBeInTheDocument();
  });

  it("tells an uninvited person to ask for an invitation", async () => {
    stubMethods({ local: false, oidc: ["https://idp.example.com"], cloudflare_access: false });

    const element = await SignInPage({
      searchParams: Promise.resolve({
        error: "CredentialsSignin",
        code: "invitation_required",
      }),
    } as Parameters<typeof SignInPage>[0]);
    render(element);

    expect(screen.getByText(/ask your administrator to invite you/i)).toBeInTheDocument();
    expect(screen.queryByText(/please try again/i)).not.toBeInTheDocument();
  });

  describe("after a refusal behind Cloudflare Access", () => {
    afterEach(() => {
      requestHeaders = new Headers();
    });

    async function renderRefusal(withHeader: boolean) {
      vi.stubEnv("CF_ACCESS_TEAM_DOMAIN", "https://team.example.com");
      vi.stubEnv("CF_ACCESS_AUD", "aud-tag-1");
      if (withHeader) requestHeaders = new Headers({ "cf-access-jwt-assertion": "jwt" });
      stubMethods({ local: false, oidc: [], cloudflare_access: true });
      render(
        await SignInPage({
          searchParams: Promise.resolve({
            error: "CredentialsSignin",
            code: "invitation_required",
            callbackUrl: "/fleet?tab=a&b=c",
          }),
        } as Parameters<typeof SignInPage>[0]),
      );
    }

    it("offers a way to sign in again", async () => {
      // The error in the address suppresses the automatic hand-off, and there
      // is no SSO button here, so without a link the page is a dead end.
      await renderRefusal(true);
      expect(screen.getByRole("link", { name: /sign in again/i })).toHaveAttribute(
        "href",
        "/signin/cloudflare?callbackUrl=%2Ffleet%3Ftab%3Da%26b%3Dc",
      );
    });

    it("offers no link that could not work", async () => {
      await renderRefusal(false);
      expect(screen.queryByRole("link")).not.toBeInTheDocument();
    });
  });
});
