"use client";

import { useEffect, useRef } from "react";

import type { Refusal } from "@/lib/bridge/read-reply";
import { cn } from "@/lib/utils";

/**
 * A box for a text whose lines are named by their number, such as YAML. It
 * numbers them, never wraps one, and goes to the line that is refused.
 */

/** On both sides, so that a number stands beside its line. */
const LINES = "m-0 px-2.5 py-2 font-mono text-xs/5 whitespace-pre";

function numbered(from: number, to: number): string {
  let lines = "";
  for (let line = from; line <= to; line += 1) lines += `${line}\n`;
  return lines;
}

export function LineEditor({
  label,
  text,
  refused,
  readOnly,
  describedBy,
  onType,
  testId,
}: {
  label: string;
  text: string;
  /** Why this text cannot be used. */
  refused: Refusal | null;
  readOnly: boolean;
  describedBy?: string;
  onType: (text: string) => void;
  testId: string;
}) {
  const box = useRef<HTMLTextAreaElement>(null);
  const numbers = useRef<HTMLPreElement>(null);
  const count = text.split("\n").length;
  const marked = refused?.line ?? count + 1;

  useEffect(() => {
    const area = box.current;
    if (!area || !refused?.line) return;
    const lines = area.value.split("\n");
    const before = lines.slice(0, refused.line - 1);
    const start = before.reduce((sum, line) => sum + line.length + 1, 0);
    area.focus();
    area.setSelectionRange(start, start);
    // To the middle of the box: what is wrong is often on the line above.
    area.scrollTop = (before.length / lines.length) * area.scrollHeight - area.clientHeight / 2;
  }, [refused]);

  return (
    <div
      className={cn(
        "flex overflow-hidden rounded-md border border-input bg-card",
        "has-focus-visible:outline-2 has-focus-visible:outline-offset-1 has-focus-visible:outline-ring",
        refused?.line && "border-destructive"
      )}
    >
      {/* As high as the box, however high somebody drags that. */}
      <div
        aria-hidden
        className="relative shrink-0 border-r border-border bg-muted/40 font-mono text-xs/5"
        style={{ width: `calc(${Math.max(2, String(count).length)}ch + 1.25rem)` }}
      >
        {/* Longer than its text, because the box also scrolls by its own scroll bar. */}
        <pre
          ref={numbers}
          data-testid={`${testId}-numbers`}
          className={cn(
            LINES,
            "absolute inset-0 overflow-hidden pb-8 text-right text-muted-foreground select-none"
          )}
        >
          {numbered(1, Math.min(marked - 1, count))}
          {marked <= count ? (
            <>
              <span
                data-testid={`${testId}-line`}
                className="-mx-1 rounded-sm bg-destructive px-1 text-white"
              >
                {marked}
              </span>
              {"\n"}
            </>
          ) : null}
          {numbered(marked + 1, count)}
        </pre>
      </div>
      <textarea
        ref={box}
        data-testid={testId}
        aria-label={label}
        aria-invalid={refused?.line ? true : undefined}
        aria-describedby={describedBy}
        className={cn(
          LINES,
          "max-h-[60vh] min-w-0 flex-1 resize-y overflow-auto bg-transparent text-foreground outline-none"
        )}
        rows={Math.min(Math.max(count, 8), 24)}
        wrap="off"
        value={text}
        readOnly={readOnly}
        autoCapitalize="off"
        autoComplete="off"
        autoCorrect="off"
        spellCheck={false}
        onChange={(event) => onType(event.target.value)}
        onScroll={(event) => {
          if (numbers.current) numbers.current.scrollTop = event.currentTarget.scrollTop;
        }}
      />
    </div>
  );
}
