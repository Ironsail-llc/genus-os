"use client";

/**
 * One chat: what was said, and the answer being written.
 *
 * Everything is held under the chat's own id, and a screen holds one chat at a
 * time, so a reply that arrives late lands in the chat it belongs to. The
 * server keeps writing whether or not anybody reads: leaving closes the stream
 * and coming back opens it again, from the answer's first word.
 */
import { useEffect, useMemo, useState } from "react";
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { useStableCallback } from "@/components/chat/use-stable-callback";
import { useAppQueryClient } from "@/lib/query/query-client";
import { AssistantError, fetchMessages, readAnswer, retryAnswer, sendMessage, stopAnswer } from "./api";
import { redraft, type Drafts } from "./drafts";
import { look, nextTry, noAnswer, signedOut } from "./look-again";
import { chatKey, chatQuery, refreshChats } from "./queries";
import type { ChatDetail, Message, SheetItem, Step } from "./types";
import { notAskedAgain, notSent } from "./words";

export interface LiveAnswer {
  text: string;
  steps: Step[];
  /** The model refuses for now, and is asked again. Over at the next words or step. */
  waiting?: boolean;
}
const NO_MESSAGES: Message[] = [];
const NOTHING_YET: LiveAnswer = { text: "", steps: [] };

type Files = NonNullable<Message["files"]>;

/** Changes a chat as it is held, if it is. A read already on its way is older than the change. */
async function amend(client: QueryClient, chatId: string, change: (messages: Message[]) => Message[]) {
  await client.cancelQueries({ queryKey: chatKey(chatId) });
  client.setQueryData<ChatDetail>(chatKey(chatId), (held) => held && { ...held, messages: change(held.messages) });
}
const adding = (message: Message, insteadOf?: string) => (messages: Message[]) => [
  ...messages.filter((m) => m.id !== message.id && m.id !== insteadOf),
  message,
];
/** Where the one with its id is, for what is written in place of a failed answer. */
const putting = (message: Message) => (messages: Message[]) =>
  messages.some((m) => m.id === message.id) ? messages.map((m) => (m.id === message.id ? message : m)) : [...messages, message];

/** How soon to read a chat again for what is going on without an answer being written; false for nothing. */
function lookAgain(messages: Message[] = []): number | false {
  const items = messages.flatMap((m) => m.items ?? []);
  if (items.some((i) => i.kind === "changes" && i.status === "running")) return 2_000;
  const sent = items.filter((i) => i.kind === "handoff" && i.status === "sent").length;
  return sent > messages.filter((m) => m.kind === "handoff_answer").length ? 15_000 : false;
}

/** The person's last message, while no answer to it is stored. How a job went is no answer to it, nor is that one was sent. */
export function unanswered(messages: Message[]): Message | null {
  const at = messages.findLastIndex((m) => m.role === "user");
  const besides = (m: Message) => m.kind === "handoff_answer" || m.items?.some((i) => i.kind === "handoff" && i.status === "sent");
  return at < 0 || messages.slice(at + 1).some((m) => !besides(m)) ? null : messages[at];
}

/** The answer to the last question, when it failed and can be asked for again. */
export function failedAnswer(messages: Message[]): Message | undefined {
  return messages
    .slice(messages.findLastIndex((m) => m.role === "user") + 1)
    .find((m) => m.failed && (m.failed === "lost" || typeof m.id === "number"));
}

async function deliver(client: QueryClient, chatId: string, content: string, files: Files, unseen: (words: string) => void) {
  const local = `local-${crypto.randomUUID()}`;
  const before = client.getQueryData<ChatDetail>(chatKey(chatId))?.messages ?? [];
  await amend(client, chatId, adding({ id: local, role: "user", content, files }));
  let kept: Message;
  try {
    kept = await sendMessage(chatId, content, files.map((f) => f.id)).catch(async (error) => {
      if (!noAnswer(error)) throw error;
      const known = new Set(before.map((m) => m.id));
      const among = (messages: Message[] = []) =>
        messages.findLast((m) => m.role === "user" && typeof m.id === "number" && m.content === content && !known.has(m.id));
      // The stream of its answer may have brought it in already.
      const read = async () =>
        among(client.getQueryData<ChatDetail>(chatKey(chatId))?.messages) ?? among((await fetchMessages(chatId)).messages);
      const arrived = await look(read, "your message arrived", unseen);
      if (!arrived) throw error;
      return arrived;
    });
  } catch (error) {
    await amend(client, chatId, (messages) => messages.filter((m) => m.id !== local));
    throw error;
  }
  await amend(client, chatId, adding(kept, local));
  // The first message names its chat, and any message moves it up.
  void refreshChats(client);
}

