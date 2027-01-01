"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { useAppQueryClient } from "@/lib/query/query-client";
import { useDraftText, type Drafts } from "@/lib/assistant/drafts";
import { useAttachments } from "@/lib/assistant/files";
import { changeProject, useChats, useProjects } from "@/lib/assistant/queries";
import type { Project } from "@/lib/assistant/types";
import { when } from "@/lib/assistant/when";
import { Composer } from "./composer";
import { linkTo, type Go } from "./go";
import { CHAT_NAME } from "./names";
import { Notice } from "./notice";
import { ProjectFiles } from "./project-files";
import type { Start } from "./opening";

interface ProjectPageProps {
  projectId: string;
  active: boolean;
  drafts: Drafts;
  focus: number;
  go: Go;
  onStart: Start;
}

/** A project: its chats, and what the Assistant is told in every one of them. */
export function ProjectPage({ projectId, active, drafts, focus, go, onStart }: ProjectPageProps) {
  const projects = useProjects(active);
  const project = projects.data?.find((p) => p.id === projectId);
  const [text, setText] = useDraftText(drafts, projectId);
  const attachments = useAttachments(drafts, projectId);
  const [starting, setStarting] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const start = async (words: string) => {
    if (starting) return;
    setStarting(true);
    setProblem(null);
    const failure = await onStart(words, attachments.files);
    setStarting(false);
    setProblem(failure);
  };

  if (projects.isError && !projects.data) {
    return <Notice className="p-8" onRetry={() => void projects.refetch()}>This project could not be loaded.</Notice>;
  }
  // A list still being read again may have it in a moment: it was just made.
  if (!project && !projects.isFetching && projects.data) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center">
        <h1 className="text-lg font-medium">This project is not here</h1>
        <Button onClick={() => go({})} className="h-11 rounded-[9px]">New chat</Button>
      </div>
    );
  }
  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex w-full max-w-[1020px] flex-col gap-[30px] px-4 py-8 md:px-8 md:py-[52px]">
        <h1 className="break-words text-[28px] font-medium leading-[34px] tracking-[-0.02em]">{project?.name ?? "\u00a0"}</h1>
        <div className="space-y-2">
          <Composer
            rows={2}
            text={text}
            onText={setText}
            onSend={(words) => void start(words)}
            attachments={attachments}
            placeholder="Start a chat in this project"
            waiting={starting ? "Starting the chat" : null}
            focus={focus}
          />
          {(problem ?? attachments.problem) && <Notice>{problem ?? attachments.problem}</Notice>}
        </div>
        <div className="flex flex-wrap gap-x-14 gap-y-8">
          <ProjectChats projectId={projectId} active={active} go={go} />
          <div className="min-w-0 flex-[1_1_320px]">
            <ProjectFiles projectId={projectId} active={active} />
            {project && <Instructions key={project.id} project={project} />}
          </div>
        </div>
      </div>
    </div>
  );
}

function ProjectChats({ projectId, active, go }: { projectId: string; active: boolean; go: Go }) {
  const chats = useChats(active, { projectId });
  const rows = [...(chats.data ?? [])].sort((a, b) => b.lastMessageAt.localeCompare(a.lastMessageAt));
  return (
    <section className="min-w-0 flex-[1.3_1_420px]">
      <h2 className="mb-3 text-base font-semibold leading-[44px]">Chats</h2>
      {chats.isError ? (
        <Notice onRetry={() => void chats.refetch()}>This project&apos;s chats could not be loaded.</Notice>
      ) : chats.isPending ? (
        <div role="status" aria-label="Loading this project's chats" className="h-12 animate-pulse rounded-lg bg-muted" />
      ) : rows.length === 0 ? (
        <p className="border-t border-border py-3 text-sm text-muted-foreground">No chats yet.</p>
      ) : (
        <ul className="border-b border-border">
          {rows.map((chat) => (
            <li key={chat.id} className="border-t border-border">
              <a
                {...linkTo({ chat: chat.id }, go)}
                className="flex gap-3 rounded py-[13px] text-sm leading-[21px] hover:bg-accent/60 focus:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              >
                <span className="min-w-0 truncate">{chat.title || CHAT_NAME}</span>{" "}
                <span className="ml-auto shrink-0 text-[13px] text-muted-foreground">{when(chat.lastMessageAt)}</span>
              </a>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Instructions({ project }: { project: Project }) {
  const client = useAppQueryClient();
  const [text, setText] = useState(project.instructions);
  const [state, setState] = useState<"idle" | "saving" | "saved" | "failed">("idle");
  const changed = text !== project.instructions;

  const save = async () => {
    setState("saving");
    try {
      await changeProject(client, project.id, { instructions: text });
      setState("saved");
    } catch {
      setState("failed");
    }
  };
  return (
    <div className="space-y-2">
      <label className="flex flex-col gap-2 text-base font-semibold">
        How to work here
        <textarea
          rows={4}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setState("idle");
          }}
          placeholder="Anything the Assistant should know or do in every chat here"
          className="w-full rounded-[9px] border border-input bg-card p-3 text-base font-normal leading-[21px] placeholder:text-muted-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring md:text-sm"
        />
      </label>
      <div className="flex min-h-9 flex-wrap items-center gap-3">
        {changed && (
          <Button size="sm" variant="outline" className="h-9 bg-card" disabled={state === "saving"} onClick={() => void save()}>
            Save
          </Button>
        )}
        {!changed && state === "saved" && <span role="status" className="text-[13px] text-muted-foreground">Saved</span>}
        {state === "failed" && <Notice>Your words were not saved. They are still here.</Notice>}
      </div>
    </div>
  );
}
