"use client";

/**
 * The button that shows what the agent in this chat can reach. The dialog
 * behind it (`tools-dialog.tsx`) is its own chunk: the composer is on the
 * first screen of the app, and the dialog's primitives are not needed there.
 */
import { useState } from "react";
import dynamic from "next/dynamic";
import { Wrench } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";

const ToolsDialog = dynamic(
  () => import("@/components/chat/tools-dialog").then((m) => m.ToolsDialog),
  { ssr: false },
);

export const TOOLS_LABEL = "Tools and MCP servers";

export interface ToolsPopoverProps {
  /** The agent the chat is talking to, or null until the chat knows. */
  agentId: string | null;
  /** The fleet listing was refused for this session's role (a member). */
  listingRefused?: boolean;
  /** Labelled chip and bottom sheet instead of icon button and dialog. */
  mobile?: boolean;
  disabled?: boolean;
}

export function ToolsPopover({
  agentId,
  listingRefused = false,
  mobile = false,
  disabled = false,
}: ToolsPopoverProps) {
  const [open, setOpen] = useState(false);
  // Mounted by the first press and kept, so closing still animates.
  const [asked, setAsked] = useState(false);
  const show = () => {
    setAsked(true);
    setOpen(true);
  };
  const dialog = asked && (
    <ToolsDialog
      agentId={agentId}
      listingRefused={listingRefused}
      mobile={mobile}
      open={open}
      onOpenChange={setOpen}
    />
  );

  if (mobile) {
    return (
      <>
        <button
          type="button"
          onClick={show}
          disabled={disabled}
          aria-label={TOOLS_LABEL}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-medium transition-colors bg-muted/50 text-muted-foreground border border-transparent disabled:opacity-50"
          data-testid="tools-toggle"
        >
          <Wrench className="w-3.5 h-3.5" />
          Tools
        </button>
        {dialog}
      </>
    );
  }

  return (
    <>
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              size="icon"
              variant="ghost"
              onClick={show}
              disabled={disabled}
              aria-label={TOOLS_LABEL}
              className="text-muted-foreground hover:text-foreground"
              data-testid="tools-toggle"
            >
              <Wrench className="w-4 h-4" />
            </Button>
          </TooltipTrigger>
          <TooltipContent side="top">
            <p>{TOOLS_LABEL}</p>
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>
      {dialog}
    </>
  );
}
