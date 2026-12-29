"use client";

import { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";

import { CharacterCount, Comparison, VersionHistory } from "@/components/business/kept-text";
import { Button } from "@/components/ui/button";
import { readBridgeReply } from "@/lib/bridge/read-reply";

const BRIDGE = "/api/bridge/api/agent-manifests";
const MAX_TEXT = 10_000;
const MAX_REASON = 200;
const ID = "agent-skill";

type Source = "instance" | "bundled" | "plugin" | "managed";

interface SkillSummary {
  name: string;
  description: string;
  source: Source;
  editable: boolean;
  shadows_bundled: boolean;
}

interface SkillList {
  id: string;
  skills: SkillSummary[];
  pinned: boolean;
}

interface SkillDetail extends SkillSummary {
  text: string;
  read_stamp: string;
  updated_at: string | null;
}

interface SkillVersion {
  stamp: string;
  at: string;
  actor: string;
  reason: string;
  text: string;
  chars: number;
}

interface PendingSwitch {
  action: "switch";
  target: string;
  source: string | null;
  text: string;
  reason: string;
  readStamp: string | null;
  uncertain: boolean;
}

interface PendingRestore {
  action: "restore";
  version: SkillVersion;
  source: string;
  text: string;
  reason: string;
  readStamp: string;
  currentText: string;
  sourceType: Source;
}

function when(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function validDetail(value: unknown): value is SkillDetail {
  if (!value || typeof value !== "object") return false;
  const found = value as Partial<SkillDetail>;
  return typeof found.name === "string" && typeof found.text === "string" &&
    typeof found.read_stamp === "string" && typeof found.editable === "boolean" &&
    ["instance", "bundled", "plugin", "managed"].includes(found.source ?? "");
}

function label(source: Source): string {
  return source === "instance" ? "Instance" : source === "plugin" ? "Plugin" : source === "bundled" ? "Bundled" : "Managed";
}

export function AgentSkills({ agentId }: { agentId: string }) {
  return <AgentSkillsEditor key={agentId} agentId={agentId} />;
}

function AgentSkillsEditor({ agentId }: { agentId: string }) {
  const base = `${BRIDGE}/${encodeURIComponent(agentId)}/skills`;
  const [catalog, setCatalog] = useState<SkillList | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<SkillDetail | null>(null);
  const [text, setText] = useState("");
  const [reason, setReason] = useState("");
  const [historyOpen, setHistoryOpen] = useState(false);
  const [history, setHistory] = useState<SkillVersion[] | null>(null);
  const [compared, setCompared] = useState<SkillVersion | null>(null);
  const [newer, setNewer] = useState<SkillDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [writeUncertain, setWriteUncertain] = useState(false);
  const [reload, setReload] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingSwitch | PendingRestore | null>(null);
  const pendingSwitch = pending?.action === "switch" ? pending : null;
  const pendingRestore = pending?.action === "restore" ? pending : null;
  const request = useRef(0);
  const switchCancel = useRef<HTMLButtonElement>(null);
  const restoreCancel = useRef<HTMLButtonElement>(null);
  const retainDraft = useRef(false);
  const uncertainWrite = useRef<{ stamp: string; before: string; expected: string } | null>(null);

  useEffect(() => { if (pendingSwitch) switchCancel.current?.focus(); }, [pendingSwitch]);
  useEffect(() => { if (pendingRestore) restoreCancel.current?.focus(); }, [pendingRestore]);

  useEffect(() => {
    let live = true;
    void (async () => {
      try {
        const response = await fetch(base);
        if (!response.ok) throw new Error(await readBridgeReply(response));
        const found = await response.json() as SkillList;
        if (!found || !Array.isArray(found.skills)) throw new Error("The skill list could not be read.");
        if (live) { setCatalog(found); setError(null); }
      } catch (cause) {
        if (live) setError(cause instanceof Error ? cause.message : "The skill list could not be read.");
      }
    })();
    return () => { live = false; };
  }, [base]);

  useEffect(() => {
    if (!selected) return;
    const serial = ++request.current;
    const url = `${base}/${encodeURIComponent(selected)}`;
    void (async () => {
      try {
        const response = await fetch(url);
        if (!response.ok) throw new Error(await readBridgeReply(response));
        const found: unknown = await response.json();
        if (!validDetail(found) || found.name !== selected) throw new Error("The skill could not be read.");
        if (request.current === serial) {
          const attempted = retainDraft.current ? uncertainWrite.current : null;
          if (attempted && (found.read_stamp !== attempted.stamp || found.text !== attempted.before)) {
            uncertainWrite.current = null;
            retainDraft.current = false;
            setWriteUncertain(false);
            setError(null);
            if (found.text !== attempted.expected) {
              setNewer(found);
              return;
            }
            setDetail(found);
            setText((draft) => draft === attempted.expected || draft === attempted.before ? found.text : draft);
            setCompared(null);
            setNotice("The current skill matches your requested change.");
            return;
          }
          setDetail(found);
          if (!retainDraft.current) setText(found.text);
          uncertainWrite.current = null;
          retainDraft.current = false;
          setWriteUncertain(false);
          setError(null);
        }
      } catch (cause) {
        if (request.current === serial) setError(cause instanceof Error ? cause.message : "The skill could not be read.");
      }
    })();
  }, [base, selected, reload]);

  useEffect(() => {
    if (!selected || !historyOpen) return;
    let live = true;
    void (async () => {
      try {
        const response = await fetch(`${base}/${encodeURIComponent(selected)}/history`);
        if (!response.ok) throw new Error(await readBridgeReply(response));
        const found = await response.json() as { history?: SkillVersion[] };
        if (!Array.isArray(found.history)) throw new Error("The skill history could not be read.");
        if (live) setHistory(found.history.map((version, index) => ({
          ...version,
          chars: version.text.length,
          // A local file can be edited outside Genus. Only mark a matching snapshot.
          in_force: index === 0 && version.text === detail?.text,
        })));
      } catch (cause) {
        if (live) setError(cause instanceof Error ? cause.message : "The skill history could not be read.");
      }
    })();
    return () => { live = false; };
  }, [base, selected, historyOpen, detail]);

  function applySelection(name: string) {
    request.current += 1;
    setSelected(name);
    setDetail(null);
    setText("");
    setReason("");
    setHistoryOpen(false);
    setHistory(null);
    setCompared(null);
    setNewer(null);
    setWriteUncertain(false);
    retainDraft.current = false;
    uncertainWrite.current = null;
    setError(null);
    setNotice(null);
    setPending(null);
  }

  function select(name: string) {
    if (name === selected) return;
    if ((detail && (text !== detail.text || reason.trim())) || writeUncertain) {
      setPending({ action: "switch", target: name, source: selected, text, reason,
        readStamp: detail?.read_stamp ?? null, uncertain: writeUncertain });
      return;
    }
    applySelection(name);
  }

  const switchReady = pendingSwitch && selected === pendingSwitch.source && text === pendingSwitch.text &&
    reason === pendingSwitch.reason && detail?.read_stamp === pendingSwitch.readStamp &&
    writeUncertain === pendingSwitch.uncertain && !busy;

  function confirmSwitch() {
    if (pendingSwitch && switchReady) applySelection(pendingSwitch.target);
  }

  const restoreReady = pendingRestore && selected === pendingRestore.source &&
    compared?.stamp === pendingRestore.version.stamp && detail?.read_stamp === pendingRestore.readStamp &&
    detail.text === pendingRestore.currentText && detail.source === pendingRestore.sourceType &&
    detail.editable && text === pendingRestore.text && reason === pendingRestore.reason &&
    !newer && !writeUncertain && !busy;

  function requestRestore(version: SkillVersion) {
    if (!detail) return;
    if (text !== detail.text) {
      setPending({ action: "restore", version, source: selected ?? "", text, reason,
        readStamp: detail.read_stamp, currentText: detail.text, sourceType: detail.source });
      return;
    }
    void save(version);
  }

  function confirmRestore() {
    if (!pendingRestore || !restoreReady) return;
    const version = pendingRestore.version;
    setPending(null);
    void save(version);
  }

  async function save(restoredFrom?: SkillVersion) {
    if (!selected || !detail || !detail.editable || detail.source !== "instance" || busy || writeUncertain ||
      !reason.trim() || reason.trim().length > MAX_REASON || (!restoredFrom && (!text.trim() || text.length > MAX_TEXT)) ||
      newer) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    const url = `${base}/${encodeURIComponent(selected)}`;
    try {
      const response = await fetch(url, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...(restoredFrom ? { restored_from: restoredFrom.stamp } : { text }),
          read_stamp: detail.read_stamp,
          reason: reason.trim(),
        }),
      });
      if (response.status === 409) {
        const latest = await fetch(url);
        if (!latest.ok) throw new Error(await readBridgeReply(latest));
        const found: unknown = await latest.json();
        if (!validDetail(found) || found.name !== selected) throw new Error("The current skill could not be read. Your draft is still here.");
        setNewer(found);
        return;
      }
      if (!response.ok) {
        const message = await readBridgeReply(response);
        if (response.status === 408 || response.status >= 500) throw new Error(message);
        setError(message);
        return;
      }
      const saved: unknown = await response.json();
      const expected = (restoredFrom?.text ?? text).trim().replace(/\r\n?/g, "\n");
      if (!validDetail(saved) || saved.name !== selected || saved.source !== "instance" ||
          !saved.editable || !saved.read_stamp || saved.read_stamp === detail.read_stamp ||
          saved.text !== expected) {
        throw new Error("The save response could not be verified. Reload the skill before editing again.");
      }
      setPending(null);
      setDetail(saved);
      uncertainWrite.current = null;
      setText(saved.text);
      setReason("");
      setNewer(null);
      setCompared(null);
      setNotice(restoredFrom ? "Restored. The change applies from the agent's next run." : "Saved. The change applies from the agent's next run.");
    } catch (cause) {
      setWriteUncertain(true);
      retainDraft.current = true;
      uncertainWrite.current = { stamp: detail.read_stamp, before: detail.text,
        expected: (restoredFrom?.text ?? text).trim().replace(/\r\n?/g, "\n") };
      setError(cause instanceof Error ? cause.message : "The skill could not be saved.");
    } finally {
      setBusy(false);
    }
  }

  const editable = detail?.editable && detail.source === "instance";
  const canSave = editable && !busy && !writeUncertain && !newer && text !== detail.text &&
    text.trim().length > 0 && text.length <= MAX_TEXT && reason.trim().length > 0 && reason.trim().length <= MAX_REASON;
  const readOnly = detail && !editable;

  return (
    <section className="flex flex-col gap-2 rounded-md border border-border bg-background p-3" data-testid="agent-skills">
      <h3 className="text-sm font-medium text-foreground">Skills</h3>
      <p className="text-xs text-muted-foreground" data-testid="agent-skills-shared-note">
        Skills are shared across agents in this tenant. An instance skill edit may also affect other agents that use it.
      </p>
      {catalog?.pinned ? <p className="text-xs text-muted-foreground">This agent runs a pinned release; skill edits apply when it uses the current registry.</p> : null}
      {catalog?.skills.length === 0 ? <p className="text-xs text-muted-foreground">No skills are available to this agent.</p> : null}
      {catalog ? (
        <div className="flex flex-wrap gap-1.5" aria-label="Agent skills">
          {catalog.skills.map((skill) => (
            <Button key={skill.name} variant={selected === skill.name ? "secondary" : "outline"} size="xs" disabled={busy} onClick={() => select(skill.name)}>
              {skill.name}
            </Button>
          ))}
        </div>
      ) : !error ? <p className="text-xs text-muted-foreground">Loading skills…</p> : null}
      {pendingSwitch ? (
        <div role="group" aria-labelledby="agent-skill-switch-title" aria-describedby="agent-skill-switch-description"
          data-testid="agent-skill-switch-confirm" className="rounded-md border border-border bg-card p-3 text-sm"
          onKeyDown={(event) => { if (event.key === "Escape") setPending(null); }}>
          <p id="agent-skill-switch-title" className="font-medium">Switch to {pendingSwitch.target}?</p>
          <p id="agent-skill-switch-description" className="mt-1 text-muted-foreground">
            {pendingSwitch.uncertain
              ? "The last save may have succeeded. Switching skills will discard this draft and its reload check."
              : "Switching skills will discard your unsaved draft and reason."}
          </p>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button ref={switchCancel} variant="outline" size="xs" data-testid="agent-skill-switch-cancel" onClick={() => setPending(null)}>Keep editing</Button>
            <Button size="xs" data-testid="agent-skill-switch-continue" disabled={!switchReady} onClick={confirmSwitch}>Discard draft and switch</Button>
          </div>
        </div>
      ) : null}
      {error ? <p className="text-xs text-destructive" data-testid="agent-skill-error">{error}</p> : null}
      {selected && !detail && !error ? <p className="text-xs text-muted-foreground">Loading skill…</p> : null}
      {detail ? (
        <div className="flex flex-col gap-2 border-t border-border pt-3">
          <div className="text-xs text-muted-foreground" data-testid="agent-skill-source">
            {`${label(detail.source)} source · ${editable ? "editable" : "read-only"}${detail.shadows_bundled ? " · overrides a bundled skill" : ""}`}
            {detail.updated_at ? ` · Updated ${when(detail.updated_at)}` : ""}
          </div>
          {detail.description ? <p className="text-xs text-muted-foreground">{detail.description}</p> : null}
          {readOnly ? (
            <>
              <pre className="max-h-64 overflow-auto rounded-md border border-border bg-card p-2.5 text-xs whitespace-pre-wrap">{detail.text}</pre>
              <p className="text-xs text-muted-foreground">This source is read-only here. Use <a className="underline" href="#agent-standing-instructions">Standing instructions</a> above to change this agent&apos;s behavior.</p>
            </>
          ) : (
            <>
              <label className="text-xs font-medium text-foreground" htmlFor="agent-skill-text">Skill text</label>
              <textarea id="agent-skill-text" data-testid="agent-skill-text" disabled={busy} className="min-h-40 w-full rounded-md border border-input bg-card p-2 text-sm text-foreground" value={text} onChange={(event) => { setText(event.target.value); setPending(null); setNotice(null); }} />
              <CharacterCount text={text} limit={MAX_TEXT} testId="agent-skill-count" />
              <label className="text-xs font-medium text-foreground" htmlFor="agent-skill-reason">Reason for change</label>
              <input id="agent-skill-reason" data-testid="agent-skill-reason" disabled={busy} className="w-full rounded-md border border-input bg-card px-2.5 py-2 text-sm text-foreground" maxLength={MAX_REASON} value={reason} onChange={(event) => { setReason(event.target.value); setPending(null); }} />
              <div className="flex flex-wrap gap-2">
                <Button size="xs" data-testid="agent-skill-save" disabled={!canSave} onClick={() => void save()}>{busy ? <Loader2 aria-hidden className="animate-spin" /> : null}Save</Button>
                {text !== detail.text ? <Button variant="ghost" size="xs" disabled={busy} onClick={() => { setPending(null); setText(detail.text); }}>Discard changes</Button> : null}
                {writeUncertain ? <Button variant="outline" size="xs" onClick={() => setReload((value) => value + 1)}>Reload current skill</Button> : null}
              </div>
              {newer ? (
                <div className="rounded-md border border-border p-3 text-xs" data-testid="agent-skill-changed">
                  <p>Someone changed this skill while you were editing. Your draft is still in the box.</p>
                  <pre className="max-h-48 overflow-auto whitespace-pre-wrap">{newer.text}</pre>
                  <Button variant="outline" size="xs" onClick={() => { setPending(null); setDetail(newer); setNewer(null); }}>Use latest version as the base for my draft</Button>
                </div>
              ) : null}
              {notice ? <p className="text-xs text-success" data-testid="agent-skill-saved">{notice}</p> : null}
              <VersionHistory
                testId={ID}
                open={historyOpen}
                onToggle={() => { setHistoryOpen(!historyOpen); setPending(null); }}
                versions={history}
                title={(version) => `${version.actor || "Unknown author"} · ${when(version.at)}`}
                onCompare={(stamp) => { setCompared(history?.find((version) => version.stamp === stamp) ?? null); setPending(null); }}
              >
                {compared ? (
                  <>
                    {!reason.trim() ? <p className="text-xs text-muted-foreground">Enter a reason above to restore this version.</p> : null}
                    <Comparison testId={ID} intro="What restoring this version would change:" before={detail.text} after={compared.text} action="Restore this version" busy={busy} onAct={reason.trim() && reason.trim().length <= MAX_REASON && !newer && !writeUncertain ? () => requestRestore(compared) : null} onClose={() => { setCompared(null); setPending(null); }} />
                    {pendingRestore ? (
                      <div role="group" aria-labelledby="agent-skill-restore-title" aria-describedby="agent-skill-restore-description"
                        data-testid="agent-skill-restore-confirm" className="mt-2 rounded-md border border-border bg-card p-3 text-sm"
                        onKeyDown={(event) => { if (event.key === "Escape") setPending(null); }}>
                        <p id="agent-skill-restore-title" className="font-medium">Replace your unsaved skill text?</p>
                        <p id="agent-skill-restore-description" className="mt-1 text-muted-foreground">Restoring this version will replace your draft. Your reason will be recorded with the restore.</p>
                        <div className="mt-2 flex flex-wrap gap-2">
                          <Button ref={restoreCancel} variant="outline" size="xs" data-testid="agent-skill-restore-cancel" onClick={() => setPending(null)}>Keep my draft</Button>
                          <Button size="xs" data-testid="agent-skill-restore-continue" disabled={!restoreReady} onClick={confirmRestore}>Replace draft and restore</Button>
                        </div>
                      </div>
                    ) : null}
                  </>
                ) : null}
              </VersionHistory>
            </>
          )}
        </div>
      ) : null}
    </section>
  );
}
