import { act, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Room } from "@/lib/rooms/types";
import type { ReviewItem, ReviewSchema, SuggestedReviewView } from "@/lib/rooms/review";

let capturedRoomEventHandler: ((event: { type: string; payload?: Record<string, unknown> }) => void) | null =
  null;

vi.mock("next-auth/react", () => ({
  // Mirrors real Auth.js bridgeSessionCallback: name, email and role, and NO user.id.
  useSession: () => ({
    data: { user: { name: "Member Reviewer", email: "member@example.com", role: "member" } },
    status: "authenticated",
  }),
}));

vi.mock("@/hooks/use-rooms", () => ({
  useRoomEvents: (
    _roomId: string,
    handler: (event: { type: string; payload?: Record<string, unknown> }) => void,
  ) => {
    capturedRoomEventHandler = handler;
  },
}));

vi.mock("@/components/chat-panel", () => ({
  ChatPanel: () => <div data-testid="mock-chat-panel" />,
}));

const fetchReviewViewsMock = vi.fn();
const fetchReviewItemsMock = vi.fn();
const fetchReviewItemMock = vi.fn();
const fetchSuggestedReviewViewMock = vi.fn();
const clearSuggestedReviewViewMock = vi.fn();

vi.mock("@/lib/rooms/review", async () => {
  const actual = await vi.importActual<typeof import("@/lib/rooms/review")>("@/lib/rooms/review");
  return {
    ...actual,
    fetchReviewViews: (...args: unknown[]) => fetchReviewViewsMock(...args),
    fetchReviewItems: (...args: unknown[]) => fetchReviewItemsMock(...args),
    fetchReviewItem: (...args: unknown[]) => fetchReviewItemMock(...args),
    fetchSuggestedReviewView: (...args: unknown[]) => fetchSuggestedReviewViewMock(...args),
    clearSuggestedReviewView: (...args: unknown[]) => clearSuggestedReviewViewMock(...args),
  };
});

import { ReviewWorkspace } from "@/components/rooms/review/review-workspace";

const SCHEMA: ReviewSchema = {
  item_kind: "example.candidate",
  columns: [{ key: "score", label: "Score", type: "number", sortable: true, filterable: true }],
  statuses: [
    { id: "new", label: "New", needs_decision: true },
    { id: "approved", label: "Approved", needs_decision: false },
  ],
  actions: [{ id: "approve", label: "Approve", style: "primary", next_status: "approved" }],
};

const ROOM = {
  id: "room-sse-1",
  kind: "review",
  title: "Candidates",
  agentId: "main",
  archivedAt: null,
  settings: { review_schema: SCHEMA },
} as unknown as Room;

const ITEM: ReviewItem = {
  id: "item-1",
  roomId: "room-sse-1",
  externalKey: "cand-1",
  itemKind: "example.candidate",
  title: "Alice Example",
  subtitle: "Channel A",
  status: "new",
  needsDecision: true,
  priorityScore: 85,
  fields: { score: 85 },
  suggestedFields: {},
  sections: [],
  crmPersonId: null,
  crmCompanyId: null,
  operationActionId: null,
  rev: 1,
  decidedBy: null,
  decidedAt: null,
  createdAt: "2026-12-30T10:00:00Z",
  updatedAt: "2026-12-30T10:00:00Z",
};

describe("ReviewWorkspace room.review_view SSE without session.user.id", () => {
  beforeEach(() => {
    capturedRoomEventHandler = null;
    vi.clearAllMocks();
    fetchReviewViewsMock.mockResolvedValue([]);
    fetchReviewItemsMock.mockResolvedValue({ items: [ITEM], total: 1, counts: { new: 1 } });
    fetchReviewItemMock.mockResolvedValue({ item: ITEM, decisions: [], linkedAction: null });
    clearSuggestedReviewViewMock.mockResolvedValue(undefined);
  });

  it("applies caller-scoped suggested view on SSE event even when session.user.id is undefined and ignores stale timestamps", async () => {
    const firstSuggestion: SuggestedReviewView = {
      filters: [{ field: "score", op: "gte", value: 80 }],
      sort: [{ field: "score", dir: "desc" }],
      search: "Alice",
      selectItemId: "item-1",
      label: "Top score 80+",
      updatedAt: "2026-12-30T12:00:00Z",
    };
    fetchSuggestedReviewViewMock.mockResolvedValueOnce(firstSuggestion);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ReviewWorkspace
          room={ROOM}
          canPost={true}
          canDecide={true}
          archived={false}
          chatRefresh={0}
          onActivityRead={vi.fn()}
        />
      </QueryClientProvider>,
    );

    await waitFor(() =>
      expect(screen.getAllByText("Alice Example").length).toBeGreaterThanOrEqual(1),
    );
    expect(capturedRoomEventHandler).not.toBeNull();

    // Deliver SSE event carrying only IDs while session.user.id is absent.
    await act(async () => {
      capturedRoomEventHandler?.({
        type: "room.review_view",
        payload: { room_id: "room-sse-1", user_id: "bridge-user-uuid-1" },
      });
    });

    await waitFor(() =>
      expect(screen.getByTestId("review-ai-view-banner").textContent).toContain("Top score 80+"),
    );
    expect(fetchSuggestedReviewViewMock).toHaveBeenCalledWith("room-sse-1");

    // Another member's SSE event returns the caller's unchanged updatedAt -> ignored cleanly.
    fetchSuggestedReviewViewMock.mockResolvedValueOnce({
      ...firstSuggestion,
      label: "Should not overwrite stale timestamp",
    });
    await act(async () => {
      capturedRoomEventHandler?.({
        type: "room.review_view",
        payload: { room_id: "room-sse-1", user_id: "other-member-uuid" },
      });
    });
    await waitFor(() => expect(fetchSuggestedReviewViewMock).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId("review-ai-view-banner").textContent).toContain("Top score 80+");
    expect(screen.getByTestId("review-ai-view-banner").textContent).not.toContain(
      "Should not overwrite stale timestamp",
    );
  });
});
