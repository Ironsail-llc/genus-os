"use client";

import { useState } from "react";
import { useSession } from "next-auth/react";
import { useQuery } from "@tanstack/react-query";
import { Lock } from "lucide-react";
import { useAppQueryClient } from "@/lib/query/query-client";
import { fetchPrompts } from "@/lib/assistant/api";
import { useDraftText, type Drafts } from "@/lib/assistant/drafts";
import { useAttachments, type AttachedFile } from "@/lib/assistant/files";
import type { Prompt } from "@/lib/assistant/types";
import { Composer } from "./composer";
import { Notice } from "./notice";

/** Offered until the person has prompts of their own. Each needs nothing but its text. */
const STARTERS: Array<Prompt & { hint: string }> = [
  { id: "reply", title: "Draft a reply to this email", body: "Draft a reply to this email: ", hint: "Paste the email" },
  { id: "notes", title: "Turn these notes into a list of things to do", body: "Turn these notes into a list of things to do: ", hint: "Paste the notes" },
  { id: "table", title: "Put this into a table", body: "Put this into a table: ", hint: "Paste the text" },
];

export const OPENING = "opening";

/** Start a chat; the reason when that failed. */
export type Start = (text: string, files: AttachedFile[]) => Promise<string | null>;

/** What the Assistant shows before a chat is open. */
export function Opening({ active, drafts, focus, onFocus, onStart }: {
  active: boolean;
  drafts: Drafts;
  focus: number;
  onFocus: () => void;
  onStart: Start;
}) {
  const [text, setText] = useDraftText(drafts, OPENING);
  const attachments = useAttachments(drafts, OPENING);
  const [starting, setStarting] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const firstName = useSession().data?.user?.name?.trim().split(/\s+/)[0];
  const saved = useQuery(
    { queryKey: ["assistant", "prompts"], queryFn: ({ signal }) => fetchPrompts(signal), enabled: active, staleTime: 300_000 },
    useAppQueryClient(),
  );
  // Not there yet, none saved or not readable: the starters do.
  const prompts: Array<Prompt & { hint?: string }> = saved.data?.length ? saved.data.slice(0, 3) : saved.isPending ? [] : STARTERS;

  const start = async (words: string) => {
    if (starting) return;
    setStarting(true);
    setProblem(null);
    const failure = await onStart(words, attachments.files);
    setStarting(false);
    setProblem(failure);
  };

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex w-full max-w-[720px] flex-col gap-[26px] px-4 pb-10 pt-[clamp(32px,16vh,148px)] md:px-7">
        <h1 className="text-balance text-[28px] font-medium leading-[34px] tracking-[-0.025em] md:text-[34px] md:leading-10">
          {firstName ? `What do you need done, ${firstName}?` : "What do you need done?"}
        </h1>
        <div className="space-y-2">
          <Composer
            large
            rows={3}
            text={text}
            onText={setText}
            onSend={(words) => void start(words)}
            attachments={attachments}
            placeholder="Ask a question, hand over a job, or drop in a file"
            waiting={starting ? "Starting the chat" : null}
            focus={focus}
          />
          {(problem ?? attachments.problem) && <Notice>{problem ?? attachments.problem}</Notice>}
        </div>
        <ul className="min-h-[157px] border-b border-border">
          {prompts.map((prompt) => (
            <li key={prompt.id} className="border-t border-border">
              <button
                type="button"
                onClick={() => {
                  setText(prompt.body);
                  onFocus();
                }}
                className="flex min-h-[52px] w-full flex-wrap items-baseline gap-x-3.5 gap-y-0.5 rounded px-1 py-3.5 text-left text-[15px] leading-[22px] hover:bg-accent/60 focus:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              >
                <span className="min-w-0 flex-[1_1_240px]">{prompt.title}</span>
                {prompt.hint && <span className="text-[13px] text-muted-foreground">{prompt.hint}</span>}
              </button>
            </li>
          ))}
        </ul>
        <p className="flex items-center gap-2 text-[13px] text-muted-foreground">
          <Lock aria-hidden className="size-3.5 shrink-0" />
          Only you can open your chats.
        </p>
      </div>
    </div>
  );
}
