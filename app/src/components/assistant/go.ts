import type { MouseEvent } from "react";
import { ACCOUNTS_PATH, DEFAULT_SETTINGS_PAGE, formatViewRoute, type ViewRouteApi } from "@/hooks/use-view-route";
import { isPlainClick } from "@/lib/rooms/navigate";

/** What the Assistant has open; nothing is its opening screen. */
export interface Target {
  chat?: string;
  project?: string;
  accounts?: true;
}

export type Go = (target: Target) => void;

export const goWith =
  (navigate: ViewRouteApi["navigate"]): Go =>
  (target) =>
    navigate("assistant", undefined, target);

/** A real link, so it can be opened in a new tab; a plain click stays in the page. */
export function linkTo(target: Target, go: Go) {
  return {
    href: target.accounts ? ACCOUNTS_PATH : `/${formatViewRoute({ place: "assistant", settingsPage: DEFAULT_SETTINGS_PAGE, ...target })}`,
    onClick: (event: MouseEvent) => {
      if (!isPlainClick(event)) return;
      event.preventDefault();
      go(target);
    },
  };
}
