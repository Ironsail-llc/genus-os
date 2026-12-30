"use client";

import { useLayoutEffect, useState } from "react";

/** The width the panel takes beside a list, and the least the list must keep. */
export const PANEL_WIDTH = 390;
export const LIST_MIN_WIDTH = 560;

/** Beside the list only when the list keeps its room; not yet measured counts as room. */
export function panelFitsBeside(width: number): boolean {
  return width === 0 || width - PANEL_WIDTH >= LIST_MIN_WIDTH;
}

/**
 * The element's own width, kept current. Measured here and not from the window,
 * because a docked chat or a sidebar takes room the window does not know about.
 */
export function useElementWidth(): [(el: HTMLElement | null) => void, number] {
  const [el, setEl] = useState<HTMLElement | null>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    if (!el) return;
    const read = () => setWidth(el.clientWidth);
    read();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(read);
    observer.observe(el);
    return () => observer.disconnect();
  }, [el]);
  return [setEl, width];
}
