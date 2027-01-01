"use client";

import { useRef, type ReactNode } from "react";
import { Loader2, Paperclip, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { Attachments } from "@/lib/assistant/files";

/** A button that opens the computer's own file chooser. */
export function FileButton({ onFiles, className, children, label }: {
  onFiles: (files: File[]) => void;
  className: string;
  /** For a button that shows only a picture. */
  label?: string;
  children: ReactNode;
}) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <input
        ref={input}
        type="file"
        multiple
        hidden
        data-testid="file-input"
        onChange={(e) => {
          const chosen = [...(e.target.files ?? [])];
          // Emptied, so choosing the same file again is a choice too.
          e.target.value = "";
          onFiles(chosen);
        }}
      />
      <Button variant="ghost" aria-label={label} title={label} onClick={() => input.current?.click()} className={className}>
        {children}
      </Button>
    </>
  );
}

export function AttachButton({ attachments }: { attachments: Attachments }) {
  return (
    <FileButton label="Add files" onFiles={(files) => void attachments.add(files)} className="-ml-3 size-11 rounded-[9px] text-muted-foreground">
      <Paperclip aria-hidden className="size-[17px]" />
    </FileButton>
  );
}

/** The files that will go with the message. */
export function AttachedFiles({ attachments }: { attachments: Attachments }) {
  const { files, adding, remove } = attachments;
  if (!files.length && !adding.length) return null;
  return (
    <ul className="flex flex-wrap gap-1.5 pr-2 pt-1.5 text-[13px]">
      {files.map((file) => (
        <li key={file.id} className="flex min-h-8 min-w-0 max-w-full items-center gap-1 rounded-lg border border-border bg-muted/50 pl-2.5">
          <span className="truncate">{file.name}</span>
          <button
            type="button"
            aria-label={`Remove ${file.name}`}
            onClick={() => remove(file.id)}
            className="flex size-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground hover:text-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring [@media(pointer:coarse)]:size-11"
          >
            <X aria-hidden className="size-3.5" />
          </button>
        </li>
      ))}
      {adding.map((name, n) => (
        <li key={`${name}-${n}`} role="status" className="flex min-h-8 items-center gap-2 rounded-lg border border-dashed border-border px-2.5 text-muted-foreground">
          <Loader2 aria-hidden className="size-3.5 animate-spin" />
          Adding {name}
        </li>
      ))}
    </ul>
  );
}
