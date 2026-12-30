"use client";

import { useCallback, useEffect, useEffectEvent, useState } from "react";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEventStream } from "@/lib/event-bus/use-event-stream";
import { queryView } from "@/lib/views/api";
import type { QueryParams } from "@/lib/views/types";

const KEY = "view-query";
const REFRESH_DELAY_MS = 400;

/** One live list. The rows on screen stay while the next answer is on its way. */
export function useViewQuery(source: string, params: QueryParams) {
  return useQuery({
    queryKey: [KEY, source, params],
    queryFn: ({ signal }) => queryView(source, params, signal),
    placeholderData: keepPreviousData,
    retry: false,
  });
}

/** Read every list on screen again. */
export function useRefreshViews(): () => Promise<void> {
  const client = useQueryClient();
  return useCallback(() => client.invalidateQueries({ queryKey: [KEY] }), [client]);
}

/** Keep the lists current when somebody else, or an agent, changes a task or workspace. */
export function useLiveRefresh(): void {
  const refresh = useRefreshViews();
  const { events } = useEventStream({ streams: ["agent"], maxEvents: 5 });
  const latest = events.find((e) => /^(task|room)\./.test(e.type))?.id;
  useEffect(() => {
    if (!latest) return;
    const timer = setTimeout(() => void refresh(), REFRESH_DELAY_MS);
    return () => clearTimeout(timer);
  }, [latest, refresh]);
}

/** An element's own width. The layout follows the room a view has, not the window. */
export function useWidth(): [(node: HTMLElement | null) => (() => void) | undefined, number] {
  const [width, setWidth] = useState(0);
  const ref = useCallback((node: HTMLElement | null) => {
    if (!node) return undefined;
    setWidth(node.getBoundingClientRect().width);
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

/** Calls back with `value` once it has stopped changing. */
export function useSettled<T>(value: T, ms: number, onSettled: (value: T) => void): void {
  const settled = useEffectEvent(onSettled);
  useEffect(() => {
    const timer = setTimeout(() => settled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
}
