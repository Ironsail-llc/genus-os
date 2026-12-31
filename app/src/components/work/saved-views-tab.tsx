"use client";

import { useState } from "react";
import { LayoutList, Lock } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { VIEW_LIST_KEY } from "@/components/canvas/view/views-menu";
import { ViewPane, type ShownView } from "@/components/canvas/view-pane";
import { WorkError, WorkToolbar } from "@/components/work/work-toolbar";
import { relativeTime } from "@/lib/inbox/pending";
import { listViews, ViewError } from "@/lib/views/api";
import type { SavedViewSummary } from "@/lib/views/types";

/** The views this person kept, and the ones their company shares with them. */
export function SavedViewsTab({ active, onOpen }: { active: boolean; onOpen: (viewId: string) => void }) {
  const [search, setSearch] = useState("");
  const query = useQuery({
    queryKey: VIEW_LIST_KEY,
    queryFn: ({ signal }) => listViews(signal),
    enabled: active,
    // The assistant saves views too, so coming back reads the list again.
    staleTime: 0,
    retry: false,
  });
  const words = search.trim().toLowerCase();
  const views = (query.data ?? []).filter((view) => view.title.toLowerCase().includes(words));
  const refused = query.error instanceof ViewError && query.error.noAccess;
  const groups = [
    { label: "Your views", views: views.filter((view) => view.mine) },
    { label: "Shared with you", views: views.filter((view) => !view.mine) },
  ].filter((group) => group.views.length > 0);

  return (
    <>
      <WorkToolbar search={search} onSearch={setSearch} searchLabel="Search saved views" />
      <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto pb-6">
        {refused ? (
          <EmptyState icon={Lock} title="Your role cannot use saved views" description="Ask an owner or admin if you need them." />
        ) : query.isError ? (
          <WorkError what="Saved views" onRetry={() => void query.refetch()} />
        ) : !query.data ? (
          <ListSkeleton testId="saved-views-loading" label="Loading saved views" className="px-4" />
        ) : query.data.length === 0 ? (
          <EmptyState
            icon={LayoutList}
            title="No saved views yet"
            description="Ask the assistant to show you something, then press Save view. Views your colleagues share appear here too."
          />
        ) : groups.length === 0 ? (
          <EmptyState title="Nothing matches this search" action={{ label: "Clear search", onClick: () => setSearch("") }} />
        ) : (
          groups.map((group) => (
            <section key={group.label} className="px-4" aria-label={group.label}>
              <h3 className="pb-1.5 text-xs font-medium text-muted-foreground">{group.label}</h3>
              <ul className="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
                {group.views.map((view) => (
                  <li key={view.id}>
                    <ViewRow view={view} onOpen={onOpen} />
                  </li>
                ))}
              </ul>
            </section>
          ))
        )}
      </div>
    </>
  );
}

function ViewRow({ view, onOpen }: { view: SavedViewSummary; onOpen: (viewId: string) => void }) {
  const whose = view.mine
    ? view.visibility === "shared"
      ? "Shared with your company"
      : "Only you"
    : `From ${view.ownerName ?? "a colleague"}`;
  return (
    <button
      type="button"
      onClick={() => onOpen(view.id)}
      data-testid={`saved-view-${view.id}`}
      className="flex min-h-11 w-full items-center gap-3 px-3 py-2 text-left transition-colors hover:bg-muted/60 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
    >
      <LayoutList aria-hidden className="size-4 shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium text-foreground">{view.title}</span>
        <span className="block truncate text-xs text-muted-foreground">{whose}</span>
      </span>
      <span className="shrink-0 text-xs text-muted-foreground">{relativeTime(view.updatedAt)}</span>
    </button>
  );
}

/** The saved view the address names. */
export function SavedViewPane({
  viewId,
  active,
  onView,
  onClose,
}: {
  viewId: string;
  active: boolean;
  /** Another view was picked, or a copy of this one was saved. */
  onView: (viewId: string) => void;
  onClose: () => void;
}) {
  // The address holds the id only; saving moves the same view on to a new version.
  const [saved, setSaved] = useState<ShownView | null>(null);
  const shown = saved?.viewId === viewId ? saved : { viewId, rev: 0, title: "Saved view" };
  return (
    <ViewPane
      {...shown}
      active={active}
      onShow={(next) => {
        setSaved(next);
        if (next.viewId !== viewId) onView(next.viewId);
      }}
      onClose={onClose}
    />
  );
}
