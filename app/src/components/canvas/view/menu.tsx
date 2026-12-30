"use client";

import { Popover } from "radix-ui";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/** A small panel under a button. Escape and a click outside close it. */
export function Menu({
  trigger,
  label,
  open,
  onOpenChange,
  align = "start",
  className,
  children,
}: {
  trigger: ReactNode;
  label: string;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  align?: "start" | "end";
  className?: string;
  children: ReactNode;
}) {
  return (
    <Popover.Root open={open} onOpenChange={onOpenChange}>
      <Popover.Trigger asChild>{trigger}</Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          aria-label={label}
          align={align}
          sideOffset={4}
          collisionPadding={12}
          className={cn(
            "z-50 max-h-[min(24rem,var(--radix-popover-content-available-height))] w-72 max-w-[calc(100vw-1.5rem)]",
            "overflow-y-auto rounded-md border border-border bg-popover p-3 text-sm text-popover-foreground shadow-md",
            className,
          )}
        >
          {children}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
