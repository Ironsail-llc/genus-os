"use client";

import { useEffect, useState } from "react";
import { Activity, Lock } from "lucide-react";
import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { StatusBadge, fromEngineStatus } from "@/components/business/status-badge";
import { Button } from "@/components/ui/button";
import { durationText, humanizeStatus } from "@/lib/automations/run-truth";
import { relativeTime } from "@/lib/inbox/pending";
import type { Run } from "../runs-view";

const LIMIT = 20;
const SINCE_HOURS = 168;

type Reading = { runs: Run[] } | { refused: true } | { failed: string };

async function readRuns(agentId: string): Promise<Reading> {
  const params = new URLSearchParams({ agent: agentId, limit: String(LIMIT), since: String(SINCE_HOURS) });
  try {
    const res = await fetch(`/api/bridge/api/runs?${params}`);
    if (res.status === 403) return { refused: true };
    if (!res.ok) return { failed: `The service answered ${res.status}.` };
    const body: unknown = await res.json();
    return Array.isArray(body) ? { runs: body as Run[] } : { failed: "The service sent an answer this page cannot read." };
  } catch {
    return { failed: "The service could not be reached." };
  }
}

/** One agent's latest runs, newest first: what it did, when, and whether it worked. */
export function AgentActivity({
  agentId,
  name,
  onOpenRun,
}: {
  agentId: string;
  name: string;
  onOpenRun: (runId: string) => void;
}) {
  const [reading, setReading] = useState<Reading | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    void readRuns(agentId).then((next) => {
      if (current) setReading(next);
    });
    return () => {
      current = false;
    };
  }, [agentId, attempt]);

  if (!reading) return <ListSkeleton testId="agent-activity-loading" label={`Loading what ${name} did`} />;
  if ("refused" in reading) {
    return (
      <EmptyState
        testId="agent-activity-no-access"
        icon={Lock}
        title="Runs are for owners and admins"
        description={`Ask an owner or admin what ${name} has been doing.`}
      />
    );
  }
  if ("failed" in reading) {
    return (
      <div role="alert" className="flex flex-col items-start gap-2 text-sm">
        <p className="font-medium text-foreground">Recent runs could not be read</p>
        <p className="text-xs text-muted-foreground">{reading.failed}</p>
        <Button
          size="sm"
          variant="outline"
          onClick={() => {
            setReading(null);
            setAttempt((n) => n + 1);
          }}
        >
          Try again
        </Button>
      </div>
    );
  }
  if (reading.runs.length === 0) {
    return (
      <EmptyState
        testId="agent-activity-empty"
        icon={Activity}
        title="Nothing yet"
        description={`${name} has not run in the last 7 days. Its runs appear here when it does.`}
      />
    );
  }
  return (
    <section aria-label="Recent runs">
      <h3 className="pb-1.5 text-xs font-medium text-muted-foreground">Recent runs</h3>
      <ul className="divide-y divide-border rounded-lg border border-border">
        {reading.runs.map((run) => (
          <li key={run.id}>
            <button
              type="button"
              onClick={() => onOpenRun(run.id)}
              data-testid={`agent-run-${run.id}`}
              className="flex min-h-[44px] w-full items-center gap-3 px-3 py-2 text-left transition-colors hover:bg-muted/60 focus:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring"
            >
              <StatusBadge status={fromEngineStatus(run.status)} label={humanizeStatus(run.status ?? "unknown")} />
              <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">
                {run.trigger_type ? humanizeStatus(run.trigger_type) : ""}
              </span>
              <span className="shrink-0 text-xs text-muted-foreground">
                {[relativeTime(run.started_at), durationText(run.duration_ms)].filter(Boolean).join(", ")}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
