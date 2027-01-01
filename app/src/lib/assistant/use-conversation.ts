"use client";

/**
 * One chat: what was said, and the answer being written.
 *
 * Everything is held under the chat's own id, and a screen holds one chat at a
 * time, so a reply that arrives late lands in the chat it belongs to. The
 * server keeps writing whether or not anybody reads: leaving closes the stream
 * and coming back opens it again, from the answer's first word.
 */
import { useEffect, useState } from "react";
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { useStableCallback } from "@/components/chat/use-stable-callback";
import { useAppQueryClient } from "@/lib/query/query-client";
import { AssistantError, fetchMessages, readAnswer, sendMessage, stopAnswer } from "./api";
import type { Drafts } from "./drafts";
import { chatKey, chatQuery, refreshChats } from "./queries";
import type { ChatDetail, Message, SheetItem, Step } from "./types";
import { notSent } from "./words";

export interface LiveAnswer {
  text: string;
  steps: Step[];
}
const NOTHING_YET: LiveAnswer = { text: "", steps: [] };

type Files = NonNullable<Message["files"]>;

/** How long to wait before the nth try to read an answer again. */
const WAITS_MS = [0, 1_000, 2_000, 5_000, 10_000];

/** Changes a chat as it is held, if it is. A read already on its way is older than the change. */
async function amend(client: QueryClient, chatId: string, change: (messages: Message[]) => Message[]) {
  await client.cancelQueries({ queryKey: chatKey(chatId) });
  client.setQueryData<ChatDetail>(chatKey(chatId), (held) => held && { ...held, messages: change(held.messages) });
}
const adding = (message: Message, insteadOf?: string) => (messages: Message[]) => [
  ...messages.filter((m) => m.id !== message.id && m.id !== insteadOf),
  message,
];

/** How soon to read a chat again for what is going on without an answer being written; false for nothing. */
function lookAgain(messages: Message[] = []): number | false {
  const items = messages.flatMap((m) => m.items ?? []);
  if (items.some((i) => i.kind === "changes" && i.status === "running")) return 2_000;
  const sent = items.filter((i) => i.kind === "handoff" && i.status === "sent").length;
  return sent > messages.filter((m) => m.kind === "handoff_answer").length ? 15_000 : false;
}

/** Whether a message whose reply was lost arrived all the same. */
async function arrived(chatId: string, content: string, known: ReadonlySet<Message["id"]>): Promise<Message | null> {
  try {
    const { messages } = await fetchMessages(chatId);
    return messages.findLast((m) => m.role === "user" && m.content === content && !known.has(m.id)) ?? null;
  } catch {
    return null;
  }
}

/** Puts a message into a chat and waits for the server to keep it. Any failure is the caller's. */
async function deliver(client: QueryClient, chatId: string, content: string, files: Files) {
  const local = `local-${crypto.randomUUID()}`;
  const before = client.getQueryData<ChatDetail>(chatKey(chatId))?.messages ?? [];
  await amend(client, chatId, adding({ id: local, role: "user", content, files }));
  let kept: Message | null = null;
  try {
    kept = await sendMessage(chatId, content, files.map((f) => f.id));
  } catch (error) {
    if (error instanceof AssistantError && error.status === 0) {
      kept = await arrived(chatId, content, new Set(before.map((m) => m.id)));
    }
    if (!kept) {
      await amend(client, chatId, (messages) => messages.filter((m) => m.id !== local));
      throw error;
    }
  }
  await amend(client, chatId, adding(kept, local));
  // The first message names its chat, and any message moves it up.
  void refreshChats(client);
}

/** Sends, and on failure leaves the words and the reason in the chat's draft. */
export async function sendOrKeep(client: QueryClient, drafts: Drafts, chatId: string, text: string, files: Files = []): Promise<string | null> {
  drafts.set(chatId, { text: "" });
  try {
    await deliver(client, chatId, text, files);
    return null;
  } catch (error) {
    const problem = notSent(error);
    // Something typed since is not overwritten.
    drafts.set(chatId, { text: drafts.get(chatId)?.text || text, files, problem });
    if (error instanceof AssistantError && error.status === 404) {
      void client.invalidateQueries({ queryKey: chatKey(chatId) });
    }
    return problem;
  }
}

