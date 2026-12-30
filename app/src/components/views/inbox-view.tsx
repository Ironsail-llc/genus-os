"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { CheckCheck, FilterX, RefreshCw } from "lucide-react";

import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { PageHeader } from "@/components/business/page-header";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import {
  DecisionRefused,
  itemOf,
  refLink,
  type Decision,
  type DecisionFilters,
  type OwnerFilter,
} from "@/lib/inbox/decisions";
import { navigateTo } from "@/lib/rooms/navigate";
import { cn } from "@/lib/utils";

import { DecisionDetail } from "./inbox/decision-detail";
import { DecisionList } from "./inbox/decision-list";
import { GroupReview } from "./inbox/group-review";
import { InboxNotifications } from "./inbox/inbox-notifications";
import { decisionKey, useDecision, useDecisions } from "./inbox/use-decisions";
import { PANEL_WIDTH, useDetailBeside } from "./inbox/use-detail-placement";

/** The most items one group review takes; the bridge refuses more. */
const MAX_GROUP = 100;
const ALL: DecisionFilters = { state: "open", owner: "all", group: "", q: "" };
const OWNERS: Array<{ value: OwnerFilter; label: string; count: "open" | "mine" | "unassigned" }> = [
  { value: "all", label: "All", count: "open" },
  { value: "mine", label: "Mine", count: "mine" },
  { value: "unassigned", label: "Unassigned", count: "unassigned" },
];
const NONE: { group: string; ids: string[] } = { group: "", ids: [] };

/** What the shell handed the old, presentational Inbox. Accepted and not read. */
type FormerProps = Partial<
  Record<
    | "items"
    | "isLoading"
    | "error"
    | "unrenderable"
    | "refusedAsNonOperator"
    | "onRefresh"
    | "onAnswer"
    | "role"
    | "roleLoading",
    unknown
  >
>;

export interface InboxViewProps extends FormerProps {
  visible: boolean;
  /** Opens the runs page. Without it the run's own link is followed. */
  onOpenRuns?: () => void;
}

/**
 * The Inbox: everything waiting on a person, in one list, decided in place.
 *
 * It reads and settles for itself (`/api/decisions`), so it needs nothing from
 * the shell but whether it is on screen. The list, its filters and the panel
 * all come from one paged read whose totals count every match. An operator
 * sees the tenant's; a member sees their own, and the bridge decides which.
 *
 * The list stays mounted under the panel, so closing the panel finds the same
 * scroll, filters and selection.
 */
