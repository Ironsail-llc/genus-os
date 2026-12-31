"use client";

import { useCallback, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import { LayoutGrid, List, Search, X } from "lucide-react";

import { ChatPanel } from "@/components/chat-panel";
import { ReviewBoardPane } from "@/components/rooms/review/review-board-pane";
import { ReviewBulkBar } from "@/components/rooms/review/review-bulk-bar";
import { ReviewComparePane } from "@/components/rooms/review/review-compare-pane";
import { ReviewItemPane } from "@/components/rooms/review/review-item-pane";
import { ReviewListPane } from "@/components/rooms/review/review-list-pane";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useReviewItems } from "@/hooks/use-review-items";
import { useRoomEvents } from "@/hooks/use-rooms";
import { useAppQueryClient } from "@/lib/query/query-client";
import { RoomRequestError } from "@/lib/rooms/api";
import {
  bulkDecideReviewItems,
  clearSuggestedReviewView,
  createReviewView,
  decideReviewItem,
  fetchReviewItem,
  fetchReviewViews,
  fetchSuggestedReviewView,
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
  currentUserId?: string;
  /** The item a link named: open on it rather than on the first. */
  initialItemId?: string;
}

type ViewMode = "list" | "board";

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
 * 3-pane Review List workspace supporting List and Board views, bulk human
 * decisions, and 2–3 item side-by-side comparison alongside docked Chat.
 */
