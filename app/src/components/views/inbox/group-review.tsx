"use client";

import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { decideGroup, previewGroup, type GroupOutcome, type GroupPreviewItem } from "@/lib/inbox/decisions";

const words = (err: unknown) => (err instanceof Error ? err.message : "That did not work. Try again.");

/**
 * Several items of one group, decided together, in two steps that cannot be
 * skipped: read exactly what each one is, then decide. The server checks every
 * item again, and each gets its own result.
 */
export function GroupReview({
  group,
  label,
  ids,
  onDecided,
  onClose,
}: {
  group: string;
  label: string;
  ids: string[];
  /** Something was decided; the list is out of date. */
  onDecided: () => void;
  onClose: () => void;
}) {
  const [items, setItems] = useState<GroupPreviewItem[] | null>(null);
  const [outcome, setOutcome] = useState<GroupOutcome | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    previewGroup(group, ids).then(
      (found) => current && setItems(found),
      (err) => current && setProblem(words(err)),
    );
    return () => {
      current = false;
    };
    // Mounted for one selection; what is previewed is what is decided.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const ready = (items ?? []).filter((item) => item.ok);

  async function decide(approved: boolean) {
    setBusy(true);
    setProblem(null);
    try {
      setOutcome(await decideGroup(group, ready.map((item) => item.id), approved));
      onDecided();
    } catch (err) {
      setProblem(words(err));
    } finally {
      setBusy(false);
    }
  }

  const result = (id: string) => outcome?.results.find((r) => r.id === id);

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="max-h-[85dvh] grid-rows-[auto_1fr_auto] sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Review {label}</DialogTitle>
          <DialogDescription>
            {outcome
              ? "What happened to each item."
              : "Read each item before you decide. Your decision applies to every item listed as ready."}
          </DialogDescription>
        </DialogHeader>
        <ul className="flex min-h-0 flex-col gap-2 overflow-y-auto" tabIndex={0} aria-label="Items to review">
          {(items ?? []).map((item) => {
            const after = result(item.id);
            const note = after ? after.message : item.message;
            return (
              <li key={item.id} className="rounded-lg border border-border p-3 text-xs" data-testid={`group-item-${item.id}`}>
                <p className="text-sm font-medium wrap-anywhere">{item.title || "Item"}</p>
                {Object.entries(item.envelope).map(([name, value]) => (
                  <p key={name} className="text-muted-foreground wrap-anywhere">
                    {name}: {value}
                  </p>
                ))}
                {item.detail && (
                  <p className="mt-1 whitespace-pre-wrap text-muted-foreground wrap-anywhere">{item.detail}</p>
                )}
                {note ? (
                  <p className="mt-1 text-warning">{note}</p>
                ) : after ? (
                  <p className="mt-1 text-success">{outcome?.decision === "approved" ? "Approved" : "Rejected"}</p>
                ) : null}
              </li>
            );
          })}
          {!items && !problem && <li role="status" className="text-xs text-muted-foreground">Loading the items…</li>}
        </ul>
        <DialogFooter className="items-center">
          {problem && (
            <p role="alert" className="mr-auto text-xs text-destructive">
              {problem}
            </p>
          )}
          {outcome ? (
            <>
              <p className="mr-auto text-sm" role="status" data-testid="group-outcome">
                {outcome.settled} of {outcome.results.length} {outcome.decision}
              </p>
              <Button onClick={onClose}>Close</Button>
            </>
          ) : (
            <>
              <Button variant="ghost" disabled={busy} onClick={onClose}>
                Cancel
              </Button>
              <Button variant="outline" disabled={busy || !ready.length} onClick={() => void decide(false)}>
                Reject {ready.length}
              </Button>
              <Button disabled={busy || !ready.length} onClick={() => void decide(true)}>
                Approve {ready.length}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
