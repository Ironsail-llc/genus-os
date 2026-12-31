"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ArrowLeft } from "lucide-react";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { ShowViewContext } from "@/components/canvas/show-view-context";
import type { ShownView } from "@/components/canvas/view-pane";
import { useElementWidth } from "@/components/records/use-element-width";
import { focusAfterNavigation } from "@/lib/focus-after-navigation";
import { onScreen } from "@/lib/views/on-screen";
import { Button } from "@/components/ui/button";

const ViewPane = dynamic(() => import("@/components/canvas/view-pane").then((m) => m.ViewPane), {
  ssr: false,
  loading: () => <ListSkeleton testId="view-skeleton" label="Loading the view" className="p-4" />,
});

/** What each side needs to be worth reading. */
const VIEW_MIN = 560;
const CHAT_WIDTH = 440;

/**
 * A workspace with a canvas of its own: a view drawn in its conversation opens
 * beside the conversation, or over the workspace when both do not fit.
 *
 * The workspace stays mounted either way, so nothing typed is lost.
 */
export function RoomCanvas({
  children,
  alone = false,
}: {
  children: ReactNode;
  /** The workspace needs its whole width: a view always covers it. */
  alone?: boolean;
}) {
  const [view, setView] = useState<ShownView | null>(null);
  const [measure, width] = useElementWidth();
  const back = useRef<HTMLButtonElement>(null);
  const beside = !alone && width - CHAT_WIDTH >= VIEW_MIN;
  const covers = view !== null && !beside;

  // The conversation under a covering view is out of reach: focus goes to the way back.
  useLayoutEffect(() => {
    if (covers) focusAfterNavigation(back.current);
  }, [covers]);
  const close = useCallback(() => setView(null), []);
  // They went back to write, perhaps about this very view.
  const backToChat = () => {
    onScreen.behind = view?.viewId ?? null;
    close();
  };
  useEffect(() => {
    if (view) onScreen.behind = null;
  }, [view]);
  useEffect(() => () => void (onScreen.behind = null), []);

  return (
    <ShowViewContext.Provider value={setView}>
      <div ref={measure} className="relative flex min-h-0 flex-1" data-testid="room-canvas">
        {view && (
          <section
            aria-label={view.title}
            data-testid="room-shown-view"
            data-covers={String(covers)}
            className={covers ? "absolute inset-0 z-10 flex flex-col bg-background" : "flex min-w-0 flex-1 flex-col border-r border-border"}
          >
            {covers && (
              <div className="shrink-0 border-b border-border px-3 py-1.5">
                <Button ref={back} size="sm" variant="ghost" onClick={backToChat}>
                  <ArrowLeft aria-hidden /> Back to the conversation
                </Button>
              </div>
            )}
            <div className="min-h-0 flex-1">
              <ViewPane {...view} onShow={setView} onClose={close} closeButton={!covers} />
            </div>
          </section>
        )}
        <div
          className={view && beside ? "flex min-h-0 shrink-0 flex-col overflow-hidden" : "flex min-h-0 min-w-0 flex-1 flex-col"}
          style={view && beside ? { width: CHAT_WIDTH } : undefined}
          inert={covers}
        >
          {children}
        </div>
      </div>
    </ShowViewContext.Provider>
  );
}
