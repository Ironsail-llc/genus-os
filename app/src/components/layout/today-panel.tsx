"use client";

import type { ReactNode } from "react";
import { ChevronRight, Sparkles } from "lucide-react";
import { computeGreeting, formatToday, useIsClient } from "@/components/business/greeting";
import { SectionError } from "@/components/business/section-error";
import { useServices } from "@/components/business/use-home-metrics";
import { useQuickActions } from "@/components/business/quick-actions";
import { Button } from "@/components/ui/button";
import type { AgentInfo } from "@/hooks/use-agents";
import { offersTab } from "@/components/layout/nav-config";
import { relativeTime } from "@/lib/inbox/pending";
import { navigateTo } from "@/lib/rooms/navigate";
import { needsALook } from "@/lib/shell-status";
import { ROOM_KIND_LABELS, ROOM_LABEL } from "@/lib/rooms/labels";
import type { RoomSummary } from "@/lib/rooms/types";
import { useShell } from "./places/shell-context";

const ROWS_SHOWN = 5;

/**
 * What the canvas shows until something is drawn on it: what needs this
 * person, the workspaces that moved last, and which agents are in trouble.
 *
 * Everything here comes from listings the shell already reads, so the first
 * screen of the app draws at once and never waits on a model.
 */
export function TodayPanel({
  onDraw,
  onLastView,
}: {
  /** Ask for a generated view: the one thing here that calls a model. */
  onDraw: () => void;
  /** Given while a view drawn earlier can be shown again. */
  onLastView?: () => void;
}) {
  return (
    <div className="h-full overflow-y-auto" data-testid="today-panel">
      <div className="mx-auto w-full max-w-3xl p-4 @min-[640px]/canvas:p-6">
        <TodaySections onDraw={onDraw} onLastView={onLastView} />
      </div>
    </div>
  );
}

/**
 * Today itself, without a frame: on the canvas, and above the prompts of an
 * empty chat that has no canvas beside it (a phone, or a collapsed canvas).
 */
export function TodaySections({
  onDraw,
  onLastView,
  onViewOpened,
}: {
  onDraw: () => void;
  onLastView?: () => void;
  /** Called once one of the ready-made views has opened. */
  onViewOpened?: () => void;
}) {
  const { ownerName } = useShell();
  // The hour and the date are the reader's own, so the server draws neither.
  const isClient = useIsClient();
  return (
      <div className="flex flex-col gap-6" data-testid="today">
        <div className="flex flex-wrap items-start gap-2">
          <div className="min-w-0 flex-1">
            <h2 className="text-lg font-semibold tracking-tight" data-testid="today-greeting">
              {isClient ? `${computeGreeting()}${ownerName ? `, ${ownerName}` : ""}` : "Today"}
            </h2>
            <p className="text-xs text-muted-foreground">
              What needs you today{isClient ? `, ${formatToday()}` : ""}
            </p>
          </div>
          {onLastView && (
            <Button variant="outline" size="sm" onClick={onLastView} data-testid="canvas-last-view">
              Back to your view
            </Button>
          )}
        </div>
        <NeedsYou />
        <RecentWorkspaces />
        <AgentTrouble />
        <ShowMe onDraw={onDraw} onViewOpened={onViewOpened} />
      </div>
  );
}

function NeedsYou() {
  const { inbox, tasks, reviewCount, navigate } = useShell();
  const waiting = inbox.items;
  const reading = inbox.isLoading && inbox.items.length === 0;
  const tasksError = tasks?.error;
  const nothing = !reading && !inbox.error && !tasksError && inbox.count === 0 && reviewCount === 0;
  return (
    <Section title="Needs you" testId="today-needs-you">
      {reading && <Loading label="Reading your inbox" />}
      {inbox.error && <Unread what="Your inbox" />}
      {tasksError && <Unread what="Your tasks" />}
      {nothing && <Note>Nothing is waiting on you.</Note>}
      {waiting.map((item) => {
        const due = relativeTime(item.dueAt);
        return (
          <Row
            key={`${item.kind}:${item.id}`}
            title={item.title}
            detail={item.groupLabel}
            aside={due && (due.startsWith("in ") ? `Due ${due}` : "Overdue")}
            onClick={() => navigateTo(item.link)}
          />
        );
      })}
      {inbox.count > waiting.length && (
        <Row title={`See all ${inbox.count} in your inbox`} onClick={() => navigate("inbox")} />
      )}
      {reviewCount > 0 && (
        <Row
          title={`${reviewCount} ${reviewCount === 1 ? "task" : "tasks"} to review`}
          onClick={() => navigate("work", "tasks")}
        />
      )}
    </Section>
  );
}

const activity = (room: RoomSummary) => Date.parse(room.lastActivityAt ?? "") || 0;

