"use client";

import { useRef } from "react";
import { MoreHorizontal } from "lucide-react";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { Project } from "@/lib/assistant/types";
import { cn } from "@/lib/utils";

export interface RowMenuProps {
  name: string;
  onRename: () => void;
  /** For a chat: the projects there are, and the one it is in. */
  move?: { projects: Project[]; from?: Project; onMove: (to: Project | null) => void };
  onArchive?: () => void;
  /** Asks first. `from` is where the focus goes back to. */
  onDelete: (from: HTMLElement | null) => void;
  className?: string;
}

/** What can be done with a chat or a project, wherever it is listed. */
export function RowMenu({ name, onRename, move, onArchive, onDelete, className }: RowMenuProps) {
  const button = useRef<HTMLButtonElement>(null);
  const others = move?.projects.filter((p) => p.id !== move.from?.id) ?? [];
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        ref={button}
        aria-label={`Options for ${name}`}
        className={cn(
          "flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-background hover:text-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring [@media(pointer:coarse)]:size-9",
          className,
        )}
      >
        <MoreHorizontal aria-hidden className="size-4" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem onSelect={onRename}>Rename</DropdownMenuItem>
        {others.length > 0 && (
          <DropdownMenuSub>
            <DropdownMenuSubTrigger>Move to project</DropdownMenuSubTrigger>
            <DropdownMenuSubContent className="max-h-[50dvh] max-w-60 overflow-y-auto">
              {others.map((project) => (
                <DropdownMenuItem key={project.id} onSelect={() => move?.onMove(project)}>
                  <span className="truncate">{project.name}</span>
                </DropdownMenuItem>
              ))}
            </DropdownMenuSubContent>
          </DropdownMenuSub>
        )}
        {move?.from && (
          <DropdownMenuItem onSelect={() => move.onMove(null)}>
            <span className="max-w-60 truncate">Take out of {move.from.name}</span>
          </DropdownMenuItem>
        )}
        {onArchive && <DropdownMenuItem onSelect={onArchive}>Archive</DropdownMenuItem>}
        <DropdownMenuItem onSelect={() => onDelete(button.current)} className="text-destructive data-[highlighted]:text-destructive">
          Delete
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
