"use client";

import { useLayoutEffect, useState, type RefObject } from "react";

/** What the list keeps before the panel may sit beside it, and what the panel takes. */
export const LIST_MIN = 560;
export const PANEL_WIDTH = 400;

/**
 * Whether the detail panel fits beside the list, from the Inbox's OWN width
 * (the sidebar and the chat rail take from it, so the window's says nothing).
 */
export function useDetailBeside(ref: RefObject<HTMLElement | null>): boolean {
  const [beside, setBeside] = useState(false);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const measure = () => {
      // A hidden view measures 0; keep the last answer until it is shown.
      const width = element.clientWidth;
      if (width > 0) setBeside(width - PANEL_WIDTH >= LIST_MIN);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref]);
  return beside;
}
