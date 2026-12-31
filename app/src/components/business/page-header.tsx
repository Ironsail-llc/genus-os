"use client";

import { createContext, useContext } from "react";
import { cn } from "@/lib/utils";

/**
 * Whether the title is already on screen: a place's tab names it, and the
 * shell's header names the place. The header then keeps its description and
 * actions, and its title stays for a screen reader's heading list only.
 */
const TitleShown = createContext(false);
export const PageTitleShown = TitleShown.Provider;

export function PageHeader({
  title,
  description,
  children,
  className,
}: {
  title: string;
  description?: string;
  children?: React.ReactNode;
  className?: string;
}) {
  const titleShown = useContext(TitleShown);
  return (
    <div data-testid="page-header" className={cn("flex items-baseline gap-3", className)}>
      <h2 className={titleShown ? "sr-only" : "text-base font-semibold tracking-tight text-foreground"}>{title}</h2>
      {description && <span className="text-xs text-muted-foreground/80">{description}</span>}
      {children && <div className="ml-auto flex items-center gap-2">{children}</div>}
    </div>
  );
}
