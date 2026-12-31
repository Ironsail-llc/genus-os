"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { ArrowLeft } from "lucide-react";
import { focusAfterNavigation } from "@/lib/focus-after-navigation";
import { Button } from "@/components/ui/button";

/**
 * A list and the detail of the row that is open.
 *
 * The detail sits beside the list only when the list keeps at least 560px;
 * otherwise it covers it, with a way back. The width measured is this box's
 * own (a container query), so the same screen is right on a phone, in a narrow
 * canvas and full width. A covered list is hidden, not removed: its scroll,
 * filters and selection are as they were on the way back. It is hidden with
 * `content-visibility` because `visibility` is inherited, and a row whose
 * styles animate would refuse focus for the first moment after it returns.
 */
export function DetailSplit({
  list,
  detail,
  label,
  onClose,
}: {
  list: ReactNode;
  /** Null while nothing is open. */
  detail: ReactNode;
  /** What the open record is called. */
  label: string;
  onClose: () => void;
}) {
  const open = detail !== null && detail !== undefined;
  const back = useRef<HTMLButtonElement>(null);
  // Focus goes to the panel that just opened, and returns to the row it came
  // from. The row is noted as it takes focus: a covered list has already lost
  // it by the time the panel is on screen.
  const row = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (!open) return;
    focusAfterNavigation(back.current);
    return () => row.current?.focus();
  }, [open]);

  return (
    <div className="@container/split relative flex h-full min-w-0" data-testid="detail-split">
      <div
        className={`h-full min-w-0 flex-1 ${open ? "[content-visibility:hidden] @min-[950px]/split:[content-visibility:visible]" : ""}`}
        onFocusCapture={(event) => {
          row.current = event.target as HTMLElement;
        }}
      >
        {list}
      </div>
      {open && (
        <aside
          aria-label={label}
          data-testid="detail-panel"
          onKeyDown={(event) => {
            if (event.key === "Escape") onClose();
          }}
          className="absolute inset-0 z-10 flex flex-col overflow-y-auto bg-background p-4 @min-[950px]/split:static @min-[950px]/split:w-[390px] @min-[950px]/split:shrink-0 @min-[950px]/split:border-l @min-[950px]/split:border-border"
        >
          <div className="mb-3 flex items-center gap-2">
            <Button ref={back} variant="ghost" size="sm" onClick={onClose}>
              <ArrowLeft aria-hidden className="size-3.5" />
              Back
            </Button>
            <h2 className="min-w-0 truncate text-sm font-semibold text-foreground">{label}</h2>
          </div>
          {detail}
        </aside>
      )}
    </div>
  );
}
