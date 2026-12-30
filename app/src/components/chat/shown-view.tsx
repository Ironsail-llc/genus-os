"use client";

import dynamic from "next/dynamic";
import { useContext, useState } from "react";
import { LayoutList } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { ShowViewContext } from "@/components/canvas/show-view-context";
import type { ShownView } from "@/components/canvas/view-pane";

const ViewPane = dynamic(() => import("@/components/canvas/view-pane").then((m) => m.ViewPane), { ssr: false });

/** A view over the conversation, where no canvas stands beside it. */
export function ShownViewDialog({ view, onShow }: { view: ShownView; onShow: (view: ShownView | null) => void }) {
  return (
    <Dialog open onOpenChange={(next) => !next && onShow(null)}>
      <DialogContent
        aria-describedby={undefined}
        className="flex h-dvh max-h-dvh w-screen max-w-none flex-col gap-0 rounded-none p-0 pt-10 sm:h-[90dvh] sm:max-w-6xl sm:rounded-lg"
      >
        <DialogTitle className="sr-only">{view.title}</DialogTitle>
        <div className="min-h-0 flex-1">
          <ViewPane {...view} onShow={onShow} onClose={() => onShow(null)} />
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** Under a reply that drew a view: opens it again, where the conversation opens its views. */
export function ShownViewCard({ view }: { view: ShownView }) {
  const show = useContext(ShowViewContext);
  const [open, setOpen] = useState<ShownView | null>(null);
  return (
    <>
      <Button variant="outline" size="sm" className="mt-2 max-w-full justify-start" data-testid="shown-view" onClick={() => (show ?? setOpen)(view)}>
        <LayoutList aria-hidden /> <span className="truncate">Open “{view.title}”</span>
      </Button>
      {open && <ShownViewDialog view={open} onShow={setOpen} />}
    </>
  );
}
