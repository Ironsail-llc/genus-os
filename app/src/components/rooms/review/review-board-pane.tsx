"use client";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { ReviewItem, ReviewSchema } from "@/lib/rooms/review";

export interface ReviewBoardPaneProps {
  schema: ReviewSchema;
  items: ReviewItem[];
  /** How many match in each status, loaded or not. */
  counts?: Record<string, number>;
  loadingMore?: boolean;
  /** Loads more of one status; absent when every item is here. */
  /** Load more, until there is another item whose status is one of the column's. */
  onMore?: (mine: (status: string) => boolean) => void;
  selectedItemId: string | null;
  checkedIds: ReadonlySet<string>;
  onSelectItem: (itemId: string) => void;
  onToggleCheck: (itemId: string) => void;
}

function formatCell(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "number") return Number.isInteger(value) ? String(value) : value.toFixed(1);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

/**
 * Kanban-style board view grouping filtered/sorted review items by `schema.statuses`.
 * Clicking any card opens it in `ReviewItemPane` with its fixed decision controls.
 */
export function ReviewBoardPane({
  schema,
  items,
  counts = {},
  loadingMore,
  onMore,
  selectedItemId,
  checkedIds,
  onSelectItem,
  onToggleCheck,
}: ReviewBoardPaneProps) {
  const previewCols = schema.columns.filter((c) => c.default_visible !== false).slice(0, 2);
  const knownIds = new Set(schema.statuses.map((s) => s.id));
  const grouped = new Map<string, ReviewItem[]>();
  for (const status of schema.statuses) {
    grouped.set(status.id, []);
  }
  const otherItems: ReviewItem[] = [];
  for (const item of items) {
    if (knownIds.has(item.status)) {
      grouped.get(item.status)!.push(item);
    } else {
      otherItems.push(item);
    }
  }
  const others = Object.entries(counts).reduce((n, [id, count]) => (knownIds.has(id) ? n : n + count), 0);
  const columns =
    otherItems.length > 0 || others > 0
      ? [...schema.statuses, { id: "__other__", label: "Other", needs_decision: true }]
      : schema.statuses;
  if (otherItems.length > 0 || others > 0) {
    grouped.set("__other__", otherItems);
  }

  return (
    <div
      className="flex h-full min-h-0 flex-1 gap-3 overflow-x-auto bg-muted/15 p-3"
      data-testid="review-board-pane"
    >
      {columns.map((status) => {
        const colItems = grouped.get(status.id) ?? [];
        const count = Math.max(status.id === "__other__" ? others : (counts[status.id] ?? 0), colItems.length);
        return (
          <section
            key={status.id}
            data-testid={`review-board-col-${status.id}`}
            aria-label={status.label}
            className="flex min-h-0 w-64 shrink-0 flex-col rounded-lg border border-border bg-card/50"
          >
            <header className="flex shrink-0 items-center justify-between gap-2 border-b border-border px-3 py-2">
              <span className="truncate text-xs font-semibold text-foreground">{status.label}</span>
              <Badge
                variant="secondary"
                className="font-mono text-[10px]"
                data-testid={`review-board-count-${status.id}`}
              >
                {count}
              </Badge>
            </header>

            <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto p-2">
              {count === 0 ? (
                <div className="rounded-md border border-dashed border-border/70 px-2 py-4 text-center text-[11px] text-muted-foreground">
                  No items
                </div>
              ) : (
                colItems.map((item) => {
                  const active = item.id === selectedItemId;
                  const checked = checkedIds.has(item.id);
                  return (
                    <div
                      key={item.id}
                      data-testid={`review-board-card-${item.id}`}
                      className={`flex items-start gap-2 rounded-md border bg-background p-2.5 shadow-2xs transition-colors ${
                        active ? "border-primary ring-1 ring-primary/30" : "border-border hover:border-foreground/30"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => onToggleCheck(item.id)}
                        aria-label={`Select ${item.title}`}
                        data-testid={`review-board-check-${item.id}`}
                        className="mt-0.5 size-3.5 shrink-0 cursor-pointer accent-primary"
                      />
                      <button
                        type="button"
                        data-testid={`review-board-open-${item.id}`}
                        onClick={() => onSelectItem(item.id)}
                        className="flex min-w-0 flex-1 flex-col gap-1 text-left"
                      >
                        <div className="flex items-start justify-between gap-1.5">
                          <span className="truncate text-xs font-medium text-foreground">
                            {item.title}
                          </span>
                          {item.priorityScore !== null && (
                            <Badge
                              variant="outline"
                              className="shrink-0 px-1.5 py-0 font-mono text-[10px]"
                              data-testid={`review-board-score-${item.id}`}
                            >
                              {formatCell(item.priorityScore)}
                            </Badge>
                          )}
                        </div>
                        {item.subtitle && (
                          <span className="truncate text-[11px] text-muted-foreground">
                            {item.subtitle}
                          </span>
                        )}
                        {previewCols.length > 0 && (
                          <div className="flex flex-wrap gap-x-2 gap-y-0.5 text-[10.5px] text-muted-foreground">
                            {previewCols.map((col) => (
                              <span key={col.key} className="truncate">
                                {col.label}: {formatCell(item.fields[col.key])}
                              </span>
                            ))}
                          </div>
                        )}
                      </button>
                    </div>
                  );
                })
              )}
              {onMore && count > colItems.length && (
                <Button size="xs" variant="outline" disabled={loadingMore} onClick={() => onMore((id) => (knownIds.has(id) ? id : "__other__") === status.id)}>
                  Show more
                </Button>
              )}
            </div>
          </section>
        );
      })}
    </div>
  );
}
