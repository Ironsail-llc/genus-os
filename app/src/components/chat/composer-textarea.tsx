"use client";

import type { ComponentProps, DragEvent } from "react";

type TakeFiles = (files: FileList) => void;

/** Spread on whatever surrounds a composer: files can be dropped anywhere on it. */
export function fileDropProps(onFiles: TakeFiles) {
  return {
    onDragOver: (e: DragEvent) => {
      if (e.dataTransfer?.types?.includes?.("Files")) e.preventDefault();
    },
    onDrop: (e: DragEvent) => {
      if (!e.dataTransfer?.files?.length) return;
      e.preventDefault();
      onFiles(e.dataTransfer.files);
    },
  };
}

interface ComposerTextareaProps extends Omit<ComponentProps<"textarea">, "onKeyDown" | "onPaste"> {
  onSend: () => void;
  onFiles?: TakeFiles;
}

/** A chat's message box: Enter sends, Shift+Enter is a new line, pasted files are attached. */
export function ComposerTextarea({ onSend, onFiles, ...props }: ComposerTextareaProps) {
  return (
    <textarea
      {...props}
      onKeyDown={(e) => {
        if (e.key === "Enter" && !e.shiftKey) {
          e.preventDefault();
          onSend();
        }
      }}
      onPaste={(e) => {
        // Files only when the paste carries no text: Word, Excel and OneNote put a picture beside it.
        const clip = e.clipboardData;
        if (onFiles && clip?.files?.length && !Array.from(clip.types ?? []).includes("text/plain")) {
          e.preventDefault();
          onFiles(clip.files);
        }
      }}
    />
  );
}
