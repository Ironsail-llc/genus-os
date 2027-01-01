"use client";

/** The sheet beside a chat: a file, a list of changes, a hand-off. */
import { createContext, useContext, useEffect, useRef, type ReactNode } from "react";
import { Bot, FileText, MoreHorizontal, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import type { SheetItem } from "@/lib/assistant/types";
import { cn } from "@/lib/utils";
import { SHEETS, type SheetProps } from "./sheet-kinds";

const Frame = createContext<{ phone: boolean; takeFocus: boolean; onClose: () => void; onHandOff?: () => void } | null>(null);

function useFrame() {
  const frame = useContext(Frame);
  if (!frame) throw new Error("A sheet's parts belong inside a sheet");
  return frame;
}

interface ItemSheetProps extends SheetProps {
  phone: boolean;
  /** Opened by the person, so the focus goes to it. */
  takeFocus: boolean;
  /** Give what is on the sheet to an agent. */
  onHandOff?: () => void;
}

/** Beside the chat where there is room, over it where there is not. */
export function ItemSheet({ phone, takeFocus, onHandOff, ...props }: ItemSheetProps) {
  const { item, onClose } = props;
  const Body = SHEETS[item.kind].Body;
  const inside = (
    <Frame.Provider value={{ phone, takeFocus, onClose, onHandOff }}>
      <Body {...props} />
    </Frame.Provider>
  );
  if (phone) {
    return (
      <Sheet open onOpenChange={(open) => !open && onClose()}>
        <SheetContent
          side="bottom"
          showCloseButton={false}
          aria-describedby={undefined}
          // Where the focus goes is the chat's to say.
          onCloseAutoFocus={(e) => e.preventDefault()}
          className="h-[calc(100dvh-78px)] gap-0 rounded-t-[18px] border-0 bg-card pb-[env(safe-area-inset-bottom)]"
        >
          {inside}
        </SheetContent>
      </Sheet>
    );
  }
  return (
    <aside
      aria-label={item.title}
      onKeyDown={(e) => {
        if (e.key === "Escape" && !e.defaultPrevented) onClose();
      }}
      className="absolute inset-3 z-10 flex min-w-0 flex-col overflow-hidden rounded-[14px] border border-foreground/15 bg-card @min-[860px]:static @min-[860px]:my-3 @min-[860px]:mr-3 @min-[860px]:flex-[1.35_1_440px]"
    >
      {inside}
    </aside>
  );
}

export function SheetHead({ title, sub, children }: { title: string; sub?: ReactNode; children?: ReactNode }) {
  const { phone, takeFocus, onClose, onHandOff } = useFrame();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (!phone && takeFocus) heading.current?.focus();
  }, [phone, takeFocus]);
  const words = "text-[17px] font-semibold leading-6 tracking-[-0.01em] break-words focus:outline-none";
  return (
    <header className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border py-3.5 pl-5 pr-3 md:border-b-0 md:pl-[22px]">
      <div className="min-w-0 flex-1">
        {phone ? (
          <SheetTitle className={words}>{title}</SheetTitle>
        ) : (
          <h2 ref={heading} tabIndex={-1} className={words}>{title}</h2>
        )}
        {sub && <div className="text-[13px] text-muted-foreground">{sub}</div>}
      </div>
      <div className="ml-auto flex items-center gap-1">
        {children}
        {onHandOff && !phone && (
          <Button variant="outline" onClick={onHandOff} className="h-11 rounded-[9px] bg-card">
            <Bot aria-hidden />
            Send to an agent
          </Button>
        )}
        {onHandOff && phone && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" size="icon" aria-label="More" className="size-11 rounded-[9px]">
                <MoreHorizontal aria-hidden className="size-[18px]" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={onHandOff}>
                <Bot aria-hidden />
                Send to an agent
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
        <Button variant="ghost" size="icon" aria-label="Close" onClick={onClose} className="size-11 rounded-[9px]">
          <X aria-hidden className="size-[18px]" />
        </Button>
      </div>
    </header>
  );
}

export function SheetBody({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("min-h-0 flex-1 overflow-auto px-5 text-sm leading-[21px] md:px-[22px]", className)}>{children}</div>;
}

export function SheetFoot({ children }: { children: ReactNode }) {
  return (
    <footer className="flex shrink-0 flex-col gap-3 border-t border-border px-5 py-3.5 text-[13px] leading-[19px] md:flex-row md:items-center md:bg-background md:pl-[22px]">
      {children}
    </footer>
  );
}

/** The sheets an answer made, each a line that opens its own. */
export function ItemCards({ items, openId, onOpen }: {
  items?: SheetItem[];
  openId: string | null;
  onOpen: (item: SheetItem) => void;
}) {
  const known = items?.filter((item) => Object.hasOwn(SHEETS, item.kind)) ?? [];
  if (known.length === 0) return null;
  return (
    <ul className="mt-4 space-y-2">
      {known.map((item) => {
        const open = item.id === openId;
        return (
          <li key={item.id}>
            <button
              type="button"
              data-testid="item-card"
              data-item={item.id}
              aria-expanded={open}
              onClick={() => onOpen(item)}
              className={cn(
                "flex min-h-11 w-full items-center gap-2.5 rounded-[10px] border px-3.5 text-left font-medium focus:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                open ? "border-primary/40 bg-primary/10" : "border-border bg-card hover:border-foreground/25",
              )}
            >
              <FileText aria-hidden className="size-4 shrink-0 text-primary" />
              <span className="min-w-0 truncate">{item.title}</span>
              <span className="ml-auto text-[13px] font-normal text-muted-foreground">{open ? "Open" : "Show"}</span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}
