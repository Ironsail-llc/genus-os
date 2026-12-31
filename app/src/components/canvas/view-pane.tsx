"use client";

import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { getView } from "@/lib/views/api";
import { useViewEdits } from "@/lib/views/edits";
import type { SavedView } from "@/lib/views/types";
import { BlockError } from "./view/block-state";
import { SaveViewDialog } from "./view/save-view-dialog";
import { ViewsMenu } from "./view/views-menu";
import { ViewRenderer } from "./view-renderer";

export interface ShownView {
  viewId: string;
  rev: number;
  title: string;
}

interface ViewPaneProps extends ShownView {
  /** Another view, or this one after it was kept. */
  onShow: (view: ShownView) => void;
  onClose: () => void;
  /** Offer to close it here, where nothing around the view does. */
  closeButton?: boolean;
  /** False while it is kept but another place is on screen. */
  active?: boolean;
}

/**
 * One stored view with its name, its save controls and the menu of others.
 * A new `rev` for the same id is the assistant changing it: the new version
 * takes over in place, without the screen going blank in between.
 */
export function ViewPane({ viewId, rev, onShow, onClose, closeButton, active }: ViewPaneProps) {
  const query = useQuery<SavedView>({
    queryKey: ["saved-view", viewId, rev],
    queryFn: ({ signal }) => getView(viewId, signal),
    placeholderData: (previous) => (previous?.id === viewId ? previous : undefined),
    retry: false,
  });
  if (query.isError) {
    return (
      <div className="flex flex-col items-center">
        <BlockError error={query.error} onRetry={() => void query.refetch()} />
        {closeButton && <Button size="sm" variant="outline" onClick={onClose}>Close view</Button>}
      </div>
    );
  }
  if (!query.data) {
    return (
      <div className="p-4">
        <ListSkeleton testId="view-skeleton" label="Loading the view" rows={5} />
      </div>
    );
  }
  return <Shown key={viewId} view={query.data} onShow={onShow} onClose={onClose} closeButton={closeButton} active={active} />;
}

const shownOf = (view: { id: string; rev: number; title: string }): ShownView => ({
  viewId: view.id,
  rev: view.rev,
  title: view.title,
});

function Shown({ view, onShow, onClose, closeButton, active }: { view: SavedView } & Pick<ViewPaneProps, "onShow" | "onClose" | "closeButton" | "active">) {
  const client = useQueryClient();
  const { spec, change, reset, dirty, toSave } = useViewEdits(view.spec);
  const [saving, setSaving] = useState(false);
  const label = !view.canEdit ? "Save a copy" : view.state === "draft" ? "Save view" : dirty ? "Save changes" : "Edit view";

  return (
    <div className="flex h-full min-h-0 flex-col" data-testid="view-pane">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-border px-4 py-2">
        <h2 className="min-w-0 truncate text-sm font-semibold text-foreground">{view.title}</h2>
        {view.state === "draft" && <Badge variant="outline">Not saved</Badge>}
        {view.state === "saved" && view.visibility === "shared" && <Badge variant="outline">Shared</Badge>}
        <div className="ml-auto flex items-center gap-1">
          {dirty && <Button size="sm" variant="ghost" onClick={reset}>Undo my changes</Button>}
          {view.canSave && <Button size="sm" variant="outline" onClick={() => setSaving(true)}>{label}</Button>}
          <ViewsMenu currentId={view.id} onOpen={(next) => onShow(shownOf(next))} />
          {closeButton && (
            <Button size="icon-sm" variant="ghost" aria-label="Close view" onClick={onClose}>
              <X aria-hidden />
            </Button>
          )}
        </div>
      </div>
      <div className="min-h-0 flex-1">
        <ViewRenderer spec={spec} viewId={view.id} onChange={change} active={active} />
      </div>
      {saving && (
        <SaveViewDialog
          view={view}
          spec={toSave}
          onClose={() => setSaving(false)}
          onSaved={(saved) => {
            setSaving(false);
            client.setQueryData(["saved-view", saved.id, saved.rev], saved);
            reset();
            onShow(shownOf(saved));
          }}
          onDeleted={() => {
            setSaving(false);
            onClose();
          }}
        />
      )}
    </div>
  );
}
