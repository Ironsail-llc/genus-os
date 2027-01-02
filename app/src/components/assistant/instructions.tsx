"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { whyNot } from "@/lib/assistant/queries";
import { useAppQueryClient } from "@/lib/query/query-client";
import { Notice } from "./notice";

/** The most the server keeps (`robothor/assistant/store.py`). */
export const MOST_WORDS = 20_000;

export const TEXT_FIELD =
  "w-full rounded-[9px] border border-input bg-card p-3 text-base font-normal leading-[21px] placeholder:text-muted-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring md:text-sm";

/** Something the Assistant is always told, and a way to keep it. */
export function Instructions({ label, placeholder, saved, onSave }: {
  label: string;
  placeholder: string;
  saved: string;
  onSave: (words: string) => Promise<void>;
}) {
  const [text, setText] = useState(saved);
  const [state, setState] = useState<"idle" | "saving" | "saved">("idle");
  const [problem, setProblem] = useState<string | null>(null);
  const client = useAppQueryClient();
  const changed = text !== saved;

  const save = async () => {
    // As the server keeps it.
    const words = text.trim();
    setText(words);
    setState("saving");
    setProblem(null);
    try {
      await onSave(words);
      setState("saved");
    } catch (error) {
      setState("idle");
      setProblem(whyNot(client, error, "Your words were not saved. They are still here."));
    }
  };
  return (
    <div className="space-y-2">
      <label className="flex flex-col gap-2 text-base font-semibold">
        {label}
        <textarea
          rows={4}
          maxLength={MOST_WORDS}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setState("idle");
            setProblem(null);
          }}
          placeholder={placeholder}
          className={TEXT_FIELD}
        />
      </label>
      <div className="flex min-h-9 flex-wrap items-center gap-3">
        {(changed || state === "saving") && (
          <Button size="sm" variant="outline" className="h-9 bg-card" disabled={state === "saving"} onClick={() => void save()}>
            Save
          </Button>
        )}
        {!changed && state === "saved" && <span role="status" className="text-[13px] text-muted-foreground">Saved</span>}
        {problem && <Notice>{problem}</Notice>}
      </div>
    </div>
  );
}
