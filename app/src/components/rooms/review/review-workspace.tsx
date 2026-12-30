"use client";

import { useCallback, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { ChatPanel } from "@/components/chat-panel";
import { ReviewItemPane } from "@/components/rooms/review/review-item-pane";
import { ReviewListPane } from "@/components/rooms/review/review-list-pane";
import { useRoomEvents } from "@/hooks/use-rooms";
import { useAppQueryClient } from "@/lib/query/query-client";
import { RoomRequestError } from "@/lib/rooms/api";
import {
  createReviewView,
  decideReviewItem,
  fetchReviewItem,
  fetchReviewItems,
  fetchReviewViews,
  type DecidePayload,
  type ReviewFilter,
  type ReviewSchema,
  type ReviewSort,
} from "@/lib/rooms/review";
import type { Room } from "@/lib/rooms/types";

export interface ReviewWorkspaceProps {
  room: Room;
  canPost: boolean;
  canDecide: boolean;
  archived: boolean;
  chatRefresh: number;
  onActivityRead: () => void;
}

const FALLBACK_SCHEMA: ReviewSchema = {
  item_kind: "generic.item",
  columns: [{ key: "score", label: "Score", type: "number", sortable: true, filterable: true }],
  statuses: [
    { id: "new", label: "New", needs_decision: true },
    { id: "approved", label: "Approved", needs_decision: false },
  ],
  actions: [{ id: "approve", label: "Approve", style: "primary", next_status: "approved" }],
};

/**
 * 3-pane Review List workspace: [List | Item Detail + Fixed Decisions | Docked Chat].
 */
export function ReviewWorkspace({
  room,
  canPost,
  canDecide,
  archived,
  chatRefresh,
  onActivityRead,
}: ReviewWorkspaceProps) {
  const client = useAppQueryClient();
  const schema = useMemo<ReviewSchema>(() => {
    const raw = room.settings?.review_schema;
    return raw && typeof raw === "object" ? (raw as ReviewSchema) : FALLBACK_SCHEMA;
  }, [room.settings]);

  const [activeViewId, setActiveViewId] = useState<string | null>(null);
  const [aiFilters, setAiFilters] = useState<ReviewFilter[] | null>(null);
  const [aiSort, setAiSort] = useState<ReviewSort[] | null>(null);
  const [aiLabel, setAiLabel] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [selectedItemId, setSelectedItemId] = useState<string | null>(null);

  const viewsKey = useMemo(() => ["rooms", room.id, "review-views"] as const, [room.id]);
  const viewsQuery = useQuery(
    { queryKey: viewsKey, queryFn: ({ signal }) => fetchReviewViews(room.id, signal), staleTime: 30_000 },
    client,
  );
  const views = useMemo(() => viewsQuery.data ?? [], [viewsQuery.data]);

  const activeView = useMemo(
    () => (activeViewId ? views.find((v) => v.id === activeViewId) ?? null : null),
    [views, activeViewId],
  );

  const effectiveFilters = useMemo(
    () => aiFilters ?? activeView?.filters ?? [],
    [aiFilters, activeView],
  );
  const effectiveSort = useMemo(() => aiSort ?? activeView?.sort ?? [], [aiSort, activeView]);

  const itemsKey = useMemo(
    () => ["rooms", room.id, "review-items", effectiveFilters, effectiveSort, search] as const,
    [room.id, effectiveFilters, effectiveSort, search],
  );
  const itemsQuery = useQuery(
    {
      queryKey: itemsKey,
      queryFn: ({ signal }) =>
        fetchReviewItems(
          room.id,
          { filters: effectiveFilters, sort: effectiveSort, search },
          signal,
        ),
      staleTime: 10_000,
    },
    client,
  );
  const items = useMemo(() => itemsQuery.data ?? [], [itemsQuery.data]);

  // Derive the active selection cleanly without cascading setState in an effect.
  const effectiveSelectedId = useMemo(() => {
    if (items.length === 0) return null;
    if (selectedItemId && items.some((i) => i.id === selectedItemId)) return selectedItemId;
    return items[0].id;
  }, [items, selectedItemId]);

  const detailKey = useMemo(
    () => ["rooms", room.id, "review-item", effectiveSelectedId] as const,
    [room.id, effectiveSelectedId],
  );
  const detailQuery = useQuery(
    {
      queryKey: detailKey,
      queryFn: ({ signal }) => fetchReviewItem(room.id, effectiveSelectedId!, signal),
      enabled: Boolean(effectiveSelectedId),
      staleTime: 10_000,
    },
    client,
  );

  useRoomEvents(room.id, (event) => {
    if (event.type === "room.review_item" || event.type === "room.review_decision") {
      void client.invalidateQueries({ queryKey: ["rooms", room.id, "review-items"] });
      if (effectiveSelectedId) void client.invalidateQueries({ queryKey: detailKey });
      onActivityRead();
    } else if (event.type === "room.review_view") {
      const p = (event.payload ?? {}) as Record<string, unknown>;
      if (Array.isArray(p.filters)) setAiFilters(p.filters as ReviewFilter[]);
      if (Array.isArray(p.sort)) setAiSort(p.sort as ReviewSort[]);
      if (typeof p.search === "string") setSearch(p.search);
      if (typeof p.select_item_id === "string" && p.select_item_id) {
        setSelectedItemId(p.select_item_id);
      }
      setAiLabel(typeof p.label === "string" && p.label ? p.label : "Custom chat view");
    }
  });

  const handleDecide = useCallback(
    async (payload: DecidePayload) => {
      if (!effectiveSelectedId) return { ok: false, error: "No item selected." };
      try {
        await decideReviewItem(room.id, effectiveSelectedId, payload);
        void client.invalidateQueries({ queryKey: ["rooms", room.id, "review-items"] });
        void client.invalidateQueries({ queryKey: detailKey });
        return { ok: true };
      } catch (err) {
        if (err instanceof RoomRequestError) {
          return {
            ok: false,
            error: err.serverMessage || err.message,
            conflict: err.status === 409,
          };
        }
        return { ok: false, error: "Could not record decision." };
      }
    },
    [client, detailKey, effectiveSelectedId, room.id],
  );

  const handleSaveView = useCallback(
    async (name: string) => {
      try {
        const created = await createReviewView(room.id, {
          name,
          filters: effectiveFilters,
          sort: effectiveSort,
          columns: schema.columns.map((c) => c.key),
        });
        void client.invalidateQueries({ queryKey: viewsKey });
        setActiveViewId(created.id);
        setAiFilters(null);
        setAiSort(null);
        setAiLabel(null);
      } catch {
        // Refusals keep the current view intact.
      }
    },
    [client, effectiveFilters, effectiveSort, room.id, schema.columns, viewsKey],
  );

  const uiContext = useMemo(
    () => ({
      workspaceKind: "review",
      selectedItemId: effectiveSelectedId,
      activeViewId,
      activeFilters: effectiveFilters,
      activeSort: effectiveSort,
      search,
    }),
    [activeViewId, effectiveFilters, effectiveSelectedId, effectiveSort, search],
  );

  return (
    <div
      className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[300px_1fr_360px]"
      data-testid="review-workspace"
    >
      <ReviewListPane
        schema={schema}
        items={items}
        views={views}
        activeViewId={activeViewId}
        selectedItemId={effectiveSelectedId}
        search={search}
        aiViewLabel={aiLabel}
        onResetAiView={() => {
          setAiFilters(null);
          setAiSort(null);
          setAiLabel(null);
          setSearch("");
        }}
        onSearchChange={setSearch}
        onSelectView={(vid) => {
          setActiveViewId(vid);
          setAiFilters(null);
          setAiSort(null);
          setAiLabel(null);
        }}
        onSelectItem={setSelectedItemId}
        onSaveView={canDecide ? (name) => void handleSaveView(name) : undefined}
      />

      <ReviewItemPane
        schema={schema}
        item={detailQuery.data?.item ?? items.find((i) => i.id === effectiveSelectedId) ?? null}
        decisions={detailQuery.data?.decisions ?? []}
        canDecide={canDecide}
        onDecide={handleDecide}
        onReload={() => {
          void client.invalidateQueries({ queryKey: ["rooms", room.id, "review-items"] });
          void client.invalidateQueries({ queryKey: detailKey });
        }}
      />

      <div className="min-h-0 border-l border-border">
        <ChatPanel
          variant="dock"
          room={{
            id: room.id,
            readOnly: !canPost,
            ...(!canPost ? { readOnlyReason: archived ? ("archived" as const) : ("viewer" as const) } : {}),
            refreshKey: chatRefresh,
            uiContext,
          }}
        />
      </div>
    </div>
  );
}
