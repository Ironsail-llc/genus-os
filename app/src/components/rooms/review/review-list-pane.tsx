"use client";

import { useState } from "react";
import { BookmarkPlus, Search, SlidersHorizontal, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { ReviewItem, ReviewSchema, ReviewView } from "@/lib/rooms/review";

export interface ReviewListPaneProps {
  schema: ReviewSchema;
  items: ReviewItem[];
  /** Every matching item, loaded or not. */
  total?: number;
  loadingMore?: boolean;
  /** Loads the next items; absent when all are here. */
  onMore?: () => void;
  views: ReviewView[];
  activeViewId: string | null;
  selectedItemId: string | null;
  search: string;
  aiViewLabel?: string | null;
  checkedIds?: ReadonlySet<string>;
  onToggleCheck?: (itemId: string) => void;
  onToggleCheckAll?: (itemIds: string[], checked: boolean) => void;
  onResetAiView?: () => void;
  onSearchChange: (value: string) => void;
  onSelectView: (viewId: string | null) => void;
  onSelectItem: (itemId: string) => void;
  onSaveView?: (name: string) => void;
}

function statusLabel(schema: ReviewSchema, statusId: string): string {
  return schema.statuses.find((s) => s.id === statusId)?.label ?? statusId;
}

function formatCell(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "number") return Number.isInteger(value) ? String(value) : value.toFixed(1);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

/**
 * Reusable left-hand list pane for Review List workspaces (and future CRM Contacts / Sales views).
 */
export function ReviewListPane({
  schema,
  items,
  total = items.length,
  loadingMore,
  onMore,
  views,
  activeViewId,
  selectedItemId,
  search,
  aiViewLabel,
  checkedIds,
  onToggleCheck,
  onToggleCheckAll,
  onResetAiView,
  onSearchChange,
  onSelectView,
  onSelectItem,
  onSaveView,
}: ReviewListPaneProps) {
  const [saving, setSaving] = useState(false);
  const [viewName, setViewName] = useState("");
  const visibleCols = schema.columns.filter((c) => c.default_visible !== false).slice(0, 3);
  const hasSelectionControls = Boolean(onToggleCheck);
  const visibleIds = items.map((i) => i.id);
  const checkedCount = checkedIds ? visibleIds.filter((id) => checkedIds.has(id)).length : 0;
  const allVisibleChecked = items.length > 0 && checkedCount === items.length;
  const someVisibleChecked = checkedCount > 0 && checkedCount < items.length;

  function submitSave() {
    const trimmed = viewName.trim();
    if (!trimmed || !onSaveView) return;
    onSaveView(trimmed);
    setViewName("");
    setSaving(false);
  }

  return (
    <div className="flex h-full min-h-0 flex-col border-r border-border bg-card/30" data-testid="review-list-pane">
      <div className="flex flex-col gap-2 border-b border-border p-3">
        <div className="flex flex-wrap items-center gap-1.5">
          <SlidersHorizontal className="size-3.5 text-muted-foreground" aria-hidden />
          <button
            type="button"
            onClick={() => onSelectView(null)}
            data-testid="review-view-all"
            className={`rounded-md px-2 py-0.5 text-xs transition-colors ${
              activeViewId === null
                ? "bg-primary/15 font-medium text-primary"
                : "text-muted-foreground hover:bg-accent hover:text-foreground"
            }`}
          >
            All ({total})
          </button>
          {views.map((view) => (
            <button
              key={view.id}
              type="button"
              onClick={() => onSelectView(view.id)}
              data-testid={`review-view-${view.id}`}
              className={`rounded-md px-2 py-0.5 text-xs transition-colors ${
                activeViewId === view.id
                  ? "bg-primary/15 font-medium text-primary"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground"
              }`}
            >
              {view.name}
            </button>
          ))}
          {onSaveView && !saving && (
            <button
              type="button"
              onClick={() => setSaving(true)}
              data-testid="review-save-view-trigger"
              className="ml-auto inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground"
            >
              <BookmarkPlus className="size-3" aria-hidden />
              Save view
            </button>
          )}
        </div>

        {saving && (
          <div className="flex items-center gap-1.5">
            <Input
              value={viewName}
              onChange={(e) => setViewName(e.target.value)}
              placeholder="View name…"
              className="h-7 text-xs"
              data-testid="review-save-view-input"
              onKeyDown={(e) => {
                if (e.key === "Enter") submitSave();
                if (e.key === "Escape") setSaving(false);
              }}
            />
            <Button size="xs" onClick={submitSave} data-testid="review-save-view-confirm">
              Save
            </Button>
            <Button size="xs" variant="ghost" onClick={() => setSaving(false)}>
              Cancel
            </Button>
          </div>
        )}

        {aiViewLabel && (
          <div
            className="flex items-center justify-between gap-2 rounded-md border border-primary/25 bg-primary/10 px-2 py-1 text-[11px] text-primary"
            data-testid="review-ai-view-banner"
          >
            <span className="truncate">Filtered from chat: {aiViewLabel}</span>
            {onResetAiView && (
              <button
                type="button"
                onClick={onResetAiView}
                className="inline-flex shrink-0 items-center gap-0.5 font-medium hover:underline"
              >
                <X className="size-3" aria-hidden />
                Reset
              </button>
            )}
          </div>
        )}

        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input
            value={search}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="Filter items…"
            className="h-8 pl-8 text-xs"
            data-testid="review-search"
          />
        </div>

        {hasSelectionControls && onToggleCheckAll && items.length > 0 && (
          <label className="flex cursor-pointer items-center gap-2 pt-0.5 text-[11px] text-muted-foreground">
            <input
              type="checkbox"
              checked={allVisibleChecked}
              aria-checked={allVisibleChecked ? "true" : someVisibleChecked ? "mixed" : "false"}
              data-testid="review-select-all"
              onChange={() => onToggleCheckAll(visibleIds, !allVisibleChecked)}
              className="size-3.5 cursor-pointer accent-primary"
            />
            <span>
              {checkedCount > 0 ? `${checkedCount} of ${items.length} selected` : total > items.length ? `Select ${items.length} shown` : `Select all (${total})`}
            </span>
          </label>
        )}
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto divide-y divide-border" role="listbox" aria-label="Review items">
        {items.length === 0 ? (
          <div className="p-6 text-center text-xs text-muted-foreground" data-testid="review-list-empty">
            No items match this view.
          </div>
        ) : (
          items.map((item) => {
            const selected = item.id === selectedItemId;
            const checked = Boolean(checkedIds?.has(item.id));
            return (
              <div
                key={item.id}
                className={`flex items-start gap-2 px-3 py-2.5 transition-colors ${
                  selected ? "bg-accent/70" : "hover:bg-accent/35"
                }`}
              >
                {onToggleCheck && (
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => onToggleCheck(item.id)}
                    aria-label={`Select ${item.title}`}
                    data-testid={`review-check-${item.id}`}
                    className="mt-1 size-3.5 shrink-0 cursor-pointer accent-primary"
                  />
                )}
                <button
                  type="button"
                  role="option"
                  aria-selected={selected}
                  data-testid={`review-row-${item.id}`}
                  onClick={() => onSelectItem(item.id)}
                  className="flex min-w-0 flex-1 flex-col gap-1 text-left"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate text-sm font-medium text-foreground">{item.title}</span>
                    {item.priorityScore !== null && (
                      <span className="shrink-0 font-mono text-xs font-semibold text-foreground">
                        {formatCell(item.priorityScore)}
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                    <Badge variant="outline" className="px-1.5 py-0 text-[10px]">
                      {statusLabel(schema, item.status)}
                    </Badge>
                    {item.subtitle && <span className="truncate">{item.subtitle}</span>}
                    {visibleCols
                      .filter((c) => c.key !== "score")
                      .map((col) => (
                        <span key={col.key} className="truncate">
                          · {col.label}: {formatCell(item.fields[col.key])}
                        </span>
                      ))}
                  </div>
                </button>
              </div>
            );
          })
        )}
        {onMore && (
          <div className="flex items-center justify-between gap-2 px-3 py-2 text-xs text-muted-foreground">
            <span>
              Showing {items.length} of {total}
            </span>
            <Button size="xs" variant="outline" data-testid="review-more" disabled={loadingMore} onClick={onMore}>
              Show more
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}
