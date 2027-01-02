"use client";

import { useQuery } from "@tanstack/react-query";
import { ASSISTANT_API, list } from "@/lib/assistant/api";
import { when } from "@/lib/assistant/when";
import { useAppQueryClient } from "@/lib/query/query-client";
import { Notice } from "./notice";

/** `GET /api/assistant/activity` → `{ activity: Deed[] }`, newest first. */
interface Deed {
  id: string;
  at: string;
  /** "Created 3 tasks in Tracker". */
  text: string;
}

/** Today by the clock, before that by the day. */
function moment(iso: string): string {
  const day = when(iso);
  return day === "Today" ? new Date(iso).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" }) : day;
}

/** What the Assistant did as this person. */
export function Activity({ active }: { active: boolean }) {
  const deeds = useQuery(
    { queryKey: ["assistant", "activity"], queryFn: ({ signal }) => list<Deed>(`${ASSISTANT_API}/activity`, "activity", signal), enabled: active },
    useAppQueryClient(),
  );
  return (
    <section aria-label="Done under your name" className="min-w-0 flex-[1_1_320px]">
      <h2 className="mb-3 text-base font-semibold">Done under your name</h2>
      {deeds.isError ? (
        <Notice onRetry={() => void deeds.refetch()}>This list could not be loaded.</Notice>
      ) : deeds.isPending ? (
        <div role="status" aria-label="Loading what was done" className="h-11 animate-pulse rounded-lg bg-muted" />
      ) : deeds.data.length === 0 ? (
        <p className="border-t border-border py-[11px] text-muted-foreground">Nothing yet.</p>
      ) : (
        <ul className="border-b border-border">
          {deeds.data.map((deed) => (
            <li key={deed.id} className="flex gap-4 border-t border-border py-[11px]">
              <time dateTime={deed.at} className="w-[76px] shrink-0 text-muted-foreground">{moment(deed.at)}</time>
              <span className="min-w-0 break-words">{deed.text}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
