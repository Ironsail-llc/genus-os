"use client";

import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { useAppQueryClient } from "@/lib/query/query-client";
import { useDraftText, type Drafts } from "@/lib/assistant/drafts";
import { useAttachments } from "@/lib/assistant/files";
import { changeProject, useChats, useProjects } from "@/lib/assistant/queries";
import { latestFirst, usedAt, when } from "@/lib/assistant/when";
import { Composer } from "./composer";
import { linkTo, type Go } from "./go";
import { NameBox } from "./list-row";
import { CHAT_NAME } from "./names";
import { Instructions } from "./instructions";
import { Notice } from "./notice";
import { ProjectFiles } from "./project-files";
import { RowMenu } from "./row-menu";
import type { Start } from "./opening";
import { useRowActions } from "./use-row-actions";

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
  const client = useAppQueryClient();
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
            active={active}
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
            {project && (
              <Instructions
                key={project.id}
                label="How to work here"
                placeholder="Anything the Assistant should know or do in every chat here"
                saved={project.instructions}
                onSave={(instructions) => changeProject(client, project.id, { instructions })}
              />
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function ProjectChats({ projectId, active, go }: { projectId: string; active: boolean; go: Go }) {
  const chats = useChats(active, { projectId });
  const projects = useProjects(active).data ?? [];
  const project = projects.find((p) => p.id === projectId);
  const heading = useRef<HTMLHeadingElement>(null);
  const actions = useRowActions({ open: { project: projectId }, go, rest: heading });
  const [renaming, setRenaming] = useState<string | null>(null);
  const rows = [...(chats.data ?? [])].sort(latestFirst);
  return (
    <section className="min-w-0 flex-[1.3_1_420px]">
      <h2 ref={heading} tabIndex={-1} className="mb-3 text-base font-semibold leading-[44px] focus:outline-none">Chats</h2>
      {chats.isError ? (
        <Notice onRetry={() => void chats.refetch()}>This project&apos;s chats could not be loaded.</Notice>
      ) : chats.isPending ? (
        <div role="status" aria-label="Loading this project's chats" className="h-12 animate-pulse rounded-lg bg-muted" />
      ) : rows.length === 0 ? (
        <p className="border-t border-border py-3 text-sm text-muted-foreground">No chats yet.</p>
      ) : (
        <ul className="border-b border-border">
          {rows.map((chat) => (
            <li key={chat.id} className="flex min-h-[47px] items-center gap-2 border-t border-border">
              {renaming === chat.id ? (
                <NameBox
                  label="New name"
                  initial={chat.title || CHAT_NAME}
                  onDone={(title) => {
                    setRenaming(null);
                    if (title) actions.renameChat(chat, title);
                  }}
                />
              ) : (
                <>
                  <a
                    {...linkTo({ chat: chat.id }, go)}
                    className="flex min-w-0 flex-1 gap-3 rounded py-[13px] text-sm leading-[21px] hover:bg-accent/60 focus:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                  >
                    <span className="min-w-0 truncate">{chat.title || CHAT_NAME}</span>{" "}
                    <span className="ml-auto shrink-0 text-[13px] text-muted-foreground">{when(usedAt(chat))}</span>
                  </a>
                  <RowMenu
                    name={chat.title || CHAT_NAME}
                    onRename={() => setRenaming(chat.id)}
                    move={{ projects, from: project, onMove: (to) => void actions.move(chat, project, to) }}
                    onArchive={() => void actions.archive(chat)}
                    onDelete={(from) => actions.deleteChat(chat, from)}
                  />
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {actions.outcome}
      {actions.dialog}
    </section>
  );
}
