import { useEffect } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { ReviewBoardPane } from "@/components/rooms/review/review-board-pane";
import { ReviewBulkBar } from "@/components/rooms/review/review-bulk-bar";
import { ReviewComparePane } from "@/components/rooms/review/review-compare-pane";
import { ReviewItemPane } from "@/components/rooms/review/review-item-pane";
import { ReviewListPane } from "@/components/rooms/review/review-list-pane";
import { ReviewWorkspace } from "@/components/rooms/review/review-workspace";
import { normalizePending } from "@/lib/inbox/pending";
import { can } from "@/lib/rooms/access";
import { ROOM_GROUP_LABELS, ROOM_KIND_LABELS } from "@/lib/rooms/labels";
import type { ReviewItem, ReviewSchema, ReviewView } from "@/lib/rooms/review";
import type { Room } from "@/lib/rooms/types";

vi.mock("@/lib/event-bus/use-event-stream", () => ({
  useEventStream: () => ({ events: [], connected: true, synced: true }),
}));

vi.mock("next-auth/react", () => ({
  useSession: () => ({ data: { user: { id: "user-1" } } }),
}));

let chatMountCount = 0;
vi.mock("@/components/chat-panel", () => ({
  ChatPanel: function MockChatPanel() {
    useEffect(() => {
      chatMountCount += 1;
    }, []);
    return <div data-testid="mock-chat-panel" />;
  },
}));

afterEach(() => {
  vi.unstubAllGlobals();
});

const SCHEMA: ReviewSchema = {
  item_kind: "example.candidate",
  columns: [
    { key: "score", label: "Score", type: "number", sortable: true, filterable: true },
    { key: "channel", label: "Channel", type: "text", sortable: true, filterable: true },
  ],
  statuses: [
    { id: "new", label: "New", needs_decision: true },
    { id: "hold", label: "Hold", needs_decision: true },
    { id: "approved", label: "Approved", needs_decision: false },
    { id: "rejected", label: "Rejected", needs_decision: false },
  ],
  editable_fields: [
    { key: "fit_rating", label: "Fit rating", type: "select", options: [0, 25, 50, 75, 100] },
    { key: "quality_rating", label: "Quality rating", type: "select", options: [0, 50, 100] },
  ],
  actions: [
    {
      id: "approve",
      label: "Approve",
      style: "primary",
      next_status: "approved",
      requires_reason: false,
      requires_fields: ["fit_rating", "quality_rating"],
      approves_action: true,
    },
    {
      id: "hold",
      label: "Hold",
      style: "secondary",
      next_status: "hold",
      requires_reason: true,
    },
    {
      id: "reject",
      label: "Reject",
      style: "destructive",
      next_status: "rejected",
      requires_reason: true,
      cancels_action: true,
    },
  ],
};

const ITEMS: ReviewItem[] = [
  {
    id: "item-1",
    roomId: "room-1",
    externalKey: "cand-1",
    itemKind: "example.candidate",
    title: "Alice Smith",
    subtitle: "Instagram",
    status: "new",
    needsDecision: true,
    priorityScore: 84,
    fields: { score: 84, channel: "Instagram" },
    suggestedFields: { fit_rating: 75, quality_rating: 100 },
    sections: [
      { kind: "summary", title: "Overview", text: "Strong campaign match." },
      { kind: "reasons", title: "Why", items: ["Engagement 3.8%", "US audience 74%"] },
      {
        kind: "evidence_links",
        title: "Evidence",
        links: [{ label: "Recent post", url: "https://example.com/posts/1" }],
      },
      {
        kind: "draft_email",
        title: "Outreach draft",
        from: "assistant@example.com",
        reply_to: "reviewer@example.com",
        to: ["alice@example.com"],
        subject: "Partnership idea",
        body: "Hi Alice, we loved your recent post.",
      },
    ],
    crmPersonId: "person-1",
    crmCompanyId: null,
    operationActionId: "action-1",
    rev: 1,
    decidedBy: null,
    decidedAt: null,
    createdAt: "2026-12-30T10:00:00Z",
    updatedAt: "2026-12-30T10:00:00Z",
  },
  {
    id: "item-2",
    roomId: "room-1",
    externalKey: "cand-2",
    itemKind: "example.candidate",
    title: "Bob Lee",
    subtitle: "TikTok",
    status: "hold",
    needsDecision: true,
    priorityScore: 71,
    fields: { score: 71, channel: "TikTok" },
    suggestedFields: {},
    sections: [],
    crmPersonId: null,
    crmCompanyId: null,
    operationActionId: null,
    rev: 1,
    decidedBy: null,
    decidedAt: null,
    createdAt: "2026-12-30T09:00:00Z",
    updatedAt: "2026-12-30T09:00:00Z",
  },
];

