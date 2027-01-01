import { headers } from "next/headers";
import { redirect } from "next/navigation";

import { LocalSignInForm } from "@/components/local-signin-form";
import { bridgeLocalLoginOffered } from "@/lib/auth-local";
import { oidcProviderConfigured, signIn } from "@/lib/auth";
import { getServiceUrl } from "@/lib/services/registry";
import {
  CF_JWT_HEADER,
  cfAccessEnabled,
  resolveSignInMode,
} from "@/lib/cf-access";
import { isInvitationRequired } from "@/lib/sign-in-refusal";

/**
 * Sign-in page. When the deployment trusts Cloudflare Access and the edge
 * injected its JWT, this immediately hands off to /signin/cloudflare — the
 * operator authenticated at the edge already, so no second prompt. Otherwise
 * it renders the OIDC "Sign in with SSO" action (when configured). An `error`
 * query param always renders (never auto-redirects), breaking failure loops.
 */

const ERROR_MESSAGES: Record<string, string> = {
  CloudflareAccessFailed:
    "Cloudflare Access sign-in failed. Your identity was verified at the edge but the dashboard could not establish a session — check the bridge exchange and account binding.",
  CloudflareAccessUnavailable:
    "Cloudflare Access sign-in is not available for this request.",
  // Auth.js reports every failure after the identity provider answers as
  // `Configuration`: an account that is not set up for SSO yet, but also a
  // secret mismatch or an unreachable bridge. The copy must not blame the
  // account for what may be the server.
  Configuration:
    "Your sign-in could not be completed. Your account may not be set up for SSO yet: ask your administrator to invite you again or to enable SSO for your address. If sign-in fails for everyone, the dashboard cannot reach its sign-in service.",
};

// Shown for every refused account alike, so it does not claim to know why.
const INVITATION_MESSAGE =
  "You do not have access yet. Ask your administrator to invite you, then sign in again.";

export default async function SignInPage({
  searchParams,
}: {
  searchParams: Promise<{ callbackUrl?: string; error?: string; code?: string }>;
}) {
  const { callbackUrl, error, code } = await searchParams;
  const requestHeaders = await headers();
  const cfEnabled = cfAccessEnabled();
  const hasCfHeader = Boolean(requestHeaders.get(CF_JWT_HEADER));
  // Asked of the BRIDGE, not of this process's environment. The first-run
  // wizard turns local login on for the instance in config.yaml, which the
  // dashboard does not read, so the boot-time constant this used to read said
  // "off" for the whole of first run — and an operator who had just created
  // their account landed here with no form to use it in.
  const localEnabled = await bridgeLocalLoginOffered(
    getServiceUrl("bridge") || "http://localhost:9100",
  );

  const mode = resolveSignInMode({
    hasCfHeader,
    cfEnabled,
    oidcConfigured: oidcProviderConfigured(),
    errorParam: error,
  });

  const cloudflareSignIn = `/signin/cloudflare?callbackUrl=${encodeURIComponent(callbackUrl || "/")}`;
  if (mode === "cf-redirect") redirect(cloudflareSignIn);

  async function doSignIn() {
    "use server";
    await signIn("oidc", { redirectTo: callbackUrl || "/" });
  }

  const errorMessage = error
    ? isInvitationRequired({ code })
      ? INVITATION_MESSAGE
      : (ERROR_MESSAGES[error] ?? "Sign-in failed. Please try again.")
    : null;

  return (
    <main className="flex min-h-screen flex-col items-center justify-center bg-background p-6">
      <div className="glass-panel flex w-full max-w-sm flex-col items-center gap-6 px-8 py-10">
        <div className="flex flex-col items-center gap-3">
          <span
            aria-hidden
            className="flex size-10 items-center justify-center rounded-xl bg-gradient-to-br from-primary to-brand-2 text-white shadow-lg shadow-primary/20"
          >
            <svg viewBox="0 0 24 24" fill="currentColor" className="size-5">
              <path d="M13 2 4.5 13.5h5L8 22l8.5-11.5h-5L13 2z" />
            </svg>
          </span>
          <div className="flex flex-col items-center gap-1">
            <h1 className="text-xl font-semibold tracking-tight">Genus OS</h1>
            <p className="text-sm text-muted-foreground">Sign in to continue</p>
          </div>
        </div>
        {errorMessage && (
          <p className="text-center text-sm text-destructive">{errorMessage}</p>
        )}
        {/* The error in the address suppresses the automatic hand-off, so offer
            it by hand. A plain link: the route signs in, and must not be
            prefetched. */}
        {errorMessage && cfEnabled && hasCfHeader && (
          <a
            href={cloudflareSignIn}
            className="text-sm font-medium text-primary underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-ring focus-visible:outline-offset-2"
          >
            Sign in again
          </a>
        )}
        {localEnabled && <LocalSignInForm callbackUrl={callbackUrl || "/"} />}

        {mode === "oidc-button" && localEnabled && (
          <div className="flex w-full items-center gap-3">
            <span className="h-px flex-1 bg-border" aria-hidden />
            <span className="text-xs uppercase tracking-wide text-muted-foreground">
              or
            </span>
            <span className="h-px flex-1 bg-border" aria-hidden />
          </div>
        )}

        {mode === "oidc-button" ? (
          <form action={doSignIn} className="w-full">
            <button
              type="submit"
              className="w-full rounded-md bg-primary px-6 py-2.5 text-sm font-medium text-primary-foreground transition-[filter] hover:brightness-110 focus-visible:outline-2 focus-visible:outline-ring focus-visible:outline-offset-2"
            >
              Sign in with SSO
            </button>
          </form>
        ) : (
          !errorMessage &&
          !localEnabled && (
            <p className="text-center text-sm text-muted-foreground">
              {cfEnabled && !hasCfHeader
                ? "This deployment signs in through its access-protected hostname. Open the dashboard via its public URL."
                : "No sign-in method is configured for this deployment."}
            </p>
          )
        )}
      </div>
    </main>
  );
}

// Avoid static prerender — depends on request-time auth config and headers.
export const dynamic = "force-dynamic";

export async function generateMetadata() {
  return { title: "Sign in · Genus OS" };
}
