import { memo, type ReactNode } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";

import { Button } from "@/components/ui/button";
import { lineDiff, type DiffLine } from "@/lib/agents/manifests";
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

/** How many unchanged lines are shown before and after a change. */
const AROUND = 3;

const LINE_STYLE = {
  same: "text-muted-foreground before:content-['_']",
  added: "text-success before:content-['+']",
  removed: "text-destructive line-through before:content-['-']",
  "left-out": "text-muted-foreground italic",
};

interface ShownLine {
  kind: keyof typeof LINE_STYLE;
  text: string;
}

/** The lines that change with a few around them; in place of the rest, how many they are. */
function shownLines(lines: DiffLine[]): ShownLine[] {
  const shown: ShownLine[] = [];
  let at = 0;
  while (at < lines.length) {
    let end = at;
    while (end < lines.length && lines[end].kind === "same") end += 1;
    const from = at === 0 ? 0 : at + AROUND;
    const to = end === lines.length ? end : end - AROUND;
    if (to - from > 1) {
      shown.push(...lines.slice(at, from));
      shown.push({ kind: "left-out", text: `${NUMBER.format(to - from)} unchanged lines` });
      shown.push(...lines.slice(to, end));
    } else {
      shown.push(...lines.slice(at, end));
    }
    for (; end < lines.length && lines[end].kind !== "same"; end += 1) shown.push(lines[end]);
    at = end;
  }
  return shown;
}

/** What going from `before` to `after` changes, line by line. */
export const LineDiff = memo(function LineDiff({
  before,
  after,
  testId,
}: {
  before: string;
  after: string;
  testId: string;
}) {
  if (before === after) {
    return (
      <p data-testid={testId} className="text-xs text-muted-foreground">
        No difference.
      </p>
    );
  }
  return (
    <pre
      data-testid={testId}
      className="max-h-64 overflow-auto rounded-md border border-border bg-card p-2.5 font-mono text-[11px]"
    >
      {shownLines(lineDiff(before, after)).map((line, index) => (
        <div key={index} data-kind={line.kind} className={LINE_STYLE[line.kind]}>
          {line.text}
        </div>
      ))}
    </pre>
  );
});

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
  currentLabel = "in use",
  title,
  onCompare,
  children,
  testId,
}: {
  open: boolean;
  onToggle: () => void;
  /** Newest first; null while they are read. */
  versions: Version[] | null;
  /** A pinned agent can have current instructions that it does not read yet. */
  currentLabel?: string;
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
                  className="flex items-center justify-between gap-2 text-xs"
                >
                  <span className="min-w-0 text-foreground">
                    {title(version)}
                    <span className="text-muted-foreground">
                      {` · ${NUMBER.format(version.chars)} characters${version.in_force ? ` · ${currentLabel}` : ""}`}
                    </span>
                    {version.reason ? (
                      <span className="block break-words text-muted-foreground">
                        {version.reason}
                      </span>
                    ) : null}
                  </span>
                  {version.stamp && !version.in_force ? (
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

/** What another text would change in the one in force, and the button that does it, if it may. */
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
  onAct: (() => void) | null;
  onClose: () => void;
  testId: string;
}) {
  return (
    <div className="flex flex-col gap-2">
      <p className="text-[11px] text-muted-foreground">{intro}</p>
      <LineDiff before={before} after={after} testId={`${testId}-diff`} />
      <div className="flex gap-2">
        {onAct ? (
          <Button size="xs" data-testid={`${testId}-restore`} disabled={busy} onClick={onAct}>
            {action}
          </Button>
        ) : null}
        <Button variant="ghost" size="xs" onClick={onClose}>
          Close
        </Button>
      </div>
    </div>
  );
}
