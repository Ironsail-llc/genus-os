"use client";

import dynamic from "next/dynamic";
import { ArrowLeft } from "lucide-react";
import { SurfaceBoundary } from "@/components/surface-boundary";
import { Button } from "@/components/ui/button";
import { ViewBoundary, ViewLoading } from "./places/lazy-view";
import { TodayPanel } from "./today-panel";

// What the conversation draws (components, generated pages) loads only when
// something is drawn, keeping it out of the first load. Mounting it with
// nothing to show asks a model for a page, so Today is shown instead.
const LiveCanvas = dynamic(
  () => import("@/components/canvas/live-canvas").then((m) => m.LiveCanvas),
  { ssr: false, loading: ViewLoading },
);

/**
 * The canvas beside the chat: Today, or what the conversation drew.
 *
 * It is a size container (`@container/canvas`), so what is drawn in it lays
 * itself out by the canvas's own width and never by the window's. It is one
 * column: a detail opened inside covers the list when both do not fit.
 */
export function CanvasPanel({
  drawing,
  onDrawingChange,
  hasView,
}: {
  /** True shows what was drawn, false shows Today. */
  drawing: boolean;
  onDrawingChange: (drawing: boolean) => void;
  /** Something was drawn earlier and can be shown again. */
  hasView: boolean;
}) {
  return (
    <section
      aria-label="Canvas"
      data-testid="canvas-panel"
      className="@container/canvas flex min-h-0 min-w-0 flex-1 flex-col"
    >
      {drawing ? (
        <>
          <div className="shrink-0 border-b border-border px-2 py-1">
            <Button variant="ghost" size="sm" onClick={() => onDrawingChange(false)} data-testid="canvas-today">
              <ArrowLeft aria-hidden className="size-3.5" />
              Today
            </Button>
          </div>
          <div className="min-h-0 flex-1">
            <ViewBoundary visible>
              <SurfaceBoundary name="Canvas">
                <LiveCanvas />
              </SurfaceBoundary>
            </ViewBoundary>
          </div>
        </>
      ) : (
        <SurfaceBoundary name="Today">
          <TodayPanel
            onDraw={() => onDrawingChange(true)}
            onLastView={hasView ? () => onDrawingChange(true) : undefined}
          />
        </SurfaceBoundary>
      )}
    </section>
  );
}