const VIEWS: ReviewView[] = [
  {
    id: "view-1",
    roomId: "room-1",
    name: "Needs a decision",
    filters: [{ field: "needs_decision", op: "eq", value: true }],
    sort: [{ field: "score", dir: "desc" }],
    columns: ["score", "channel"],
    shared: true,
    isDefault: true,
    createdBy: "user-1",
  },
];

describe("Review list workspace access & labels", () => {
  it("registers review kind labels and decide_review permissions", () => {
    expect(ROOM_GROUP_LABELS.review).toBe("Review lists");
    expect(ROOM_KIND_LABELS.review).toBe("Review list");
    expect(can("shared", "decide_review")).toBe(true);
    expect(can("viewer", "decide_review")).toBe(false);
    expect(can("assigned", "decide_review", true)).toBe(false);
  });
});

describe("ReviewListPane", () => {
  it("renders items, saved views, search filter, and selection", () => {
    const onSelect = vi.fn();
    render(
      <ReviewListPane
        schema={SCHEMA}
        items={ITEMS}
        views={VIEWS}
        activeViewId="view-1"
        selectedItemId="item-1"
        search=""
        onSearchChange={vi.fn()}
        onSelectView={vi.fn()}
        onSelectItem={onSelect}
        onSaveView={vi.fn()}
      />,
    );

    expect(screen.getByText("Alice Smith")).toBeTruthy();
    expect(screen.getByText("Bob Lee")).toBeTruthy();
    fireEvent.click(screen.getByTestId("review-row-item-2"));
    expect(onSelect).toHaveBeenCalledWith("item-2");
  });
});

const LINKED_ACTION = {
  id: "action-1",
  kind: "room.email",
  status: "review",
  payload: {
    sender: "assistant@example.com",
    reply_to: "reviewer@example.com",
    recipient: ["alice@example.com"],
    subject: "Partnership idea",
    body: "Hi Alice, we loved your recent post.",
  },
  expiresAt: "2027-01-06T00:00:00Z",
  decidedBy: null,
  decidedAt: null,
};

