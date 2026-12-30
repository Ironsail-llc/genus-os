import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import { ReviewItemPane } from "@/components/rooms/review/review-item-pane";
import { ReviewListPane } from "@/components/rooms/review/review-list-pane";
import { InboxView } from "@/components/views/inbox-view";
import { normalizePending } from "@/lib/inbox/pending";
import { can } from "@/lib/rooms/access";
import { ROOM_GROUP_LABELS, ROOM_KIND_LABELS } from "@/lib/rooms/labels";
import type { ReviewItem, ReviewSchema, ReviewView } from "@/lib/rooms/review";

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
  it("normalizes and renders a single-line workspace summary card in InboxView", () => {
    const pending = normalizePending({
      scope: "own",
      count: 1,
      pending: [
        {
          kind: "review_summary",
          id: "room-1",
          room_id: "room-1",
          question: "Creators to review: 12 items need a decision",
          detail: "/?v=chat&room=room-1",
          pending_count: 12,
          link: "/?v=chat&room=room-1",
          mine: true,
        },
      ],
    });
    expect(pending).toHaveLength(1);
    expect(pending[0].kind).toBe("review_summary");

    render(
      <InboxView
        visible={true}
        items={pending}
        isLoading={false}
        error={null}
        unrenderable={0}
        refusedAsNonOperator={false}
        onRefresh={vi.fn()}
        onAnswer={vi.fn()}
        onOpenRuns={vi.fn()}
        role="member"
      />,
    );

    expect(screen.getByText("Creators to review: 12 items need a decision")).toBeTruthy();
    expect(screen.getByTestId("inbox-review-open-room-1")).toBeTruthy();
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
