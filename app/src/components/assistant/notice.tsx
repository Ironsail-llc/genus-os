"use client";

import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/** Something did not work: what, in a line, and the way on. */
export function Notice({ children, onRetry, retry = "Try again", className }: {
  children: ReactNode;
  onRetry?: () => void;
  retry?: string;
  className?: string;
}) {
  return (
    <div role="alert" className={cn("flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-destructive", className)}>
      <span>{children}</span>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="min-h-9 rounded font-medium text-foreground underline underline-offset-2 focus:outline-none focus-visible:ring-1 focus-visible:ring-ring [@media(pointer:coarse)]:min-h-11"
        >
          {retry}
        </button>
      )}
    </div>
  );
}
