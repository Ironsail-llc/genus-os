"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { FileText, RefreshCw } from "lucide-react";

import { isOperatorRole } from "@/components/layout/nav-config";
import { PageHeader } from "@/components/business/page-header";
import { EmptyState } from "@/components/business/empty-state";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { readBridgeReply } from "@/lib/bridge/read-reply";

const BASE = "/api/bridge/api/knowledge";
const TITLE_MAX = 80;
const BODY_MAX = 3000;
const REASON_MAX = 200;
const PREVIEW_MAX = 200;
const UNCONFIGURED = "Team knowledge is not configured for this workspace.";
const PREVIEW_UNAVAILABLE = "Search check is unavailable. Try again.";

interface PreviewMatch { title: string; version: number; fits: boolean }
interface PreviewReply {
  match: PreviewMatch | null;
  suggestions: PreviewMatch[];
  related_only: boolean;
}

function previewMatch(value: unknown): value is PreviewMatch {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const row = value as Record<string, unknown>;
  return Object.keys(row).length === 3 && typeof row.title === "string" && row.title.trim().length > 0 &&
    typeof row.version === "number" && Number.isSafeInteger(row.version) && row.version > 0 &&
    typeof row.fits === "boolean";
}

function previewReply(value: unknown): value is PreviewReply {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const reply = value as Record<string, unknown>;
  return Object.keys(reply).length === 3 &&
    (reply.match === null || previewMatch(reply.match)) &&
    Array.isArray(reply.suggestions) && reply.suggestions.length <= 3 && reply.suggestions.every(previewMatch) &&
    typeof reply.related_only === "boolean" &&
    reply.related_only === (reply.match === null && reply.suggestions.length > 0) &&
    (reply.match === null || reply.suggestions.length === 0);
}

function KnowledgeSearchPreview() {
  const [terms, setTerms] = useState("");
  const [result, setResult] = useState<PreviewReply | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const request = useRef(0);
  useEffect(() => () => { request.current++; }, []);
  const query = terms.trim();

  async function check(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!query || query.length > PREVIEW_MAX) return;
    const current = ++request.current;
    setBusy(true);
    setResult(null);
    setError("");
    try {
      const res = await fetch(`${BASE}/search-preview`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query }), cache: "no-store",
      });
      if (res.status !== 200) throw new Error(PREVIEW_UNAVAILABLE);
      const reply: unknown = await res.json();
      if (!previewReply(reply)) throw new Error(PREVIEW_UNAVAILABLE);
      if (current === request.current) setResult(reply);
    } catch {
      if (current === request.current) setError(PREVIEW_UNAVAILABLE);
    } finally {
      if (current === request.current) setBusy(false);
    }
  }

  return <section role="region" aria-label="Check agent search" className="space-y-2 rounded-md border border-border bg-card/50 p-3">
    <h2 className="text-sm font-semibold">Check agent search</h2>
    <p className="text-xs text-muted-foreground">Check saved shared guidance using search terms. Unsaved drafts and private memory are excluded. An agent may use other terms or skip search.</p>
    <form onSubmit={(event) => void check(event)} className="flex flex-wrap items-end gap-2">
      <label className="flex min-w-0 basis-48 grow flex-col gap-1 text-sm">Agent search terms
        <Input type="search" maxLength={PREVIEW_MAX} value={terms} onChange={(event) => {
          request.current++;
          setTerms(event.target.value);
          setResult(null);
          setError("");
          setBusy(false);
        }} />
      </label>
      <Button size="sm" type="submit" variant="outline" disabled={!query || query.length > PREVIEW_MAX || busy}>Check</Button>
    </form>
    {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
    {result?.match && <div role="status" className="space-y-1 text-xs">
      <p className="font-medium [overflow-wrap:anywhere]">{result.match.title} · Version {result.match.version}</p>
      <p>{result.match.fits ? "Full saved article fits the current search result budget." :
        "Full saved article exceeds the current search result budget, so the agent skips it."}</p>
    </div>}
    {result?.related_only && <div role="status" className="space-y-1 text-xs">
      <p>Related suggestions only. This check shows up to three related articles. A search for one result is stricter and may skip weak or close matches. Check whether each article answers your question.</p>
      {new Set(result.suggestions.map((item) => item.title.trim().toLowerCase())).size < result.suggestions.length &&
        <p>An agent asking for one result may receive none when titles repeat. Give these articles distinct titles and check again.</p>}
      {result.suggestions.map((item, index) => <p key={`${item.title}:${item.version}:${index}`} className="[overflow-wrap:anywhere]">
        {item.title} · Version {item.version} · {item.fits ? "fits" : "over budget"}
      </p>)}
    </div>}
    {result && !result.match && !result.related_only && <p role="status" className="text-xs text-muted-foreground">No current shared article matched these terms.</p>}
  </section>;
}

