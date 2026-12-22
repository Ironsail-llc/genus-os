"use client";

import { useCallback, useEffect, useState } from "react";
import { ChevronDown, ChevronRight, Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  STANDING_MAX_CHARS,
  lineDiff,
  type StandingInstructionsDoc,
  type StandingVersion,
} from "@/lib/agents/manifests";
import { readBridgeReply } from "@/lib/bridge/read-reply";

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
const NUMBER = new Intl.NumberFormat("en-US");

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

interface Compared {
  stamp: string;
  text: string;
}

export function StandingInstructions({ agentId }: { agentId: string }) {
  const base = `${BRIDGE}/api/agent-manifests/${encodeURIComponent(agentId)}/operator-instructions`;

  const [saved, setSaved] = useState<StandingInstructionsDoc | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [history, setHistory] = useState<StandingVersion[] | null>(null);
  const [compared, setCompared] = useState<Compared | null>(null);
  /** What somebody else saved since this panel read the text. */
  const [newer, setNewer] = useState<StandingInstructionsDoc | null>(null);

  const loadHistory = useCallback(async () => {
    try {
      const res = await fetch(`${base}/history`);
      if (!res.ok) {
        setError(await readBridgeReply(res));
        return;
      }
      setHistory(((await res.json()) as { history: StandingVersion[] }).history ?? []);
    } catch {
      setError("The dashboard could not reach the bridge to read the history.");
    }
  }, [base]);

  useEffect(() => {
    let live = true;
    void (async () => {
      try {
        const res = await fetch(base);
        if (!live) return;
        if (!res.ok) {
          setError(await readBridgeReply(res));
          return;
        }
        const body = (await res.json()) as StandingInstructionsDoc;
        if (!live) return;
        setSaved(body);
        setText(body.text ?? "");
        setError(null);
      } catch {
        if (live) {
          setError("The dashboard could not reach the bridge to read the standing instructions.");
        }
      }
    })();
    return () => {
      live = false;
    };
  }, [base]);

  async function save(next: string, restoredFrom?: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const body: Record<string, string> = { text: next, read_stamp: saved?.read_stamp ?? "" };
      if (restoredFrom) body.restored_from = restoredFrom;
      const res = await fetch(base, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (res.status === 409) {
        const now = await fetch(base);
        if (now.ok) {
          setNewer((await now.json()) as StandingInstructionsDoc);
          if (historyOpen) void loadHistory();
          return;
        }
      }
      if (!res.ok) {
        setError(await readBridgeReply(res));
        return;
      }
      const doc = (await res.json()) as StandingInstructionsDoc;
      setSaved(doc);
      setText(doc.text ?? next);
      setCompared(null);
      setNewer(null);
      const done = restoredFrom ? "Restored." : "Saved.";
      setNotice(doc.pinned ? done : `${done} The agent uses it from its next run.`);
      if (historyOpen) void loadHistory();
    } catch {
      setError("The dashboard could not reach the bridge to save.");
    } finally {
      setBusy(false);
    }
  }

  /** Once it was shown, a save may replace it. A box nobody typed in takes it. */
  function showNewer(doc: StandingInstructionsDoc) {
    if (text === saved?.text) setText(doc.text);
    setSaved(doc);
  }

  async function compare(stamp: string) {
    setError(null);
    try {
      const res = await fetch(`${base}/history/${encodeURIComponent(stamp)}`);
      if (!res.ok) {
        setError(await readBridgeReply(res));
        return;
      }
      const version = (await res.json()) as { text: string };
      setCompared({ stamp, text: version.text ?? "" });
    } catch {
      setError("The dashboard could not reach the bridge to read that version.");
    }
  }

  function toggleHistory() {
    const open = !historyOpen;
    setHistoryOpen(open);
    if (open) void loadHistory();
  }

  const tooLong = text.length > STANDING_MAX_CHARS;
  const changed = saved !== null && text !== saved.text;
  const unreadable = saved !== null && saved.readable === false;
  const last = saved?.last_change;
  const outside = Boolean(last && !last.actor && !last.nothing_yet);

  return (
    <div className="flex flex-col gap-1" data-testid="standing-instructions">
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
        onChange={(event) => {
          setText(event.target.value);
          setNotice(null);
        }}
      />
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="xs"
          data-testid="standing-instructions-save"
          disabled={busy || !changed || tooLong || unreadable}
          onClick={() => void save(text)}
        >
          {busy ? <Loader2 aria-hidden className="animate-spin" /> : null}
          Save
        </Button>
        <span
          data-testid="standing-instructions-count"
          className={tooLong ? "text-[11px] text-destructive" : "text-[11px] text-muted-foreground"}
        >
          {`${NUMBER.format(text.length)} / ${NUMBER.format(STANDING_MAX_CHARS)}`}
        </span>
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
          {error}
        </p>
      ) : null}
      {newer ? (
        <div
          aria-live="polite"
          className="flex flex-col items-start gap-2 rounded-md border border-border bg-background p-3 text-xs"
          data-testid="standing-instructions-changed"
        >
          <p className="text-foreground">
            {`${changedBy(newer)}, after you opened them here. Nothing was saved, and what you typed is still in the box.`}
          </p>
          {saved === newer ? (
            <>
              <pre
                data-testid="standing-instructions-newer"
                className="max-h-64 w-full overflow-auto rounded-md border border-border bg-card p-2.5 font-mono text-[11px] whitespace-pre-wrap"
              >
                {newer.text || "(empty)"}
              </pre>
              <p className="text-muted-foreground">
                This is the text in force. Save replaces it with the one in the box; History keeps
                both.
              </p>
            </>
          ) : (
            <Button
              variant="outline"
              size="xs"
              data-testid="standing-instructions-show-new"
              onClick={() => showNewer(newer)}
            >
              Show the new text
            </Button>
          )}
        </div>
      ) : null}

      <div>
        <Button
          variant="ghost"
          size="xs"
          data-testid="standing-instructions-history-toggle"
          aria-expanded={historyOpen}
          onClick={toggleHistory}
        >
          {historyOpen ? <ChevronDown aria-hidden /> : <ChevronRight aria-hidden />}
          History
        </Button>
      </div>

      {historyOpen ? (
        <div className="flex flex-col gap-2 rounded-md border border-border bg-background p-3">
          {history === null ? (
            <p className="text-xs text-muted-foreground">Reading the history…</p>
          ) : history.length === 0 ? (
            <p className="text-xs text-muted-foreground">No saved versions yet.</p>
          ) : (
            <ul className="flex flex-col gap-1">
              {history.map((version) => (
                <li
                  key={version.stamp || "now"}
                  data-testid={`standing-instructions-version-${version.stamp || "now"}`}
                  className="flex flex-wrap items-center justify-between gap-2 text-xs"
                >
                  <span className="text-foreground">
                    {savedBy(version)}
                    <span className="text-muted-foreground">{` · ${NUMBER.format(version.chars)} characters`}</span>
                  </span>
                  {version.stamp ? (
                    <Button variant="outline" size="xs" onClick={() => void compare(version.stamp)}>
                      Compare
                    </Button>
                  ) : null}
                </li>
              ))}
            </ul>
          )}

          {compared ? (
            <div className="flex flex-col gap-2">
              <p className="text-[11px] text-muted-foreground">
                What restoring this version would change in the current text:
              </p>
              <pre
                data-testid="standing-instructions-diff"
                className="max-h-64 overflow-auto rounded-md border border-border bg-card p-2.5 font-mono text-[11px]"
              >
                {lineDiff(text, compared.text).map((line, index) => (
                  <div
                    key={index}
                    data-kind={line.kind}
                    className={
                      line.kind === "added"
                        ? "text-success"
                        : line.kind === "removed"
                          ? "text-destructive line-through"
                          : "text-muted-foreground"
                    }
                  >
                    {line.text}
                  </div>
                ))}
              </pre>
              <div className="flex gap-2">
                <Button
                  size="xs"
                  data-testid="standing-instructions-restore"
                  disabled={busy}
                  onClick={() => void save(compared.text, compared.stamp)}
                >
                  Restore this version
                </Button>
                <Button variant="ghost" size="xs" onClick={() => setCompared(null)}>
                  Close
                </Button>
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
