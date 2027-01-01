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
import { FetchRefused } from "@/lib/query/fetch-refused";
import { fetchChat, readAnswer, sendMessage } from "./api";
import type { Drafts } from "./drafts";
import { chatKey, refreshChats } from "./queries";
import type { ChatDetail, Message, SentMessage, Step } from "./types";
import { notSent } from "./words";

export interface LiveAnswer {
  text: string;
  steps: Step[];
}
const NOTHING_YET: LiveAnswer = { text: "", steps: [] };

/** How long to wait before the nth try to read an answer again. */
const WAITS_MS = [0, 1_000, 2_000, 5_000, 10_000];

const withMessage = (held: ChatDetail, message: Message, without?: string): Message[] => [
  ...held.messages.filter((m) => m.id !== message.id && m.id !== without),
  message,
];

/** Puts a message into a chat and waits for the server to take it. Any failure is the caller's. */
export async function deliver(client: QueryClient, chatId: string, text: string, requestId: string): Promise<SentMessage> {
  const key = chatKey(chatId);
  const local: Message = { id: `local-${requestId}`, role: "user", content: text, created_at: new Date().toISOString() };
  await client.cancelQueries({ queryKey: key });
  client.setQueryData<ChatDetail>(key, (held) => held && { ...held, messages: withMessage(held, local) });
  try {
    const sent = await sendMessage(chatId, { text, request_id: requestId });
    await client.cancelQueries({ queryKey: key });
    client.setQueryData<ChatDetail>(
      key,
      (held) => held && { ...held, messages: withMessage(held, sent.message, local.id), running: sent.running },
    );
    void refreshChats(client);
    return sent;
  } catch (error) {
    client.setQueryData<ChatDetail>(
      key,
      (held) => held && { ...held, messages: held.messages.filter((m) => m.id !== local.id) },
    );
    throw error;
  }
}

/** Sends, and on failure leaves the words, the reason and the id for the next try in the chat's draft. */
export async function sendOrKeep(client: QueryClient, drafts: Drafts, chatId: string, text: string): Promise<string | null> {
  const before = drafts.get(chatId);
  const requestId = before?.request_id && before.text === text ? before.request_id : crypto.randomUUID();
  drafts.set(chatId, { text: "" });
  try {
    await deliver(client, chatId, text, requestId);
    return null;
  } catch (error) {
    const problem = notSent(error);
    // Something typed since is not overwritten.
    drafts.set(chatId, drafts.get(chatId)?.text ? { text: drafts.get(chatId)!.text, problem } : { text, request_id: requestId, problem });
    if (error instanceof FetchRefused && (error.status === 404 || error.status === 409)) {
      void client.invalidateQueries({ queryKey: chatKey(chatId) });
    }
    return problem;
  }
}

export function useConversation(chatId: string, active: boolean) {
  const client = useAppQueryClient();
  const query = useQuery<ChatDetail>(
    { queryKey: chatKey(chatId), queryFn: ({ signal }) => fetchChat(chatId, signal), enabled: active, staleTime: 0 },
    client,
  );
  const running = query.data?.running ?? null;
  const [live, setLive] = useState<{ turn: string | null; answer: LiveAnswer }>({ turn: null, answer: NOTHING_YET });
  const [reconnecting, setReconnecting] = useState(false);

  const finish = useStableCallback(async (message: Message | undefined) => {
    const key = chatKey(chatId);
    await client.cancelQueries({ queryKey: key });
    if (message?.id) {
      client.setQueryData<ChatDetail>(key, (held) => held && { ...held, messages: withMessage(held, message), running: null });
    }
    void client.invalidateQueries({ queryKey: key });
    // The server names a new chat after its first answer.
    void refreshChats(client);
  });
  const readAgain = useStableCallback(async () => (await query.refetch()).data?.running ?? null);

  useEffect(() => {
    if (!active || !running) return;
    const leaving = new AbortController();
    const { signal } = leaving;

    /** Reads to the end of the answer; false when the line dropped before it. */
    const follow = async (heard: () => void): Promise<boolean> => {
      let answer = NOTHING_YET;
      for await (const { event, data } of readAnswer(chatId, signal)) {
        if (signal.aborted) return true;
        heard();
        if (event === "done") {
          await finish(data.message as Message | undefined);
          return true;
        }
        if (event === "delta") answer = { ...answer, text: answer.text + String(data.text ?? "") };
        else if (event === "step") {
          const step = { id: String(data.id), label: String(data.label ?? "") };
          answer = { ...answer, steps: [...answer.steps.filter((s) => s.id !== step.id), step] };
        } else continue;
        setLive({ turn: running, answer });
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
        } catch {
          // A refusal and a lost line are told apart by reading the chat again.
        }
        if (signal.aborted) return;
        if (drops > 0) setReconnecting(true);
        await new Promise((next) => setTimeout(next, WAITS_MS[Math.min(drops, WAITS_MS.length - 1)]));
        drops += 1;
        if (signal.aborted || (await readAgain()) !== running) return;
      }
    })();
    return () => {
      leaving.abort();
      setReconnecting(false);
    };
  }, [active, running, chatId, finish, readAgain]);

  return {
    query,
    running,
    /** The answer being written; null when none is. */
    live: running ? (live.turn === running ? live.answer : NOTHING_YET) : null,
    reconnecting,
  };
}
