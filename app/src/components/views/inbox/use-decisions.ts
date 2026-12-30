"use client";

import { useCallback, useEffect, useMemo } from "react";
import { keepPreviousData, useInfiniteQuery, useQuery } from "@tanstack/react-query";

import {
  fetchDecision,
  fetchDecisions,
  type Decision,
  type DecisionFilters,
} from "@/lib/inbox/decisions";
import { DECISIONS_QUERY_KEY, WAITING_QUERY_KEY } from "@/lib/inbox/pending";
import { useAppQueryClient } from "@/lib/query/query-client";

const LIST = [...DECISIONS_QUERY_KEY, "list"] as const;
// Apart from the lists: an open item is read again only when it is opened.
const ITEM = ["inbox", "decision"] as const;
const POLL_MS = 30_000;

export const decisionKey = (d: { kind: string; id: string }) => `${d.kind}:${d.id}`;

/** The filtered list, page by page, read again every half minute while it is on screen. */
export function useDecisions(filters: DecisionFilters, active: boolean) {
  const client = useAppQueryClient();
  const query = useInfiniteQuery(
    {
      queryKey: [...LIST, filters],
      queryFn: ({ pageParam, signal }) => fetchDecisions(filters, pageParam, signal),
      initialPageParam: 0,
      getNextPageParam: (last, pages) => {
        const read = pages.reduce((n, page) => n + page.decisions.length, 0);
        return last.decisions.length > 0 && read < last.total ? read : undefined;
      },
      enabled: active,
      refetchInterval: active ? POLL_MS : false,
      placeholderData: keepPreviousData,
    },
    client,
  );
  // A row can move between two pages while they are read; it is shown once.
  const decisions = useMemo(() => {
    const seen = new Map<string, Decision>();
    for (const page of query.data?.pages ?? [])
      for (const d of page.decisions) if (!seen.has(decisionKey(d))) seen.set(decisionKey(d), d);
    return [...seen.values()];
  }, [query.data]);

  // The badge says what the list says, without waiting for its own next read.
  const waiting = query.data?.pages.at(-1)?.counts?.open;
  useEffect(() => {
    if (waiting === undefined) return;
    client.setQueryData<{ count: number }>(WAITING_QUERY_KEY, (old) =>
      old && old.count !== waiting ? { ...old, count: waiting } : old,
    );
  }, [client, waiting]);

  /** Something was settled: read the list and the badge again (a read already
   * on its way is dropped, so it cannot bring the item back). */
  const changed = useCallback(() => client.invalidateQueries({ queryKey: DECISIONS_QUERY_KEY }), [client]);

  return { ...query, decisions, latest: query.data?.pages.at(-1), changed };
}

/** One item, read fresh whenever it is opened. */
export function useDecision(selected: { kind: string; id: string } | null, listed: Decision | undefined) {
  const client = useAppQueryClient();
  const queryKey = [...ITEM, selected ? decisionKey(selected) : ""];
  const query = useQuery(
    {
      queryKey,
      queryFn: ({ signal }) => fetchDecision(selected!, signal),
      enabled: selected !== null,
      placeholderData: listed,
      staleTime: 0,
    },
    client,
  );
  return { ...query, put: (d: Decision) => client.setQueryData(queryKey, d) };
}
