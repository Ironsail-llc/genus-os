"use client";

import { useQuery } from "@tanstack/react-query";
import { DecisionRefused, fetchDecisions, type Decision } from "@/lib/inbox/decisions";
import { WAITING_QUERY_KEY } from "@/lib/inbox/pending";
import { useAppQueryClient } from "@/lib/query/query-client";

/** While the Inbox is on screen it moves every half minute; the badge alone, every minute. */
const ACTIVE_POLL_MS = 30_000;
const BACKGROUND_POLL_MS = 60_000;

/** How many items Today lists before "See all". */
export const WAITING_SHOWN = 3;

export interface UseInboxApi {
  /** The first few items, in the Inbox's own order. */
  items: Decision[];
  /** Everything the Inbox lists as waiting: the badge, Today and the Inbox's total. */
  count: number;
  isLoading: boolean;
  /** Why the list could not be read. A role that has no Inbox is not an error. */
  error: string | null;
}

/**
 * What waits on this person, for the badge and for Today.
 *
 * The same route the Inbox pages through, so there is one count: the server's.
 * Mounted once, by the shell. A hidden tab does not poll (`query-client.ts`),
 * and settling anything reads it again (`DECISIONS_QUERY_KEY`).
 */
export function useInbox({ active = false, role }: { active?: boolean; role?: string | null } = {}): UseInboxApi {
  // Null while the role is unknown. A viewer or an auditor has no Inbox to read.
  const enabled = role !== null && role !== "viewer" && role !== "auditor";
  const query = useQuery(
    {
      queryKey: WAITING_QUERY_KEY,
      queryFn: async ({ signal }) => {
        try {
          const page = await fetchDecisions({ state: "open", owner: "all", group: "", q: "" }, 0, signal, WAITING_SHOWN);
          return { items: page.decisions ?? [], count: page.counts?.open ?? page.total ?? 0 };
        } catch (err) {
          if (err instanceof DecisionRefused && err.status === 403) return { items: [], count: 0 };
          throw err;
        }
      },
      enabled,
      staleTime: 15_000,
      refetchInterval: active ? ACTIVE_POLL_MS : BACKGROUND_POLL_MS,
    },
    useAppQueryClient(),
  );
  return {
    items: query.data?.items ?? [],
    count: query.data?.count ?? 0,
    isLoading: role === null || (enabled && query.isPending),
    error: query.error?.message ?? null,
  };
}
