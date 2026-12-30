"use client";

/**
 * What the agent in this chat can reach: its tools, grouped by where each one
 * comes from, and the MCP servers with their health.
 *
 * Read-only on purpose. Which tools an agent gets is decided by its manifest
 * (`tools_allowed`, edited in the agent editor; `tools_denied`, edited in the
 * manifest file), so this dialog shows the answer and links to where it is
 * changed rather than growing a second place to change it.
 *
 * The button is here; what it opens is in `tools-dialog.tsx`.
 */
import dynamic, { type DynamicOptionsLoadingProps } from "next/dynamic";
import { useState } from "react";
import { Wrench } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";

export const TOOLS_LABEL = "Tools and MCP servers";

const ToolsDialog = dynamic(() => import("./tools-dialog").then((m) => m.ToolsDialog), {
  ssr: false,
  loading: ({ error }: DynamicOptionsLoadingProps) =>
    error ? <span role="alert" className="text-xs text-destructive">Tools could not be loaded. Reload the page.</span> : null,
});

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
  // Null until it is first opened: only then is the dialog downloaded.
  const [open, setOpen] = useState<boolean | null>(null);
  const dialog = open !== null && (
    <ToolsDialog open={open} onOpenChange={setOpen} mobile={mobile} agentId={agentId} listingRefused={listingRefused} />
  );

  if (mobile) {
    return (
      <>
        <button
          type="button"
          onClick={() => setOpen(true)}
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
              onClick={() => setOpen(true)}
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
