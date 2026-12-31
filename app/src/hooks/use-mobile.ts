"use client";

import { useSyncExternalStore } from "react";

export type ScreenSize = "mobile" | "tablet" | "desktop";

const MOBILE_BREAKPOINT = 768;
const DESKTOP_BREAKPOINT = 1024;

function getScreenSize(): ScreenSize {
  const w = window.innerWidth;
  if (w < MOBILE_BREAKPOINT) return "mobile";
  if (w < DESKTOP_BREAKPOINT) return "tablet";
  return "desktop";
}

function subscribe(onChange: () => void): () => void {
  const queries = [`(max-width: ${MOBILE_BREAKPOINT - 1}px)`, `(min-width: ${DESKTOP_BREAKPOINT}px)`].map((query) =>
    window.matchMedia(query),
  );
  for (const query of queries) query.addEventListener("change", onChange);
  return () => {
    for (const query of queries) query.removeEventListener("change", onChange);
  };
}

/**
 * The server cannot see the window and renders the desktop. The first render in
 * the browser must be the same, or React throws the page away and starts again;
 * the real width is adopted right after.
 */
const serverScreenSize = (): ScreenSize => "desktop";

export function useScreenSize(): ScreenSize {
  return useSyncExternalStore(subscribe, getScreenSize, serverScreenSize);
}

export function useIsMobile(): boolean {
  return useScreenSize() === "mobile";
}
