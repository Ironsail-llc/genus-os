"use client";

import { useCallback, useMemo } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";

import { useAppQueryClient } from "@/lib/query/query-client";
import { fetchReviewItems, type ReviewFilter, type ReviewItem, type ReviewSort } from "@/lib/rooms/review";

/** A review list's items, page by page, with the true total and count per status. */
export function useReviewItems(roomId: string, filters: ReviewFilter[], sort: ReviewSort[], search: string) {
  const query = useInfiniteQuery(
    {
      queryKey: ["rooms", roomId, "review-items", filters, sort, search] as const,
      queryFn: ({ pageParam, signal }) =>
        fetchReviewItems(roomId, { filters, sort, search, offset: pageParam }, signal),
      initialPageParam: 0,
      getNextPageParam: (last, pages) => {
        const read = pages.reduce((n, page) => n + page.items.length, 0);
        return last.items.length > 0 && read < last.total ? read : undefined;
      },
      staleTime: 10_000,
    },
    useAppQueryClient(),
  );
  const pages = query.data?.pages;
  // An item can move between two pages while they are read; it is shown once.
  const items = useMemo(() => {
    const seen = new Map<string, ReviewItem>();
    for (const page of pages ?? []) for (const item of page.items) if (!seen.has(item.id)) seen.set(item.id, item);
    return [...seen.values()];
  }, [pages]);

  const { fetchNextPage } = query;
  /** The next page; for a board column, page after page until one brings an item of its own. */
  const more = useCallback(
    async (mine?: (status: string) => boolean) => {
      const held = (all: Array<{ items: ReviewItem[] }> = []) =>
        all.reduce((n, page) => n + page.items.filter((i) => mine?.(i.status)).length, 0);
      const before = held(pages);
      for (;;) {
        const read = await fetchNextPage();
        if (!mine || !read.hasNextPage || read.isError || held(read.data?.pages) > before) return;
      }
    },
    [fetchNextPage, pages],
  );

  const latest = pages?.at(-1);
  return {
    items,
    total: latest?.total ?? 0,
    counts: latest?.counts ?? {},
    hasMore: query.hasNextPage,
    loadingMore: query.isFetchingNextPage,
    more,
  };
}