interface KnowledgeSummary {
  id: string;
  title: string;
  kind: "taught" | "external";
  excerpt: string;
  staff_only?: boolean;
  version: number;
  updated_at: string | null;
  updated_by: string | null;
  updated_by_name?: string | null;
  removed: boolean;
  source_url?: string | null;
  source?: string | null;
}

interface KnowledgeWarning {
  id: string;
  reason: "ambiguous" | "untracked";
}

function isKnowledgeWarning(value: unknown): value is KnowledgeWarning {
  if (!value || typeof value !== "object") return false;
  const warning = value as Partial<KnowledgeWarning>;
  return typeof warning.id === "string" && (warning.reason === "ambiguous" || warning.reason === "untracked");
}

interface KnowledgeItem extends KnowledgeSummary {
  body: string;
  staff_only: boolean;
}

interface KnowledgeVersion extends KnowledgeItem {
  reason: string;
}

function safeLink(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : null;
  } catch {
    return null;
  }
}

function fullItem(value: unknown): value is KnowledgeItem {
  if (!value || typeof value !== "object") return false;
  const item = value as Partial<KnowledgeItem>;
  return typeof item.id === "string" && item.id.length > 0 && item.kind === "taught" &&
    typeof item.title === "string" && typeof item.body === "string" &&
    typeof item.version === "number" && Number.isSafeInteger(item.version) && item.version > 0 &&
    typeof item.removed === "boolean" && typeof item.staff_only === "boolean";
}

function labelDate(value: string | null): string {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString();
}

function author(row: KnowledgeSummary) {
  return row.updated_by_name || row.updated_by || "Unknown author";
}

function labelSource({ kind, source }: KnowledgeSummary) {
  if (kind === "external") return "External article";
  return source === "knowledge_page" ? "Knowledge page" : source === "chat" ? "Chat" : "Unknown source";
}

