"use client";

import { useMemo } from "react";
import { useViewRoute } from "@/hooks/use-view-route";
import { QueryProvider } from "@/lib/query/query-client";
import { ChatList } from "./chat-list";
import { goWith } from "./go";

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

function Assistant({ visible }: { visible: boolean }) {
  const { chat, project, navigate } = useViewRoute();
  const go = useMemo(() => goWith(navigate), [navigate]);

  return (
    <div className="flex h-full" hidden={!visible} data-testid="assistant-place">
      <div className="w-[232px] shrink-0 border-r border-border">
        <ChatList active={visible} open={{ chat, project }} go={go} onNewChat={() => go({})} />
      </div>
      <h1 className="sr-only">Assistant</h1>
    </div>
  );
}