export function ReviewWorkspace({
  room,
  canPost,
  canDecide,
  archived,
  chatRefresh,
  onActivityRead,
  currentUserId,
  initialItemId,
}: ReviewWorkspaceProps) {
  const client = useAppQueryClient();
  const { data: session } = useSession();
  const viewerUserId = currentUserId ?? session?.user?.id ?? "";
  const schema = useMemo<ReviewSchema>(() => {
    const raw = room.settings?.review_schema;
    return raw && typeof raw === "object" ? (raw as ReviewSchema) : FALLBACK_SCHEMA;
  }, [room.settings]);

  const [viewMode, setViewMode] = useState<ViewMode>("list");
  const [activeViewId, setActiveViewId] = useState<string | null>(null);
  const [aiFilters, setAiFilters] = useState<ReviewFilter[] | null>(null);
  const [aiSort, setAiSort] = useState<ReviewSort[] | null>(null);
  const [aiLabel, setAiLabel] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [selectedItemId, setSelectedItemId] = useState<string | null>(initialItemId ?? null);
  const [named, setNamed] = useState<string | null>(initialItemId ?? null);
  const lastSuggestedAtRef = useRef<string | null>(null);
  const [boardDetailOpen, setBoardDetailOpen] = useState(false);
  // Maps checked itemId -> the rev observed when the reviewer ticked it so
  // background updates cannot silently bypass the optimistic concurrency lock.
  const [checkedRevs, setCheckedRevs] = useState<Record<string, number>>({});
  const [compareMode, setCompareMode] = useState(false);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkResultBanner, setBulkResultBanner] = useState<string | null>(null);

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

  const list = useReviewItems(room.id, effectiveFilters, effectiveSort, search);
  const { items } = list;

  // Derive active selection and visible checked items cleanly without effects.
  const listed = Boolean(selectedItemId) && items.some((i) => i.id === selectedItemId);
  // An item a link or the chat named may be on a page not loaded yet: it opens by itself.
  const effectiveSelectedId = listed || (selectedItemId && selectedItemId === named) ? selectedItemId : (items[0]?.id ?? null);

  const checkedIds = useMemo(() => {
    const visible = new Set(items.map((i) => i.id));
    return new Set(Object.keys(checkedRevs).filter((id) => visible.has(id)));
  }, [checkedRevs, items]);

  const checkedItems = useMemo(
    () => items.filter((item) => checkedIds.has(item.id)),
    [checkedIds, items],
  );

  const compareOpen = compareMode && checkedItems.length >= 2 && checkedItems.length <= 3;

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

  // The named item is gone, or was never here: back to the list's first.
  const missing = detailQuery.isError || (detailQuery.isSuccess && !detailQuery.data?.item);
  if (missing && !listed && named && effectiveSelectedId === named) setNamed(null);

  /** The person chose what to list: an item named before no longer holds the pane. */
  const chooseView = (viewId: string | null) => {
    setNamed(null);
    setActiveViewId(viewId);
    setAiFilters(null);
    setAiSort(null);
    setAiLabel(null);
    void clearSuggestedReviewView(room.id).catch(() => {});
  };
  const chooseSearch = (text: string) => {
    setNamed(null);
    setSearch(text);
  };

  useRoomEvents(room.id, (event) => {
    if (event.type === "room.review_item" || event.type === "room.review_decision") {
      void client.invalidateQueries({ queryKey: ["rooms", room.id, "review-items"] });
      if (effectiveSelectedId) void client.invalidateQueries({ queryKey: detailKey });
      onActivityRead();
    } else if (event.type === "room.review_view") {
      const p = (event.payload ?? {}) as Record<string, unknown>;
      const targetUserId = typeof p.user_id === "string" ? p.user_id : "";
      if (viewerUserId && targetUserId && targetUserId !== viewerUserId) {
        return;
      }
      void fetchSuggestedReviewView(room.id)
        .then((suggested) => {
          if (!suggested) return;
          const nextUpdatedAt = suggested.updatedAt ?? null;
          if (nextUpdatedAt && nextUpdatedAt === lastSuggestedAtRef.current) {
            return;
          }
          lastSuggestedAtRef.current = nextUpdatedAt;
          setAiFilters(Array.isArray(suggested.filters) ? suggested.filters : []);
          setAiSort(Array.isArray(suggested.sort) ? suggested.sort : []);
          setSearch(typeof suggested.search === "string" ? suggested.search : "");
          if (suggested.selectItemId) {
            setSelectedItemId(suggested.selectItemId);
            setNamed(suggested.selectItemId);
          }
          setAiLabel(suggested.label || "Custom chat view");
        })
        .catch(() => {
          // Keep current view intact if suggested view could not be read.
        });
    }
  });

  const handleToggleCheck = useCallback(
    (itemId: string) => {
      setBulkResultBanner(null);
      const found = items.find((i) => i.id === itemId);
      setCheckedRevs((prev) => {
        if (Object.hasOwn(prev, itemId)) {
          const next = { ...prev };
          delete next[itemId];
          return next;
        }
        return { ...prev, [itemId]: found?.rev ?? 1 };
      });
    },
    [items],
  );

  const handleToggleCheckAll = useCallback(
    (itemIds: string[], checked: boolean) => {
      setBulkResultBanner(null);
      const revById = new Map(items.map((i) => [i.id, i.rev]));
      setCheckedRevs((prev) => {
        const next = { ...prev };
        if (!checked) {
          for (const id of itemIds) delete next[id];
          return next;
        }
        for (const id of itemIds) {
          if (!Object.hasOwn(next, id)) {
            next[id] = revById.get(id) ?? 1;
          }
        }
        return next;
      });
    },
    [items],
  );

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

  const handleBulkDecide = useCallback(
    async (actionId: string, reason: string) => {
      if (!canDecide || checkedItems.length === 0) return;
      setBulkBusy(true);
      setBulkResultBanner(null);
      try {
        const MAX_BULK_BATCH = 100;
        const payloadItems = checkedItems.map((item) => ({
          itemId: item.id,
          expectedRev: checkedRevs[item.id] ?? item.rev,
        }));
        const allDecided: Array<{ itemId: string }> = [];
        const allConflicts: Array<{ itemId: string; currentRev: number }> = [];
        const allErrors: Array<{ itemId: string; error: string }> = [];
        let unknownChunkCount = 0;
        let unsentCount = 0;
        let batchFailureMessage: string | null = null;

        for (let offset = 0; offset < payloadItems.length; offset += MAX_BULK_BATCH) {
          const chunk = payloadItems.slice(offset, offset + MAX_BULK_BATCH);
          try {
            const result = await bulkDecideReviewItems(room.id, {
              items: chunk,
              actionId,
              reason,
            });
            allDecided.push(...result.decided);
            allConflicts.push(...result.conflicts);
            allErrors.push(...result.errors);
          } catch (err) {
            unknownChunkCount = chunk.length;
            unsentCount = Math.max(0, payloadItems.length - (offset + chunk.length));
            batchFailureMessage =
              err instanceof RoomRequestError
                ? err.serverMessage || err.message
                : "request failed";
            break;
          }
        }

        // Untick decided items AND conflicted items from any completed chunks so
        // earlier committed decisions are never hidden if a later batch fails.
        const untickSet = new Set([
          ...allDecided.map((d) => d.itemId),
          ...allConflicts.map((c) => c.itemId),
        ]);
        if (untickSet.size > 0) {
          setCheckedRevs((prev) => {
            const next = { ...prev };
            for (const id of untickSet) delete next[id];
            return next;
          });
        }

        const titleById = new Map(checkedItems.map((i) => [i.id, i.title]));
        const parts: string[] = [];
        if (allDecided.length > 0) parts.push(`${allDecided.length} updated`);
        if (allConflicts.length > 0) {
          const names = allConflicts
            .slice(0, 3)
            .map((c) => titleById.get(c.itemId) ?? c.itemId)
            .join(", ");
          const suffix = allConflicts.length > 3 ? ` +${allConflicts.length - 3} more` : "";
          parts.push(
            `${allConflicts.length} ${allConflicts.length === 1 ? "conflict" : "conflicts"} (changed since selected — review again: ${names}${suffix})`,
          );
        }
        if (allErrors.length > 0) {
          const details = allErrors
            .slice(0, 2)
            .map((e) => {
              const title = titleById.get(e.itemId) ?? e.itemId;
              return e.error ? `${title}: ${e.error}` : title;
            })
            .join("; ");
          const suffix = allErrors.length > 2 ? ` +${allErrors.length - 2} more` : "";
          parts.push(
            `${allErrors.length} ${allErrors.length === 1 ? "error" : "errors"} (${details}${suffix})`,
          );
        }
        if (unknownChunkCount > 0) {
          parts.push(
            `${unknownChunkCount} outcome unknown — list refreshed${batchFailureMessage ? ` (${batchFailureMessage})` : ""}`,
          );
        }
        if (unsentCount > 0) {
          parts.push(`${unsentCount} not sent`);
        }
        if (parts.length > 0) {
          setBulkResultBanner(parts.join(" · "));
        } else {
          setBulkResultBanner(batchFailureMessage ?? "No items updated");
        }
        // Always refresh the list after a bulk attempt so any partial server commits are reflected.
        void client.invalidateQueries({ queryKey: ["rooms", room.id, "review-items"] });
        if (effectiveSelectedId) void client.invalidateQueries({ queryKey: detailKey });
      } finally {
        setBulkBusy(false);
      }
    },
    [canDecide, checkedItems, checkedRevs, client, detailKey, effectiveSelectedId, room.id],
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

  const handleOpenItemFromCompare = useCallback((itemId: string) => {
    setSelectedItemId(itemId);
    setCompareMode(false);
    setBoardDetailOpen(true);
  }, []);

  const handleOpenItemFromBoard = useCallback((itemId: string) => {
    setSelectedItemId(itemId);
    setCompareMode(false);
    setBoardDetailOpen(true);
  }, []);

  const uiContext = useMemo(
    () => ({
      workspace_kind: "review",
      view_mode: viewMode,
      selected_item_id: effectiveSelectedId,
      view_id: activeViewId,
      filters: effectiveFilters,
      sort: effectiveSort,
      search,
    }),
    [activeViewId, effectiveFilters, effectiveSelectedId, effectiveSort, search, viewMode],
  );

  const activeItem = detailQuery.data?.item ?? items.find((i) => i.id === effectiveSelectedId) ?? null;
  const activeLinkedAction = detailQuery.data?.linkedAction ?? null;

  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="review-workspace">
      <div
        className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border bg-card/40 px-3 py-1.5"
        data-testid="review-workspace-toolbar"
      >
        <div
          className="inline-flex items-center rounded-md border border-border bg-background p-0.5"
          role="group"
          aria-label="Workspace view mode"
        >
          <button
            type="button"
            aria-pressed={viewMode === "list"}
            data-testid="review-mode-list"
            onClick={() => setViewMode("list")}
            className={`inline-flex items-center gap-1 rounded-xs px-2 py-0.5 text-xs transition-colors ${
              viewMode === "list"
                ? "bg-primary text-primary-foreground font-medium"
                : "text-muted-foreground hover:text-foreground"
            }`}
          >
            <List className="size-3.5" aria-hidden />
            List
          </button>
          <button
            type="button"
            aria-pressed={viewMode === "board"}
            data-testid="review-mode-board"
            onClick={() => setViewMode("board")}
            className={`inline-flex items-center gap-1 rounded-xs px-2 py-0.5 text-xs transition-colors ${
              viewMode === "board"
                ? "bg-primary text-primary-foreground font-medium"
                : "text-muted-foreground hover:text-foreground"
            }`}
          >
            <LayoutGrid className="size-3.5" aria-hidden />
            Board
          </button>
        </div>

        {viewMode === "board" && (
          <div className="flex flex-1 flex-wrap items-center justify-end gap-2">
            <div className="flex flex-wrap items-center gap-1">
              <button
                type="button"
                onClick={() => chooseView(null)}
                className={`rounded-md px-2 py-0.5 text-xs transition-colors ${
                  activeViewId === null
                    ? "bg-primary/15 font-medium text-primary"
                    : "text-muted-foreground hover:bg-accent hover:text-foreground"
                }`}
              >
                All ({list.total})
              </button>
              {views.map((view) => (
                <button
                  key={view.id}
                  type="button"
                  onClick={() => chooseView(view.id)}
                  className={`rounded-md px-2 py-0.5 text-xs transition-colors ${
                    activeViewId === view.id
                      ? "bg-primary/15 font-medium text-primary"
                      : "text-muted-foreground hover:bg-accent hover:text-foreground"
                  }`}
                >
                  {view.name}
                </button>
              ))}
            </div>
            <div className="relative w-44">
              <Search
                className="pointer-events-none absolute left-2 top-1/2 size-3 -translate-y-1/2 text-muted-foreground"
                aria-hidden
              />
              <Input
                value={search}
                onChange={(e) => chooseSearch(e.target.value)}
                placeholder="Filter items…"
                className="h-7 pl-7 text-xs"
                data-testid="review-board-search"
              />
            </div>
          </div>
        )}
      </div>

      {checkedItems.length > 0 ? (
        <ReviewBulkBar
          schema={schema}
          selectedItems={checkedItems}
          canDecide={canDecide}
          busy={bulkBusy}
          resultBanner={bulkResultBanner}
          compareOpen={compareOpen}
          onClear={() => {
            setCheckedRevs({});
            setCompareMode(false);
          }}
          onCompare={() => setCompareMode((prev) => !prev)}
          onBulkDecide={handleBulkDecide}
        />
      ) : bulkResultBanner ? (
        <div
          className="flex shrink-0 items-center justify-between gap-2 border-b border-border bg-primary/5 px-3 py-1.5 text-xs text-foreground"
          data-testid="review-bulk-result"
        >
          <span>{bulkResultBanner}</span>
          <Button size="xs" variant="ghost" onClick={() => setBulkResultBanner(null)}>
            <X className="size-3" aria-hidden />
          </Button>
        </div>
      ) : null}

      <div className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[1fr_360px]">
        {viewMode === "list" ? (
          <div className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[300px_1fr]">
            <ReviewListPane
              schema={schema}
              items={items}
              total={list.total}
              loadingMore={list.loadingMore}
              onMore={list.hasMore ? () => void list.more() : undefined}
              views={views}
              activeViewId={activeViewId}
              selectedItemId={effectiveSelectedId}
              search={search}
              aiViewLabel={aiLabel}
              checkedIds={checkedIds}
              onToggleCheck={handleToggleCheck}
              onToggleCheckAll={handleToggleCheckAll}
              onResetAiView={() => {
                setAiFilters(null);
                setAiSort(null);
                setAiLabel(null);
                setSearch("");
                void clearSuggestedReviewView(room.id).catch(() => {});
              }}
              onSearchChange={chooseSearch}
              onSelectView={chooseView}
              onSelectItem={(id) => {
                setSelectedItemId(id);
                setCompareMode(false);
              }}
              onSaveView={canDecide ? (name) => void handleSaveView(name) : undefined}
            />

            {compareOpen ? (
              <ReviewComparePane
                schema={schema}
                items={checkedItems}
                onOpenItem={handleOpenItemFromCompare}
                onClose={() => setCompareMode(false)}
              />
            ) : (
              <ReviewItemPane
                schema={schema}
                item={activeItem}
                decisions={detailQuery.data?.decisions ?? []}
                linkedAction={activeLinkedAction}
                linkedActionLoading={detailQuery.isPending}
                linkedActionError={detailQuery.isError}
                canDecide={canDecide}
                onDecide={handleDecide}
                onReload={() => {
                  void client.invalidateQueries({ queryKey: ["rooms", room.id, "review-items"] });
                  void client.invalidateQueries({ queryKey: detailKey });
                }}
              />
            )}
          </div>
        ) : (
          <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
            {compareOpen ? (
              <ReviewComparePane
                schema={schema}
                items={checkedItems}
                onOpenItem={handleOpenItemFromCompare}
                onClose={() => setCompareMode(false)}
              />
            ) : (
              <div
                className={`grid min-h-0 flex-1 ${
                  boardDetailOpen && activeItem ? "grid-cols-1 xl:grid-cols-[1fr_420px]" : "grid-cols-1"
                }`}
              >
                <ReviewBoardPane
                  schema={schema}
                  items={items}
                  counts={list.counts}
                  loadingMore={list.loadingMore}
                  onMore={list.hasMore ? (status) => void list.more(status) : undefined}
                  selectedItemId={boardDetailOpen ? effectiveSelectedId : null}
                  checkedIds={checkedIds}
                  onSelectItem={handleOpenItemFromBoard}
                  onToggleCheck={handleToggleCheck}
                />
                {boardDetailOpen && activeItem && (
                  <div className="flex min-h-0 flex-col border-l border-border">
                    <div className="flex shrink-0 items-center justify-between border-b border-border bg-card/40 px-3 py-1.5">
                      <span className="text-xs font-medium text-muted-foreground">Item detail</span>
                      <Button
                        size="xs"
                        variant="ghost"
                        data-testid="review-board-detail-close"
                        onClick={() => setBoardDetailOpen(false)}
                      >
                        <X className="mr-1 size-3" aria-hidden />
                        Close
                      </Button>
                    </div>
                    <div className="min-h-0 flex-1">
                      <ReviewItemPane
                        schema={schema}
                        item={activeItem}
                        decisions={detailQuery.data?.decisions ?? []}
                        linkedAction={activeLinkedAction}
                        linkedActionLoading={detailQuery.isPending}
                        linkedActionError={detailQuery.isError}
                        canDecide={canDecide}
                        onDecide={handleDecide}
                        onReload={() => {
                          void client.invalidateQueries({ queryKey: ["rooms", room.id, "review-items"] });
                          void client.invalidateQueries({ queryKey: detailKey });
                        }}
                      />
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        <div className="min-h-0 border-l border-border">
          <ChatPanel
            variant="dock"
            room={{
              id: room.id,
              readOnly: !canPost,
              ...(!canPost
                ? { readOnlyReason: archived ? ("archived" as const) : ("viewer" as const) }
                : {}),
              refreshKey: chatRefresh,
              uiContext,
            }}
          />
        </div>
      </div>
    </div>
  );
}
