"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useSession } from "next-auth/react";
import { Menu, Plus } from "lucide-react";
import { visiblePlaces } from "@/components/layout/nav-config";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { useIsMobile } from "@/hooks/use-mobile";
import { useViewRoute } from "@/hooks/use-view-route";
import { createChat } from "@/lib/assistant/api";
import { Drafts, redraft } from "@/lib/assistant/drafts";
import type { AttachedFile } from "@/lib/assistant/files";
import { refreshChats, useOpenTitle } from "@/lib/assistant/queries";
import { sendOrKeep } from "@/lib/assistant/use-conversation";
import { notSent } from "@/lib/assistant/words";
import { QueryProvider, useAppQueryClient } from "@/lib/query/query-client";
import { AccountsPage } from "./accounts-page";
import { ChatList } from "./chat-list";
import { Conversation } from "./conversation";
import { goWith, type Go, type Target } from "./go";
import { CHAT_NAME } from "./names";
import { Opening, OPENING } from "./opening";
import { ProjectPage } from "./project-page";

/**
 * The Assistant: the signed-in person's own chats and projects. What is open is
 * in the address (`?v=assistant&chat=`, `&project=`).
 */
export function AssistantPlace({ visible }: { visible: boolean }) {
  const { data, status } = useSession();
  // Until the role is known nothing is asked for.
  if (status === "loading") return null;
  if (!visiblePlaces(data?.role).some((p) => p.id === "assistant")) {
    return <p hidden={!visible} className="p-8 text-sm text-muted-foreground">The Assistant is not available for your role.</p>;
  }
  return (
    <QueryProvider>
      <Assistant visible={visible} />
    </QueryProvider>
  );
}

const BAR_BUTTON =
  "flex size-11 shrink-0 items-center justify-center rounded-[9px] hover:bg-accent focus:outline-none focus-visible:ring-1 focus-visible:ring-ring";

const keyOf = ({ chat, project, accounts }: Target) => chat ?? project ?? (accounts ? "accounts" : OPENING);

function Assistant({ visible }: { visible: boolean }) {
  const client = useAppQueryClient();
  const { place, chat, project, accounts, navigate } = useViewRoute();
  const go = useMemo(() => goWith(navigate), [navigate]);
  const [drafts] = useState(() => new Drafts());
  // Which screen's message box was last given the focus, and how often.
  const [focus, setFocus] = useState({ key: "", times: 0 });
  const giveFocus = (key: string) => setFocus((was) => ({ key, times: was.times + 1 }));
  const focusOf = (key: string) => (focus.key === key ? focus.times : 0);

  const here = place === "assistant" ? keyOf({ chat, project, accounts }) : "";
  const showing = useRef(here);
  useEffect(() => {
    showing.current = here;
  });

  const phone = useIsMobile();
  const title = useOpenTitle(chat);
  const [listOpen, setListOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const chosen = useRef(false);
  /** A choice made in the list over a phone's screen closes it. */
  const goAndClose: Go = (target) => {
    chosen.current = true;
    setListOpen(false);
    go(target);
  };

  const newChat = () => {
    chosen.current = true;
    setListOpen(false);
    go({});
    giveFocus(OPENING);
  };

  /** Starts a chat with its first message. Somebody who has moved on by then stays where they are. */
  const start = (from: Target) => async (text: string, files: AttachedFile[]): Promise<string | null> => {
    const origin = keyOf(from);
    let id: string;
    try {
      id = (await createChat(from.project)).id;
    } catch (error) {
      return notSent(error);
    }
    const since = drafts.get(origin);
    // A file still on its way up arrives where it was added.
    drafts.set(origin, { text: "", adding: since?.adding });
    // Refused or not, the chat exists and holds the words: it is where to go on.
    // That is known once it was sent or refused, or while nobody can say which.
    const sent = new Promise<void>((known) => void sendOrKeep(client, drafts, id, text, files, known).then(() => known()));
    // So is anything typed or added while it was being made.
    const typed = since?.text.trim() ?? "";
    redraft(drafts, id, {
      text: typed.startsWith(text) ? typed.slice(text.length).trimStart() : typed,
      files: since?.files?.filter((f) => !files.some((s) => s.id === f.id)),
    });
    await sent;
    void refreshChats(client);
    if (showing.current === origin) {
      go({ chat: id });
      giveFocus(id);
    }
    return null;
  };

  const list = <ChatList active={visible} open={{ chat, project, accounts }} go={phone ? goAndClose : go} onNewChat={newChat} />;

  return (
    <div className="flex h-full flex-col bg-background md:flex-row" hidden={!visible} data-testid="assistant-place">
      {phone ? (
        <header className="flex shrink-0 items-center gap-1 border-b border-border p-2">
          <button ref={menuButton} type="button" aria-label="Your chats" onClick={() => setListOpen(true)} className={BAR_BUTTON}>
            <Menu aria-hidden className="size-5" />
          </button>
          {chat && <h1 className="min-w-0 truncate text-base font-semibold">{title || CHAT_NAME}</h1>}
          <button type="button" aria-label="New chat" onClick={newChat} className={`${BAR_BUTTON} ml-auto`}>
            <Plus aria-hidden className="size-5" />
          </button>
          <Sheet open={listOpen && visible} onOpenChange={setListOpen}>
            <SheetContent
              side="left"
              showCloseButton={false}
              className="w-[min(320px,85vw)] gap-0"
              onOpenAutoFocus={() => {
                chosen.current = false;
              }}
              onCloseAutoFocus={(e) => {
                e.preventDefault();
                // Closed without a choice: back to where it was opened from.
                if (!chosen.current) menuButton.current?.focus();
              }}
            >
              <SheetTitle className="sr-only">Your chats</SheetTitle>
              <SheetDescription className="sr-only">Open, search, rename or archive a chat</SheetDescription>
              {list}
            </SheetContent>
          </Sheet>
        </header>
      ) : (
        <div className="w-[232px] shrink-0 border-r border-border">{list}</div>
      )}
      <section aria-label={accounts ? "Your accounts" : project ? "Project" : "Conversation"} className="min-h-0 min-w-0 flex-1">
        {accounts ? (
          <AccountsPage active={visible} />
        ) : chat ? (
          <Conversation
            key={chat}
            chatId={chat}
            active={visible}
            drafts={drafts}
            focus={focusOf(chat)}
            title={title}
            titled={phone}
            onNewChat={newChat}
          />
        ) : project ? (
          <ProjectPage
            key={project}
            projectId={project}
            active={visible}
            drafts={drafts}
            focus={focusOf(project)}
            go={go}
            onStart={start({ project })}
          />
        ) : (
          <Opening
            key={OPENING}
            active={visible}
            drafts={drafts}
            focus={focusOf(OPENING)}
            onFocus={() => giveFocus(OPENING)}
            onStart={start({})}
          />
        )}
      </section>
    </div>
  );
}
