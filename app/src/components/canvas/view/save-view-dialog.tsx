"use client";

import { useId, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { createView, deleteView, updateView, ViewError } from "@/lib/views/api";
import type { SavedView, ViewSpec } from "@/lib/views/types";
import { VIEW_LIST_KEY } from "./views-menu";

const wordsFor = (err: unknown): string => {
  if (err instanceof ViewError) {
    return err.stale ? "This view changed while you had it open. Close this and look again before you save." : err.message;
  }
  return "Something went wrong. Try again.";
};

/** Keep a view: its name, who sees it, and removing it. */
export function SaveViewDialog({
  view,
  spec,
  onClose,
  onSaved,
  onDeleted,
}: {
  view: SavedView;
  /** What is on screen, with this person's own changes. */
  spec: ViewSpec;
  onClose: () => void;
  onSaved: (view: SavedView) => void;
  onDeleted: () => void;
}) {
  const id = useId();
  const client = useQueryClient();
  const copy = !view.canEdit;
  // The server refuses these too: they were read once, with one person's access.
  const figures = spec.blocks.some((b) => !b.source && b.component !== "render_markdown" && b.component !== "render_form");
  const [title, setTitle] = useState(copy ? `${view.title} (copy)`.slice(0, 200) : view.title);
  const [shared, setShared] = useState(!copy && !figures && view.visibility === "shared");
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const attempt = async (work: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await work();
      await client.invalidateQueries({ queryKey: VIEW_LIST_KEY });
    } catch (err) {
      setError(wordsFor(err));
    } finally {
      setBusy(false);
    }
  };
  const save = (e: React.FormEvent) => {
    e.preventDefault();
    void attempt(async () => {
      const named = { title: title.trim(), visibility: shared ? ("shared" as const) : ("private" as const) };
      const next = { ...spec, title: named.title };
      onSaved(copy ? await createView(next, named) : await updateView(view.id, view.rev, { spec: next, ...named, save: true }));
    });
  };

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{copy ? "Save a copy" : "Save this view"}</DialogTitle>
          <DialogDescription>
            It keeps the filters, sorting and columns you see now. The records in it stay up to date.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={save} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1">
            <label htmlFor={`${id}-title`} className="text-sm text-muted-foreground">Name</label>
            <Input id={`${id}-title`} value={title} required maxLength={200} onChange={(e) => setTitle(e.target.value)} />
          </div>
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" className="mt-0.5 size-4 accent-primary" checked={shared} disabled={figures} onChange={(e) => setShared(e.target.checked)} />
            <span>
              Share with everyone in your company
              <span className="block text-xs text-muted-foreground">
                {figures
                  ? "It holds fixed figures, which would show everyone the same whatever their access, so it stays private."
                  : "Each person sees only the records they already may see. Text shows as written."}
              </span>
            </span>
          </label>
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <div className="flex flex-wrap justify-end gap-2">
            {!copy && view.state === "saved" && (
              <Button
                type="button"
                size="sm"
                variant={asking ? "destructive" : "ghost"}
                className="mr-auto"
                disabled={busy}
                onClick={() =>
                  asking
                    ? void attempt(async () => {
                        await deleteView(view.id, view.rev);
                        onDeleted();
                      })
                    : setAsking(true)
                }
              >
                {asking ? "Delete for good" : "Delete view"}
              </Button>
            )}
            <Button type="button" size="sm" variant="outline" disabled={busy} onClick={onClose}>Cancel</Button>
            <Button type="submit" size="sm" disabled={busy || !title.trim()}>{busy ? "Working…" : "Save"}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