export function useConversation(chatId: string, active: boolean, onAnswer?: (message: Message) => void) {
  const client = useAppQueryClient();
  const query = useQuery({ ...chatQuery(chatId, active), refetchInterval: ({ state }) => lookAgain(state.data?.messages) }, client);
  const loaded = query.data !== undefined;
  /** The answer being written; null when none is, as far as is known. */
  const [live, setLive] = useState<LiveAnswer | null>(null);
  const [reconnecting, setReconnecting] = useState(false);
  const [reads, setReads] = useState(0);

  const settle = useStableCallback(async (data: Record<string, unknown>, heard: LiveAnswer) => {
    // One cut off by the end of the answer went nowhere.
    const steps = heard.steps.filter((s) => s.state !== "running");
    const failed = data.status === "failed";
    const message: Message = {
      id: (data.messageId as number | null) ?? `local-${crypto.randomUUID()}`,
      role: "assistant",
      // What it said before it broke off; the text that comes with it is an apology.
      content: failed ? heard.text : String(data.text ?? ""),
      ...(steps.length && { steps }),
      ...(Array.isArray(data.items) && { items: data.items as SheetItem[] }),
      ...(failed && { failed }),
    };
    await amend(client, chatId, adding(message));
    onAnswer?.(message);
    void refreshChats(client);
  });
  /** No answer is being written. One that ended since the chat was read is read now. */
  const settled = useStableCallback(async () => {
    if (query.data?.messages.at(-1)?.role === "user") await query.refetch();
  });

  useEffect(() => {
    if (!active || !loaded) return;
    const leaving = new AbortController();
    const { signal } = leaving;

    /** Reads to the end of the answer; false when the line dropped before it. */
    const follow = async (heard: () => void): Promise<boolean> => {
      let answer = NOTHING_YET;
      for await (const { event, data } of readAnswer(chatId, signal)) {
        if (signal.aborted) return true;
        heard();
        if (event === "idle" || event === "done") {
          await (event === "done" ? settle(data, answer) : settled());
          if (!signal.aborted) setLive(null);
          return true;
        }
        if (event === "turn" && data.message) await amend(client, chatId, adding(data.message as Message));
        else if (event === "delta") answer = { ...answer, text: answer.text + String(data.text ?? "") };
        else if (event === "step") {
          // Told once when it begins and once when it ends, when its words say how it went.
          const [id, label] = [String(data.id), String(data.label ?? "")];
          const ended = answer.steps.some((s) => s.id === id);
          const step: Step = { id, label, state: !ended ? "running" : label.startsWith("Could not") ? "failed" : "done" };
          answer = { ...answer, steps: ended ? answer.steps.map((s) => (s.id === id ? step : s)) : [...answer.steps, step] };
        }
        if (signal.aborted) return true;
        setLive(answer);
      }
      return false;
    };

    void (async () => {
      let drops = 0;
      while (!signal.aborted) {
        try {
          const done = await follow(() => {
            drops = 0;
            setReconnecting(false);
          });
          if (done) return;
        } catch (error) {
          // The chat's own read says what is wrong with it.
          if (error instanceof AssistantError && error.status === 404) return void query.refetch();
        }
        if (signal.aborted) return;
        if (drops > 0) setReconnecting(true);
        await new Promise((next) => setTimeout(next, WAITS_MS[Math.min(drops, WAITS_MS.length - 1)]));
        drops += 1;
      }
    })();
    return () => {
      leaving.abort();
      setReconnecting(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `query` is new on every render; its refetch is not
  }, [active, loaded, reads, chatId, client, settle, settled]);

  return {
    query,
    live,
    reconnecting,
    /** Look for an answer being written: a message has just been sent, or refused because one is. */
    follow: () => setReads((n) => n + 1),
    stop: () => stopAnswer(chatId),
    /** Brings in the page before the first message held. */
    loadEarlier: async () => {
      const first = query.data?.messages.find((m) => typeof m.id === "number")?.id;
      const page = await fetchMessages(chatId, first);
      client.setQueryData<ChatDetail>(
        chatKey(chatId),
        (held) => held && { ...held, messages: [...page.messages, ...held.messages], hasMore: page.hasMore },
      );
    },
  };
}
