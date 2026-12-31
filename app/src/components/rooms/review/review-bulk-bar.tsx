"use client";

import { useState } from "react";
import { Columns2, Loader2, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { ReviewAction, ReviewItem, ReviewSchema } from "@/lib/rooms/review";

export interface ReviewBulkBarProps {
  schema: ReviewSchema;
  selectedItems: ReviewItem[];
  canDecide: boolean;
  busy?: boolean;
  resultBanner?: string | null;
  compareOpen?: boolean;
  onClear: () => void;
  onCompare?: () => void;
  onBulkDecide: (actionId: string, reason: string) => Promise<void> | void;
}

function actionVariant(style: ReviewAction["style"]): "default" | "outline" | "destructive" {
  if (style === "primary") return "default";
  if (style === "destructive") return "destructive";
  return "outline";
}

/**
 * Bulk selection action bar for Review List workspaces.
 * Only exposes fixed schema actions that do not require per-item unique fields;
 * prompts for a shared reason whenever an action has `requires_reason: true`.
 */
export function ReviewBulkBar({
  schema,
  selectedItems,
  canDecide,
  busy = false,
  resultBanner,
  compareOpen = false,
  onClear,
  onCompare,
  onBulkDecide,
}: ReviewBulkBarProps) {
  const [reasonAction, setReasonAction] = useState<ReviewAction | null>(null);
  const [sharedReason, setSharedReason] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);

  const count = selectedItems.length;
  const canCompare = Boolean(onCompare) && count >= 2 && count <= 3;
  const hasLinkedAction = selectedItems.some((item) => Boolean(item.operationActionId));
  const bulkActions = schema.actions.filter(
    (action) => !action.requires_fields || action.requires_fields.length === 0,
  );
  const blockedApproveNotice =
    canDecide && hasLinkedAction && bulkActions.some((action) => Boolean(action.approves_action));

  async function runAction(action: ReviewAction) {
    if (!canDecide || busy) return;
    if (action.approves_action && hasLinkedAction) {
      setLocalError(
        "Items with a linked draft must be approved individually after reviewing the exact action.",
      );
      return;
    }
    setLocalError(null);
    if (action.requires_reason) {
      setReasonAction(action);
      return;
    }
    setReasonAction(null);
    setSharedReason("");
    await onBulkDecide(action.id, "");
  }

  async function confirmReasonAction() {
    if (!reasonAction || !canDecide || busy) return;
    const trimmed = sharedReason.trim();
    if (!trimmed) {
      setLocalError(`Please enter a shared reason for "${reasonAction.label}".`);
      return;
    }
    setLocalError(null);
    const chosen = reasonAction;
    setReasonAction(null);
    setSharedReason("");
    await onBulkDecide(chosen.id, trimmed);
  }

  return (
    <div
      className="flex shrink-0 flex-col gap-2 border-b border-border bg-primary/5 px-3 py-2"
      data-testid="review-bulk-bar"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-medium text-foreground" data-testid="review-bulk-count">
            {count} selected
          </span>
          {canCompare && onCompare && (
            <Button
              size="xs"
              variant={compareOpen ? "default" : "outline"}
              aria-pressed={compareOpen}
              data-testid="review-bulk-compare"
              onClick={onCompare}
            >
              <Columns2 className="mr-1 size-3" aria-hidden />
              Compare ({count})
            </Button>
          )}
          {resultBanner && (
            <span
              className="rounded-md border border-border bg-background px-2 py-0.5 text-[11px] text-muted-foreground"
              data-testid="review-bulk-result"
            >
              {resultBanner}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {canDecide &&
            bulkActions.map((action) => {
              const blockedByLinkedDraft = Boolean(action.approves_action) && hasLinkedAction;
              return (
                <Button
                  key={action.id}
                  size="xs"
                  variant={actionVariant(action.style)}
                  disabled={busy || blockedByLinkedDraft}
                  title={
                    blockedByLinkedDraft
                      ? "Items with a linked draft must be approved individually after reviewing the exact action"
                      : undefined
                  }
                  data-testid={`review-bulk-action-${action.id}`}
                  onClick={() => void runAction(action)}
                >
                  {busy && <Loader2 className="mr-1 size-3 animate-spin" aria-hidden />}
                  {action.label}
                </Button>
              );
            })}
          <Button
            size="xs"
            variant="ghost"
            disabled={busy}
            data-testid="review-bulk-clear"
            onClick={() => {
              setReasonAction(null);
              setSharedReason("");
              setLocalError(null);
              onClear();
            }}
          >
            <X className="mr-1 size-3" aria-hidden />
            Clear
          </Button>
        </div>
      </div>

      {blockedApproveNotice && (
        <div
          className="text-[11px] text-muted-foreground"
          data-testid="review-bulk-linked-draft-notice"
        >
          Bulk approve is disabled when selected items have a linked draft — open each item to
          review the exact action before approving.
        </div>
      )}

      {reasonAction && canDecide && (
        <div className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-background p-2">
          <span className="text-xs font-medium text-foreground">
            Reason for {reasonAction.label} ({count}):
          </span>
          <Input
            value={sharedReason}
            onChange={(e) => setSharedReason(e.target.value)}
            placeholder="Shared reason for selected items…"
            className="h-7 min-w-[200px] flex-1 text-xs"
            disabled={busy}
            data-testid="review-bulk-reason-input"
            onKeyDown={(e) => {
              if (e.key === "Enter") void confirmReasonAction();
              if (e.key === "Escape") {
                setReasonAction(null);
                setLocalError(null);
              }
            }}
          />
          <Button
            size="xs"
            variant={actionVariant(reasonAction.style)}
            disabled={busy}
            data-testid="review-bulk-reason-confirm"
            onClick={() => void confirmReasonAction()}
          >
            Confirm {reasonAction.label}
          </Button>
          <Button
            size="xs"
            variant="ghost"
            disabled={busy}
            data-testid="review-bulk-reason-cancel"
            onClick={() => {
              setReasonAction(null);
              setLocalError(null);
            }}
          >
            Cancel
          </Button>
        </div>
      )}

      {localError && (
        <div className="text-xs text-destructive" role="alert" data-testid="review-bulk-error">
          {localError}
        </div>
      )}
    </div>
  );
}