/**
 * Sends; the reason when that failed, which is kept with the chat's draft. The
 * words and files in the message box are left alone. `unseen` is told when
 * nobody can say yet whether it arrived.
 */
export async function sendAgain(
  client: QueryClient, drafts: Drafts, chatId: string, text: string, files: Files = [], unseen?: () => void,
): Promise<string | null> {
  redraft(drafts, chatId, { sending: true, problem: null });
  let problem: string | null = null;
  try {
    await deliver(client, chatId, text, files, (words) => {
      redraft(drafts, chatId, { problem: words });
      unseen?.();
    });
  } catch (error) {
    if (error instanceof AssistantError && error.status === 404) {
      void client.invalidateQueries({ queryKey: chatKey(chatId) });
    }
    problem = notSent(error);
  }
  redraft(drafts, chatId, { sending: false, problem });
  return problem;
}

/** Sends what is in the message box, and on failure puts it back there, before anything typed or added since. */
export async function sendOrKeep(
  client: QueryClient, drafts: Drafts, chatId: string, text: string, files: Files = [], unseen?: () => void,
): Promise<string | null> {
  redraft(drafts, chatId, { text: "", files: [], filesProblem: null });
  const problem = await sendAgain(client, drafts, chatId, text, files, unseen);
  if (problem) {
    const since = drafts.get(chatId);
    redraft(drafts, chatId, {
      text: since?.text.trim() ? `${text}\n\n${since.text}` : text,
      files: [...files, ...(since?.files ?? [])],
    });
  }
  return problem;
}

