"use client";

import { useRef, useState } from "react";
import { Archive, ChevronLeft, Folder, Plug, Plus, Search, Trash2 } from "lucide-react";
import { flushSync } from "react-dom";
import { Button } from "@/components/ui/button";
import { useAppQueryClient } from "@/lib/query/query-client";
import { createProject } from "@/lib/assistant/api";
import { refreshProjects, useChats, useOpenProject, useProjects } from "@/lib/assistant/queries";
import type { Chat } from "@/lib/assistant/types";
import { groupChats } from "@/lib/assistant/when";
import { ChatSearch } from "./chat-search";
import { linkTo, type Go, type Target } from "./go";
import { ListRow, NameBox, ROW } from "./list-row";
import { CHAT_NAME } from "./names";
import { Notice } from "./notice";
import { useRowActions } from "./use-row-actions";

const HEADING = "mx-2.5 mb-1 mt-4 text-xs font-medium text-muted-foreground";

interface ChatListProps {
  active: boolean;
  open: Target;
  go: Go;
  onNewChat: () => void;
}

/** The person's projects and chats, and the ways to find, rename and put away. */
export function ChatList({ active, open, go, onNewChat }: ChatListProps) {
  const client = useAppQueryClient();
  const chats = useChats(active);
  const projects = useProjects(active);
  const [face, setFace] = useState<"chats" | "search" | "archive">("chats");
  const [naming, setNaming] = useState(false);
  const around = useOpenProject(open.chat);
  const newProjectButton = useRef<HTMLButtonElement>(null);
  const searchButton = useRef<HTMLButtonElement>(null);
  const newChatButton = useRef<HTMLButtonElement>(null);
  const actions = useRowActions({ open, go, rest: newChatButton });

  const makeProject = async (name: string | null, byKey: boolean) => {
    flushSync(() => setNaming(false));
    if (byKey) newProjectButton.current?.focus();
    if (!name) return;
    const making = createProject(name);
    if (!(await actions.attempt(making, "The project was not made."))) return;
    await refreshProjects(client);
    go({ project: (await making).id });
  };

  const loading = chats.isPending || projects.isPending;
  const groups = groupChats(chats.data ?? []);

  return (
    <nav aria-label="Your chats" className="flex h-full w-full flex-col gap-px overflow-hidden px-2.5 py-3.5">
      {face === "search" ? (
        <ChatSearch
          go={go}
          onClose={() => {
            flushSync(() => setFace("chats"));
            searchButton.current?.focus();
          }}
        />
      ) : (
        <>
          <div className="flex items-center gap-1.5">
            <Button ref={newChatButton} variant="outline" onClick={onNewChat} className="h-11 rounded-[9px] bg-card shadow-none">
              <Plus aria-hidden />
              New chat
            </Button>
            <button
              ref={searchButton}
              type="button"
              aria-label="Search your chats"
              onClick={() => setFace("search")}
              className="ml-auto flex size-11 items-center justify-center rounded-[9px] hover:bg-sidebar-accent/60 focus:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            >
              <Search aria-hidden className="size-[18px]" />
            </button>
          </div>
          {face === "archive" ? (
            <ArchivedChats active={active} onBack={() => setFace("chats")} onRestore={(chat) => void actions.restore(chat)} onDelete={actions.deleteChat} />
          ) : (
            <div className="-mx-1 min-h-0 flex-1 overflow-y-auto px-1 pb-2">
              {projects.isError ? (
                <Notice className="mx-2.5 mt-4" onRetry={() => void projects.refetch()}>Your projects could not be loaded.</Notice>
              ) : (
                projects.data && (
                  <section>
                    <div className="mt-3 flex items-center justify-between">
                      <h2 className="mx-2.5 text-xs font-medium text-muted-foreground">Projects</h2>
                      <button
                        ref={newProjectButton}
                        type="button"
                        aria-label="New project"
                        title="New project"
                        onClick={() => setNaming(true)}
                        className="mr-1 flex size-7 items-center justify-center rounded-md text-muted-foreground hover:bg-sidebar-accent/60 hover:text-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring [@media(pointer:coarse)]:size-11"
                      >
                        <Plus aria-hidden className="size-3.5" />
                      </button>
                    </div>
                    {naming && <NameBox label="Project name" onDone={(name, byKey) => void makeProject(name, byKey)} />}
                    {projects.data.map((project) => (
                      <ListRow
                        key={project.id}
                        name={project.name}
                        icon={<Folder aria-hidden />}
                        target={{ project: project.id }}
                        go={go}
                        current={open.project === project.id}
                        around={around === project.id}
                        onRename={(name) => actions.renameProject(project, name)}
                        onDelete={(from) => actions.deleteProject(project, from)}
                      />
                    ))}
                  </section>
                )
              )}
              {groups.map((group) => (
                <section key={group.label}>
                  <h2 className={HEADING}>{group.label}</h2>
                  {group.chats.map((chat) => (
                    <ListRow
                      key={chat.id}
                      name={chat.title || CHAT_NAME}
                      target={{ chat: chat.id }}
                      go={go}
                      current={open.chat === chat.id}
                      onRename={(title) => actions.renameChat(chat, title)}
                      move={{ projects: projects.data ?? [], onMove: (to) => void actions.move(chat, undefined, to) }}
                      onArchive={() => void actions.archive(chat)}
                      onDelete={(from) => actions.deleteChat(chat, from)}
                    />
                  ))}
                </section>
              ))}
              {chats.isError ? (
                <Notice className="mx-2.5 mt-4" onRetry={() => void chats.refetch()}>Your chats could not be loaded.</Notice>
              ) : loading ? (
                <ListLoading label="Loading your chats" />
              ) : (
                groups.length === 0 && !naming && (
                  <p className="mx-2.5 mt-4 text-[13px] text-muted-foreground">Your chats will be listed here.</p>
                )
              )}
            </div>
          )}
          <div className="mx-2.5">{actions.outcome}</div>
          {face === "chats" && (
            <button type="button" onClick={() => setFace("archive")} className={`${ROW} shrink-0 hover:bg-sidebar-accent/60`}>
              <Archive aria-hidden />
              Archived chats
            </button>
          )}
          <a
            {...linkTo({ accounts: true }, go)}
            aria-current={open.accounts ? "page" : undefined}
            className={`${ROW} shrink-0 ${open.accounts ? "bg-sidebar-accent font-semibold" : "hover:bg-sidebar-accent/60"}`}
          >
            <Plug aria-hidden />
            Your accounts
          </a>
        </>
      )}
      {actions.dialog}
    </nav>
  );
}

