"use client";

import { useCallback } from "react";

import { useQuery } from "@tanstack/react-query";

import {
  fetchMyNotifications,
  markNotificationRead,
  type InboxNotification,
} from "@/lib/inbox/notifications";
import { refusalOf } from "@/lib/query/fetch-refused";
import { useAppQueryClient } from "@/lib/query/query-client";

// Apart from `use-inbox.ts` on purpose: the shell loads that one on every page.
const POLL_MS = 30_000;

/** The cache entry for the caller's own notifications. */
export const MY_NOTIFICATIONS_QUERY_KEY = ["inbox", "notifications", "mine"] as const;

/**
 * The signed-in person's own notifications (workspace notes among them), for
 * the Inbox view. Read while the Inbox is on screen; marking one read updates
 * this user's row and the list at once.
 */
export function useMyNotifications({ active = false }: { active?: boolean } = {}) {
  const client = useAppQueryClient();
  const query = useQuery(
    {
      queryKey: MY_NOTIFICATIONS_QUERY_KEY,
      queryFn: ({ signal }) => fetchMyNotifications(signal),
      enabled: active,
      staleTime: 30_000,
      refetchInterval: active ? POLL_MS : false,
    },
    client,
  );
  const markRead = useCallback(
    async (id: string) => {
      const ok = await markNotificationRead(id);
      if (ok) {
        const at = new Date().toISOString();
        client.setQueryData<InboxNotification[]>(MY_NOTIFICATIONS_QUERY_KEY, (prev) =>
          prev?.map((n) => (n.id === id ? { ...n, readAt: n.readAt ?? at } : n)),
        );
      }
      return ok;
    },
    [client],
  );
  const refusal = refusalOf(query.error);
  return {
    notifications: query.data ?? [],
    isLoading: active && query.isPending,
    error: refusal ? { endpoint: refusal.endpoint, status: refusal.status } : null,
    markRead,
  };
}
