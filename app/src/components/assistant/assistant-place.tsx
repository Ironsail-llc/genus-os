"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useViewRoute } from "@/hooks/use-view-route";
import { createChat } from "@/lib/assistant/api";
import type { Drafts } from "@/lib/assistant/drafts";
import { refreshChats } from "@/lib/assistant/queries";
import { sendOrKeep } from "@/lib/assistant/use-conversation";
import { notSent } from "@/lib/assistant/words";
import { QueryProvider, useAppQueryClient } from "@/lib/query/query-client";
import { ChatList } from "./chat-list";
import { Conversation } from "./conversation";
import { goWith, type Target } from "./go";
import { Opening, OPENING } from "./opening";
import { ProjectPage } from "./project-page";

/**
 * The Assistant: the signed-in person's own chats and projects. What is open is
 * in the address (`?v=assistant&chat=`, `&project=`).
 */
export function AssistantPlace({ visible }: { visible: boolean }) {
  return (
    <QueryProvider>
      <Assistant visible={visible} />
    </QueryProvider>
  );
}

const keyOf = ({ chat, project }: Target) => chat ?? project ?? OPENING;

function Assistant({ visible }: { visible: boolean }) {
  const client = useAppQueryClient();
  const { place, chat, project, navigate } = useViewRoute();
  const go = useMemo(() => goWith(navigate), [navigate]);
  const [drafts] = useState<Drafts>(() => new Map());
  // Which screen's message box was last given the focus, and how often.
  const [focus, setFocus] = useState({ key: "", times: 0 });
  const giveFocus = (key: string) => setFocus((was) => ({ key, times: was.times + 1 }));
  const focusOf = (key: string) => (focus.key === key ? focus.times : 0);

  const here = place === "assistant" ? keyOf({ chat, project }) : "";
  const showing = useRef(here);
  useEffect(() => {
    showing.current = here;
  });

  const newChat = () => {
    go({});
    giveFocus(OPENING);
  };

  /** Starts a chat with its first message. Somebody who has moved on by then stays where they are. */
  const start = (from: Target) => async (text: string): Promise<string | null> => {
    const origin = keyOf(from);
    let id: string;
    try {
      id = (await createChat(from.project)).id;
    } catch (error) {
      return notSent(error);
    }
    drafts.delete(origin);
    // Refused or not, the chat exists and holds the words: it is where to go on.
    await sendOrKeep(client, drafts, id, text);
    void refreshChats(client);
    if (showing.current === origin) {
      go({ chat: id });
      giveFocus(id);
    }
    return null;
  };

  return (
    <div className="flex h-full" hidden={!visible} data-testid="assistant-place">
      <div className="w-[232px] shrink-0 border-r border-border">
        <ChatList active={visible} open={{ chat, project }} go={go} onNewChat={newChat} />
      </div>
      <section aria-label={project ? "Project" : "Conversation"} className="min-w-0 flex-1">
        {chat ? (
          <Conversation
            key={chat}
            chatId={chat}
            active={visible}
            drafts={drafts}
            focus={focusOf(chat)}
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
