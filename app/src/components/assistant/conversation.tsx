"use client";

import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { usePinnedScroll } from "@/components/chat/use-pinned-scroll";
import { useStableCallback } from "@/components/chat/use-stable-callback";
import { cn } from "@/lib/utils";
import { useAppQueryClient } from "@/lib/query/query-client";
import { FetchRefused } from "@/lib/query/fetch-refused";
import { useDraft, useDraftText, type Drafts } from "@/lib/assistant/drafts";
import { useAttachments, type AttachedFile } from "@/lib/assistant/files";
import { handOffFrom } from "@/lib/assistant/handoff";
import { failedAnswer, sendAgain, sendOrKeep, useConversation } from "@/lib/assistant/use-conversation";
import type { SheetItem } from "@/lib/assistant/types";
import { MODEL_BUSY } from "@/lib/assistant/words";
import { Composer } from "./composer";
import { LiveRow, MessageRow } from "./message";
import { CHAT_NAME } from "./names";
import { Notice } from "./notice";
import { ItemSheet } from "./sheet";
import { SHEETS } from "./sheet-kinds";

/** As in the sheet's own classes. */
const ROOM_FOR_BOTH = 860;
const COLUMN = "mx-auto w-full max-w-[760px]";

interface ConversationProps {
  chatId: string;
  active: boolean;
  drafts: Drafts;
  focus: number;
  title: string | null;
  /** The screen around it already names the chat. */
  titled: boolean;
  onNewChat: () => void;
}