function ListLoading({ label }: { label: string }) {
  return (
    <div role="status" aria-label={label} className="mx-2.5 mt-5 space-y-4">
      {["w-28", "w-36", "w-24"].map((width) => (
        <div key={width} className={`h-3.5 animate-pulse rounded bg-muted ${width}`} />
      ))}
    </div>
  );
}

function ArchivedChats({ active, onBack, onRestore, onDelete }: {
  active: boolean;
  onBack: () => void;
  onRestore: (chat: Chat) => void;
  onDelete: (chat: Chat, from: HTMLElement) => void;
}) {
  const chats = useChats(active, { archived: true });
  return (
    <div className="-mx-1 min-h-0 flex-1 overflow-y-auto px-1 pt-3">
      <button type="button" autoFocus onClick={onBack} className={`${ROW} hover:bg-sidebar-accent/60`}>
        <ChevronLeft aria-hidden />
        Back to your chats
      </button>
      <h2 className={HEADING}>Archived</h2>
      {chats.isError ? (
        <Notice className="mx-2.5" onRetry={() => void chats.refetch()}>Your archived chats could not be loaded.</Notice>
      ) : chats.isPending ? (
        <ListLoading label="Loading archived chats" />
      ) : chats.data.length === 0 ? (
        <p className="mx-2.5 text-[13px] text-muted-foreground">Nothing is archived.</p>
      ) : (
        chats.data.map((chat) => (
          <div key={chat.id} className="flex items-center gap-2 pl-2.5 text-[13px]">
            <span className="min-w-0 flex-1 truncate">{chat.title || CHAT_NAME}</span>
            <Button size="sm" variant="ghost" aria-label={`Restore ${chat.title || CHAT_NAME}`} onClick={() => onRestore(chat)}>
              Restore
            </Button>
            <button
              type="button"
              aria-label={`Delete ${chat.title || CHAT_NAME}`}
              onClick={(e) => onDelete(chat, e.currentTarget)}
              className="-ml-1 flex size-8 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:text-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring [@media(pointer:coarse)]:size-11"
            >
              <Trash2 aria-hidden className="size-4" />
            </button>
          </div>
        ))
      )}
    </div>
  );
}