export function KnowledgeView({
  visible = true,
  role,
  roleLoading = false,
}: {
  visible?: boolean;
  role?: string | null;
  roleLoading?: boolean;
}) {
  const allowed = visible && !roleLoading && isOperatorRole(role);
  const [rows, setRows] = useState<KnowledgeSummary[]>([]);
  const [warnings, setWarnings] = useState<KnowledgeWarning[]>([]);
  const [consumerAgents, setConsumerAgents] = useState<string[] | null>(null);
  const [builtInRecall, setBuiltInRecall] = useState(false);
  const [providerMissing, setProviderMissing] = useState(false);
  const [cursor, setCursor] = useState<string | null>(null);
  const [queryDraft, setQueryDraft] = useState("");
  const [query, setQuery] = useState("");
  const [showRemoved, setShowRemoved] = useState(false);
  const [selected, setSelected] = useState<KnowledgeItem | null>(null);
  const [creating, setCreating] = useState(false);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [reason, setReason] = useState("");
  const [staffOnly, setStaffOnly] = useState(false);
  const [history, setHistory] = useState<KnowledgeVersion[] | null>(null);
  const [pendingOpen, setPendingOpen] = useState<KnowledgeSummary | "create" | null>(null);
  const [pendingRestore, setPendingRestore] = useState<number | null>(null);
  const [conflict, setConflict] = useState<KnowledgeItem | null>(null);
  const [uncertain, setUncertain] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [busy, setBusy] = useState(false);
  const [replacing, setReplacing] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const listRequest = useRef(0);
  // An earlier read can finish after the operator has switched documents or
  // started a new draft. Its history must never offer a restore on another one.
  const editorRequest = useRef(0);
  const draftRevision = useRef(0);
  const dirty = creating ? Boolean(title || body || reason || staffOnly) : selected ?
    title !== selected.title || body !== selected.body || staffOnly !== selected.staff_only || Boolean(reason) : false;

  const load = useCallback(async (next: string | null = null) => {
    const request = ++listRequest.current;
    setLoading(true);
    const params = new URLSearchParams({ limit: "50", include_removed: String(showRemoved) });
    if (query.trim()) params.set("q", query.trim());
    if (next) params.set("cursor", next);
    try {
      const res = await fetch(`${BASE}?${params}`, { cache: "no-store" });
      if (!res.ok) {
        const message = await readBridgeReply(res);
        if (request === listRequest.current && res.status === 503 && message === UNCONFIGURED) {
          setProviderMissing(true);
          setError("");
          return;
        }
        throw new Error(message);
      }
      const reply = (await res.json()) as { items: KnowledgeSummary[]; next_cursor: string | null; warnings?: unknown; consumer_agents?: unknown; built_in_recall?: unknown };
      if (request !== listRequest.current) return;
      if (!Array.isArray(reply.items) || !(reply.next_cursor === null || typeof reply.next_cursor === "string")) {
        throw new Error("The knowledge list did not answer correctly.");
      }
      setWarnings(Array.isArray(reply.warnings) ? reply.warnings.filter(isKnowledgeWarning) : []);
      if (!next) {
        setConsumerAgents(Array.isArray(reply.consumer_agents) && reply.consumer_agents.every((id) => typeof id === "string") ? reply.consumer_agents : null);
        setBuiltInRecall(reply.built_in_recall === true);
      }
      setRows((previous) => next ? [...previous, ...reply.items] : reply.items);
      setCursor(reply.next_cursor);
      setProviderMissing(false);
      setError("");
    } catch (cause) {
      if (request === listRequest.current) {
        setProviderMissing(false);
        setBuiltInRecall(false);
        setError(cause instanceof Error ? cause.message : "Knowledge is unavailable.");
      }
    } finally {
      if (request === listRequest.current) setLoading(false);
    }
  }, [query, showRemoved]);

  useEffect(() => {
    if (!allowed) return;
    let cancelled = false;
    queueMicrotask(() => { if (!cancelled) void load(); });
    return () => { cancelled = true; };
  }, [allowed, load, revision]);

  function startCreate() {
    editorRequest.current++;
    setPendingOpen(null);
    setPendingRestore(null);
    setCreating(true);
    setSelected(null);
    setTitle("");
    setBody("");
    setReason("");
    setStaffOnly(false);
    setHistory(null);
    setConflict(null);
    setUncertain(false);
    setRemoving(false);
    setError("");
    setNotice("");
  }

  async function openItem(row: KnowledgeSummary) {
    if (row.kind !== "taught") return;
    const request = ++editorRequest.current;
    const openedDraft = draftRevision.current;
    setError("");
    setNotice("");
    try {
      const res = await fetch(`${BASE}/${encodeURIComponent(row.id)}`, { cache: "no-store" });
      if (!res.ok) throw new Error(await readBridgeReply(res));
      const item = ((await res.json()) as { item?: unknown }).item;
      if (request !== editorRequest.current) return;
      if (!fullItem(item) || item.id !== row.id) throw new Error("The document did not load completely. Try again.");
      if (draftRevision.current !== openedDraft) {
        setPendingOpen(row);
        return;
      }
      setSelected(item);
      setTitle(item.title);
      setBody(item.body);
      setStaffOnly(item.staff_only ?? false);
      setReason("");
      setCreating(false);
      setRemoving(false);
      setHistory(null);
      setPendingOpen(null);
      setPendingRestore(null);
      setConflict(null);
      setUncertain(false);
    } catch (cause) {
      if (request === editorRequest.current) setError(cause instanceof Error ? cause.message : "Document is unavailable.");
    }
  }

  function requestOpen(row: KnowledgeSummary | "create") {
    if (dirty) {
      setPendingOpen(row);
      return;
    }
    if (row === "create") startCreate();
    else void openItem(row);
  }

  function discardAndOpen() {
    const next = pendingOpen;
    setPendingOpen(null);
    if (next === "create") startCreate();
    else if (next) void openItem(next);
  }

  async function mutate(method: "POST" | "PUT" | "DELETE", url: string, payload: object) {
    editorRequest.current++;
    const submittedDraft = draftRevision.current;
    const replacingDocument = method === "DELETE" || url.endsWith("/restore");
    setPendingRestore(null);
    setBusy(true);
    setReplacing(replacingDocument);
    setError("");
    setNotice("");
    try {
      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const message = await readBridgeReply(res);
        if (res.status === 503 && message === UNCONFIGURED) {
          setProviderMissing(true);
          setUncertain(false);
          setError("");
          return;
        }
        if (res.status === 409 && selected) {
          const latest = await fetch(`${BASE}/${encodeURIComponent(selected.id)}`, { cache: "no-store" });
          const found = latest.ok ? ((await latest.json()) as { item?: unknown }).item : null;
          if (fullItem(found) && found.id === selected.id) {
            setConflict(found);
            const detail = message.trimEnd();
            const end = /[.!?]$/.test(detail) ? "" : ".";
            setError(`${detail}${end} Review the current version before saving again.`);
          } else {
            setUncertain(true);
            setError("This document changed, but the current version could not be loaded. Keep your draft and reload the page before another write.");
          }
          return;
        }
        if (res.status >= 500) {
          setUncertain(true);
          setError("The change may have saved, but the service did not confirm it. Keep your draft and reload before another write.");
        } else {
          setError(message);
        }
        return;
      }
      const item = ((await res.json()) as { item?: unknown }).item;
      if (!fullItem(item) || (selected && item.id !== selected.id)) {
        setUncertain(true);
        setError("The change may have saved, but the full document was not returned. Keep your draft and reload before another write.");
        return;
      }
      setSelected(item);
      setCreating(false);
      setRemoving(false);
      setHistory(null);
      setConflict(null);
      setUncertain(false);
      const newerDraft = !replacingDocument && draftRevision.current !== submittedDraft;
      if (!newerDraft) {
        setTitle(item.title);
        setBody(item.body);
        setStaffOnly(item.staff_only ?? false);
        setReason("");
        setPendingOpen(null);
      }
      setNotice(method === "DELETE" ? "Document removed." :
        newerDraft ? "Document saved. Newer draft kept." : "Document saved.");
      setRevision((value) => value + 1);
    } catch {
      // No response leaves the write outcome unknown; another send could create a duplicate.
      setUncertain(true);
      setError("The change may have saved, but the service did not confirm it. Keep your draft and reload before another write.");
    } finally {
      setBusy(false);
      setReplacing(false);
    }
  }

  async function showHistory() {
    if (!selected) return;
    const request = ++editorRequest.current;
    setError("");
    try {
      const res = await fetch(`${BASE}/${encodeURIComponent(selected.id)}/history`, { cache: "no-store" });
      if (!res.ok) throw new Error(await readBridgeReply(res));
      const { versions } = (await res.json()) as { versions: KnowledgeVersion[] };
      if (request === editorRequest.current) setHistory(versions);
    } catch (cause) {
      if (request === editorRequest.current) setError(cause instanceof Error ? cause.message : "History is unavailable.");
    }
  }

  function adoptCurrent(keepDraft: boolean) {
    if (!conflict) return;
    if (keepDraft && selected) {
      setTitle(title === selected.title ? conflict.title : title);
      setBody(body === selected.body ? conflict.body : body);
      setStaffOnly(staffOnly === selected.staff_only ? conflict.staff_only : staffOnly);
    }
    setSelected(conflict);
    if (!keepDraft) {
      setTitle(conflict.title);
      setBody(conflict.body);
      setStaffOnly(conflict.staff_only);
      setReason("");
    }
    setConflict(null);
    setError("");
    setNotice(keepDraft ? "Draft kept. Review it against the latest version before saving." : "Current version loaded.");
  }

  async function reloadCurrent() {
    if (!selected) return;
    const request = ++editorRequest.current;
    const openedDraft = draftRevision.current;
    try {
      const res = await fetch(`${BASE}/${encodeURIComponent(selected.id)}`, { cache: "no-store" });
      const item = res.ok ? ((await res.json()) as { item?: unknown }).item : null;
      if (request !== editorRequest.current) return;
      if (!fullItem(item) || item.id !== selected.id) throw new Error("Current document unavailable.");
      if (draftRevision.current !== openedDraft) {
        setError("Your draft changed while loading. Keep editing or load again to discard it.");
        return;
      }
      setPendingOpen(null);
      setSelected(item);
      setTitle(item.title);
      setBody(item.body);
      setStaffOnly(item.staff_only);
      setReason("");
      setUncertain(false);
      setConflict(null);
      setError("");
      setNotice("Current version loaded.");
      setRevision((value) => value + 1);
    } catch {
      if (request === editorRequest.current) setError("The current document could not be loaded. Keep your draft and try again.");
    }
  }

  if (!visible) return null;
  if (roleLoading) return <section className="p-5" data-testid="knowledge-view"><PageHeader title="Knowledge" /><p className="text-sm text-muted-foreground">Checking access…</p></section>;
  if (!isOperatorRole(role)) return <section className="p-5" data-testid="knowledge-view">
    <PageHeader title="Knowledge" />
    <EmptyState icon={FileText} title="Knowledge is an operator screen"
      description="An owner or admin can edit team knowledge here. The service checks access again on every request." />
  </section>;

  if (providerMissing) return <section className="space-y-4 p-5" data-testid="knowledge-view">
    <PageHeader title="Knowledge" description="Team-taught documents and linked reference material." />
    <EmptyState icon={FileText} title="Knowledge is unavailable on this workspace"
      description="The knowledge service is not configured here." />
    <Button size="sm" variant="outline" aria-label="Refresh" onClick={() => setRevision((value) => value + 1)}>
      <RefreshCw size={15} /> Refresh
    </Button>
  </section>;

  const needsReview = warnings.some(({ id }) => id === selected?.id);
  const writeBlocked = busy || Boolean(conflict) || uncertain || needsReview;
  const canSave = title.trim().length > 0 && title.length <= TITLE_MAX &&
    body.trim().length > 0 && body.length <= BODY_MAX &&
    reason.trim().length > 0 && reason.length <= REASON_MAX && !writeBlocked;
  const documentUrl = selected ? `${BASE}/${encodeURIComponent(selected.id)}` : BASE;

  return (
    <section className="flex h-full flex-col gap-4 overflow-y-auto p-5" data-testid="knowledge-view">
      <PageHeader title="Knowledge" description="Team-taught documents and linked reference material." />
      <p className="text-sm text-muted-foreground">
        {consumerAgents === null ? "Agents can retrieve matching documents when they search this collection." :
          consumerAgents.length === 0 ? "No agents are listed as consumers of this collection." :
            <>Agents searching this collection: {consumerAgents.join(", ")}.</>}
      </p>
      {builtInRecall && !busy && <KnowledgeSearchPreview key={`${revision}:${selected?.id ?? ""}:${selected?.version ?? ""}:${query}:${showRemoved}`} />}
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex min-w-48 flex-1 flex-col gap-1 text-sm">
          Search knowledge
          <Input type="search" value={queryDraft} onChange={(event) => setQueryDraft(event.target.value)}
            onKeyDown={(event) => { if (event.key === "Enter") setQuery(queryDraft); }} />
        </label>
        <Button size="sm" variant="outline" onClick={() => setQuery(queryDraft)}>Search</Button>
        <label className="flex items-center gap-1 text-sm">
          <input type="checkbox" checked={showRemoved} onChange={(event) => setShowRemoved(event.target.checked)} />
          Show removed
        </label>
        <Button size="sm" disabled={busy} onClick={() => requestOpen("create")}>New document</Button>
        <Button size="sm" variant="outline" aria-label="Refresh" onClick={() => setRevision((value) => value + 1)}>
          <RefreshCw size={15} />
        </Button>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {warnings.length > 0 && (
        <div role="alert" className="space-y-1 rounded-md border border-amber-500/50 bg-amber-500/5 p-3 text-sm">
          <p className="font-medium">Some documents need review</p>
          <p>Ask an operator to compare the saved history with the searchable copy. Other documents are unaffected.</p>
          <ul className="list-inside list-disc break-words">
            {warnings.map(({ id, reason }) => (
              <li key={id}>{rows.find((row) => row.id === id)?.title || id} · {reason === "untracked" ? "Missing history" : "Different versions"}</li>
            ))}
          </ul>
        </div>
      )}
      {notice && <p role="status" className="text-sm text-success">{notice}</p>}
      {pendingOpen && <div className="space-y-2 rounded-md border border-amber-500/50 bg-amber-500/5 p-4 text-sm">
        <p>You have an unsaved draft. Opening another document will discard it.</p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={() => setPendingOpen(null)}>Keep editing</Button>
          <Button size="sm" variant="outline" disabled={busy} onClick={discardAndOpen}>Discard draft and open</Button>
        </div>
      </div>}
      {pendingRestore !== null && selected && <div className="space-y-2 rounded-md border border-amber-500/50 bg-amber-500/5 p-4 text-sm">
        <p>You have an unsaved draft. Restoring an earlier version will discard it.</p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={() => setPendingRestore(null)}>Keep editing</Button>
          <Button size="sm" variant="outline" disabled={writeBlocked} onClick={() => void mutate(
            "POST", `${documentUrl}/restore`,
            { version: pendingRestore, expected_version: selected.version, reason: "Restored an earlier version" },
          )}>Discard draft and restore</Button>
        </div>
      </div>}
      {conflict && <div className="space-y-2 rounded-md border border-amber-500/50 bg-amber-500/5 p-4 text-sm" aria-label="Current version">
        <p className="font-semibold">Current version {conflict.version} · {author(conflict)} · {labelDate(conflict.updated_at)} · {labelSource(conflict)}</p>
        <p>Title: {conflict.title}</p>
        <p>{conflict.staff_only ? "Staff only" : "Team taught"}</p>
        <p className="whitespace-pre-wrap">{conflict.body}</p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={() => adoptCurrent(false)}>Use current version</Button>
          {!conflict.removed && <Button size="sm" variant="outline" onClick={() => adoptCurrent(true)}>Edit against latest version</Button>}
        </div>
      </div>}
      {uncertain && selected && <Button size="sm" variant="outline" onClick={() => void reloadCurrent()}>
        Load current document (discard draft)
      </Button>}
      <div className="grid gap-4 lg:grid-cols-[minmax(240px,1fr)_minmax(320px,2fr)]">
        <div className="space-y-2" aria-label="Documents">
          {loading && rows.length === 0 && <p className="text-sm text-muted-foreground">Loading knowledge…</p>}
          {!loading && !error && rows.length === 0 && <p className="text-sm text-muted-foreground">No documents found.</p>}
          {rows.map((row) => {
            const summary = (
              <>
                <span className="font-medium">{row.title}</span>
                <span className="block text-xs text-muted-foreground">{row.kind === "external" ? "External reference" : row.staff_only ? "Staff only" : "Team taught"}{row.removed ? " · Removed" : ""}</span>
                {row.excerpt && <span className="block text-xs text-muted-foreground">{row.excerpt}</span>}
                {row.updated_by && <span className="block text-xs text-muted-foreground">{author(row)} · {labelDate(row.updated_at)} · {labelSource(row)}</span>}
              </>
            );
            const link = row.kind === "external" ? safeLink(row.source_url) : null;
            return link ? (
              <a key={row.id} href={link} target="_blank" rel="noopener noreferrer"
                className="block rounded-md border border-border p-3 text-sm hover:bg-accent">{summary}</a>
            ) : row.kind === "external" ? (
              <div key={row.id} className="rounded-md border border-border p-3 text-sm">{summary}</div>
            ) : (
              <button key={row.id} type="button" disabled={busy} onClick={() => requestOpen(row)}
                className="block w-full rounded-md border border-border p-3 text-left text-sm hover:bg-accent">{summary}</button>
            );
          })}
          {cursor && <Button size="sm" variant="outline" disabled={loading} onClick={() => void load(cursor)}>Load more</Button>}
        </div>
        {(creating || selected) && (
          <div className="space-y-3 rounded-md border border-border p-4" data-testid="knowledge-editor">
            <h2 className="text-base font-semibold">{creating ? "New document" : needsReview ? "Review document" : selected?.removed ? "Removed document" : "Edit document"}</h2>
            {selected && <p className="text-xs text-muted-foreground">Version {selected.version} · {author(selected)} · {labelDate(selected.updated_at)} · {labelSource(selected)}</p>}
            <label className="block text-sm" htmlFor="knowledge-title">Title</label>
            <Input id="knowledge-title" maxLength={TITLE_MAX} value={title} onChange={(event) => { draftRevision.current++; setTitle(event.target.value); }} disabled={selected?.removed || needsReview || replacing} />
            <label className="block text-sm" htmlFor="knowledge-body">Body</label>
            <textarea id="knowledge-body" maxLength={BODY_MAX} value={body} onChange={(event) => { draftRevision.current++; setBody(event.target.value); }}
              disabled={selected?.removed || needsReview || replacing} className="min-h-40 w-full rounded-md border border-input bg-card p-2 text-sm" />
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" aria-describedby="knowledge-audience" checked={staffOnly} onChange={(event) => { draftRevision.current++; setStaffOnly(event.target.checked); }} disabled={selected?.removed || needsReview || replacing} />
              Staff only
            </label>
            <p id="knowledge-audience" className="text-xs text-muted-foreground">
              On the built-in service, staff-only documents stay out of general agent memory search. Leave it off for shared guidance.
            </p>
            {!selected?.removed && <>
              <label className="block text-sm" htmlFor="knowledge-reason">Reason</label>
              <Input id="knowledge-reason" disabled={needsReview || replacing} maxLength={REASON_MAX} value={reason} onChange={(event) => { draftRevision.current++; setReason(event.target.value); }} />
              <Button size="sm" disabled={!canSave} onClick={() => void mutate(
                creating ? "POST" : "PUT", documentUrl,
                { title: title.trim(), body: body.trim(), staff_only: staffOnly, reason: reason.trim(),
                  ...(!creating && selected ? { expected_version: selected.version } : {}) },
              )}>{creating ? "Create" : "Save"}</Button>
            </>}
            {selected && <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="outline" onClick={() => void showHistory()}>History</Button>
              {!selected.removed && <Button size="sm" variant="outline" disabled={writeBlocked} onClick={() => setRemoving(true)}>Remove document</Button>}
            </div>}
            {removing && selected && <div className="space-y-2 rounded-md border border-border p-3">
              <label className="block text-sm" htmlFor="knowledge-removal-reason">Removal reason</label>
              <Input id="knowledge-removal-reason" maxLength={REASON_MAX} value={reason} onChange={(event) => { draftRevision.current++; setReason(event.target.value); }} disabled={replacing} />
              <Button size="sm" disabled={!reason.trim() || writeBlocked} onClick={() => void mutate("DELETE", documentUrl,
                { reason: reason.trim(), expected_version: selected.version })}>Confirm remove</Button>
              <Button size="sm" variant="outline" onClick={() => setRemoving(false)}>Cancel</Button>
            </div>}
            {history && <div className="space-y-2" aria-label="Document history">
              {history.map((version) => <div key={version.version} className="rounded-md border border-border p-2 text-sm">
                <p>Version {version.version} · {author(version)} · {labelDate(version.updated_at)} · {labelSource(version)}</p>
                <p>{version.reason}</p>
                <p className="whitespace-pre-wrap">{version.body}</p>
                <p>{version.staff_only ? "Staff only" : "Team taught"}{version.removed ? " · Removed" : ""}</p>
                {!version.removed && version.version !== selected?.version && <Button size="xs" variant="outline" aria-label={`Restore version ${version.version}`}
                  disabled={writeBlocked} onClick={() => {
                    if (dirty) setPendingRestore(version.version);
                    else void mutate("POST", `${documentUrl}/restore`,
                      { version: version.version, expected_version: selected?.version, reason: "Restored an earlier version" });
                  }}>Restore</Button>}
              </div>)}
            </div>}
          </div>
        )}
      </div>
    </section>
  );
}