/** One chat. Give it the chat's id as its key: nothing in it outlives a switch. */
export function Conversation({ chatId, active, drafts, focus, title, titled, onNewChat }: ConversationProps) {
  const client = useAppQueryClient();
  const [open, setOpen] = useState<{ id: string; byPerson: boolean; own?: SheetItem } | null>(null);
  const root = useRef<HTMLDivElement>(null);
  // Focus asked for from inside this screen, on top of what the place asks for.
  const [asks, setAsks] = useState(0);
  /** Whether an open sheet hides the chat: on a phone, or with too little room to stand beside it. */
  const sheetCovers = () => {
    const room = root.current?.clientWidth ?? 0;
    return titled || (room > 0 && room < ROOM_FOR_BOTH);
  };
  const { query, messages, live, answering, finished, reconnecting, refused, asking, retry, notAsked, follow, stop, loadEarlier } = useConversation(chatId, active, (answer) => {
    const made = answer.items?.findLast((item) => SHEETS[item.kind]?.opensItself);
    // One that would hide the answer waits to be opened.
    if (made && !sheetCovers()) setOpen({ id: made.id, byPerson: false });
  });
  const [text, setText] = useDraftText(drafts, chatId);
  const attachments = useAttachments(drafts, chatId);
  const { problem = null, sending = false } = useDraft(drafts, chatId) ?? {};
  const [notStopped, setNotStopped] = useState(false);
  const [sentCount, setSentCount] = useState(0);

  const [earlier, setEarlier] = useState<"idle" | "loading" | "failed">("idle");
  const { containerRef, onScroll } = usePinnedScroll<HTMLDivElement>([messages, live], sentCount, true);

  /** `again`: asked from an answer, so what is in the box stays there. */
  const send = async (words: string, files: AttachedFile[], again = false) => {
    if (sending || asking || answering) return;
    setNotStopped(false);
    setSentCount((n) => n + 1);
    if (await (again ? sendAgain : sendOrKeep)(client, drafts, chatId, words, files)) follow();
  };
  const showEarlier = async () => {
    setEarlier("loading");
    try {
      await loadEarlier();
      setEarlier("idle");
    } catch {
      setEarlier("failed");
    }
  };
  const halt = async () => {
    setNotStopped(false);
    try {
      await stop();
    } catch {
      setNotStopped(true);
    }
  };
  const trouble = problem ?? notAsked ?? (notStopped ? "The answer could not be stopped." : attachments.problem);
  const failed = failedAnswer(messages);
  const openItem = useStableCallback((made: SheetItem) => setOpen({ id: made.id, byPerson: true }));
  const askAgain = useStableCallback(() => {
    if (typeof failed?.id === "number") {
      if (sending || asking || answering) return;
      setNotStopped(false);
      setSentCount((n) => n + 1);
      return void retry(failed.id);
    }
    // Nothing is stored to take the place of.
    const last = messages.findLast((m) => m.role === "user");
    if (last) void send(last.content, last.files ?? [], true);
  });

  if (query.isError && !query.data) {
    return query.error instanceof FetchRefused && query.error.status === 404 ? (
      <Missing titled={titled} onNewChat={onNewChat} />
    ) : (
      <div className={`${COLUMN} p-6`}>
        <Notice onRetry={() => void query.refetch()}>This chat could not be loaded.</Notice>
      </div>
    );
  }
  // Gone since it was opened: what is still held is not shown as if it were there.
  if (query.error instanceof FetchRefused && query.error.status === 404) return <Missing titled={titled} onNewChat={onNewChat} />;

  const item = open && (open.own ?? messages.flatMap((m) => m.items ?? []).find((i) => i.id === open.id));
  const closeSheet = () => {
    setOpen(null);
    // To the card it came from; a sheet nobody asked for has taken no focus.
    if (open?.byPerson) root.current?.querySelector<HTMLElement>(`[data-item="${CSS.escape(open.id)}"]`)?.focus();
  };
  return (
    <div ref={root} className="@container relative flex h-full">
      <div className={cn("flex min-w-0 flex-[1_1_380px] flex-col", item && !titled && "@max-[860px]:invisible")}>
        <div ref={containerRef} onScroll={onScroll} className="min-h-0 flex-1 overflow-y-auto px-4 pt-6 md:px-6">
          <div className={`${COLUMN} flex flex-col gap-4 pb-6 text-[15px] leading-[22px] md:text-sm md:leading-[21px]`}>
            {!titled && <h1 className="truncate text-[15px] font-semibold">{title || CHAT_NAME}</h1>}
            {query.isPending && (
              <div role="status" aria-label="Loading this chat" className="space-y-4 pt-2">
                <div className="ml-auto h-11 w-2/5 animate-pulse rounded-[14px] bg-muted" />
                <div className="h-4 w-4/5 animate-pulse rounded bg-muted" />
                <div className="h-4 w-3/5 animate-pulse rounded bg-muted" />
              </div>
            )}
            {query.data?.hasMore && (
              <button
                type="button"
                disabled={earlier === "loading"}
                onClick={() => void showEarlier()}
                className="min-h-9 self-center rounded text-[13px] text-muted-foreground hover:text-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              >
                {earlier === "loading" ? "Loading earlier messages" : "Show earlier messages"}
              </button>
            )}
            {earlier === "failed" && <Notice className="self-center">Earlier messages could not be loaded.</Notice>}
            {messages.map((message) => (
              <MessageRow
                key={message.id}
                message={message}
                openId={message.items?.some((i) => i.id === item?.id) ? item!.id : null}
                onOpen={openItem}
                onAskAgain={message === failed && !answering ? askAgain : undefined}
              />
            ))}
            {live && <LiveRow answer={live} reconnecting={reconnecting} />}
            {refused && <Notice onRetry={follow}>You are signed out. Sign in again to see the answer.</Notice>}
            <p role="status" className="sr-only">{live?.waiting ? MODEL_BUSY : finished && "Answer finished"}</p>
          </div>
        </div>
        <div className="shrink-0 px-3 pb-3 md:px-6 md:pb-[18px]">
          <div className={`${COLUMN} space-y-2`}>
            {trouble && <Notice>{trouble}</Notice>}
            <Composer
              active={active}
              rows={1}
              text={text}
              onText={setText}
              onSend={(words) => void send(words, attachments.files)}
              attachments={attachments}
              placeholder={item ? "Ask for a change" : "Ask anything"}
              onStop={answering ? () => void halt() : undefined}
              waiting={answering ? "You can send this when the answer is finished" : sending || asking || !query.data ? "One moment" : null}
              focus={focus + asks}
            />
          </div>
        </div>
      </div>
      {item && Object.hasOwn(SHEETS, item.kind) && (
        <ItemSheet
          key={item.id}
          chatId={chatId}
          item={item}
          phone={titled}
          takeFocus={open.byPerson}
          onClose={closeSheet}
          onHandOff={
            item.kind === "handoff" ? undefined : () => setOpen({ id: open.id, byPerson: true, own: handOffFrom(item) })
          }
          onAskForChange={() => {
            if (sheetCovers()) setOpen(null);
            setAsks((n) => n + 1);
          }}
        />
      )}
    </div>
  );
}

/** The same words for a chat that is gone, never was, or is somebody else's. */
function Missing({ titled, onNewChat }: { titled: boolean; onNewChat: () => void }) {
  const Heading = titled ? "h2" : "h1";
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center">
      <Heading className="text-lg font-medium">This chat is not here</Heading>
      <p className="max-w-[44ch] text-sm text-muted-foreground">
        It may have been deleted, or the link may belong to somebody else. Nobody can open another person&apos;s chats.
      </p>
      <Button onClick={onNewChat} className="h-11 rounded-[9px]">New chat</Button>
    </div>
  );
}
