"use client";

import { Fragment } from "react";
import { MessageSquare, Zap } from "lucide-react";
import { visiblePlaces, type NavContext, type PlaceId } from "./nav-config";

export interface PlaceNavProps {
  activePlace: PlaceId;
  onNavigate: (place: PlaceId) => void;
  /** What waits in each place; nothing is drawn for zero. */
  badges: Partial<Record<PlaceId, number>>;
  /**
   * The signed-in role, straight from the session the auth layer already
   * exposes. This hides places from people they hold nothing for — a UX gate
   * only. The bridge checks the caller's role on every route.
   */
  role?: string | null;
  navContext: NavContext;
}

interface SidebarProps extends PlaceNavProps {
  /** An icon strip with the names beneath, for a place that brings a list of its own. */
  slim?: boolean;
  chatOpen?: boolean;
  /** Absent where no chat panel is docked (Chat itself, an open workspace): no toggle is shown. */
  onChatToggle?: () => void;
}

const ITEM =
  "relative flex items-center gap-2.5 rounded-md border px-2 py-1.5 text-[13px] transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-ring";
const ITEM_ON = "border-primary/25 bg-primary/10 text-sidebar-foreground";
const ITEM_OFF =
  "border-transparent text-sidebar-foreground/65 hover:bg-sidebar-accent/60 hover:text-sidebar-foreground";

const SLIM_ITEM =
  "relative flex min-h-[52px] w-16 shrink-0 flex-col items-center justify-center gap-1 rounded-[10px] text-[11px] leading-[14px] transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-ring";
const SLIM_ON = "bg-primary/10 font-semibold text-primary";
const SLIM_OFF = "text-sidebar-foreground hover:bg-sidebar-accent/60";

export function Sidebar({
  slim = false,
  activePlace,
  onNavigate,
  badges,
  role,
  navContext,
  chatOpen,
  onChatToggle,
}: SidebarProps) {
  return (
    <nav
      aria-label="Primary"
      className={`hidden md:flex flex-col shrink-0 bg-sidebar border-r border-sidebar-border py-3 overflow-y-auto ${
        slim ? "w-20 items-center gap-1 px-2" : "w-[196px] gap-0.5 px-2.5"
      }`}
      data-testid="sidebar"
    >
      {/* Brand lockup — bolt on a gradient tile */}
      <div className={`flex items-center gap-2.5 ${slim ? "pb-2.5" : "px-1.5 pb-3"}`} data-testid="sidebar-bolt">
        <span
          {...(slim ? { role: "img", "aria-label": "Genus OS" } : { "aria-hidden": true })}
          className={`flex shrink-0 items-center justify-center bg-gradient-to-br from-primary to-brand-2 text-white shadow-sm ${
            slim ? "size-[30px] rounded-[9px]" : "size-6 rounded-[7px]"
          }`}
        >
          <Zap className={slim ? "size-4" : "size-3.5"} fill="currentColor" strokeWidth={0} />
        </span>
        {!slim && (
          <span className="text-sm font-semibold tracking-tight text-sidebar-foreground">
            Genus&thinsp;
            <span className="font-medium text-muted-foreground">OS</span>
          </span>
        )}
      </div>

      {visiblePlaces(role, navContext).map((place) => {
        const active = place.id === activePlace;
        const badge = badges[place.id] || 0;
        const look = slim
          ? `${SLIM_ITEM} ${active ? SLIM_ON : SLIM_OFF}`
          : `${ITEM} ${active ? ITEM_ON : ITEM_OFF}`;
        return (
          <Fragment key={place.id}>
          <button
            type="button"
            onClick={() => onNavigate(place.id)}
            aria-current={active ? "page" : undefined}
            // Admin sits apart from the five places people work in.
            className={`${look} ${place.id === "admin" ? "mt-auto" : ""}`}
            data-testid={`nav-${place.id}`}
          >
            <place.icon aria-hidden className={`${slim ? "size-[19px]" : "w-4 h-4"} ${active ? "text-primary" : ""}`} />
            <span className={slim ? undefined : "truncate"}>{place.label}</span>
            {badge > 0 && (
              <span
                className={`${slim ? "absolute right-2 top-1" : "ml-auto"} flex h-4 min-w-[16px] items-center justify-center rounded-full bg-destructive px-1 font-mono text-[10px] font-medium text-white`}
                data-testid={`badge-${place.id}`}
              >
                {badge > 99 ? "99+" : badge}
              </span>
            )}
          </button>
          {/* Above it is the person's own; below it, the agents' side. */}
          {place.id === "assistant" && (
            <div
              role="separator"
              data-testid="sidebar-divider"
              className={`my-1.5 h-px shrink-0 bg-sidebar-border ${slim ? "w-10" : "mx-2"}`}
            />
          )}
          </Fragment>
        );
      })}

      {onChatToggle && (
        <button
          type="button"
          onClick={onChatToggle}
          aria-pressed={chatOpen}
          className={`${ITEM} ${chatOpen ? ITEM_ON : ITEM_OFF}`}
          data-testid="chat-panel-toggle"
        >
          <MessageSquare className={`w-4 h-4 ${chatOpen ? "text-primary" : ""}`} />
          Chat panel
        </button>
      )}
    </nav>
  );
}
