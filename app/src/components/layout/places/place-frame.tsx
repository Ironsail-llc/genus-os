"use client";

import { useState, type ReactNode } from "react";
import { defaultTab, offersTab, places, visiblePlaces, type PlaceId, type TabId } from "@/components/layout/nav-config";
import { ViewBoundary, ViewLoading } from "./lazy-view";
import { NoAccess } from "./no-access";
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
 * - A link may name a place or a tab this person's role does not have: that is
 *   said here, and the screen is never mounted, so it asks for nothing. The
 *   command centre says it itself: who has it is known only after a request.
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
  const tab = places.find((p) => p.id === place)?.tabs.find((t) => t.id === active);
  const offered = Boolean(tab) && (tab?.requires === "parent" || offersTab(place, tab!.id, role, navContext));
  const refused = !roleLoading && !offered;
  const [visited, setVisited] = useState<ReadonlySet<TabId>>(new Set());
  if (active && offered && !visited.has(active)) setVisited(new Set(visited).add(active));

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
        {!offered && (refused ? <NoAccess /> : <ViewLoading />)}
        {[...visited].map((id) => {
          const showing = visible && offered && id === active;
          return (
            <ViewBoundary key={id} visible={showing}>
              {views[id]?.(showing)}
            </ViewBoundary>
          );
        })}
      </div>
    </div>
  );
}
