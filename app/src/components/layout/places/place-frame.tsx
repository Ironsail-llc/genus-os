"use client";

import { useState, type ReactNode } from "react";
import { Lock } from "lucide-react";
import { PageTitleShown } from "@/components/business/page-header";
import { defaultTab, visiblePlaces, type PlaceId, type TabId } from "@/components/layout/nav-config";
import { ViewBoundary, ViewLoading } from "./lazy-view";
import { useShell } from "./shell-context";

/** A place with tabs: each entry draws one tab's screen, given whether it shows. */
export type PlaceViews = Partial<Record<TabId, (visible: boolean) => ReactNode>>;

/**
 * The one frame every place with tabs uses.
 *
 * - The page header is the shell's: it names the place, once. A tab's own
 *   `PageHeader` keeps its description and actions, and its title is read out
 *   but not drawn a second time.
 * - Tabs are links in a labelled `nav`: the address bar says which is open.
 * - A tab mounts the first time it is shown and then stays mounted, hidden by
 *   its own `visible` prop, so its state survives switching away. One never
 *   opened is neither downloaded nor mounted.
 */
export function PlaceFrame({
  place,
  visible,
  views,
}: {
  place: PlaceId;
  visible: boolean;
  views: PlaceViews;
}) {
  const { route, navigate, role, roleLoading, navContext, tabBadges } = useShell();
  const shown = visiblePlaces(role, navContext).find((p) => p.id === place);
  const wanted = route.tab ?? defaultTab(place, role, navContext);

  // While another place is open the route's tab is that place's, so the last
  // one shown here is kept. Adjusted during render, not in an effect, so the
  // first frame of a newly opened tab is already its skeleton.
  const [last, setLast] = useState<TabId | undefined>(undefined);
  const active = visible ? wanted : last;
  if (active !== last) setLast(active);
  const [visited, setVisited] = useState<ReadonlySet<TabId>>(new Set());
  if (active && !visited.has(active)) setVisited(new Set(visited).add(active));

  return (
    <div
      className="h-full w-full min-w-0 flex-col"
      style={{ display: visible ? "flex" : "none" }}
      data-testid={`place-${place}`}
    >
      {shown && shown.tabs.length > 1 && (
        <nav
          aria-label={shown.label}
          className="flex shrink-0 gap-1 overflow-x-auto border-b border-border px-3"
        >
          {shown.tabs.map((tab) => {
            const current = tab.id === active;
            const badge = tabBadges[tab.id] || 0;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => navigate(place, tab.id)}
                aria-current={current ? "page" : undefined}
                data-testid={`tab-${tab.id}`}
                className={`-mb-px inline-flex min-h-[40px] shrink-0 items-center gap-1.5 border-b-2 px-2.5 text-[13px] transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring ${
                  current
                    ? "border-primary font-medium text-foreground"
                    : "border-transparent text-muted-foreground hover:text-foreground"
                }`}
              >
                {tab.label}
                {badge > 0 && (
                  <span
                    data-testid={`badge-tab-${tab.id}`}
                    className="flex h-4 min-w-[16px] items-center justify-center rounded-full bg-destructive px-1 font-mono text-[10px] font-medium text-white"
                  >
                    {badge > 99 ? "99+" : badge}
                  </span>
                )}
              </button>
            );
          })}
        </nav>
      )}
      <PageTitleShown value={(shown?.tabs.length ?? 0) > 1}>
        <div className="relative min-h-0 min-w-0 flex-1">
          {!active && (roleLoading ? <ViewLoading /> : <NoAccess />)}
          {[...visited].map((tab) => {
            const showing = visible && tab === active;
            return (
              <ViewBoundary key={tab} visible={showing}>
                {views[tab]?.(showing)}
              </ViewBoundary>
            );
          })}
        </div>
      </PageTitleShown>
    </div>
  );
}

/** A link opened a place that holds nothing for this person. */
function NoAccess() {
  return (
    <div
      className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center"
      data-testid="place-no-access"
    >
      <Lock aria-hidden className="size-6 text-muted-foreground/60" strokeWidth={1.5} />
      <p className="text-sm font-medium text-foreground">You don&apos;t have access to this page</p>
      <p className="max-w-sm text-xs text-muted-foreground">
        Ask an owner or admin here if you need something from it.
      </p>
    </div>
  );
}
