"use client";

import { useCallback, useEffect, useEffectEvent, useState } from "react";
import { keepPreviousData, useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEventStream } from "@/lib/event-bus/use-event-stream";
import { queryView } from "@/lib/views/api";
import { refKey } from "@/lib/views/record";
import type { QueryParams, QueryResult, ViewRow } from "@/lib/views/types";

const KEY = "view-query";
const REFRESH_DELAY_MS = 400;

/** One live list. The rows on screen stay while the next answer is on its way. */
export function useViewQuery(source: string, params: QueryParams, enabled = true) {
  return useQuery({
    enabled,
    queryKey: [KEY, source, params],
    queryFn: ({ signal }) => queryView(source, params, signal),
    placeholderData: keepPreviousData,
    retry: false,
  });
}

/** One live list read page after page, all of it kept: `data` holds every row so far. */
export function useViewPages(source: string, params: QueryParams) {
  const query = useInfiniteQuery({
    queryKey: [KEY, "pages", source, params],
    queryFn: ({ signal, pageParam }) => queryView(source, { ...params, offset: pageParam }, signal),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const read = pages.reduce((n, page) => n + page.rows.length, 0);
      return last.rows.length > 0 && read < last.total ? read : undefined;
    },
    placeholderData: keepPreviousData,
    retry: false,
  });
  const pages = query.data?.pages;
  const data: QueryResult | undefined = pages && { ...pages[0], total: pages[pages.length - 1].total, rows: distinct(pages.flatMap((p) => p.rows)) };
  return { ...query, data };
}

/** A record that moved down between two pages comes twice; it is one record. */
function distinct(rows: ViewRow[]): ViewRow[] {
  const seen = new Set<string>();
  return rows.filter((row) => {
    if (!row.ref) return true;
    const key = refKey(row.ref);
    return !seen.has(key) && Boolean(seen.add(key));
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
