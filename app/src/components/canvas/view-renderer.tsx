"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { ComponentRenderer } from "@/components/component-renderer";
import { useViewEdits, type BlockChange } from "@/lib/views/edits";
import { refKey } from "@/lib/views/record";
import { leaveScreen, reportScreen } from "@/lib/views/screen";
import type { RecordRef, ViewBlock, ViewSpec } from "@/lib/views/types";
import { cn } from "@/lib/utils";
import { LiveBoard } from "./view/live-board";
import { LiveFigure } from "./view/live-figures";
import { LiveTable, type LiveBlockProps } from "./view/live-table";
import { FormBlock, RecordBlock, RecordPanel } from "./view/record";
import { useLiveRefresh, useWidth } from "./view/use-view-data";

/** What the list keeps when the details stand beside it; with less, they cover it. */
export const LIST_MIN_WIDTH = 560;
export const PANEL_WIDTH = 390;

interface ViewRendererProps {
  spec: ViewSpec;
  /** The stored view this is, for the assistant to know what is on screen. */
  viewId?: string;
  /** Given, the caller keeps the changes; left out, they last while it is open. */
  onChange?: (blockId: string, change: BlockChange) => void;
  className?: string;
  /** False while it is kept but another place is on screen: it is then not what the person is looking at. */
  active?: boolean;
}

/**
 * Draws a view: every block, the record somebody opened, and what they picked.
 * It fills its parent and scrolls itself. The layout goes by the width it is
 * given, so it is the same beside a chat as on a small screen.
 */
export function ViewRenderer({ spec, viewId, onChange, className, active = true }: ViewRendererProps) {
  const own = useViewEdits(spec);
  const shown = onChange ? spec : own.spec;
  const change = onChange ?? own.change;
  const [measure, width] = useWidth();
  const [open, setOpen] = useState<RecordRef | null>(null);
  const [picked, setPicked] = useState<Record<string, RecordRef[]>>({});
  const openedFrom = useRef<Element | null>(null);
  const screenKey = useId();
  useLiveRefresh();

  const beside = width - PANEL_WIDTH >= LIST_MIN_WIDTH;
  const covering = open !== null && !beside;
  const blockWidth = Math.max(0, (open && beside ? width - PANEL_WIDTH : width) - 32);

  useEffect(() => {
    if (!active) return leaveScreen(screenKey);
    const here = new Set(shown.blocks.map((b) => b.id));
    const refs = Object.entries(picked).flatMap(([id, chosen]) => (here.has(id) ? chosen : []));
    reportScreen(screenKey, { viewId, selection: open ? [open, ...refs] : refs });
  }, [active, screenKey, viewId, open, picked, shown.blocks]);
  useEffect(() => () => leaveScreen(screenKey), [screenKey]);

  const show = useCallback((ref: RecordRef) => {
    openedFrom.current = document.activeElement;
    setOpen(ref);
  }, []);
  const close = () => {
    setOpen(null);
    const from = openedFrom.current;
    requestAnimationFrame(() => {
      if (from instanceof HTMLElement && from.isConnected) from.focus({ preventScroll: true });
    });
  };

  return (
    <div ref={measure} className={cn("relative flex h-full min-h-0 w-full", className)} data-testid="view-renderer">
      {/* Kept in place under a covering panel, so Back finds the same scroll,
          filters and selection. */}
      <div className="@container min-w-0 flex-1 overflow-y-auto p-4" inert={covering} data-testid="view-blocks">
        <div className="flex flex-col gap-6">
          {shown.blocks.map((block) => (
            <Block
              key={`${block.id} ${block.component} ${block.source?.name ?? ""}`}
              block={block}
              width={blockWidth}
              openKey={open && refKey(open)}
              onOpen={show}
              onChange={(next) => change(block.id, next)}
              onSelect={(refs) => setPicked((all) => ({ ...all, [block.id]: refs }))}
            />
          ))}
        </div>
      </div>
      {open && (
        <div
          className={covering ? "absolute inset-0 z-10" : "h-full shrink-0 border-l border-border"}
          style={covering ? undefined : { width: PANEL_WIDTH }}
        >
          <RecordPanel key={refKey(open)} target={open} covering={covering} onClose={close} />
        </div>
      )}
    </div>
  );
}

function Block(props: LiveBlockProps) {
  const { block } = props;
  if (block.component === "render_form") return <FormBlock block={block} />;
  if (!block.source) return <ComponentRenderer toolName={block.component} props={block.props ?? {}} />;
  switch (block.component) {
    case "render_data_table":
      return <LiveTable {...props} />;
    case "render_task_board":
      return <LiveBoard {...props} />;
    case "render_record":
      return <RecordBlock block={block as ViewBlock} />;
    default:
      return <LiveFigure block={block} />;
  }
}