export function InboxView({ visible, onOpenRuns }: InboxViewProps) {
  const [filters, setFilters] = useState(ALL);
  const [typed, setTyped] = useState("");
  const [open, setOpen] = useState<{ kind: string; id: string } | null>(null);
  const [selected, setSelected] = useState(NONE);
  const [reviewing, setReviewing] = useState(false);
  const view = useRef<HTMLDivElement>(null);
  const beside = useDetailBeside(view);

  const list = useDecisions(filters, visible);
  const { decisions, latest, changed } = list;
  const openKey = open ? decisionKey(open) : null;
  const listed = decisions.find((d) => decisionKey(d) === openKey);
  const item = useDecision(visible ? open : null, listed);
  const refused = list.error instanceof DecisionRefused ? list.error : null;
  const operator = latest?.scope === "tenant";

  // Typing settles before it is searched for.
  useEffect(() => {
    const timer = setTimeout(() => setFilters((f) => (f.q === typed.trim() ? f : { ...f, q: typed.trim() })), 250);
    return () => clearTimeout(timer);
  }, [typed]);

  // `?item=<kind>:<id>` opens an item, on arrival and when a link is followed here.
  useEffect(() => {
    const follow = () => {
      const named = itemOf(window.location.search);
      if (named) setOpen(named);
    };
    follow();
    window.addEventListener("popstate", follow);
    return () => window.removeEventListener("popstate", follow);
  }, []);

  /** Keep the address on what is open, so it can be copied and reloaded. */
  const address = useCallback((d: { kind: string; id: string } | null) => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("v") !== "inbox") return;
    if (d) params.set("item", decisionKey(d));
    else params.delete("item");
    window.history.replaceState(window.history.state, "", `/?${params}`);
  }, []);

  const show = useCallback(
    (d: Decision) => {
      if (d.actions.includes("open")) return navigateTo(d.link);
      setOpen({ kind: d.kind, id: d.id });
      address(d);
    },
    [address],
  );

  const returnTo = useRef<string | null>(null);
  const close = () => {
    returnTo.current = open?.id ?? null;
    setOpen(null);
    address(null);
  };
  // Once the panel is gone and the list is no longer inert, back to its row.
  useLayoutEffect(() => {
    if (open || !returnTo.current) return;
    view.current
      ?.querySelector<HTMLElement>(`[data-testid="decision-row-${returnTo.current}"]`)
      ?.focus({ preventScroll: true });
    returnTo.current = null;
  }, [open]);

  // `item` means something else on other pages, so it does not leave with the reader.
  useEffect(() => {
    if (visible || !openKey) return;
    const params = new URLSearchParams(window.location.search);
    if (params.get("v") === "inbox" || params.get("item") !== openKey) return;
    params.delete("item");
    window.history.replaceState(window.history.state, "", `/?${params}`);
  }, [visible, openKey]);

  const filter = (change: Partial<DecisionFilters>) => {
    setFilters((f) => ({ ...f, ...change }));
    setSelected(NONE);
  };
  const clear = () => {
    setTyped("");
    filter({ ...ALL, state: filters.state });
  };
  const filtered = filters.owner !== "all" || filters.group !== "" || filters.q !== "";

  // An item that left the list is no longer selected.
  const chosen = selected.ids.filter((id) => decisions.some((d) => d.id === id && d.groupable));
  const choosable = decisions.filter((d) => d.groupKey === selected.group && d.groupable).slice(0, MAX_GROUP);
  const groupName = decisions.find((d) => d.groupKey === selected.group)?.groupLabel ?? "these items";

  // What to offer after a verdict: the row that followed it, else the first one left.
  const at = decisions.findIndex((d) => decisionKey(d) === openKey);
  const answerable = (d: Decision) => decisionKey(d) !== openKey && !d.actions.includes("open");
  const next = decisions.slice(at + 1).find(answerable) ?? decisions.find(answerable);

  const covering = open !== null && !beside;
  const total = latest?.total ?? 0;
  const counts = latest?.counts;

  return (
    <div
      ref={view}
      className="relative h-full w-full"
      style={{ display: visible ? "flex" : "none" }}
      data-testid="inbox-view"
      data-detail={open ? (beside ? "beside" : "covering") : undefined}
    >
      <div
        data-testid="inbox-list"
        inert={covering}
        className="flex min-w-0 flex-1 flex-col gap-3 overflow-y-auto p-4"
      >
        <PageHeader title="Inbox">
          <Button variant="outline" size="sm" data-testid="inbox-refresh" onClick={() => void changed()}>
            <RefreshCw aria-hidden className={list.isFetching ? "animate-spin" : undefined} />
            Refresh
          </Button>
        </PageHeader>

        {refused?.status === 403 ? (
          <p className="text-sm text-muted-foreground" data-testid="inbox-restricted">
            Your account cannot see what is waiting here. Ask an owner or administrator for access.
          </p>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2" role="search">
              <Input
                type="search"
                aria-label="Search the Inbox"
                placeholder="Search"
                data-testid="inbox-search"
                className="h-8 w-full sm:w-52"
                value={typed}
                onChange={(event) => {
                  setTyped(event.target.value);
                  setSelected(NONE);
                }}
              />
              {operator && filters.state !== "practice" && (
                <div className="flex gap-1" role="group" aria-label="Whose">
                  {OWNERS.map(({ value, label, count }) => (
                    <Button
                      key={value}
                      size="sm"
                      variant={filters.owner === value ? "secondary" : "ghost"}
                      aria-pressed={filters.owner === value}
                      data-testid={`inbox-owner-${value}`}
                      onClick={() => filter({ owner: value })}
                    >
                      {label}
                      {filters.state === "open" && counts ? ` ${counts[count]}` : ""}
                    </Button>
                  ))}
                </div>
              )}
              <NativeSelect
                aria-label="Group"
                value={filters.group}
                className="max-w-48"
                onChange={(event) => filter({ group: event.target.value })}
              >
                <option value="">All groups</option>
                {(latest?.groups ?? []).map((g) => (
                  <option key={g.key} value={g.key}>
                    {g.label} ({g.count})
                  </option>
                ))}
                {filters.group && !latest?.groups.some((g) => g.key === filters.group) && (
                  <option value={filters.group}>Chosen group (0)</option>
                )}
              </NativeSelect>
              <NativeSelect
                aria-label="Show"
                value={filters.state}
                onChange={(event) =>
                  filter({ state: event.target.value as DecisionFilters["state"], group: "", owner: "all" })
                }
              >
                <option value="open">Waiting</option>
                <option value="expired">Expired{counts ? ` (${counts.expired})` : ""}</option>
                {operator && <option value="practice">Practice{counts ? ` (${counts.practice})` : ""}</option>}
              </NativeSelect>
            </div>

            {list.error && (
              <div
                className="flex flex-wrap items-center gap-3 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm"
                data-testid="inbox-error"
                role="alert"
              >
                <span className="min-w-0 flex-1">{list.error.message}</span>
                <Button size="sm" variant="outline" data-testid="inbox-retry" onClick={() => void list.refetch()}>
                  Try again
                </Button>
              </div>
            )}

            {list.isPending && !list.error ? (
              <ListSkeleton testId="inbox-loading" label="Loading your Inbox" />
            ) : latest && decisions.length === 0 ? (
              <Empty state={filters.state} filtered={filtered} onClear={clear} />
            ) : latest ? (
              <>
                <p className="text-xs text-muted-foreground" data-testid="inbox-total" role="status">
                  {decisions.length < total ? `Showing ${decisions.length} of ${total}` : `${total}`}
                  {{ open: " waiting", expired: " expired", practice: " practice items" }[filters.state]}
                </p>
                {chosen.length > 0 && (
                  <div className="sticky top-0 z-10 flex flex-wrap items-center gap-2 rounded-lg border border-border bg-card p-2 text-sm">
                    <span className="mr-auto">{chosen.length} selected</span>
                    {chosen.length < choosable.length && (
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setSelected({ ...selected, ids: choosable.map((d) => d.id) })}
                      >
                        Select {choosable.length} shown
                      </Button>
                    )}
                    <Button size="sm" variant="ghost" onClick={() => setSelected(NONE)}>
                      Clear
                    </Button>
                    <Button
                      size="sm"
                      data-testid="group-review"
                      disabled={chosen.length > MAX_GROUP}
                      onClick={() => setReviewing(true)}
                    >
                      Review together
                    </Button>
                  </div>
                )}
                <DecisionList
                  decisions={decisions}
                  groups={latest.groups}
                  openKey={openKey}
                  selected={{ ...selected, ids: chosen }}
                  onOpen={show}
                  onSelect={(group, ids) => setSelected({ group, ids })}
                />
                {list.hasNextPage && (
                  <Button
                    variant="outline"
                    className="self-center"
                    data-testid="inbox-more"
                    disabled={list.isFetchingNextPage}
                    onClick={() => void list.fetchNextPage()}
                  >
                    Show more
                  </Button>
                )}
              </>
            ) : null}
          </>
        )}

        <InboxNotifications visible={visible} />
      </div>

      {open && (
        <div
          className={cn(
            "bg-background",
            beside ? "h-full shrink-0 border-l border-border" : "absolute inset-0 z-20",
          )}
          style={beside ? { width: PANEL_WIDTH } : undefined}
        >
          <DecisionDetail
            key={openKey}
            decision={item.data}
            loading={item.isFetching}
            problem={item.error?.message ?? null}
            covering={!beside}
            canManage={operator}
            next={next}
            onOpen={show}
            onClose={close}
            onChanged={() => void changed()}
            onSaved={(d) => {
              item.put(d);
              void changed();
            }}
            onReload={() => void item.refetch()}
            onOpenRuns={(run) =>
              onOpenRuns ? onOpenRuns() : navigateTo(refLink({ type: "run", id: run })!.href)
            }
          />
        </div>
      )}

      {reviewing && (
        <GroupReview
          group={selected.group}
          label={groupName}
          ids={chosen}
          onDecided={() => void changed()}
          onClose={() => {
            setReviewing(false);
            setSelected(NONE);
          }}
        />
      )}
    </div>
  );
}

function Empty({
  state,
  filtered,
  onClear,
}: {
  state: DecisionFilters["state"];
  filtered: boolean;
  onClear: () => void;
}) {
  if (filtered)
    return (
      <EmptyState
        testId="inbox-empty"
        icon={FilterX}
        title="Nothing matches"
        description="Nothing here fits your search and filters."
        action={{ label: "Clear filters", onClick: onClear }}
      />
    );
  const text = {
    open: [
      "Nothing is waiting on you",
      "Approvals, questions from agents, proposals and tasks that need a person appear here.",
    ],
    expired: ["Nothing has expired", "An item nobody decided in time is kept here with the reason."],
    practice: [
      "No practice activity",
      "When a plugin runs in practice mode, what it would have proposed is listed here to read.",
    ],
  }[state];
  return <EmptyState testId="inbox-empty" icon={CheckCheck} title={text[0]} description={text[1]} />;
}
