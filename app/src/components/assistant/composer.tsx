"use client";

import { useEffect, useId, useRef } from "react";
import { useSession } from "next-auth/react";
import { ArrowUp, Square } from "lucide-react";
import { ComposerTextarea, fileDropProps } from "@/components/chat/composer-textarea";
import { Button } from "@/components/ui/button";
import { usePreferences } from "@/lib/assistant/connections";
import type { Attachments } from "@/lib/assistant/files";
import { cn } from "@/lib/utils";
import { AttachButton, AttachedFiles } from "./attach";

interface ComposerProps {
  /** The screen is being shown. */
  active: boolean;
  text: string;
  onText: (text: string) => void;
  onSend: (text: string) => void;
  placeholder: string;
  /** Lines it is tall before anything is typed. */
  rows: number;
  /** The opening screen's larger box. */
  large?: boolean;
  /** Why nothing can be sent just now; what is typed stays. */
  waiting?: string | null;
  /** Given while an answer is being written: the button stops it. */
  onStop?: () => void;
  /** Each new non-zero number puts the focus here. */
  focus?: number;
  attachments: Attachments;
}

/** Where a message to the Assistant is written, and whose name it works under. */
export function Composer({ active, text, onText, onSend, placeholder, rows, large, waiting, onStop, focus = 0, attachments }: ComposerProps) {
  const box = useRef<HTMLTextAreaElement>(null);
  const name = useSession().data?.user?.name?.trim();
  const note = usePreferences(active).data?.note;
  const noteId = useId();
  useEffect(() => {
    if (focus) box.current?.focus();
  }, [focus]);
  const ready = text.trim() !== "" && !waiting && attachments.adding.length === 0;
  const addFiles = (files: FileList) => void attachments.add(files);
  const send = () => {
    if (ready) onSend(text.trim());
  };

  return (
    <>
      <div
        data-testid="composer"
        {...fileDropProps(addFiles)}
        className={cn(
          "rounded-2xl border border-foreground/15 bg-card transition-shadow focus-within:border-ring focus-within:ring-1 focus-within:ring-ring/40",
          large ? "pb-2.5 pl-5 pr-3 pt-[18px]" : "pb-1.5 pl-4 pr-2 pt-3",
        )}
        // Enter that only picks a word in an input method is not a send.
        onKeyDownCapture={(e) => {
          if (e.nativeEvent.isComposing) e.stopPropagation();
        }}
      >
        <ComposerTextarea
          ref={box}
          aria-label="Message"
          aria-describedby={note ? noteId : undefined}
          value={text}
          onChange={(e) => onText(e.target.value)}
          onSend={send}
          onFiles={addFiles}
          placeholder={placeholder}
          rows={rows}
          className={cn(
            "field-sizing-content block max-h-[40vh] w-full resize-none bg-transparent placeholder:text-muted-foreground focus:outline-none",
            // 16px on a phone: anything smaller makes its browser zoom in on focus.
            large ? "min-h-[78px] text-[17px] leading-[26px]" : "text-base leading-6 md:text-sm md:leading-[21px]",
            !large && rows > 1 && "min-h-12",
          )}
        />
        <AttachedFiles attachments={attachments} />
        <div className="flex min-h-11 items-center gap-0.5">
          <AttachButton attachments={attachments} />
          <span className="min-w-0 truncate text-[13px] text-muted-foreground">{name && `Working as ${name}`}</span>
          {waiting && <span className="sr-only" role="status">{waiting}</span>}
          {onStop ? (
            <Button size="icon" variant="outline" aria-label="Stop" title="Stop this answer" onClick={onStop} className="ml-auto size-11 rounded-[11px]">
              <Square aria-hidden className="size-3.5 fill-current" />
            </Button>
          ) : (
            <Button
              size="icon"
              aria-label="Send"
              title={waiting ?? undefined}
              disabled={!ready}
              onClick={send}
              className="ml-auto size-11 rounded-[11px]"
            >
              <ArrowUp aria-hidden className="size-[18px]" />
            </Button>
          )}
        </div>
      </div>
      {note && <p id={noteId} className="break-words px-1 text-center text-xs leading-[17px] text-muted-foreground">{note}</p>}
    </>
  );
}
