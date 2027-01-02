"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { AssistantError } from "@/lib/assistant/api";
import { sendHandOff, useAgents, type HandOff } from "@/lib/assistant/handoff";
import { chatKey } from "@/lib/assistant/queries";
import { useAppQueryClient } from "@/lib/query/query-client";
import { Notice } from "./notice";
import { SheetBody, SheetFoot, SheetHead } from "./sheet";
import type { SheetProps } from "./sheet-kinds";

const FIELD =
  "w-full rounded-[9px] border border-input bg-card px-3 text-base font-normal focus:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:opacity-70 md:text-sm";

/** A job for an agent, to look over and send. */
export function HandOffSheet({ chatId, item, onClose }: SheetProps) {
  const hand = item as HandOff;
  const client = useAppQueryClient();
  const agents = useAgents();
  const [chosen, setChosen] = useState(hand.agentId);
  const [text, setText] = useState(hand.text);
  const [left, setLeft] = useState<readonly string[]>([]);
  const [state, setState] = useState<"draft" | "sending" | "sent">(hand.status);
  const [problem, setProblem] = useState<string | null>(null);

  // Once sent, the one it went to, even if it is gone. Before, the one named or else the first.
  const agent =
    agents.data?.find((a) => a.id === chosen) ??
    (hand.status === "sent" ? { id: hand.agentId, name: hand.title.replace(/^For /, "") } : agents.data?.[0]);
  const locked = state !== "draft";

  const send = async () => {
    if (!agent || locked) return;
    setState("sending");
    setProblem(null);
    try {
      const fileIds = hand.files.map((f) => f.id).filter((id) => !left.includes(id));
      const sent = await sendHandOff(chatId, hand, { agentId: agent.id, text: text.trim(), fileIds });
      // Sent before with other words, those are what the agent has.
      setText(sent.text);
      setChosen(sent.agentId);
      setState("sent");
      void client.invalidateQueries({ queryKey: chatKey(chatId) });
    } catch (error) {
      const { status = 0, said = null } = error instanceof AssistantError ? error : {};
      setState("draft");
      setProblem(
        status === 0 || (status >= 500 && !said)
          ? "There was no answer. Send it again: the agent gets the job once."
          : `The job was not sent.${said ? ` ${said}` : ""}`,
      );
    }
  };

  return (
    <>
      <SheetHead title={hand.title} sub="It gets only this page, not your chat" />
      <SheetBody className="flex flex-col gap-[18px] pb-5 pt-1.5">
        {agents.isError ? (
          <Notice onRetry={() => void agents.refetch()}>The agents could not be loaded.</Notice>
        ) : agents.data && !agent ? (
          <p>There is no agent you can send a job to.</p>
        ) : (
          <label className="flex flex-col gap-1.5 font-medium">
            Agent
            <select
              value={agent?.id ?? ""}
              disabled={locked || !agents.data}
              onChange={(e) => setChosen(e.target.value)}
              className={`${FIELD} min-h-11`}
            >
              {agents.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>) ?? <option value="">Loading</option>}
              {agents.data && agent && !agents.data.some((a) => a.id === agent.id) && <option value={agent.id}>{agent.name}</option>}
            </select>
          </label>
        )}
        <label className="flex flex-col gap-1.5 font-medium">
          Job
          <textarea rows={5} value={text} readOnly={locked} onChange={(e) => setText(e.target.value)} className={`${FIELD} py-3 leading-[21px]`} />
        </label>
        {hand.files.map((file) => (
          <label key={file.id} className="flex min-h-11 items-center gap-3">
            <input
              type="checkbox"
              checked={!left.includes(file.id)}
              disabled={locked}
              onChange={(e) => setLeft((was) => (e.target.checked ? was.filter((id) => id !== file.id) : [...was, file.id]))}
              className="size-[18px] shrink-0 accent-primary"
            />
            <span className="min-w-0 break-words">Include {file.name}</span>
          </label>
        ))}
        <div className="border-t border-border pt-4">
          <h3 className="mb-1 font-semibold">What happens next</h3>
          <p className="max-w-[58ch]">
            The agent works under its own name. Its answer comes back to this chat, and your team can see the job in Work.
          </p>
        </div>
      </SheetBody>
      <SheetFoot>
        {state === "sent" ? (
          <p role="status" className="min-h-11 content-center">
            Sent{agent ? ` to ${agent.name}` : ""}. Its answer comes back to this chat.
          </p>
        ) : (
          <>
            <div className="min-w-0 md:flex-1">{problem && <Notice>{problem}</Notice>}</div>
            <Button variant="ghost" onClick={onClose} className="order-3 h-11 rounded-[9px] md:order-none">Cancel</Button>
            {agent && (
              <Button disabled={state === "sending" || !text.trim()} onClick={() => void send()} className="h-11 rounded-[9px] px-4">
                Send to {agent.name}
              </Button>
            )}
          </>
        )}
      </SheetFoot>
    </>
  );
}