function RecentWorkspaces() {
  const { rooms, openRoom, navigate } = useShell();
  if (!rooms.available) return null;
  const recent = rooms.rooms
    .filter((room) => !room.archived)
    .sort((a, b) => activity(b) - activity(a))
    .slice(0, ROWS_SHOWN);
  return (
    <Section title={`Recent ${ROOM_LABEL.plural.toLowerCase()}`} testId="today-workspaces">
      {rooms.isLoading && recent.length === 0 && <Loading label="Reading your workspaces" />}
      {rooms.error && <Unread what="Your workspaces" />}
      {!rooms.isLoading && !rooms.error && recent.length === 0 && (
        <>
          <Note>No {ROOM_LABEL.plural.toLowerCase()} yet.</Note>
          <Row title={`Start a ${ROOM_LABEL.singular}`} onClick={() => navigate("work", "workspaces")} />
        </>
      )}
      {recent.map((room) => (
        <Row
          key={room.id}
          title={room.title}
          detail={room.latestEdition?.title || ROOM_KIND_LABELS[room.kind]}
          aside={room.unread > 0 ? `${room.unread} new` : relativeTime(room.lastActivityAt)}
          onClick={() => openRoom(room.id)}
        />
      ))}
    </Section>
  );
}

const inTrouble = (agent: AgentInfo) => agent.status === "failed" || agent.status === "degraded";

function AgentTrouble() {
  const { agents, role, navContext, navigate } = useShell();
  const { troubled: services } = useServices();
  const troubled = agents.agents
    .filter(inTrouble)
    .sort((a, b) => Number(b.status === "failed") - Number(a.status === "failed"));
  return (
    <Section title="Agents" testId="today-agents">
      {agents.isLoading && agents.agents.length === 0 && !agents.error && <Loading label="Checking on the agents" />}
      {agents.error && <Unread what="The agents" />}
      {!agents.error && agents.agents.length > 0 && troubled.length === 0 && <Note>No agent needs a look.</Note>}
      {!agents.error && !agents.isLoading && agents.agents.length === 0 && (
        <Row title="Set up your first agent" onClick={() => navigate("agents", "team")} />
      )}
      {troubled.slice(0, ROWS_SHOWN).map((agent) => (
        <Row
          key={agent.agentId ?? agent.name}
          title={agent.name}
          detail={agent.statusSummary}
          aside={agent.status === "failed" ? "Failed" : "Needs a look"}
          onClick={() => navigate("agents", "team")}
        />
      ))}
      {troubled.length > ROWS_SHOWN && (
        <Row title={`See all ${troubled.length} that need a look`} onClick={() => navigate("agents", "team")} />
      )}
      {services.length > 0 && (
        <Row
          title={needsALook(services.length, "service")}
          detail={services.map((service) => service.label ?? service.name).join(", ")}
          onClick={offersTab("admin", "health", role, navContext) ? () => navigate("admin", "health") : undefined}
        />
      )}
    </Section>
  );
}

function ShowMe({ onDraw, onViewOpened }: { onDraw: () => void; onViewOpened?: () => void }) {
  const { actions, failure, run } = useQuickActions();
  return (
    <section aria-label="Show me">
      <h3 className="pb-1.5 text-xs font-medium text-muted-foreground">Show me</h3>
      {failure && <SectionError failure={failure} testId="section-error-actions" className="mb-2" />}
      <div className="flex flex-wrap gap-2">
        {actions.map((action) => (
          <Button key={action.label} variant="outline" size="sm" onClick={() => run(action, onViewOpened)} data-testid="quick-action">
            <action.icon aria-hidden className="size-3.5" />
            {action.label}
          </Button>
        ))}
        <Button variant="ghost" size="sm" onClick={onDraw} data-testid="canvas-draw-ai">
          <Sparkles aria-hidden className="size-3.5" />
          Draw a view with AI
        </Button>
      </div>
    </section>
  );
}

function Section({ title, testId, children }: { title: string; testId: string; children: ReactNode }) {
  return (
    <section aria-label={title} data-testid={testId}>
      <h3 className="pb-1.5 text-xs font-medium text-muted-foreground">{title}</h3>
      <div className="divide-y divide-border overflow-hidden rounded-lg border border-border">{children}</div>
    </section>
  );
}

function Row({
  title,
  detail,
  aside,
  onClick,
}: {
  title: string;
  detail?: string;
  aside?: string;
  /** Absent when it leads nowhere this person may go: then it only informs. */
  onClick?: () => void;
}) {
  const layout = "flex min-h-[44px] w-full items-center gap-3 px-3 py-2 text-left";
  const content = (
    <>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm text-foreground">{title}</span>
        {detail && <span className="block truncate text-xs text-muted-foreground">{detail}</span>}
      </span>
      {aside && <span className="shrink-0 text-xs text-muted-foreground">{aside}</span>}
      {onClick && <ChevronRight aria-hidden className="size-3.5 shrink-0 text-muted-foreground/60" />}
    </>
  );
  if (!onClick) return <div className={layout}>{content}</div>;
  return (
    <button
      type="button"
      onClick={onClick}
      className={`${layout} transition-colors hover:bg-muted/60 focus:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring`}
    >
      {content}
    </button>
  );
}

function Note({ children }: { children: ReactNode }) {
  return <p className="px-3 py-2.5 text-sm text-muted-foreground">{children}</p>;
}

/** A listing that failed: said as such, never as an empty one. */
function Unread({ what }: { what: string }) {
  return (
    <p role="alert" className="px-3 py-2.5 text-sm text-destructive">
      {what} could not be read. Reload the page to try again.
    </p>
  );
}

function Loading({ label }: { label: string }) {
  return (
    <div className="flex flex-col gap-2 px-3 py-3" aria-busy="true" aria-label={label}>
      <div className="h-4 w-2/3 animate-pulse rounded bg-muted" />
      <div className="h-4 w-1/2 animate-pulse rounded bg-muted/70" />
    </div>
  );
}
