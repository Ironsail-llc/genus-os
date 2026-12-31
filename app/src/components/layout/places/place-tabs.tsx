"use client";

import type { ReactNode } from "react";
import type { PlaceTab, TabId } from "@/components/layout/nav-config";

/**
 * The one tab bar, drawn the same in every place.
 *
 * Tabs are links in a labelled `nav`: the address bar says which is open. A
 * place with a single tab for this person has nothing to choose, so no bar.
 */
export function PlaceTabs<T extends TabId>({
  label,
  tabs,
  active,
  onSelect,
  badges = {},
  children,
}: {
  /** The place's name, for the landmark. */
  label: string;
  tabs: Array<PlaceTab & { id: T }>;
  active?: TabId;
  onSelect: (tab: T) => void;
  badges?: Partial<Record<TabId, number>>;
  /** The open tab's main action, at the far end. */
  children?: ReactNode;
}) {
  if (tabs.length < 2 && !children) return null;
  return (
    <div className="flex shrink-0 items-center gap-2 border-b border-border px-3">
      {tabs.length > 1 && (
        <nav aria-label={label} className="-mb-px flex min-w-0 flex-1 gap-1 overflow-x-auto">
          {tabs.map((tab) => {
            const current = tab.id === active;
            const badge = badges[tab.id] || 0;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => onSelect(tab.id)}
                aria-current={current ? "page" : undefined}
                data-testid={`tab-${tab.id}`}
                className={`inline-flex min-h-[40px] shrink-0 items-center gap-1.5 border-b-2 px-2.5 text-[13px] transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring ${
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
      {children && <div className="ml-auto flex shrink-0 items-center gap-2 py-1">{children}</div>}
    </div>
  );
}
