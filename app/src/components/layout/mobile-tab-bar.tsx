"use client";

import { visiblePlaces } from "./nav-config";
import type { PlaceNavProps } from "./sidebar";

/** The phone's navigation: the same places as the sidebar, each one tap away. */
export function MobileTabBar({ activePlace, onNavigate, badges, role, navContext }: PlaceNavProps) {
  return (
    <nav
      aria-label="Primary"
      className="fixed bottom-0 left-0 right-0 z-50 flex items-center justify-around h-14 border-t border-border bg-background/95 backdrop-blur-md safe-area-bottom"
      data-testid="mobile-tab-bar"
    >
      {visiblePlaces(role, navContext).map((place) => {
        const active = place.id === activePlace;
        const badge = badges[place.id] || 0;
        return (
          <button
            key={place.id}
            type="button"
            onClick={() => onNavigate(place.id)}
            aria-current={active ? "page" : undefined}
            className={`relative flex min-h-[44px] min-w-[44px] flex-1 flex-col items-center justify-center gap-0.5 transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring ${
              active ? "font-medium text-primary" : "text-muted-foreground"
            }`}
            data-testid={`mobile-tab-${place.id}`}
          >
            <place.icon aria-hidden className="w-5 h-5" />
            <span className="text-[10px] leading-tight">{place.label}</span>
            {badge > 0 && (
              <span
                data-testid={`badge-${place.id}`}
                className="absolute top-0.5 left-1/2 ml-1 min-w-[16px] h-4 rounded-full bg-destructive text-[10px] font-medium flex items-center justify-center px-1 text-white"
              >
                {badge > 99 ? "99+" : badge}
              </span>
            )}
          </button>
        );
      })}
    </nav>
  );
}
