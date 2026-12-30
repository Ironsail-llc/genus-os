"use client";

import { useState, type ReactNode } from "react";
import { defaultTab, visiblePlaces, type PlaceId, type TabId } from "@/components/layout/nav-config";
import { ViewBoundary, ViewLoading } from "./lazy-view";
import { PlaceTabs } from "./place-tabs";
import { useShell } from "./shell-context";

/** A place with tabs: each entry draws one tab's screen, given whether it shows. */
export type PlaceViews = Partial<Record<TabId, (visible: boolean) => ReactNode>>;

/**
 * The frame of a place that is nothing but its tabs (Agents and Admin; Work
 * and Records draw the same `PlaceTabs` around their own list and detail).
 *
 * - A tab mounts the first time it is shown and then stays mounted, hidden by
 *   its own `visible` prop, so its state survives switching away. One never
 *   opened is neither downloaded nor mounted.
 * - A link may name a tab this person's role does not have: the screen itself
 *   says so, since only it knows what it needed.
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
  const { route, navigate, role, navContext, tabBadges } = useShell();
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
      {shown && (
        <PlaceTabs
          label={shown.label}
          tabs={shown.tabs}
          active={active}
          onSelect={(tab) => navigate(place, tab)}
          badges={tabBadges}
        />
      )}
      <div className="relative min-h-0 min-w-0 flex-1">
        {!active && <ViewLoading />}
        {[...visited].map((tab) => {
          const showing = visible && tab === active;
          return (
            <ViewBoundary key={tab} visible={showing}>
              {views[tab]?.(showing)}
            </ViewBoundary>
          );
        })}
      </div>
    </div>
  );
}
