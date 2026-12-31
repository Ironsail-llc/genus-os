/**
 * The Inbox, for workspaces:
 * the caller's own notifications (workspace notes link to the workspace, and
 * reminders to the decision), read as THIS user (`toAgent` = their account
 * id), marked read one by one. A member's own approvals: `inbox-view.test.tsx`.
 */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { InboxView } from "../inbox-view";
import { REPORT_ID, reply } from "@/lib/rooms/__tests__/fixtures";
import { ME_ID, NOTE_ID, note } from "@/lib/rooms/__tests__/hub-fixtures";

const session = vi.hoisted(() => ({ role: "member" as string | undefined, status: "authenticated" }));
vi.mock("next-auth/react", () => ({
  useSession: () => ({ data: session.role ? { role: session.role } : null, status: session.status }),
}));

let notes: unknown[];
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  notes = [
    note(),
    note({
      id: "dddddddd-0000-4000-8000-000000000002",
      subject: "Agent finished",
      metadata: {},
      readAt: "2026-11-20T10:00:00Z",
    }),
  ];
  fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === "/api/bridge/api/auth/me") return reply({ id: ME_ID, role: "member" });
    if (url.startsWith("/api/bridge/api/notifications?")) return reply({ notifications: notes });
    if (url === `/api/bridge/api/notifications/${NOTE_ID}/read` && init?.method === "POST") {
      return reply({ success: true, id: NOTE_ID });
    }
    return reply({ error: "unexpected" }, 500);
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
  Object.assign(session, { role: "member", status: "authenticated" });
});

function renderView() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <InboxView visible />
    </QueryClientProvider>,
  );
}

describe("Inbox — notifications", () => {
  it.each(["viewer", "auditor"])("shows a %s their notifications alone, and asks for no decisions", async (role) => {
    session.role = role;
    renderView();
    expect(await screen.findByTestId("inbox-notifications")).toBeVisible();
    for (const part of ["inbox-restricted", "inbox-search", "inbox-loading", "inbox-error", "inbox-refresh"])
      expect(screen.queryByTestId(part)).toBeNull();
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/decisions"))).toEqual([]);
  });

  it("asks for nothing it may be refused while the role is unknown", () => {
    Object.assign(session, { role: undefined, status: "loading" });
    renderView();
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/decisions"))).toEqual([]);
  });

  it("lists the caller's own notifications, read as this user", async () => {
    renderView();
    const list = await screen.findByTestId("inbox-notifications");
    expect(within(list).getByText("New edition: Week 47")).toBeInTheDocument();
    expect(within(list).getByText("Agent finished")).toBeInTheDocument();
    const listing = fetchMock.mock.calls.map(([u]) => String(u)).find((u) => u.includes("/api/notifications?"))!;
    expect(new URL(listing, "http://x").searchParams.get("toAgent")).toBe(ME_ID);
  });

  it("links a workspace note to its workspace, opened in place", async () => {
    const push = vi.spyOn(window.history, "pushState");
    renderView();
    const link = await screen.findByTestId(`inbox-notification-open-${NOTE_ID}`);
    expect(link).toHaveAttribute("href", `/?v=work&room=${REPORT_ID}`);
    fireEvent.click(link);
    expect(push).toHaveBeenCalledWith(null, "", `/?v=work&room=${REPORT_ID}`);
    push.mockRestore();
  });

  it("marks one notification read, for this user only", async () => {
    renderView();
    fireEvent.click(await screen.findByTestId(`inbox-notification-read-${NOTE_ID}`));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        `/api/bridge/api/notifications/${NOTE_ID}/read`,
        expect.objectContaining({ method: "POST" }),
      ),
    );
    await waitFor(() => expect(screen.queryByTestId(`inbox-notification-read-${NOTE_ID}`)).toBeNull());
    expect(screen.getByTestId(`inbox-notification-${NOTE_ID}`)).not.toHaveAttribute("data-unread");
  });

  it("offers no mark-read on a note already read", async () => {
    renderView();
    await screen.findByTestId("inbox-notifications");
    expect(screen.queryByTestId("inbox-notification-read-dddddddd-0000-4000-8000-000000000002")).toBeNull();
  });

  it("says so when there are none", async () => {
    notes = [];
    renderView();
    expect(await screen.findByTestId("inbox-notifications-empty")).toBeInTheDocument();
  });

  it("says the notifications could not be read, rather than none", async () => {
    fetchMock.mockImplementation(async () => reply({ error: "down" }, 502));
    renderView();
    expect(await screen.findByTestId("inbox-notifications-error")).toHaveTextContent("502");
  });

  it("opens the decision a reminder is about, and nothing outside the app", async () => {
    const link = `/?v=inbox&item=action:${REPORT_ID}`;
    notes = [
      note({ metadata: { event: "decision_reminder", link } }),
      note({ id: "dddddddd-0000-4000-8000-000000000003", metadata: { link: "https://example.com/?v=inbox" } }),
    ];
    renderView();
    const open = await screen.findByTestId(`inbox-notification-link-${NOTE_ID}`);
    expect(open).toHaveAttribute("href", link);
    expect(screen.queryByTestId("inbox-notification-link-dddddddd-0000-4000-8000-000000000003")).toBeNull();
  });
});
