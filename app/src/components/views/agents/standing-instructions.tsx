"use client";

import { Loader2 } from "lucide-react";

import {
  ChangedMeanwhile,
  CharacterCount,
  Comparison,
  DiscardButton,
  VersionHistory,
} from "@/components/business/kept-text";
import { Button } from "@/components/ui/button";
import {
  STANDING_MAX_CHARS,
  type StandingInstructionsDoc,
  type StandingVersion,
} from "@/lib/agents/manifests";
import { useKeptText } from "@/lib/bridge/kept-text";

/**
 * The operator's standing instructions for one agent.
 *
 * The agent's own instruction file is often a plugin's and is shown read-only
 * above this box; editing it in place would stop it receiving the plugin's
 * updates. These are the operator's words, kept in a file of their own that
 * the engine adds to the agent's prompt, after everything the agent ships
 * with, from its next run. Every save is kept: History lists who saved each
 * version and when, shows what restoring one would change, and Restore is a
 * normal save of that version's text.
 *
 * The main agent changes the same text in the chat. A save says which text it
 * was written from, and one that would replace somebody else's is refused: the
 * box keeps what was typed, and the page says who it was.
 */

const BRIDGE = "/api/bridge";
const LABEL = "text-[11px] uppercase tracking-[0.08em] text-muted-foreground";
const TEXTAREA =
  "min-h-24 w-full rounded-md border border-input bg-card px-2.5 py-2 text-sm text-foreground " +
  "focus-visible:outline-2 focus-visible:outline-ring focus-visible:outline-offset-1";
const ID = "standing-instructions";

function when(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

const OUTSIDE = "Changed outside Genus";

/** Who saved a version and when. Nobody's name on a text nobody saved here. */
function savedBy(version: StandingVersion): string {
  const who = version.nothing_yet ? "Nothing yet" : version.actor || OUTSIDE;
  return [who, when(version.at)].filter(Boolean).join(" · ");
}

function changedBy(doc: StandingInstructionsDoc): string {
  const moment = when(doc.last_change?.at);
  const at = moment ? ` on ${moment}` : "";
  return doc.last_change?.actor
    ? `${doc.last_change.actor} changed these instructions${at}`
    : `These instructions were changed outside Genus${at}`;
}

export function StandingInstructions({ agentId }: { agentId: string }) {
  const kept = useKeptText<StandingInstructionsDoc, StandingVersion>(
    `${BRIDGE}/api/agent-manifests/${encodeURIComponent(agentId)}/operator-instructions`,
    "the standing instructions"
  );
  const { saved, text, busy, error, notice, newer, compared } = kept;

  function save(next: string, restoredFrom?: string) {
    const done = restoredFrom ? "Restored." : "Saved.";
    void kept.change({
      method: "PUT",
      body: { text: next, ...(restoredFrom ? { restored_from: restoredFrom } : {}) },
      text: next,
      done: (doc, alreadySaved) => {
        if (alreadySaved) return "These instructions were already saved. No new version was created.";
        return doc.pinned ? done : `${done} The agent uses it from its next run.`;
      },
    });
  }

  const tooLong = text.length > STANDING_MAX_CHARS;
  const unreadable = saved !== null && saved.readable === false;
  const last = saved?.last_change;
  const outside = Boolean(last && !last.actor && !last.nothing_yet);

  return (
    <div id="agent-standing-instructions" className="flex flex-col gap-1" data-testid="standing-instructions">
      <label className={LABEL} htmlFor="standing-instructions-text">
        Standing instructions
      </label>
      <span className="text-[11px] text-muted-foreground" data-testid="standing-instructions-note">
        {saved?.pinned
          ? "Your own instructions for this agent. It runs a pinned release, which does not read them: they are kept, and apply once the agent no longer runs from that release."
          : "Your own instructions for this agent, added after the ones it ships with. Plugin updates never change them. A change applies from the agent's next run."}
      </span>
      {unreadable ? (
        <p className="text-xs text-destructive" data-testid="standing-instructions-unreadable">
          {`They cannot be read or saved here: ${saved?.reason || "the engine could not read the file"}.`}
        </p>
      ) : null}
      <textarea
        id="standing-instructions-text"
        data-testid="standing-instructions-text"
        className={TEXTAREA}
        value={text}
        disabled={saved === null || unreadable}
        placeholder="For example: copy the team lead on every reply."
        onChange={(event) => kept.type(event.target.value)}
      />
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="xs"
          data-testid="standing-instructions-save"
          disabled={busy || !kept.unsaved || tooLong || unreadable}
          onClick={() => save(text)}
        >
          {busy ? <Loader2 aria-hidden className="animate-spin" /> : null}
          Save
        </Button>
        <DiscardButton kept={kept} />
        <CharacterCount text={text} limit={STANDING_MAX_CHARS} testId={`${ID}-count`} />
        {outside || saved?.updated_at ? (
          <span className="text-[11px] text-muted-foreground">
            {`${outside ? OUTSIDE : "Last saved"} ${when(saved?.updated_at)}`}
          </span>
        ) : null}
      </div>
      {notice ? (
        <p aria-live="polite" className="text-xs text-success" data-testid="standing-instructions-saved">
          {notice}
        </p>
      ) : null}
      {error ? (
        <p className="text-xs text-destructive" data-testid="standing-instructions-error">
          {error.msg}
        </p>
      ) : null}
      {newer ? (
        <ChangedMeanwhile
          testId={ID}
          who={`${changedBy(newer)}, after you opened them here. Nothing was saved, and what you typed is still in the box.`}
          onShow={saved === newer ? null : kept.showNewer}
        >
          <pre
            data-testid="standing-instructions-newer"
            className="max-h-64 w-full overflow-auto rounded-md border border-border bg-card p-2.5 font-mono text-[11px] whitespace-pre-wrap"
          >
            {newer.text || "(empty)"}
          </pre>
          <p className="text-muted-foreground">
            This is the text in force. Save replaces it with the one in the box; History keeps both.
          </p>
        </ChangedMeanwhile>
      ) : null}

      <VersionHistory
        testId={ID}
        open={kept.historyOpen}
        onToggle={kept.toggleHistory}
        // The engine lists the current text first, including an outside edit.
        currentLabel={unreadable ? "unreadable" : saved?.pinned ? "saved for later" : "in use"}
        versions={kept.history?.map((version, index) => ({ ...version, in_force: index === 0 })) ?? null}
        title={savedBy}
        onCompare={(stamp) => void kept.compare(stamp)}
      >
        {compared ? (
          <Comparison
            testId={ID}
            intro="What restoring this version would change in the current text:"
            before={saved?.text ?? ""}
            after={compared.text}
            action="Restore this version"
            busy={busy || unreadable || !saved}
            onAct={() => save(compared.text, compared.stamp)}
            onClose={kept.closeCompared}
          />
        ) : null}
      </VersionHistory>
    </div>
  );
}
