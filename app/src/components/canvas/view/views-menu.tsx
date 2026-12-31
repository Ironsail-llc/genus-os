"use client";

import { useState } from "react";
import { LayoutList } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { listViews, ViewError } from "@/lib/views/api";
import type { SavedViewSummary } from "@/lib/views/types";
import { Menu } from "./menu";

export const VIEW_LIST_KEY = ["saved-views"];

/** The views somebody kept and the ones shared with them. */
export function ViewsMenu({ currentId, onOpen }: { currentId?: string; onOpen: (view: SavedViewSummary) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <Menu
      label="Saved views"
      align="end"
      open={open}
      onOpenChange={setOpen}
      trigger={
        <Button variant="ghost" size="sm" data-testid="views-menu">
          <LayoutList aria-hidden /> Views
        </Button>
      }
    >
      <ViewList
        currentId={currentId}
        onPick={(view) => {
          setOpen(false);
          onOpen(view);
        }}
      />
    </Menu>
  );
}

function ViewList({ currentId, onPick }: { currentId?: string; onPick: (view: SavedViewSummary) => void }) {
  const query = useQuery({ queryKey: VIEW_LIST_KEY, queryFn: ({ signal }) => listViews(signal), retry: false });
  if (query.isError) {
    const refused = query.error instanceof ViewError && query.error.noAccess;
    return (
      <div role="alert" className="flex flex-col items-start gap-2">
        <p className="text-muted-foreground">
          {refused ? "Your role cannot use saved views. Ask an owner or admin." : "Saved views could not be loaded."}
        </p>
        {!refused && <Button size="xs" variant="outline" onClick={() => void query.refetch()}>Try again</Button>}
      </div>
    );
  }
  if (!query.data) return <p role="status" className="text-muted-foreground">Loading views…</p>;
  const mine = query.data.filter((v) => v.mine);
  const shared = query.data.filter((v) => !v.mine);
  if (query.data.length === 0) {
    return <p className="text-muted-foreground">No saved views yet. Ask the assistant to show you something, then save it.</p>;
  }
  const group = (label: string, views: SavedViewSummary[]) =>
    views.length > 0 && (
      <section aria-label={label} className="mb-2 last:mb-0">
        <h4 className="mb-1 text-xs font-medium text-muted-foreground">{label}</h4>
        {views.map((view) => (
          <button
            key={view.id}
            type="button"
            aria-current={view.id === currentId || undefined}
            className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring aria-[current]:bg-accent"
            onClick={() => onPick(view)}
          >
            <span className="min-w-0 flex-1 truncate">{view.title}</span>
            {(!view.mine || view.visibility === "shared") && (
              <span className="shrink-0 text-xs text-muted-foreground">{view.mine ? "Shared" : (view.ownerName ?? "Shared")}</span>
            )}
          </button>
        ))}
      </section>
    );
  return (
    <>
      {group("Your views", mine)}
      {group("Shared with you", shared)}
    </>
  );
}