export function useConversation(chatId: string, active: boolean, onAnswer?: (message: Message) => void) {
  const client = useAppQueryClient();
  const query = useQuery({ ...chatQuery(chatId, active), refetchInterval: ({ state }) => lookAgain(state.data?.messages) }, client);
  const loaded = query.data !== undefined;
  const stored = query.data?.messages ?? NO_MESSAGES;
  /** The failed answer a new one is being written for. It stays stored until that is, and is not shown meanwhile. */
  const [replacing, setReplacing] = useState<number | null>(null);
  const messages = useMemo(() => (replacing === null ? stored : stored.filter((m) => m.id !== replacing)), [stored, replacing]);
  const [notAsked, setNotAsked] = useState<string | null>(null);
  /** The last thing asked that the server holds. A new one, from here or another tab, is being answered. */
  const asked = messages.findLast((m) => m.role === "user" && typeof m.id === "number")?.id;
  /** The answer being written; null when none is, as far as is known. */
  const [live, setLive] = useState<LiveAnswer | null>(null);
  /** An answer that nobody is writing and that is not stored: what was heard of it, and the message it was for. */
  const [lost, setLost] = useState<{ to: Message["id"]; answer: Message } | null>(null);
  const [finished, setFinished] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  /** The sign-in has ended: asking again would be refused again. */
  const [refused, setRefused] = useState(false);
  const [reads, setReads] = useState(0);

  const settle = useStableCallback(async (data: Record<string, unknown>, heard: LiveAnswer, replaces: number | null) => {
    // One cut off by the end of the answer went nowhere.
    const steps = heard.steps.filter((s) => s.state !== "running");
    const message: Message = {
      id: (data.messageId as number | null) ?? replaces ?? `local-${crypto.randomUUID()}`,
      role: "assistant",
      // The whole of it; for one that failed, a sentence that says so.
      content: String(data.text ?? ""),
      ...(steps.length && { steps }),
      ...(Array.isArray(data.items) && { items: data.items as SheetItem[] }),
      ...(data.status === "failed" && { failed: (data.failed as Message["failed"]) ?? "error" }),
    };
    await amend(client, chatId, putting(message));
    setFinished(data.status === "completed");
    onAnswer?.(message);
    void refreshChats(client);
  });
  /** No answer is being written. One that ended since the chat was read is read now. */
  const settled = useStableCallback(async () => {
    if (!unanswered(messages)) return;
    const heard = live;
    const { data, error } = await query.refetch();
    if (error) throw error;
    const question = unanswered(data?.messages ?? []);
    if (typeof question?.id !== "number") return;
    const steps = heard?.steps.filter((s) => s.state !== "running");
    setLost({
      to: question.id,
      answer: { id: `lost-${question.id}`, role: "assistant", content: heard?.text ?? "", ...(steps?.length && { steps }), failed: "lost" },
    });
  });

  useEffect(() => {
    if (!active || !loaded) return;
    const leaving = new AbortController();
    const { signal } = leaving;

    /** Reads to the end of the answer; false when the line dropped before it. */
    const follow = async (heard: () => void): Promise<boolean> => {
      let answer = NOTHING_YET;
      let replaces: number | null = null;
      for await (const { event, data } of readAnswer(chatId, signal)) {
        if (signal.aborted) return true;
        heard();
        if (event === "idle" || event === "done") {
          await (event === "done" ? settle(data, answer, replaces) : settled());
          if (!signal.aborted) {
            setLive(null);
            setReplacing(null);
          }
          return true;
        }
        if (event === "turn" && data.message) {
          replaces = (data.replaces as number | undefined) ?? null;
          await amend(client, chatId, (replaces === null ? adding : putting)(data.message as Message));
          if (!signal.aborted) setReplacing(replaces);
        } else if (event === "delta") answer = { ...answer, waiting: false, text: answer.text + String(data.text ?? "") };
        else if (event === "model_waiting") answer = { ...answer, waiting: true };
        else if (event === "step") {
          const step = data as unknown as Step;
          const begun = answer.steps.some((s) => s.id === step.id);
          answer = { ...answer, waiting: false, steps: begun ? answer.steps.map((s) => (s.id === step.id ? step : s)) : [...answer.steps, step] };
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
            setRefused(false);
          });
          if (done) return;
        } catch (error) {
          // The chat's own read says what is wrong with it.
          if (error instanceof AssistantError && error.status === 404) return void query.refetch();
          if (signedOut(error) && !signal.aborted) {
            setLive(null);
            setReconnecting(false);
            setRefused(true);
            return;
          }
        }
        if (signal.aborted) return;
        if (drops > 0) setReconnecting(true);
        await nextTry(drops);
        drops += 1;
      }
    })();
    return () => {
      leaving.abort();
      setReconnecting(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `query` is new on every render; its refetch is not
  }, [active, loaded, asked, reads, chatId, client, settle, settled]);

  /** The last answer failed: asks for it again, in its place. */
  const retry = async (id: number) => {
    setNotAsked(null);
    setReplacing(id);
    try {
      await retryAnswer(chatId, id);
    } catch (error) {
      // Being written already, or nobody knows: looking shows which.
      const look = noAnswer(error) || (error instanceof AssistantError && error.status === 409);
      if (!look) {
        void client.invalidateQueries({ queryKey: chatKey(chatId) });
        setNotAsked(notAskedAgain(error));
        setReplacing(null);
        return;
      }
    }
    setReads((n) => n + 1);
  };

  const waiting = unanswered(messages);
  const asking = replacing !== null && !refused;
  return {
    query,
    /** What was said, with an answer that was lost in its place. */
    messages: useMemo(() => (lost && lost.to === waiting?.id ? [...messages, lost.answer] : messages), [lost, waiting?.id, messages]),
    /** The answer being written, until it is stored: never both, not for a frame. */
    live: waiting ? (live ?? (asking ? NOTHING_YET : null)) : null,
    answering: live !== null,
    /** A failed answer was asked for again, and is not being written yet. */
    asking: asking && live === null,
    retry,
    /** Why it was not asked for again. */
    notAsked: failedAnswer(messages) ? notAsked : null,
    /** The last answer came to its end here. */
    finished: finished && !live,
    reconnecting,
    refused,
    /** Look for an answer being written: a message was refused, perhaps because one is. */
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
