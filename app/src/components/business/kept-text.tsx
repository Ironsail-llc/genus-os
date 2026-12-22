import type { ReactNode } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";

import { Button } from "@/components/ui/button";
import { lineDiff } from "@/lib/agents/manifests";
import type { KeptVersion } from "@/lib/bridge/kept-text";
import { cn } from "@/lib/utils";

/**
 * What a page shows around a text that is kept with its history
 * (`useKeptText`): how long it is, that somebody else changed it meanwhile, its
 * versions, and what one of them would change.
 */

const NUMBER = new Intl.NumberFormat("en-US");

export function CharacterCount({
  text,
  limit,
  testId,
}: {
  text: string;
  limit: number;
  testId: string;
}) {
  return (
    <span
      data-testid={testId}
      className={cn(
        "text-[11px]",
        text.length > limit ? "text-destructive" : "text-muted-foreground"
      )}
    >
      {`${NUMBER.format(text.length)} / ${NUMBER.format(limit)}`}
    </span>
  );
}

/** Takes what was typed out of the box, and puts it back when pressed again. */
export function DiscardButton({
  kept: { unsaved, discarded, discard, putBack },
}: {
  kept: { unsaved: boolean; discarded: string | null; discard: () => void; putBack: () => void };
}) {
  if (!unsaved && discarded === null) return null;
  return (
    <Button variant="ghost" size="xs" onClick={unsaved ? discard : putBack}>
      {unsaved ? "Discard changes" : "Put the changes back"}
    </Button>
  );
}

/** What going from `before` to `after` changes, line by line. */
export function LineDiff({
  before,
  after,
  testId,
}: {
  before: string;
  after: string;
  testId: string;
}) {
  return (
    <pre
      data-testid={testId}
      className="max-h-64 overflow-auto rounded-md border border-border bg-card p-2.5 font-mono text-[11px]"
    >
      {lineDiff(before, after).map((line, index) => (
        <div
          key={index}
          data-kind={line.kind}
          className={
            line.kind === "added"
              ? "text-success"
              : line.kind === "removed"
                ? "text-destructive line-through"
                : "text-muted-foreground"
          }
        >
          {line.text}
        </div>
      ))}
    </pre>
  );
}

/** Somebody else changed the text since it was read here, so nothing was saved. */
export function ChangedMeanwhile({
  who,
  children,
  onShow,
  testId,
}: {
  /** Who changed it and when, as a sentence. */
  who: string;
  /** Their text, once it was asked for. */
  children: ReactNode;
  /** Show it; null once it is shown. */
  onShow: (() => void) | null;
  testId: string;
}) {
  return (
    <div
      aria-live="polite"
      className="flex flex-col items-start gap-2 rounded-md border border-border bg-background p-3 text-xs"
      data-testid={`${testId}-changed`}
    >
      <p className="text-foreground">{who}</p>
      {onShow ? (
        <Button variant="outline" size="xs" data-testid={`${testId}-show-new`} onClick={onShow}>
          Show the new text
        </Button>
      ) : (
        children
      )}
    </div>
  );
}

export function VersionHistory<Version extends KeptVersion>({
  open,
  onToggle,
  versions,
  title,
  onCompare,
  children,
  testId,
}: {
  open: boolean;
  onToggle: () => void;
  /** Newest first; null while they are read. */
  versions: Version[] | null;
  /** Who saved a version and when. */
  title: (version: Version) => string;
  onCompare: (stamp: string) => void;
  /** The version that is compared, if any. */
  children: ReactNode;
  testId: string;
}) {
  return (
    <>
      <div>
        <Button
          variant="ghost"
          size="xs"
          data-testid={`${testId}-history-toggle`}
          aria-expanded={open}
          onClick={onToggle}
        >
          {open ? <ChevronDown aria-hidden /> : <ChevronRight aria-hidden />}
          History
        </Button>
      </div>

      {open ? (
        <div className="flex flex-col gap-2 rounded-md border border-border bg-background p-3">
          {versions === null ? (
            <p className="text-xs text-muted-foreground">Reading the history…</p>
          ) : versions.length === 0 ? (
            <p className="text-xs text-muted-foreground">No saved versions yet.</p>
          ) : (
            <ul className="flex flex-col gap-1">
              {versions.map((version) => (
                <li
                  key={version.stamp || "now"}
                  data-testid={`${testId}-version-${version.stamp || "now"}`}
                  className="flex flex-wrap items-center justify-between gap-2 text-xs"
                >
                  <span className="text-foreground">
                    {title(version)}
                    <span className="text-muted-foreground">{` · ${NUMBER.format(version.chars)} characters`}</span>
                  </span>
                  {version.stamp ? (
                    <Button variant="outline" size="xs" onClick={() => onCompare(version.stamp)}>
                      Compare
                    </Button>
                  ) : null}
                </li>
              ))}
            </ul>
          )}
          {children}
        </div>
      ) : null}
    </>
  );
}

/** What another text would change in the one in force, and the button that does it. */
export function Comparison({
  intro,
  before,
  after,
  action,
  busy,
  onAct,
  onClose,
  testId,
}: {
  intro: string;
  before: string;
  after: string;
  action: string;
  busy: boolean;
  onAct: () => void;
  onClose: () => void;
  testId: string;
}) {
  return (
    <div className="flex flex-col gap-2">
      <p className="text-[11px] text-muted-foreground">{intro}</p>
      <LineDiff before={before} after={after} testId={`${testId}-diff`} />
      <div className="flex gap-2">
        <Button size="xs" data-testid={`${testId}-restore`} disabled={busy} onClick={onAct}>
          {action}
        </Button>
        <Button variant="ghost" size="xs" onClick={onClose}>
          Close
        </Button>
      </div>
    </div>
  );
}
