"use client";

import dynamic from "next/dynamic";
import { useState } from "react";
import { LayoutList } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import type { ShownView } from "@/components/canvas/view-pane";

const ViewPane = dynamic(() => import("@/components/canvas/view-pane").then((m) => m.ViewPane), { ssr: false });

/**
 * The view a reply drew, where the canvas is not beside the chat: in a
 * workspace and on a phone. It opens over the conversation.
 */
export function ShownViewCard({ view }: { view: ShownView }) {
  const [open, setOpen] = useState<ShownView | null>(null);
  return (
    <>
      <Button variant="outline" size="sm" className="mt-2 max-w-full justify-start" data-testid="shown-view" onClick={() => setOpen(view)}>
        <LayoutList aria-hidden /> <span className="truncate">Open “{view.title}”</span>
      </Button>
      {open && (
        <Dialog open onOpenChange={(next) => !next && setOpen(null)}>
          <DialogContent
            aria-describedby={undefined}
            className="flex h-dvh max-h-dvh w-screen max-w-none flex-col gap-0 rounded-none p-0 pt-10 sm:h-[90dvh] sm:max-w-6xl sm:rounded-lg"
          >
            <DialogTitle className="sr-only">{open.title}</DialogTitle>
            <div className="min-h-0 flex-1">
              <ViewPane {...open} onShow={setOpen} onClose={() => setOpen(null)} />
            </div>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}
