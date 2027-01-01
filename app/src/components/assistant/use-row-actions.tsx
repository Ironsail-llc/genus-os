"use client";

import { useState, type ReactNode, type RefObject } from "react";
import { useStableCallback } from "@/components/chat/use-stable-callback";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { AssistantError } from "@/lib/assistant/api";
import { changeChat, changeProject, removeChat, removeProject, whyNot } from "@/lib/assistant/queries";
import type { Chat, Project } from "@/lib/assistant/types";
import { useAppQueryClient } from "@/lib/query/query-client";
import type { Go, Target } from "./go";
import { CHAT_NAME } from "./names";
import { Notice } from "./notice";

interface Deletion {
  name: string;
  /** What goes with it, and what does not. */
  says: string;
  work: () => Promise<void>;
  from: HTMLElement | null;
}

const nameOf = (chat: Chat) => chat.title || CHAT_NAME;

/** What the menus of chats and projects do, and how it went. */
export function useRowActions({ open, go, rest }: {
  open: Target;
  go: Go;
  /** Takes the focus when the row it was on is gone. */
  rest?: RefObject<HTMLElement | null>;
}) {
  const client = useAppQueryClient();
  const [problem, setProblem] = useState<string | null>(null);
  const [did, setDid] = useState<{ words: string; undo: () => Promise<unknown> } | null>(null);
  const [deletion, setDeletion] = useState<Deletion | null>(null);
  /** To the opening screen, for somebody still looking at what has gone. */
  const leave = useStableCallback((gone: Target) => {
    if ((gone.chat && gone.chat === open.chat) || (gone.project && gone.project === open.project)) go({});
  });

  const attempt = async (work: Promise<unknown>, failure: string) => {
    setProblem(null);
    try {
      await work;
      return true;
    } catch (error) {
      const why = error instanceof AssistantError && error.status === 403 ? error.said : null;
      setProblem(whyNot(client, error, why ? `${failure} ${why}` : failure));
      return false;
    }
  };
  const change = async (chat: Chat, to: Parameters<typeof changeChat>[2], failure: string, words: string, back: Parameters<typeof changeChat>[2]) => {
    if (!(await attempt(changeChat(client, chat.id, to), failure))) return false;
    setDid({ words, undo: () => changeChat(client, chat.id, back) });
    return true;
  };
  const undo = async () => {
    if (did && (await attempt(did.undo(), "That could not be undone."))) setDid(null);
  };

  return {
    attempt,
    renameChat: (chat: Chat, title: string) => void attempt(changeChat(client, chat.id, { title }), "The name was not changed."),
    renameProject: (project: Project, name: string) =>
      void attempt(changeProject(client, project.id, { name }), "The name was not changed."),
    archive: async (chat: Chat) => {
      if (await change(chat, { archived: true }, "The chat was not archived.", `Archived ${nameOf(chat)}.`, { archived: false })) leave({ chat: chat.id });
    },
    restore: async (chat: Chat) => {
      if (await attempt(changeChat(client, chat.id, { archived: false }), "The chat was not restored.")) setDid(null);
    },
    move: (chat: Chat, from: Project | undefined, to: Project | null) =>
      change(
        chat,
        { projectId: to?.id ?? null },
        "The chat was not moved.",
        to ? `Moved ${nameOf(chat)} to ${to.name}.` : `Took ${nameOf(chat)} out of ${from?.name}.`,
        { projectId: from?.id ?? null },
      ),
    deleteChat: (chat: Chat, from: HTMLElement | null) =>
      setDeletion({
        name: nameOf(chat),
        says: "Its messages and files are deleted with it.",
        work: () => removeChat(client, chat.id, () => leave({ chat: chat.id })),
        from,
      }),
    deleteProject: (project: Project, from: HTMLElement | null) =>
      setDeletion({
        name: project.name,
        says: "Its files and instructions are deleted with it. Its chats stay, outside any project.",
        work: () => removeProject(client, project.id, () => leave({ project: project.id })),
        from,
      }),
    /** What went wrong, or can be undone. */
    outcome: (
      <>
        {problem && <Notice className="my-1">{problem}</Notice>}
        {did && (
          <p role="status" className="my-1 flex items-center gap-2 text-[13px] text-muted-foreground">
            <span className="min-w-0 break-words">{did.words}</span>
            <button
              type="button"
              onClick={() => void undo()}
              className="min-h-9 shrink-0 rounded font-medium text-foreground underline underline-offset-2 focus:outline-none focus-visible:ring-1 focus-visible:ring-ring [@media(pointer:coarse)]:min-h-11"
            >
              Undo
            </button>
          </p>
        )}
      </>
    ) satisfies ReactNode,
    dialog: deletion && (
      <ConfirmDelete
        key={deletion.name}
        {...deletion}
        rest={rest}
        onClose={(gone) => {
          // An offer to undo may be about what has just gone.
          if (gone) setDid(null);
          setDeletion(null);
        }}
      />
    ),
  };
}

function ConfirmDelete({ name, says, work, from, rest, onClose }: Deletion & {
  rest?: RefObject<HTMLElement | null>;
  onClose: (gone: boolean) => void;
}) {
  const [state, setState] = useState<"asking" | "deleting">("asking");
  const [problem, setProblem] = useState<string | null>(null);
  const client = useAppQueryClient();
  const remove = async () => {
    setState("deleting");
    setProblem(null);
    try {
      await work();
      onClose(true);
    } catch (error) {
      setState("asking");
      setProblem(whyNot(client, error, `${name} was not deleted.`));
    }
  };
  return (
    <Dialog open onOpenChange={(open) => !open && state !== "deleting" && onClose(false)}>
      <DialogContent
        role="alertdialog"
        showCloseButton={false}
        className="bg-card"
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          (from?.isConnected ? from : rest?.current)?.focus();
        }}
      >
        <DialogTitle className="min-w-0 break-words leading-6">Delete {name}?</DialogTitle>
        <DialogDescription>{says} This cannot be undone.</DialogDescription>
        {problem && <Notice>{problem}</Notice>}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" autoFocus disabled={state === "deleting"} onClick={() => onClose(false)} className="h-11 rounded-[9px]">
            Cancel
          </Button>
          <Button variant="destructive" disabled={state === "deleting"} onClick={() => void remove()} className="h-11 rounded-[9px] px-4">
            Delete
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
