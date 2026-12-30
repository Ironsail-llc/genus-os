"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { NativeSelect } from "@/components/ui/native-select";
import {
  fetchSummarySettings,
  saveSummarySettings,
  type SummarySettings,
} from "@/lib/inbox/decisions";
import { useAppQueryClient } from "@/lib/query/query-client";

const KEY = ["inbox", "decisions", "summary-settings"] as const;
const hourName = (hour: number) =>
  new Date(2000, 0, 1, hour).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });

/** The reader's own daily summary: off until they ask, at an hour in their own time zone. */
export function DailySummary({ visible }: { visible: boolean }) {
  const client = useAppQueryClient();
  const { data } = useQuery(
    { queryKey: KEY, queryFn: ({ signal }) => fetchSummarySettings(signal), enabled: visible, staleTime: Infinity },
    client,
  );
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  if (!data) return null;

  async function save(change: Partial<SummarySettings>) {
    setBusy(true);
    setProblem(null);
    try {
      const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
      client.setQueryData(KEY, await saveSummarySettings({ ...data!, ...change, timezone }));
    } catch (err) {
      setProblem(err instanceof Error ? err.message : "That could not be saved. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
      <label className="flex items-center gap-2">
        <input
          type="checkbox"
          className="size-4 accent-primary"
          checked={data.dailySummary}
          disabled={busy}
          onChange={(event) => void save({ dailySummary: event.target.checked })}
        />
        Send me a daily summary
      </label>
      {data.dailySummary && (
        <NativeSelect
          aria-label="Summary time"
          className="h-7 text-xs"
          value={data.hour}
          disabled={busy}
          onChange={(event) => void save({ hour: Number(event.target.value) })}
        >
          {Array.from({ length: 24 }, (_, hour) => (
            <option key={hour} value={hour}>
              {hourName(hour)}
            </option>
          ))}
        </NativeSelect>
      )}
      {problem && <span role="alert" className="text-destructive">{problem}</span>}
    </div>
  );
}
