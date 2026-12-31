/** A review list longer than one page: true totals, and every item within reach. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ReviewWorkspace } from "@/components/rooms/review/review-workspace";
import { reply, room } from "@/lib/rooms/__tests__/fixtures";
import type { ReviewItem } from "@/lib/rooms/review";

vi.mock("@/lib/event-bus/use-event-stream", () => ({
  useEventStream: () => ({ events: [], connected: true, synced: true }),
}));
vi.mock("next-auth/react", () => ({ useSession: () => ({ data: { user: { id: "u-1" } } }) }));
vi.mock("@/components/chat-panel", () => ({ ChatPanel: () => null }));

const SCHEMA = {
  item_kind: "example.order",
  columns: [],
  statuses: [
    { id: "new", label: "New", needs_decision: true },
    { id: "approved", label: "Approved", needs_decision: false },
  ],
  actions: [{ id: "approve", label: "Approve", next_status: "approved" }],
};
const PAGE = 200;
/** 230 pending items, then 20 approved ones, in the order the server gives them. */
const ALL = Array.from({ length: 250 }, (_, i) => ({
  id: `i-${i + 1}`, roomId: "r", externalKey: `k-${i + 1}`, itemKind: "example.order", title: `Order ${i + 1}`,
  subtitle: "", status: i < 230 ? "new" : "approved", needsDecision: i < 230, priorityScore: null, fields: {},
  suggestedFields: {}, sections: [], crmPersonId: null, crmCompanyId: null, operationActionId: null, rev: 1,
  decidedBy: null, decidedAt: null, createdAt: null, updatedAt: null,
})) as unknown as ReviewItem[];

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), "http://x");
      const one = /\/review\/items\/([^/]+)$/.exec(url.pathname);
      if (one) {
        const item = ALL.find((i) => i.id === one[1]);
        return item ? reply({ item, decisions: [], linkedAction: null }) : reply({ error: "Not found" }, 404);
      }
      if (url.pathname.endsWith("/review/items")) {
        const offset = Number(url.searchParams.get("offset") ?? 0);
        return reply({ items: ALL.slice(offset, offset + PAGE), total: 250, counts: { new: 230, approved: 20 } });
      }
      return reply({ views: [] });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

function show(initialItemId?: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ReviewWorkspace
        room={{ ...room(), settings: { review_schema: SCHEMA } } as never}
        canPost canDecide archived={false} chatRefresh={0} onActivityRead={() => {}}
        initialItemId={initialItemId}
      />
    </QueryClientProvider>,
  );
}

it("says the true total and shows the rest on request", async () => {
  show();
  await screen.findByTestId("review-row-i-1");
  expect(screen.getByTestId("review-view-all")).toHaveTextContent("All (250)");
  expect(screen.getByText("Select 200 shown")).toBeInTheDocument();
  expect(screen.queryByTestId("review-row-i-201")).toBeNull();
  fireEvent.click(screen.getByTestId("review-more"));
  await screen.findByTestId("review-row-i-250");
  expect(screen.getAllByTestId(/^review-row-/)).toHaveLength(250);
  expect(screen.queryByTestId("review-more")).toBeNull();
  expect(screen.getByText("Select all (250)")).toBeInTheDocument();
});

it("counts every item in the board's columns and can fill each one", async () => {
  show();
  await screen.findByTestId("review-row-i-1");
  fireEvent.click(screen.getByTestId("review-mode-board"));
  expect(screen.getByTestId("review-board-count-new")).toHaveTextContent("230");
  expect(screen.getByTestId("review-board-count-approved")).toHaveTextContent("20");
  const approved = screen.getByTestId("review-board-col-approved");
  expect(within(approved).queryByText("No items")).toBeNull();
  fireEvent.click(within(approved).getByRole("button", { name: "Show more" }));
  await screen.findByTestId("review-board-card-i-250");
  expect(within(approved).queryByRole("button", { name: "Show more" })).toBeNull();
});

it("fills the column of statuses the list no longer has, without reading the whole list", async () => {
  // 20 of the 250 have such a status, 5 of them on each page of 50.
  const offsets: number[] = [];
  const old = ALL.map((item, n) => (n >= 200 || n % 50 >= 5 ? item : { ...item, status: "retired" }));
  const plain = globalThis.fetch;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "http://x");
    if (!url.pathname.endsWith("/review/items")) return plain(input);
    const offset = Number(url.searchParams.get("offset") ?? 0);
    offsets.push(offset);
    return reply({ items: old.slice(offset, offset + 50), total: 250, counts: { new: 210, approved: 20, retired: 20 } });
  }));
  show();
  await screen.findByTestId("review-row-i-6");
  fireEvent.click(screen.getByTestId("review-mode-board"));
  const other = screen.getByTestId("review-board-col-__other__");
  expect(within(other).getAllByTestId(/^review-board-card-/)).toHaveLength(5);
  fireEvent.click(within(other).getByRole("button", { name: "Show more" }));
  await waitFor(() => expect(within(other).getAllByTestId(/^review-board-card-/)).toHaveLength(10));
  await new Promise((r) => setTimeout(r, 100));
  expect(offsets).toEqual([0, 50]);
});

it("opens an item a link names, on a page nobody has loaded", async () => {
  show("i-240");
  await screen.findByTestId("review-row-i-1");
  expect(await screen.findByRole("heading", { name: "Order 240" })).toBeInTheDocument();
  // Choosing another one still works, and leaves the link behind.
  fireEvent.click(screen.getByTestId("review-row-i-2"));
  expect(await screen.findByRole("heading", { name: "Order 2" })).toBeInTheDocument();
});

it("opens the first item when the link's item is gone", async () => {
  show("i-999");
  await waitFor(() => expect(screen.getByRole("heading", { name: "Order 1" })).toBeInTheDocument());
});
