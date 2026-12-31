"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ArrowLeft, X } from "lucide-react";
import { focusAfterNavigation } from "@/lib/focus-after-navigation";
import { Button } from "@/components/ui/button";

/** A list narrower than this is not worth reading, so the detail covers it instead. */
export const LIST_MIN_WIDTH = 560;
export const DETAIL_WIDTH = 390;

/**
 * A list and the detail opened from it.
 *
 * The detail sits beside the list while the list keeps `LIST_MIN_WIDTH`,
 * measured on this container (the chat may be docked next to it), and covers
 * it otherwise. A covered list stays mounted and laid out, only invisible and
 * out of reach, so Back finds its scroll, filters and selection untouched.
 */
export function WorkSplit({
  children,
  detail,
  label,
  backLabel,
  onClose,
  full = false,
}: {
  children: ReactNode;
  /** What is open, or null for the list alone. */
  detail: ReactNode;
  /** What the detail is, for its landmark and its heading. */
  label: string;
  backLabel: string;
  onClose: () => void;
  /** The detail is a whole screen of its own: it always covers. */
  full?: boolean;
}) {
  const container = useRef<HTMLDivElement>(null);
  const back = useRef<HTMLButtonElement>(null);
  const [width, setWidth] = useState<number | null>(null);

  useLayoutEffect(() => {
    const element = container.current;
    if (!element) return;
    const measure = () => {
      const next = element.getBoundingClientRect().width;
      // No width means hidden with its place, not narrow.
      if (next > 0) setWidth(next);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const open = detail !== null;
  const covers = open && (full || (width !== null && width - DETAIL_WIDTH < LIST_MIN_WIDTH));

  // Focus follows what is reachable: closing the detail returns it to what
  // opened it, and covering the list moves it onto Back.
  useLayoutEffect(() => {
    if (!open) return;
    const active = document.activeElement;
    const opener = active instanceof HTMLElement && container.current?.contains(active) ? active : null;
    return () => {
      if (opener?.isConnected && document.activeElement === document.body) opener.focus({ preventScroll: true });
    };
  }, [open]);
  useLayoutEffect(() => {
    if (covers) focusAfterNavigation(back.current);
  }, [covers]);

  return (
    <div ref={container} className="relative flex h-full min-h-0 w-full min-w-0 flex-1">
      <div
        className={`flex min-h-0 min-w-0 flex-1 flex-col ${covers ? "invisible" : ""}`}
        inert={covers}
        data-testid="work-list"
      >
        {children}
      </div>
      {open && (
        <aside
          aria-label={label}
          data-testid="work-detail"
          data-covers={String(covers)}
          className={`flex min-h-0 flex-col bg-background ${
            covers ? "absolute inset-0 z-10" : "shrink-0 border-l border-border"
          }`}
          style={covers ? undefined : { width: DETAIL_WIDTH }}
        >
          <div className="flex shrink-0 items-center gap-2 border-b border-border px-3 py-1.5">
            {covers ? (
              <Button ref={back} type="button" size="sm" variant="ghost" onClick={onClose}>
                <ArrowLeft aria-hidden />
                {backLabel}
              </Button>
            ) : (
              <>
                <span className="min-w-0 flex-1 truncate px-1 text-sm font-medium">{label}</span>
                <Button type="button" size="icon-sm" variant="ghost" onClick={onClose} aria-label="Close">
                  <X aria-hidden />
                </Button>
              </>
            )}
          </div>
          <div className={`min-h-0 flex-1 ${full ? "" : "overflow-y-auto"}`}>{detail}</div>
        </aside>
      )}
    </div>
  );
}
