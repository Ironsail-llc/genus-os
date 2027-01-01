"use client";

import { useState } from "react";
import { Pencil, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { notKept, keepPrompt, removePrompt, usePrompts } from "@/lib/assistant/prompts";
import { whyNot } from "@/lib/assistant/queries";
import type { Prompt } from "@/lib/assistant/types";
import { useAppQueryClient } from "@/lib/query/query-client";
import { MOST_WORDS, TEXT_FIELD } from "./instructions";
import { Notice } from "./notice";

const ICON_BUTTON =
  "flex size-9 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:text-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring [@media(pointer:coarse)]:size-11";

/** The person's own prompts: make, change, delete. */
export function SavedPrompts({ active }: { active: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <Dialog open={open && active} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <button
          type="button"
          className="min-h-9 rounded text-[13px] text-muted-foreground hover:text-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring [@media(pointer:coarse)]:min-h-11"
        >
          Saved prompts
        </button>
      </DialogTrigger>
      <DialogContent className="max-h-[85dvh] overflow-y-auto bg-card">
        <DialogTitle>Saved prompts</DialogTitle>
        <DialogDescription>Words you use often. They are offered where you start a chat.</DialogDescription>
        <Prompts />
      </DialogContent>
    </Dialog>
  );
}

function Prompts() {
  const client = useAppQueryClient();
  const prompts = usePrompts(true);
  const [editing, setEditing] = useState<Partial<Prompt> | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  const remove = async (prompt: Prompt) => {
    setProblem(null);
    try {
      await removePrompt(client, prompt.id);
    } catch (error) {
      setProblem(whyNot(client, error, `${prompt.title} was not deleted.`));
    }
    setDeleting(null);
  };

  if (editing) return <PromptForm prompt={editing} onDone={() => setEditing(null)} />;
  if (prompts.isError) return <Notice onRetry={() => void prompts.refetch()}>Your prompts could not be loaded.</Notice>;
  if (prompts.isPending) return <div role="status" aria-label="Loading your prompts" className="h-11 animate-pulse rounded-lg bg-muted" />;
  return (
    <div className="min-w-0 space-y-3">
      {prompts.data.length === 0 ? (
        <p className="border-t border-border py-3 text-sm text-muted-foreground">Nothing saved yet.</p>
      ) : (
        <ul className="border-b border-border text-sm">
          {prompts.data.map((prompt) => (
            <li key={prompt.id} className="flex min-h-[52px] items-center gap-1 border-t border-border">
              <span className="min-w-0 flex-1 truncate">{prompt.title}</span>
              {deleting === prompt.id ? (
                <>
                  <Button size="sm" variant="ghost" autoFocus onClick={() => setDeleting(null)}>Keep</Button>
                  <Button size="sm" variant="destructive" onClick={() => void remove(prompt)}>Delete</Button>
                </>
              ) : (
                <>
                  <button type="button" aria-label={`Change ${prompt.title}`} onClick={() => setEditing(prompt)} className={ICON_BUTTON}>
                    <Pencil aria-hidden className="size-4" />
                  </button>
                  <button type="button" aria-label={`Delete ${prompt.title}`} onClick={() => setDeleting(prompt.id)} className={ICON_BUTTON}>
                    <Trash2 aria-hidden className="size-4" />
                  </button>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {problem && <Notice>{problem}</Notice>}
      <Button variant="outline" onClick={() => setEditing({})} className="h-11 rounded-[9px] bg-card">
        <Plus aria-hidden />
        New prompt
      </Button>
    </div>
  );
}

function PromptForm({ prompt, onDone }: { prompt: Partial<Prompt>; onDone: () => void }) {
  const client = useAppQueryClient();
  const [title, setTitle] = useState(prompt.title ?? "");
  const [body, setBody] = useState(prompt.body ?? "");
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const save = async () => {
    setSaving(true);
    setProblem(null);
    try {
      await keepPrompt(client, { id: prompt.id, title: title.trim(), body });
      onDone();
    } catch (error) {
      setProblem(notKept(client, error));
      setSaving(false);
    }
  };
  return (
    <form
      className="min-w-0 space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <label className="flex flex-col gap-1.5 text-sm font-medium">
        Name
        <input autoFocus maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} className={`${TEXT_FIELD} min-h-11 py-0`} />
      </label>
      <label className="flex flex-col gap-1.5 text-sm font-medium">
        What it puts in the message box
        <textarea rows={5} maxLength={MOST_WORDS} value={body} onChange={(e) => setBody(e.target.value)} className={TEXT_FIELD} />
      </label>
      {problem && <Notice>{problem}</Notice>}
      <div className="flex justify-end gap-2">
        <Button type="button" variant="ghost" onClick={onDone} className="h-11 rounded-[9px]">Back</Button>
        <Button type="submit" disabled={saving || !title.trim() || !body.trim()} className="h-11 rounded-[9px] px-4">Save</Button>
      </div>
    </form>
  );
}
