/**
 * Records at a parent organization, with every backend intercepted in the
 * browser: one list over the organizations below it, each row naming its own,
 * and a record that is opened and read in the organization that holds it.
 */
import { expect, test, type Page, type Route } from "@playwright/test";

const org = (id: string, name: string) => ({ id, name, kind: "local" });
const ORGANIZATIONS = [org("acme-group", "Acme Group"), org("acme-north", "Acme North"), org("acme-south", "Acme South")];
const STAMP = "2026-01-02T03:04:05+00:00";
const uuid = (n: number) => `11111111-2222-4333-8444-${String(n).padStart(12, "0")}`;

const person = (n: number, firstName: string, organization: object, company: string) => ({
  id: uuid(n),
  name: { firstName, lastName: "Example" },
  emails: { primaryEmail: `${firstName.toLowerCase()}@example.com` },
  phones: { primaryPhoneNumber: "" },
  jobTitle: "",
  city: "Springfield",
  linkedinUrl: "",
  company: null,
  doNotContact: false,
  possibleDuplicate: false,
  lastActivityAt: STAMP,
  updatedAt: STAMP,
  createdAt: STAMP,
  affiliations: [{ companyId: uuid(90 + n), companyName: company, role: "owner" }],
  organization,
});
const PEOPLE = [
  person(1, "Alice", ORGANIZATIONS[1], "North Street Clinic"),
  person(2, "Bob", ORGANIZATIONS[2], "South Bay Studio"),
  person(3, "Carol", ORGANIZATIONS[0], "Example Partners"),
];

const json = (route: Route, body: unknown) =>
  route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });

async function open(page: Page) {
  const asked: { path: string; org: string | undefined }[] = [];
  await page.route("**/api/**", (route) => json(route, {}));
  await page.route("**/api/auth/session", (route) =>
    json(route, {
      user: { name: "Alice", email: "alice@example.com" },
      role: "owner",
      tenantId: "acme-group",
      homeTenantId: "acme-group",
      backendAuthorized: true,
      expires: "2099-01-01T00:00:00.000Z",
    }),
  );
  await page.route("**/api/bridge/api/**", (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace("/api/bridge/api", "");
    asked.push({ path, org: route.request().headers()["x-genus-organization"] });
    if (path === "/people/page") {
      const only = url.searchParams.get("organization");
      const people = PEOPLE.filter((p) => !only || (p.organization as { id: string }).id === only);
      return json(route, { people, total: people.length, offset: 0, limit: 50, hasMore: false, organizations: ORGANIZATIONS, unreadable: [] });
    }
    const found = PEOPLE.find((p) => path === `/people/${p.id}`);
    return json(route, found ?? {});
  });
  await page.goto("/?v=records");
  return asked;
}

test("a parent sees every organization's people, and opens one where it belongs", async ({ page }) => {
  const asked = await open(page);
  const table = page.getByTestId("records-list");
  await expect(table.getByRole("row")).toHaveCount(4);
  await expect(table.getByRole("row", { name: /Alice/ }).getByTitle("Organization: Acme North").last()).toBeVisible();

  await page.getByRole("combobox", { name: "Organization" }).selectOption("acme-south");
  await expect(table.getByRole("row")).toHaveCount(2);
  await page.getByRole("combobox", { name: "Organization" }).selectOption("");

  await page.getByRole("button", { name: "Alice Example" }).click();
  const panel = page.getByRole("complementary", { name: "Alice Example" });
  await expect(panel.getByTitle("Organization: Acme North")).toBeVisible();
  await expect(page).toHaveURL(/org=acme-north/);
  const about = asked.filter((a) => a.path.startsWith(`/people/${uuid(1)}`));
  expect(about.length).toBeGreaterThan(1);
  expect(about.every((a) => a.org === "acme-north")).toBe(true);
});

test("on a phone the organization stays on every row", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page);
  for (const { name } of ORGANIZATIONS) {
    await expect(page.getByTitle(`Organization: ${name}`).locator("visible=true")).toHaveCount(1);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});
