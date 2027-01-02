"use client";

import { memo } from "react";
import { Check, LoaderCircle, Paperclip, X } from "lucide-react";
import { ChatMarkdown } from "@/components/chat/chat-markdown";
import { MessageActions } from "@/components/chat/message-actions";
import { TypingDots } from "@/components/chat/typing-dots";
import { useThrottle } from "@/hooks/use-throttle";
import type { Message, SheetItem, Step } from "@/lib/assistant/types";
import type { LiveAnswer } from "@/lib/assistant/use-conversation";
import { MODEL_BUSY } from "@/lib/assistant/words";
import { cn } from "@/lib/utils";
import { Notice } from "./notice";
import { ItemCards } from "./sheet";

/** What was done on the way to an answer, said before the answer is. */
function Steps({ steps }: { steps?: Step[] }) {
  if (!steps?.length) return null;
  return (
    <ul className="mb-3 space-y-1.5">
      {steps.map((step) => (
        <li key={step.id} data-state={step.state} className="flex gap-2 text-[13px] leading-5 text-muted-foreground">
          {step.state === "running" ? (
            <LoaderCircle aria-hidden className="mt-[3px] size-3.5 shrink-0 motion-safe:animate-spin" />
          ) : step.state === "failed" ? (
            <X aria-hidden className="mt-[3px] size-3.5 shrink-0" />
          ) : (
            <Check aria-hidden className="mt-[3px] size-3.5 shrink-0 text-success" />
          )}
          {step.label}
        </li>
      ))}
    </ul>
  );
}

/** One message as stored. Memoised: an answer being written below it draws it only once. */
export const MessageRow = memo(function MessageRow({ message, openId, onOpen, onAskAgain }: {
  message: Message;
  /** The sheet that is open beside the chat, when this message made it. */
  openId: string | null;
  onOpen: (item: SheetItem) => void;
  /** Offered under an answer that did not finish. */
  onAskAgain?: () => void;
}) {
  if (message.role === "user") {
    return (
      <div className="flex justify-end [contain-intrinsic-size:auto_3rem] [content-visibility:auto]">
        <div className="max-w-[78%] whitespace-pre-wrap break-words rounded-[14px] bg-sidebar-accent px-4 py-[11px]">
          <span className="sr-only">You: </span>
          <span>{message.content}</span>
          {message.files?.map((file) => (
            <span key={file.id} className="mt-1 flex items-center gap-1.5 text-[13px] text-muted-foreground">
              <Paperclip aria-hidden className="size-3.5 shrink-0" />
              <span className="min-w-0 break-words">{file.name}</span>
            </span>
          ))}
        </div>
      </div>
    );
  }
  // The sentence of one that failed is not what the Assistant said.
  const said = message.failed && message.failed !== "lost" ? "" : message.content;
  return (
    <div className="group [&_.prose]:text-foreground [contain-intrinsic-size:auto_6rem] [content-visibility:auto]">
      <span className="sr-only">Assistant: </span>
      <Steps steps={message.steps} />
      {said && <ChatMarkdown content={said} />}
      {message.failed === "lost" ? (
        <Notice onRetry={onAskAgain} retry="Ask again" className={cn("text-muted-foreground", said && "mt-2")}>
          {said ? "The answer stopped before it was finished." : "No answer came back."}
        </Notice>
      ) : message.failed && (onAskAgain || typeof message.id === "string") ? (
        <Notice onRetry={onAskAgain} retry="Ask again" className="text-muted-foreground">{message.content}</Notice>
      ) : (
        // Of an earlier question: nothing to hear about now.
        message.failed && <p className="text-[13px] text-muted-foreground">{message.content}</p>
      )}
      <ItemCards items={message.items} openId={openId} onOpen={onOpen} />
      {said && (
        <div className="mt-1 opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100 [@media(hover:none)]:opacity-100">
          <MessageActions role="assistant" content={message.content} busy={false} />
        </div>
      )}
    </div>
  );
});

/** The answer as it is written. */
export function LiveRow({ answer, reconnecting }: { answer: LiveAnswer; reconnecting: boolean }) {
  const text = useThrottle(answer.text, 100);
  return (
    <div data-testid="live-answer" className="[&_.prose]:text-foreground">
      <Steps steps={answer.steps} />
      {text ? <ChatMarkdown content={text} /> : <TypingDots />}
      {reconnecting ? (
        <p role="status" className="mt-2 text-[13px] text-muted-foreground">
          The connection was lost. Connecting again.
        </p>
      ) : (
        // The chat's own status says it to a screen reader, once.
        answer.waiting && <p aria-hidden="true" className="mt-2 text-[13px] text-muted-foreground">{MODEL_BUSY}</p>
      )}
    </div>
  );
}