describe("ReviewItemPane", () => {
  it("requires human acceptance of suggested fields before enabling Approve and submits decision", async () => {
    const onDecide = vi.fn().mockResolvedValue({ ok: true });
    render(
      <ReviewItemPane
        schema={SCHEMA}
        item={ITEMS[0]}
        decisions={[]}
        linkedAction={LINKED_ACTION}
        canDecide={true}
        onDecide={onDecide}
      />,
    );

    // Structured sections render cleanly (no raw JSON).
    expect(screen.getByText("Strong campaign match.")).toBeTruthy();
    expect(screen.getByText("Engagement 3.8%")).toBeTruthy();
    expect(screen.getAllByText("Hi Alice, we loved your recent post.").length).toBeGreaterThanOrEqual(
      1,
    );

    // Approve button is disabled until required fields are human-confirmed.
    const approveBtn = screen.getByTestId("review-action-approve") as HTMLButtonElement;
    expect(approveBtn.disabled).toBe(true);

    // Accept both AI-suggested values via 1-click controls.
    fireEvent.click(screen.getByTestId("accept-suggestion-fit_rating"));
    fireEvent.click(screen.getByTestId("accept-suggestion-quality_rating"));

    expect(approveBtn.disabled).toBe(false);
    fireEvent.click(approveBtn);

    await waitFor(() => {
      expect(onDecide).toHaveBeenCalledWith({
        actionId: "approve",
        expectedRev: 1,
        reason: "",
        fields: { fit_rating: 75, quality_rating: 100 },
      });
    });
  });

  it("enforces reason for Hold and disables controls for read-only viewers", () => {
    const onDecide = vi.fn();
    const { rerender } = render(
      <ReviewItemPane
        schema={SCHEMA}
        item={ITEMS[0]}
        decisions={[]}
        canDecide={true}
        onDecide={onDecide}
      />,
    );

    fireEvent.click(screen.getByTestId("review-action-hold"));
    expect(onDecide).not.toHaveBeenCalled();
    expect(screen.getByTestId("review-decision-error")).toBeTruthy();

    rerender(
      <ReviewItemPane
        schema={SCHEMA}
        item={ITEMS[0]}
        decisions={[]}
        canDecide={false}
        onDecide={onDecide}
      />,
    );
    expect((screen.getByTestId("review-action-hold") as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("Inbox review_summary rollup", () => {
  it("reads one line per review list", () => {
    const pending = normalizePending({
      scope: "own",
      count: 1,
      pending: [
        {
          kind: "review_summary",
          id: "room-1",
          room_id: "room-1",
          question: "Creators to review: 12 items need a decision",
          detail: "/?v=work&room=room-1",
          pending_count: 12,
          link: "/?v=work&room=room-1",
          mine: true,
        },
      ],
    });
    expect(pending).toHaveLength(1);
    expect(pending[0].kind).toBe("review_summary");
  });
});

describe("Review linked action visibility & SSE room gate", () => {
  it("renders the exact non-truncated linked operation_action payload above Approve", () => {
    render(
      <ReviewItemPane
        schema={SCHEMA}
        item={ITEMS[0]}
        decisions={[]}
        linkedAction={{
          id: "action-1",
          kind: "room.email",
          status: "review",
          payload: {
            sender: "assistant@example.com",
            reply_to: "reviewer@example.com",
            recipient: ["real-recipient@example.com"],
            subject: "Real Linked Subject",
            body: "Exact payload text that will be sent on approval.",
          },
          expiresAt: "2027-01-06T00:00:00Z",
          decidedBy: null,
          decidedAt: null,
        }}
        canDecide={true}
        onDecide={vi.fn().mockResolvedValue({ ok: true })}
      />,
    );

    const card = screen.getByTestId("review-linked-action");
    expect(card.textContent).toContain("real-recipient@example.com");
    expect(card.textContent).toContain("Real Linked Subject");
    expect(card.textContent).toContain("Exact payload text that will be sent on approval.");
    expect(card.textContent).toContain("2027-01-06T00:00:00Z");
  });

  it("strips non-ID fields from room.review_view through createRoomGate while keeping user_id", async () => {
    const { createRoomGate } = await import("@/lib/event-bus/room-gate");
    const gate = createRoomGate({
      loadRoomIds: async () => new Set(["11111111-1111-4111-8111-111111111111"]),
    });
    const out = await gate.filter([
      {
        type: "room.review_view",
        payload: {
          room_id: "11111111-1111-4111-8111-111111111111",
          tenant_id: "tenant-a",
          user_id: "user-1",
          filters: [{ field: "score", op: "gte", value: 75 }],
          search: "secret",
        },
      },
    ]);
    expect(out).toHaveLength(1);
    expect(out[0].payload).toEqual({
      room_id: "11111111-1111-4111-8111-111111111111",
      tenant_id: "tenant-a",
      user_id: "user-1",
    });
  });

  it("handles boolean toggles and decimal/empty number inputs accurately", async () => {
    const numBoolSchema: ReviewSchema = {
      ...SCHEMA,
      editable_fields: [
        { key: "confirmed_score", label: "Confirmed score", type: "number" },
        { key: "verified", label: "Verified", type: "boolean" },
      ],
      actions: [
        {
          id: "approve",
          label: "Approve",
          style: "primary",
          next_status: "approved",
          requires_fields: ["confirmed_score", "verified"],
        },
      ],
    };
    const onDecide = vi.fn().mockResolvedValue({ ok: true });
    render(
      <ReviewItemPane
        schema={numBoolSchema}
        item={{ ...ITEMS[0], fields: {}, suggestedFields: {} }}
        decisions={[]}
        canDecide={true}
        onDecide={onDecide}
      />,
    );

    const approveBtn = screen.getByTestId("review-action-approve") as HTMLButtonElement;
    const numInput = screen.getByTestId("field-confirmed_score-input") as HTMLInputElement;
    // Typing decimal "84." preserves text while typing, then "84.5" sets numeric 84.5.
    fireEvent.change(numInput, { target: { value: "84." } });
    expect(numInput.value).toBe("84.");
    fireEvent.change(numInput, { target: { value: "84.5" } });
    // Clearing input leaves required field unset (NOT 0!).
    fireEvent.change(numInput, { target: { value: "" } });
    fireEvent.click(screen.getByTestId("field-verified-bool-true"));
    expect(approveBtn.disabled).toBe(true);

    // Entering valid decimal + boolean enables Approve and submits real typed values.
    fireEvent.change(numInput, { target: { value: "84.5" } });
    expect(approveBtn.disabled).toBe(false);
    fireEvent.click(approveBtn);
    await waitFor(() => {
      expect(onDecide).toHaveBeenCalledWith({
        actionId: "approve",
        expectedRev: 1,
        reason: "",
        fields: { confirmed_score: 84.5, verified: true },
      });
    });
  });

  it("renders string recipients (sales.email) and extra payload fields without hiding anything", () => {
    render(
      <ReviewItemPane
        schema={SCHEMA}
        item={ITEMS[0]}
        decisions={[]}
        linkedAction={{
          id: "action-sales-1",
          kind: "sales.email",
          status: "review",
          payload: {
            sender: "outreach@example.com",
            recipient: "prospect@example.com",
            subject: "Follow up",
            body: "Checking in on your request.",
            bcc: ["audit@example.com"],
            amount: 250,
          },
          expiresAt: "2027-01-06T00:00:00Z",
          decidedBy: null,
          decidedAt: null,
        }}
        canDecide={true}
        onDecide={vi.fn().mockResolvedValue({ ok: true })}
      />,
    );

    const card = screen.getByTestId("review-linked-action");
    expect(card.textContent).toContain("prospect@example.com");
    expect(card.textContent).toContain("Follow up");
    expect(card.textContent).toContain("Checking in on your request.");
    const extra = screen.getByTestId("review-linked-action-extra");
    expect(extra.textContent).toContain("audit@example.com");
    expect(extra.textContent).toContain("250");
  });

  it("disables Approve while linked action is unloaded/missing while keeping Hold/Reject available", () => {
    render(
      <ReviewItemPane
        schema={SCHEMA}
        item={{
          ...ITEMS[0],
          fields: { ...ITEMS[0].fields, fit_rating: 75, quality_rating: 100 },
        }}
        decisions={[]}
        linkedAction={null}
        linkedActionError={true}
        canDecide={true}
        onDecide={vi.fn().mockResolvedValue({ ok: true })}
        onReload={vi.fn()}
      />,
    );

    expect(screen.getByTestId("review-linked-action-unavailable")).toBeTruthy();
    expect((screen.getByTestId("review-action-approve") as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByTestId("review-action-hold") as HTMLButtonElement).disabled).toBe(false);
    expect((screen.getByTestId("review-action-reject") as HTMLButtonElement).disabled).toBe(false);
  });

  it("populates already-confirmed editable fields on initial mount without extra render", () => {
    render(
      <ReviewItemPane
        schema={SCHEMA}
        item={{
          ...ITEMS[0],
          fields: { ...ITEMS[0].fields, fit_rating: 75, quality_rating: 100 },
        }}
        decisions={[]}
        linkedAction={LINKED_ACTION}
        canDecide={true}
        onDecide={vi.fn().mockResolvedValue({ ok: true })}
      />,
    );
    const approveBtn = screen.getByTestId("review-action-approve") as HTMLButtonElement;
    expect(approveBtn.disabled).toBe(false);
  });
});

const ITEM_3: ReviewItem = {
  id: "item-3",
  roomId: "room-1",
  externalKey: "cand-3",
  itemKind: "example.candidate",
  title: "Carol Cruz",
  subtitle: "YouTube",
  status: "approved",
  needsDecision: false,
  priorityScore: 92,
  fields: { score: 92, channel: "YouTube", fit_rating: 100, quality_rating: 100 },
  suggestedFields: { fit_rating: 75, quality_rating: 100 },
  sections: [
    {
      kind: "evidence_links",
      title: "Evidence",
      links: [{ label: "Channel review", url: "https://example.com/channels/carol", note: "Verified" }],
    },
  ],
  crmPersonId: null,
  crmCompanyId: null,
  operationActionId: null,
  rev: 3,
  decidedBy: "user-1",
  decidedAt: "2026-12-30T11:00:00Z",
  createdAt: "2026-12-30T08:00:00Z",
  updatedAt: "2026-12-30T11:00:00Z",
};

const ALL_ITEMS: ReviewItem[] = [...ITEMS, ITEM_3];

function reviewRoom(schema: ReviewSchema = SCHEMA): Room {
  return {
    id: "room-1",
    kind: "review",
    title: "Candidates to review",
    agentId: "main",
    instructions: "",
    paused: false,
    archived: false,
    unread: 0,
    lastActivityAt: "2026-12-30T11:00:00Z",
    rev: 1,
    access: "assigned",
    members: [],
    settings: { review_schema: schema },
  };
}

describe("ReviewListPane bulk checkboxes", () => {
  it("supports per-row selection and select-all visible toggling", () => {
    const onToggleCheck = vi.fn();
    const onToggleCheckAll = vi.fn();
    render(
      <ReviewListPane
        schema={SCHEMA}
        items={ITEMS}
        views={VIEWS}
        activeViewId="view-1"
        selectedItemId="item-1"
        search=""
        checkedIds={new Set(["item-1"])}
        onToggleCheck={onToggleCheck}
        onToggleCheckAll={onToggleCheckAll}
        onSearchChange={vi.fn()}
        onSelectView={vi.fn()}
        onSelectItem={vi.fn()}
      />,
    );

    const row1Check = screen.getByTestId("review-check-item-1") as HTMLInputElement;
    const row2Check = screen.getByTestId("review-check-item-2") as HTMLInputElement;
    expect(row1Check.checked).toBe(true);
    expect(row2Check.checked).toBe(false);

    fireEvent.click(row2Check);
    expect(onToggleCheck).toHaveBeenCalledWith("item-2");

    fireEvent.click(screen.getByTestId("review-select-all"));
    expect(onToggleCheckAll).toHaveBeenCalledWith(["item-1", "item-2"], true);
  });
});

describe("ReviewBulkBar", () => {
  it("filters out actions requiring per-item fields, prompts for shared reason, and shows Compare (N) for 2-3 items", async () => {
    const onBulkDecide = vi.fn().mockResolvedValue(undefined);
    const onCompare = vi.fn();
    const { rerender } = render(
      <ReviewBulkBar
        schema={SCHEMA}
        selectedItems={[ITEMS[0]]}
        canDecide={true}
        onClear={vi.fn()}
        onCompare={onCompare}
        onBulkDecide={onBulkDecide}
      />,
    );

    expect(screen.getByTestId("review-bulk-count")).toHaveTextContent("1 selected");
    // Only 1 selected -> Compare hidden.
    expect(screen.queryByTestId("review-bulk-compare")).toBeNull();
    // Approve requires per-item fields (fit_rating, quality_rating) -> excluded from bulk bar.
    expect(screen.queryByTestId("review-bulk-action-approve")).toBeNull();
    expect(screen.getByTestId("review-bulk-action-hold")).toBeTruthy();
    expect(screen.getByTestId("review-bulk-action-reject")).toBeTruthy();

    rerender(
      <ReviewBulkBar
        schema={SCHEMA}
        selectedItems={ITEMS}
        canDecide={true}
        onClear={vi.fn()}
        onCompare={onCompare}
        onBulkDecide={onBulkDecide}
      />,
    );

    const compareBtn = screen.getByTestId("review-bulk-compare");
    expect(compareBtn).toHaveTextContent("Compare (2)");
    fireEvent.click(compareBtn);
    expect(onCompare).toHaveBeenCalledTimes(1);

    // Hold requires a shared reason.
    fireEvent.click(screen.getByTestId("review-bulk-action-hold"));
    fireEvent.click(screen.getByTestId("review-bulk-reason-confirm"));
    expect(onBulkDecide).not.toHaveBeenCalled();
    expect(screen.getByTestId("review-bulk-error")).toBeTruthy();

    fireEvent.change(screen.getByTestId("review-bulk-reason-input"), {
      target: { value: "Need additional examples" },
    });
    fireEvent.click(screen.getByTestId("review-bulk-reason-confirm"));
    await waitFor(() => {
      expect(onBulkDecide).toHaveBeenCalledWith("hold", "Need additional examples");
    });
  });

  it("hides bulk decision buttons for read-only viewers while still allowing Compare", () => {
    render(
      <ReviewBulkBar
        schema={SCHEMA}
        selectedItems={ITEMS}
        canDecide={false}
        onClear={vi.fn()}
        onCompare={vi.fn()}
        onBulkDecide={vi.fn()}
      />,
    );

    expect(screen.getByTestId("review-bulk-compare")).toHaveTextContent("Compare (2)");
    expect(screen.queryByTestId("review-bulk-action-hold")).toBeNull();
    expect(screen.queryByTestId("review-bulk-action-reject")).toBeNull();
  });
});

describe("ReviewComparePane", () => {
  it("renders side-by-side columns with schema columns, confirmed vs suggested fields, evidence links, and actions", () => {
    const onOpenItem = vi.fn();
    const onClose = vi.fn();
    render(
      <ReviewComparePane
        schema={SCHEMA}
        items={[ITEMS[0], ITEM_3]}
        onOpenItem={onOpenItem}
        onClose={onClose}
      />,
    );

    expect(screen.getByTestId("review-compare-pane")).toBeTruthy();
    const col1 = screen.getByTestId("review-compare-col-item-1");
    const col3 = screen.getByTestId("review-compare-col-item-3");

    expect(within(col1).getByText("Alice Smith")).toBeTruthy();
    expect(within(screen.getByTestId("review-compare-columns-item-1")).getByText("Instagram")).toBeTruthy();
    expect(within(screen.getByTestId("review-compare-evidence-item-1")).getByText("Recent post")).toBeTruthy();
    expect(within(screen.getByTestId("review-compare-fields-item-1")).getByText(/Suggested: 75/)).toBeTruthy();

    expect(within(col3).getByText("Carol Cruz")).toBeTruthy();
    expect(within(screen.getByTestId("review-compare-columns-item-3")).getByText("YouTube")).toBeTruthy();
    expect(within(screen.getByTestId("review-compare-evidence-item-3")).getByText("Channel review")).toBeTruthy();
    expect(within(screen.getByTestId("review-compare-fields-item-3")).getAllByText(/Confirmed: 100/)).toHaveLength(2);

    fireEvent.click(screen.getByTestId("review-compare-open-item-3"));
    expect(onOpenItem).toHaveBeenCalledWith("item-3");

    fireEvent.click(screen.getByTestId("review-compare-close"));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe("ReviewBoardPane", () => {
  it("groups items into schema status columns with counts, scores, checkboxes, and card click", () => {
    const onSelectItem = vi.fn();
    const onToggleCheck = vi.fn();
    render(
      <ReviewBoardPane
        schema={SCHEMA}
        items={ALL_ITEMS}
        selectedItemId="item-1"
        checkedIds={new Set(["item-1"])}
        onSelectItem={onSelectItem}
        onToggleCheck={onToggleCheck}
      />,
    );

    expect(screen.getByTestId("review-board-count-new")).toHaveTextContent("1");
    expect(screen.getByTestId("review-board-count-hold")).toHaveTextContent("1");
    expect(screen.getByTestId("review-board-count-approved")).toHaveTextContent("1");
    expect(screen.getByTestId("review-board-count-rejected")).toHaveTextContent("0");

    expect(within(screen.getByTestId("review-board-col-new")).getByText("Alice Smith")).toBeTruthy();
    expect(within(screen.getByTestId("review-board-col-hold")).getByText("Bob Lee")).toBeTruthy();
    expect(screen.getByTestId("review-board-score-item-1")).toHaveTextContent("84");

    fireEvent.click(screen.getByTestId("review-board-check-item-2"));
    expect(onToggleCheck).toHaveBeenCalledWith("item-2");

    fireEvent.click(screen.getByTestId("review-board-open-item-2"));
    expect(onSelectItem).toHaveBeenCalledWith("item-2");
  });
});

describe("ReviewWorkspace integrated bulk, compare, and board flows", () => {
  function setupWorkspaceFetch() {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/review/views")) {
        return new Response(JSON.stringify({ views: VIEWS }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/review/items/bulk-decide") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            decided: [
              {
                itemId: "item-1",
                item: { ...ITEMS[0], status: "hold", rev: 2 },
                decision: {
                  id: "dec-1",
                  itemId: "item-1",
                  itemRev: 2,
                  actionId: "hold",
                  fromStatus: "new",
                  toStatus: "hold",
                  decidedBy: "user-1",
                  reason: "Check next week",
                  fieldChanges: {},
                  operationActionId: "action-1",
                  createdAt: "2026-12-30T12:00:00Z",
                },
              },
            ],
            conflicts: [{ itemId: "item-2", expectedRev: 1, currentRev: 2 }],
            errors: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.match(/\/review\/items\/item-\d+$/)) {
        const id = url.split("/").pop();
        const found = ALL_ITEMS.find((i) => i.id === id) ?? ALL_ITEMS[0];
        return new Response(JSON.stringify({ item: found, decisions: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/review/items")) {
        return new Response(JSON.stringify({ items: ALL_ITEMS }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("switches between List and Board views, opens card detail with fixed buttons, compares 2 items, and runs bulk decide", async () => {
    const fetchMock = setupWorkspaceFetch();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <QueryClientProvider client={client}>
        <ReviewWorkspace
          room={reviewRoom()}
          canPost={true}
          canDecide={true}
          archived={false}
          chatRefresh={0}
          onActivityRead={vi.fn()}
        />
      </QueryClientProvider>,
    );

    // List mode loads items.
    await screen.findByTestId("review-row-item-1");

    // Check two items -> bulk bar appears with Compare (2).
    fireEvent.click(screen.getByTestId("review-check-item-1"));
    fireEvent.click(screen.getByTestId("review-check-item-2"));
    expect(screen.getByTestId("review-bulk-compare")).toHaveTextContent("Compare (2)");

    // Open Compare mode -> shows ReviewComparePane, jumping to item-2 returns to ReviewItemPane.
    fireEvent.click(screen.getByTestId("review-bulk-compare"));
    expect(screen.getByTestId("review-compare-pane")).toBeTruthy();
    fireEvent.click(screen.getByTestId("review-compare-open-item-2"));
    expect(screen.queryByTestId("review-compare-pane")).toBeNull();
    expect(screen.getByTestId("review-item-pane")).toBeTruthy();

    // Run bulk Hold with shared reason -> calls POST /review/items/bulk-decide and shows conflict feedback.
    fireEvent.click(screen.getByTestId("review-bulk-action-hold"));
    fireEvent.change(screen.getByTestId("review-bulk-reason-input"), {
      target: { value: "Check next week" },
    });
    fireEvent.click(screen.getByTestId("review-bulk-reason-confirm"));

    await screen.findByTestId("review-bulk-result");
    expect(screen.getByTestId("review-bulk-result")).toHaveTextContent(/1 updated/i);
    expect(screen.getByTestId("review-bulk-result")).toHaveTextContent(/1 conflict/i);
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) =>
          String(url).includes("/review/items/bulk-decide") && init?.method === "POST",
      ),
    ).toBe(true);

    // Toggle to Board view -> groups items by status, clicking a card opens ReviewItemPane with fixed buttons.
    const mountsBeforeToggle = chatMountCount;
    fireEvent.click(screen.getByTestId("review-mode-board"));
    expect(screen.getByTestId("review-board-pane")).toBeTruthy();
    // ChatPanel stays mounted across List <-> Board transitions (zero remounts!).
    expect(chatMountCount).toBe(mountsBeforeToggle);
    fireEvent.click(screen.getByTestId("review-mode-list"));
    expect(chatMountCount).toBe(mountsBeforeToggle);
    fireEvent.click(screen.getByTestId("review-mode-board"));
    expect(chatMountCount).toBe(mountsBeforeToggle);

    fireEvent.click(screen.getByTestId("review-board-open-item-1"));
    expect(screen.getByTestId("review-item-pane")).toBeTruthy();
    expect(screen.getByTestId("review-action-approve")).toBeTruthy();
    expect(screen.getByTestId("review-action-hold")).toBeTruthy();
    expect(screen.getByTestId("review-action-reject")).toBeTruthy();
  });

  it("sends the rev captured at checkbox tick time even after background list refresh bumps rev", async () => {
    let listFetches = 0;
    const postedBodies: Array<{ items: Array<{ itemId: string; expectedRev: number }> }> = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/review/views")) {
        return new Response(JSON.stringify({ views: VIEWS }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/review/items/bulk-decide") && init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        postedBodies.push(body);
        return new Response(
          JSON.stringify({
            decided: [],
            conflicts: [{ itemId: "item-1", expectedRev: 1, currentRev: 2 }],
            errors: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.match(/\/review\/items\/item-\d+$/)) {
        return new Response(JSON.stringify({ item: ITEMS[0], decisions: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/review/items")) {
        listFetches += 1;
        // Second fetch bumps item-1 rev from 1 -> 2 in the background!
        const list = listFetches === 1 ? [ITEMS[0]] : [{ ...ITEMS[0], rev: 2 }];
        return new Response(JSON.stringify({ items: list }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ReviewWorkspace
          room={reviewRoom()}
          canPost={true}
          canDecide={true}
          archived={false}
          chatRefresh={0}
          onActivityRead={vi.fn()}
        />
      </QueryClientProvider>,
    );

    // Tick item-1 while it is at rev 1.
    await screen.findByTestId("review-row-item-1");
    fireEvent.click(screen.getByTestId("review-check-item-1"));

    // Simulate background refetch bumping item-1 to rev 2.
    await client.invalidateQueries({ queryKey: ["rooms", "room-1", "review-items"] });
    await waitFor(() => expect(listFetches).toBeGreaterThanOrEqual(2));

    // Bulk Hold must still send expectedRev: 1 (captured when ticked!), NOT 2.
    fireEvent.click(screen.getByTestId("review-bulk-action-hold"));
    fireEvent.change(screen.getByTestId("review-bulk-reason-input"), {
      target: { value: "Hold check" },
    });
    fireEvent.click(screen.getByTestId("review-bulk-reason-confirm"));

    await screen.findByTestId("review-bulk-result");
    expect(postedBodies).toHaveLength(1);
    expect(postedBodies[0].items).toEqual([{ itemId: "item-1", expectedRev: 1 }]);
    expect(screen.getByTestId("review-bulk-result")).toHaveTextContent(/changed since selected/i);
    // Conflicted item was unticked so retrying requires a fresh review.
    expect((screen.getByTestId("review-check-item-1") as HTMLInputElement).checked).toBe(false);
  });

  it("renders an Other column in ReviewBoardPane for items with statuses not in schema", () => {
    render(
      <ReviewBoardPane
        schema={SCHEMA}
        items={[{ ...ITEMS[0], id: "item-unknown", title: "Mystery", status: "legacy_stage" }]}
        selectedItemId={null}
        checkedIds={new Set()}
        onSelectItem={vi.fn()}
        onToggleCheck={vi.fn()}
      />,
    );
    const otherCol = screen.getByTestId("review-board-col-__other__");
    expect(within(otherCol).getByText("Other")).toBeTruthy();
    expect(within(otherCol).getByText("Mystery")).toBeTruthy();
  });

  it("chunks >100 bulk selections and preserves earlier batch outcomes when a later batch fails", async () => {
    const manyItems: ReviewItem[] = Array.from({ length: 120 }, (_, idx) => ({
      ...ITEMS[0],
      id: `bulk-item-${idx + 1}`,
      externalKey: `cand-bulk-${idx + 1}`,
      title: `Candidate ${idx + 1}`,
      operationActionId: null,
      rev: 1,
    }));

    let bulkCall = 0;
    const chunkSizes: number[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/review/views")) {
        return new Response(JSON.stringify({ views: VIEWS }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/review/items/bulk-decide") && init?.method === "POST") {
        bulkCall += 1;
        const body = JSON.parse(String(init.body)) as {
          items: Array<{ itemId: string; expectedRev: number }>;
        };
        chunkSizes.push(body.items.length);
        if (bulkCall === 1) {
          return new Response(
            JSON.stringify({
              decided: body.items.map((it) => ({
                itemId: it.itemId,
                item: { ...manyItems[0], id: it.itemId, status: "hold", rev: 2 },
                decision: {
                  id: `dec-${it.itemId}`,
                  itemId: it.itemId,
                  itemRev: 2,
                  actionId: "hold",
                  fromStatus: "new",
                  toStatus: "hold",
                  decidedBy: "user-1",
                  reason: "Batch hold",
                  fieldChanges: {},
                  operationActionId: null,
                  createdAt: "2026-12-30T12:00:00Z",
                },
              })),
              conflicts: [],
              errors: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        throw new TypeError("Network error on second batch");
      }
      if (url.match(/\/review\/items\/bulk-item-\d+$/)) {
        return new Response(JSON.stringify({ item: manyItems[0], decisions: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/review/items")) {
        return new Response(JSON.stringify({ items: manyItems }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ReviewWorkspace
          room={reviewRoom()}
          canPost={true}
          canDecide={true}
          archived={false}
          chatRefresh={0}
          onActivityRead={vi.fn()}
        />
      </QueryClientProvider>,
    );

    await screen.findByTestId("review-row-bulk-item-1");
    fireEvent.click(screen.getByTestId("review-select-all"));
    fireEvent.click(screen.getByTestId("review-bulk-action-hold"));
    fireEvent.change(screen.getByTestId("review-bulk-reason-input"), {
      target: { value: "Batch hold" },
    });
    fireEvent.click(screen.getByTestId("review-bulk-reason-confirm"));

    await waitFor(() =>
      expect(screen.getByTestId("review-bulk-result").textContent).toContain("100 updated"),
    );
    expect(chunkSizes).toEqual([100, 20]);
    expect(screen.getByTestId("review-bulk-result").textContent).toContain("20 outcome unknown");
    // First 100 decided items were unticked; remaining 20 stay ticked for review!
    expect((screen.getByTestId("review-check-bulk-item-1") as HTMLInputElement).checked).toBe(
      false,
    );
    expect((screen.getByTestId("review-check-bulk-item-101") as HTMLInputElement).checked).toBe(
      true,
    );
  });

  it("disables Bulk Approve when any selected item carries a linked draft and surfaces per-item error reasons", () => {
    const schemaWithoutRequiredFields: ReviewSchema = {
      ...SCHEMA,
      actions: [
        {
          id: "approve",
          label: "Approve",
          style: "primary",
          next_status: "approved",
          approves_action: true,
        },
        { id: "hold", label: "Hold", style: "secondary", next_status: "hold" },
      ],
    };
    const onBulkDecide = vi.fn();
    const { rerender } = render(
      <ReviewBulkBar
        schema={schemaWithoutRequiredFields}
        selectedItems={[ITEMS[0], ITEMS[1]]}
        canDecide={true}
        onClear={vi.fn()}
        onBulkDecide={onBulkDecide}
      />,
    );

    // ITEMS[0] has operationActionId: "action-1" -> Bulk Approve MUST be disabled with notice!
    expect((screen.getByTestId("review-bulk-action-approve") as HTMLButtonElement).disabled).toBe(
      true,
    );
    expect((screen.getByTestId("review-bulk-action-hold") as HTMLButtonElement).disabled).toBe(
      false,
    );
    expect(screen.getByTestId("review-bulk-linked-draft-notice")).toBeTruthy();

    // Once only items without linked drafts are selected, Bulk Approve is enabled.
    rerender(
      <ReviewBulkBar
        schema={schemaWithoutRequiredFields}
        selectedItems={[ITEMS[1]]}
        canDecide={true}
        onClear={vi.fn()}
        onBulkDecide={onBulkDecide}
      />,
    );
    expect((screen.getByTestId("review-bulk-action-approve") as HTMLButtonElement).disabled).toBe(
      false,
    );
    expect(screen.queryByTestId("review-bulk-linked-draft-notice")).toBeNull();
  });
});

describe("an item of another kind of list", () => {
  it("speaks in that list's own words, and says beside the buttons what is missing", () => {
    const orders: ReviewSchema = {
      item_kind: "example.order",
      columns: SCHEMA.columns,
      statuses: [
        { id: "waiting", label: "Awaiting release", needs_decision: true },
        { id: "released", label: "Released", needs_decision: false },
      ],
      editable_fields: [{ key: "urgency", label: "Urgency", type: "select", options: ["Low", "High"] }],
      actions: [
        { id: "ok", label: "Release", style: "primary", next_status: "released", requires_fields: ["urgency"] },
        { id: "no", label: "Decline", style: "destructive", next_status: "released", requires_reason: true },
      ],
    };
    const item = { ...ITEMS[0], status: "waiting", fields: {}, suggestedFields: {}, operationActionId: null };
    const past = {
      id: "d1", itemId: item.id, itemRev: 1, actionId: "ok", fromStatus: "waiting", toStatus: "released",
      decidedBy: "u1", reason: "", fieldChanges: {}, operationActionId: null, createdAt: null,
    };
    render(
      <ReviewItemPane
        schema={orders} item={item} decisions={[past]} linkedAction={null} canDecide onDecide={vi.fn()}
      />,
    );
    expect(screen.getByText("Awaiting release")).toBeInTheDocument();
    expect(screen.getByTestId("review-decision-history")).toHaveTextContent("Release (Awaiting release → Released)");
    expect(screen.getByRole("textbox", { name: "Reason or note" })).toHaveAttribute(
      "placeholder",
      "Reason or note (required for Decline)…",
    );
    expect(screen.getByTestId("review-required")).toHaveTextContent("Required: Urgency.");
    fireEvent.click(screen.getByTestId("field-urgency-opt-High"));
    expect(screen.queryByTestId("review-required")).toBeNull();
  });
});
