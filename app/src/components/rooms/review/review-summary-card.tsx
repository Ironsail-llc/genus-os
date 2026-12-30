"use client";

import { ClipboardCheck } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { PendingItem } from "@/lib/inbox/pending";

/**
 * Single-line Inbox rollup for a Review List workspace (e.g. "Creators to review: 12 items need a decision").
 * Keeps the Inbox uncluttered by linking straight into the 3-pane workspace.
 */
export function ReviewSummaryCard({ item }: { item: PendingItem }) {
  const href = item.link || item.detail || (item.room_id ? `/?v=chat&room=${item.room_id}` : "/?v=chat");
  return (
    <article
      data-testid={`inbox-card-${item.id}`}
      className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-card p-3"
    >
      <div className="flex min-w-0 items-center gap-2.5">
        <Badge variant="outline" className="border-primary/30 bg-primary/10 text-primary">
          <ClipboardCheck className="mr-1 size-3" aria-hidden />
          Review list
        </Badge>
        <p className="truncate text-sm font-medium text-foreground">{item.question}</p>
      </div>
      <Button asChild size="xs" variant="outline" data-testid={`inbox-review-open-${item.id}`}>
        <a href={href}>Open workspace</a>
      </Button>
    </article>
  );
}
