import HomeClient from "@/components/home-client";

/**
 * `/connections/callback`: where an app sends the browser back to after a
 * person signed in to it. It is Your accounts, which takes the secrets out of
 * the address, finishes the sign-in and says how it went.
 */
export const dynamic = "force-dynamic";

export default function ConnectionsCallbackPage() {
  return <HomeClient />;
}
