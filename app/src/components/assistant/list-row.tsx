"use client";

import { useRef, useState, type ReactNode } from "react";
import { cn } from "@/lib/utils";
import { linkTo, type Go, type Target } from "./go";
import { RowMenu, type RowMenuProps } from "./row-menu";

export const ROW =
  "flex min-h-9 w-full min-w-0 items-center gap-2 rounded-lg px-2.5 text-left text-[13px] leading-[18px] transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-ring [@media(pointer:coarse)]:min-h-11 [&>svg]:size-[15px] [&>svg]:shrink-0 [&>svg]:text-muted-foreground";

/** A name typed in place: Enter or leaving keeps it, Escape does not. */
export function NameBox({ label, initial = "", onDone }: {
  label: string;
  initial?: string;
  /** The new name, or null when there is nothing to change. `byKey`: the focus is still here, and needs a place to go. */
  onDone: (name: string | null, byKey: boolean) => void;
}) {
  const [name, setName] = useState(initial);
  const done = useRef(false);
  const finish = (keep: boolean, byKey = false) => {
    if (done.current) return;
    done.current = true;
    const next = name.trim();
    onDone(keep && next && next !== initial ? next : null, byKey);
  };
  return (
    <input
      autoFocus
      aria-label={label}
      value={name}
      maxLength={200}
      onFocus={(e) => e.target.select()}
      onChange={(e) => setName(e.target.value)}
      onBlur={() => finish(true)}
      onKeyDown={(e) => {
        if (e.nativeEvent.isComposing) return;
        if (e.key !== "Enter" && e.key !== "Escape") return;
        // Else the browser gives the same key to whatever has the focus next, and presses it.
        e.preventDefault();
        finish(e.key === "Enter", true);
      }}
      className="min-h-9 w-full rounded-lg border border-ring bg-card px-2.5 text-[13px] focus:outline-none focus-visible:ring-1 focus-visible:ring-ring"
    />
  );
}

interface ListRowProps extends Pick<RowMenuProps, "name" | "move" | "onArchive" | "onDelete"> {
  target: Target;
  go: Go;
  current: boolean;
  /** The open chat is in this project. */
  around?: boolean;
  icon?: ReactNode;
  onRename: (name: string) => void;
}

/** One chat or project in the list, with its menu. */
export function ListRow({ name, target, go, current, around = false, icon, onRename, ...menu }: ListRowProps) {
  const [editing, setEditing] = useState(false);
  // After an edit the focus returns to the row it was made on.
  const takeFocus = useRef(false);

  if (editing) {
    return (
      <NameBox
        label="New name"
        initial={name}
        onDone={(next, byKey) => {
          takeFocus.current = byKey;
          setEditing(false);
          if (next) onRename(next);
        }}
      />
    );
  }
  return (
    <div className={cn("group relative flex items-center rounded-lg", current || around ? "bg-sidebar-accent" : "hover:bg-sidebar-accent/60")}>
      <a
        {...linkTo(target, go)}
        ref={(el) => {
          if (el && takeFocus.current) el.focus();
          takeFocus.current = false;
        }}
        aria-current={current ? "page" : around ? "true" : undefined}
        className={cn(ROW, "group-focus-within:pr-9 group-hover:pr-9 [@media(hover:none)]:pr-11", current && "font-semibold")}
      >
        {icon}
        <span className="truncate">{name}</span>
      </a>
      <RowMenu
        {...menu}
        name={name}
        onRename={() => setEditing(true)}
        className="absolute right-1 opacity-0 focus-visible:opacity-100 group-hover:opacity-100 data-[state=open]:opacity-100 [@media(hover:none)]:opacity-100"
      />
    </div>
  );
}
