import HomeClient from "@/components/home-client";

/**
 * `/account/connections`: the apps the Assistant may use as the signed-in
 * person. A page of the dashboard with an address of its own, because an app
 * sends the browser back here after a sign-in.
 */
export const dynamic = "force-dynamic";

export default function ConnectionsPage() {
  return <HomeClient />;
}
