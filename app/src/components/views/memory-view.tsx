"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Brain, RefreshCw, Search } from "lucide-react";

import { EmptyState } from "@/components/business/empty-state";
import { PageHeader } from "@/components/business/page-header";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { isOperatorRole } from "@/components/layout/nav-config";
import { readBridgeReply } from "@/lib/bridge/read-reply";
import { useRowActions } from "@/lib/bridge/row-actions";
import { BRIDGE_UNREACHABLE } from "@/lib/bridge/use-bridge-poll";
import { ListSkeleton } from "@/components/business/list-skeleton";

/**
 * Observe › Memory — what this tenant believes, and the one way to stop
 * believing it.
 *
 * The Memory page reads facts, previews a withdrawal, and edits or
 * forgets the exact revision its operator reviewed.
 *
 * * `GET /api/memory/facts` has **two orders**, not one. Without `q` it is
 *   `id DESC` with keyset pagination; with `q` it is a relevance ranking, and
 *   `next_cursor` is then always `null` — sending a `cursor` alongside a `q` is
 *   a 422, because a ranking has no keyset. So the pager is not merely empty in
 *   search mode, it is **absent**, and the lever a ranked page has instead is
 *   `limit`.
 * * `q` and `entity` **compose**, which means a searched page can come back
 *   shorter than `limit` for a reason that has nothing to do with how many
 *   facts match. Nothing on this page counts results or says "N of M".
 * * `POST …/forget` **bounds** the named fact — `is_active=false`,
 *   `valid_to=now()` — and retires exact linked consolidation summaries.
 *   Separately active facts and original history remain. Generated working
 *   context can refresh while independent notes may still quote the text.
 *
 * `references.blocks_scanned: false` is not "no blocks". Below twelve
 * characters the bridge skips the scan, because `strpos(content, '')` is 1 in
 * Postgres and a stub fact reported every block on the instance as citing it.
 * A warning that cries wolf is the one that gets ignored, so a short fact says
 * "too short to check" and warns about nothing.
 *
 * `PATCH …/facts/{id}` **corrects** one active fact — its text, its entities
 * or both — with a reason. The bridge keeps the original in the fact history
 * first and marks the row `operator_confirmed`, which is the badge here. A
 * correction that would duplicate another active fact is a 409, and the
 * editor stays open with the draft so the operator can change it.
 *
 * No optimistic updates anywhere: a row changes because the forget's or the
 * edit's own response said so, or because a 409 said the row was already stale.
 */

const BRIDGE = "/api/bridge";

/** Every `q` request costs an embedding call, so the box waits for a pause. */
export const SEARCH_DEBOUNCE_MS = 400;

const PAGE_LIMIT = 50;
/** The route's own ceiling. The only lever a ranked page has. */
const WIDE_LIMIT = 200;

const REASON_MIN = 3;
const REASON_MAX = 500;
/** The bridge's ceilings for an edited fact: trimmed text, entity count, one name. */
const FACT_TEXT_MAX = 2000;
const ENTITIES_MAX = 50;
const ENTITY_CHARS_MAX = 200;

type ActiveFilter = "true" | "false" | "all";

const ACTIVE_FILTERS: Array<{ id: ActiveFilter; label: string }> = [
  { id: "true", label: "Active" },
  { id: "false", label: "Inactive" },
  { id: "all", label: "All" },
];

export interface Fact {
  id: number;
  readStamp: string | null;
  factText: string;
  entities: string[];
  isActive: boolean;
  validFrom: string | null;
  validTo: string | null;
  confidence: number | null;
  source: string | null;
  createdAt: string | null;
  supersededBy: number | null;
  /** Explicitly eligible previously replaced original, as decided by the bridge. */
  canForgetReplaced: boolean;
  /** Set by an operator's edit: when, and by whom. */
  operatorConfirmed: { at: string | null; by: string | null } | null;
  /** An edit the embedding provider could not embed: ranked by the old wording. */
  embeddingStale: boolean;
}

/** What the operator is typing into one fact's editor. */
interface EditDraft {
  text: string;
  /** null keeps the stored names intact, even if one contains a comma. */
  entities: string | null;
  reason: string;
  /** The version opened for this draft, independent of later list refreshes. */
  opened: Fact;
  reviewRequired: boolean;
  saving: boolean;
}

function editDraft(fact: Fact): EditDraft {
  return {
    opened: fact,
    text: fact.factText,
    entities: null,
    reason: "",
    reviewRequired: false,
    saving: false,
  };
}

function draftEntities(draft: EditDraft): string[] {
  return draft.entities === null ? draft.opened.entities : entityList(draft.entities);
}

/** Keep only the person's changes when they choose to review a newer version. */
function reviewedDraft(draft: EditDraft, current: Fact): EditDraft {
  const next = editDraft(current);
  if (draft.text.trim() !== draft.opened.factText.trim()) next.text = draft.text;
  // One name with a comma and two distinct names can look identical in the input.
  const names = draftEntities(draft);
  const original = draft.opened.entities;
  if (names.length !== original.length || names.some((name, i) => name !== original[i])) {
    next.entities = draft.entities;
  }
  next.reason = draft.reason;
  return next;
}

/**
 * The comma-separated entities field as the list it saves: trimmed, no blanks,
 * and no repeats ignoring case (the bridge's rule), keeping the first spelling.
 */
export function entityList(raw: string): string[] {
  const names: string[] = [];
  const seen = new Set<string>();
  for (const part of raw.split(",")) {
    const name = part.trim();
    const key = name.toLowerCase();
    if (name && !seen.has(key)) {
      seen.add(key);
      names.push(name);
    }
  }
  return names;
}

interface References {
  entities: string[];
  episodes: number;
  insights: number | null;
  archivedInputs: number | null;
  blocks: string[];
  blocksScanned: boolean;
}

interface Preview {
  fact: Fact | null;
  wouldDeactivate: number[];
  references: References;
  replaced: boolean;
  alreadyInactive: boolean;
}

/** `record` without the row `id` — a closed card or editor, by key. */
function without<T>(record: Record<number, T>, id: number): Record<number, T> {
  const next = { ...record };
  delete next[id];
  return next;
}

function str(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function readStamp(value: unknown): string | null {
  return typeof value === "string" && /^[0-9a-f]{64}$/.test(value) ? value : null;
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
}

/** One fact, however thin the row that produced it turns out to be. */
export function normalizeFact(entry: unknown): Fact | null {
  if (!entry || typeof entry !== "object") return null;
  const row = entry as Record<string, unknown>;
  if (typeof row.id !== "number") return null;
  return {
    id: row.id,
    readStamp: readStamp(row.read_stamp),
    factText: typeof row.fact_text === "string" ? row.fact_text : "",
    entities: strings(row.entities),
    // Absent is not active: a row whose state cannot be read must not be
    // rendered as one an operator still has to act on.
    isActive: row.is_active === true,
    validFrom: str(row.valid_from),
    validTo: str(row.valid_to),
    confidence: typeof row.confidence === "number" ? row.confidence : null,
    source: str(row.source),
    createdAt: str(row.created_at),
    supersededBy: typeof row.superseded_by === "number" ? row.superseded_by : null,
    canForgetReplaced: row.can_forget_replaced === true,
    operatorConfirmed: confirmation(row.operator_confirmed),
    embeddingStale: row.embedding_stale === true,
  };
}

function confirmation(value: unknown): Fact["operatorConfirmed"] {
  if (!value || typeof value !== "object") return null;
  const record = value as Record<string, unknown>;
  return { at: str(record.at), by: str(record.by) };
}

function normalizePreview(body: unknown): Preview {
  const root = (body ?? {}) as Record<string, unknown>;
  const refs = (root.references ?? {}) as Record<string, unknown>;
  return {
    fact: normalizeFact(root.fact),
    wouldDeactivate: Array.isArray(root.would_deactivate)
      ? root.would_deactivate.filter((v): v is number => typeof v === "number")
      : [],
    references: {
      entities: strings(refs.entities),
      episodes: typeof refs.episodes === "number" ? refs.episodes : 0,
      insights: Number.isSafeInteger(refs.insights) && (refs.insights as number) >= 0
        ? (refs.insights as number)
        : null,
      archivedInputs: Number.isSafeInteger(refs.archived_inputs) && (refs.archived_inputs as number) >= 0
        ? (refs.archived_inputs as number)
        : null,
      blocks: strings(refs.blocks),
      // Absent reads as NOT scanned, so an older bridge warns about nothing
      // rather than warning about everything.
      blocksScanned: refs.blocks_scanned === true,
    },
    replaced: root.replaced === true,
    alreadyInactive: root.already_inactive === true,
  };
}

/** Absent or malformed fields in older replies do not prove a withdrawal. */
function withdrawalReceipt(body: unknown): { ids: number[]; message: string } | null {
  if (!body || typeof body !== "object") return null;
  const receipt = body as Record<string, unknown>;
  function ids(value: unknown): number[] | null {
    if (!Array.isArray(value) || !value.every((id) => Number.isSafeInteger(id) && id > 0)) {
      return null;
    }
    return [...new Set<number>(value)];
  }
  const summaries = ids(receipt.withdrawn_summary_ids);
  const copies = ids("withdrawn_copy_ids" in receipt ? receipt.withdrawn_copy_ids : []);
  if (!summaries || !copies) return null;
  const changes: string[] = [];
  if (copies.length) changes.push(copies.length === 1 ? "1 linked copy" : copies.length + " linked copies");
  if (summaries.length) {
    changes.push(summaries.length === 1 ? "1 linked summary" : summaries.length + " linked summaries");
  }
  return {
    ids: [...copies, ...summaries],
    message: changes.length ? changes.join(" and ") + " marked inactive." : "No linked summaries were marked inactive.",
  };
}

function when(value: string | null): string {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

export interface FactsQuery {
  query: string;
  entity: string;
  active: ActiveFilter;
  limit: number;
  cursor?: string;
}

/**
 * The one place a facts request is spelled.
 *
 * Its own exported function rather than a closure inside the component so the
 * rule below can be tested for what it is: `cursor` is **dropped** when `q` is
 * set, because the route answers that pair with a 422 — "cursor cannot be
 * combined with q; a relevance ranking has no keyset". The page also hides the
 * pager in search mode, so the two of them are belt and braces; a guard that
 * can only be reached through a control that is not on the screen is exactly
 * the kind this repo has shipped inert before, and this one is reachable from
 * a test.
 */
export function factsUrl({ query, entity, active, limit, cursor }: FactsQuery): string {
  const params = new URLSearchParams();
  if (query) params.set("q", query);
  if (entity) params.set("entity", entity);
  params.set("active", active);
  params.set("limit", String(limit));
  if (cursor && !query) params.set("cursor", cursor);
  return `${BRIDGE}/api/memory/facts?${params.toString()}`;
}

export interface MemoryViewProps {
  /** The shell keeps every opened view mounted; this is the load gate. */
  visible?: boolean;
  /** Session role. UX only — the bridge gates every memory route itself. */
  role?: string | null;
  /** The session has not resolved yet, so the role is unknown — not "denied". */
  roleLoading?: boolean;
}

export function MemoryView({ visible = true, role, roleLoading = false }: MemoryViewProps) {
  const [facts, setFacts] = useState<Fact[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [paging, setPaging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /**
   * The bridge says this listing is not this caller's. Not a failure — the
   * rule `use-bridge-poll`'s header states for the whole Helm, which this view
   * has to keep even though it hand-rolls its fetch. Reachable without any
   * bridge change: the Helm decides "operator" from the session role, and
   * `require_operator` also demands the platform tenant and a human session.
   */
  const [forbidden, setForbidden] = useState(false);

  // Two pairs on purpose: the DRAFT is what the operator is typing, the
  // applied value is what has been asked for. Only the applied pair is in the
  // request, and only it is a dependency of the load.
  const [queryDraft, setQueryDraft] = useState("");
  const [entityDraft, setEntityDraft] = useState("");
  const [query, setQuery] = useState("");
  const [entity, setEntity] = useState("");
  const [active, setActive] = useState<ActiveFilter>("true");
  const [limit, setLimit] = useState(PAGE_LIMIT);

  const [previews, setPreviews] = useState<Record<number, Preview>>({});
  const [withdrawnReceipts, setWithdrawnReceipts] = useState<Record<number, string>>({});
  const [reasons, setReasons] = useState<Record<number, string>>({});
  const reasonRefs = useRef<Record<number, HTMLInputElement | null>>({});
  const [drafts, setDrafts] = useState<Record<number, EditDraft>>({});
  const editReasonRefs = useRef<Record<number, HTMLInputElement | null>>({});
  const editTextRefs = useRef<Record<number, HTMLTextAreaElement | null>>({});

  const { busyRow, rowErrors, act, clearRow, setRowError } = useRowActions();

  const operator = isOperatorRole(role);
  const mayRead = operator || roleLoading;

  useEffect(() => {
    if (queryDraft === query && entityDraft === entity) return;
    const timer = setTimeout(() => {
      setQuery(queryDraft);
      setEntity(entityDraft);
      setLimit(PAGE_LIMIT);
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [queryDraft, entityDraft, query, entity]);

  const listUrl = useCallback(
    (cursor?: string) => factsUrl({ query, entity, active, limit, cursor }),
    [query, entity, active, limit]
  );

  const load = useCallback(
    async (cursor?: string) => {
      if (cursor) setPaging(true);
      else setLoading(true);
      try {
        const res = await fetch(listUrl(cursor));
        if (!res.ok) {
          if (res.status === 403) {
            setForbidden(true);
            setError(null);
            return;
          }
          setError(await readBridgeReply(res));
          return;
        }
        setForbidden(false);
        const body = (await res.json()) as Record<string, unknown>;
        const page = Array.isArray(body.facts)
          ? body.facts.map(normalizeFact).filter((f): f is Fact => f !== null)
          : [];
        setFacts((previous) => (cursor ? [...previous, ...page] : page));
        if (!cursor) setWithdrawnReceipts({});
        setNextCursor(typeof body.next_cursor === "string" ? body.next_cursor : null);
        setError(null);
      } catch {
        setError(BRIDGE_UNREACHABLE);
      } finally {
        setLoading(false);
        setPaging(false);
      }
    },
    [listUrl]
  );

  useEffect(() => {
    if (!visible || !operator) return;
    void load();
  }, [visible, operator, load]);

  /** The row as the SERVER last described it — never as this page hoped. */
  const replaceFact = useCallback((fact: Fact) => {
    setFacts((previous) => previous.map((row) => (row.id === fact.id ? fact : row)));
  }, []);

  /** Only a successful committed response can retire loaded rows. */
  const applyWithdrawalReceipt = useCallback((id: number, body: unknown) => {
    const receipt = withdrawalReceipt(body);
    if (receipt === null) return;
    const { ids, message } = receipt;
    const retired = new Set(ids);
    setFacts((previous) =>
      previous.map((row) => (retired.has(row.id) ? { ...row, isActive: false } : row))
    );
    setPreviews((previous) => {
      const next = { ...previous };
      for (const retiredId of ids) delete next[retiredId];
      return next;
    });
    setWithdrawnReceipts((previous) => ({ ...previous, [id]: message }));
  }, []);

  const openPreview = useCallback(
    (fact: Fact) => {
      void act(
        String(fact.id),
        `${BRIDGE}/api/memory/facts/${fact.id}/forget/preview`,
        { method: "POST" },
        (body) => {
          const preview = normalizePreview(body);
          setPreviews((previous) => ({ ...previous, [fact.id]: preview }));
          if (preview.fact?.id === fact.id) replaceFact(preview.fact);
          setReasons((previous) => ({ ...previous, [fact.id]: previous[fact.id] ?? "" }));
        }
      );
    },
    [act, replaceFact]
  );

  const closePreview = useCallback(
    (id: number) => {
      setPreviews((previous) => without(previous, id));
      clearRow(String(id));
    },
    [clearRow]
  );

  const confirmForget = useCallback(
    (id: number) => {
      const preview = previews[id];
      const previewFact = preview?.fact;
      if (preview?.alreadyInactive || !previewFact?.readStamp || previewFact.id !== id ||
        (!previewFact.isActive && !preview.replaced)) return;
      const reason = reasons[id] ?? "";
      void act(
        String(id),
        `${BRIDGE}/api/memory/facts/${id}/forget`,
        { method: "POST", body: JSON.stringify({ reason, read_stamp: previewFact.readStamp }) },
        (body) => {
          const reply = (body ?? {}) as Record<string, unknown>;
          const saved = reply.fact;
          const fact = normalizeFact(saved);
          const inactive = saved !== null && typeof saved === "object" &&
            (saved as Record<string, unknown>).is_active === false;
          if (fact?.id !== id || !fact.readStamp || !inactive || reply.forgotten !== true) {
            setRowError(String(id), "The saved fact could not be verified. Refresh before another change.");
            setPreviews((previous) => without(previous, id));
            return;
          }
          replaceFact({ ...fact, canForgetReplaced: false });
          applyWithdrawalReceipt(id, body);
          setPreviews((previous) => without(previous, id));
          setReasons((previous) => ({ ...previous, [id]: "" }));
        },
        (res) => {
          if (res.status === 412) {
            if (!previewFact.isActive) {
              setRowError(String(id), "This archived fact changed. Refresh and open a new Forget preview.");
            }
            setPreviews((previous) => without(previous, id));
            return;
          }
          if (res.status === 409) {
            setFacts((previous) =>
              previous.map((row) => (row.id === id ? { ...row, isActive: false, canForgetReplaced: false } : row))
            );
            setPreviews((previous) => without(previous, id));
          }
          if (res.status === 422) reasonRefs.current[id]?.focus();
        }
      );
    },
    [act, previews, reasons, replaceFact, applyWithdrawalReceipt, setRowError]
  );

  const openEditor = useCallback(
    (fact: Fact) => {
      clearRow(String(fact.id));
      setDrafts((previous) => ({ ...previous, [fact.id]: editDraft(fact) }));
    },
    [clearRow]
  );

  const closeEditor = useCallback(
    (id: number) => {
      setDrafts((previous) => without(previous, id));
      clearRow(String(id));
    },
    [clearRow]
  );

  const updateDraft = useCallback((id: number, change: Partial<EditDraft>) => {
    setDrafts((previous) => {
      const current = previous[id];
      return current ? { ...previous, [id]: { ...current, ...change } } : previous;
    });
  }, []);

  const saveEdit = useCallback(
    (id: number) => {
      const draft = drafts[id];
      if (!draft?.opened.readStamp || draft.reviewRequired || draft.saving) return;
      updateDraft(id, { saving: true });
      void act(
        String(id),
        `${BRIDGE}/api/memory/facts/${id}`,
        {
          method: "PATCH",
          body: JSON.stringify({
            fact_text: draft.text,
            entities: draftEntities(draft),
            reason: draft.reason,
            read_stamp: draft.opened.readStamp,
          }),
        },
        (body) => {
          const fact = normalizeFact((body as Record<string, unknown>)?.fact);
          if (fact?.id !== id || !fact.readStamp) {
            setRowError(String(id), "The saved fact could not be verified. Refresh before another change.");
            updateDraft(id, { reviewRequired: true });
            return;
          }
          replaceFact(fact);
          applyWithdrawalReceipt(id, body);
          setDrafts((previous) => without(previous, id));
        },
        (res, message) => {
          if (res.status === 412) {
            updateDraft(id, { reviewRequired: true });
            return;
          }
          if (res.status === 409 && /inactive/i.test(message)) {
            setFacts((previous) =>
              previous.map((row) => (row.id === id ? { ...row, isActive: false } : row))
            );
            setDrafts((previous) => without(previous, id));
            return;
          }
          if (res.status === 422 && /reason/i.test(message)) {
            editReasonRefs.current[id]?.focus();
          } else {
            editTextRefs.current[id]?.focus();
          }
        }
      ).finally(() => {
        // A dropped connection or unreadable reply skips both callbacks.
        // Keep the original revision on retry. A completed save removed the draft.
        updateDraft(id, { saving: false });
      });
    },
    [act, drafts, replaceFact, applyWithdrawalReceipt, setRowError, updateDraft]
  );

  const searching = query.length > 0;
  const showPager = !searching && nextCursor !== null;
  const canWiden = searching && limit < WIDE_LIMIT;

  const body = useMemo(() => {
    if (forbidden) {
      return (
        <p className="text-xs text-muted-foreground" data-testid="memory-forbidden">
          The instance&rsquo;s memory is operator-only on this appliance, so there is nothing to show
          here. A role that looks like an operator in this browser can still be refused by the
          bridge — it also requires the platform tenant and a human session. Ask an owner or admin
          on this instance.
        </p>
      );
    }
    if (loading && facts.length === 0) {
      return (
        <ListSkeleton testId="memory-loading" label="Loading what this instance believes" className="p-4" />
      );
    }
    if (facts.length === 0 && !error) {
      return (
        <EmptyState
          testId="memory-empty"
          icon={Brain}
          title={searching ? "Nothing matched that search" : "No facts recorded yet"}
          description={
            searching
              ? "The search is a relevance ranking over this tenant's facts, not a substring match — try fewer words, or widen the search."
              : "Facts are written by the memory pipeline as the fleet works. An instance that has not run yet has none."
          }
        />
      );
    }
    return null;
  }, [forbidden, loading, facts.length, error, searching]);

  if (!visible) return null;

  if (!mayRead) {
    return (
      <div className="flex h-full flex-col gap-3 overflow-y-auto p-4" data-testid="memory-view">
        <PageHeader title="Memory" />
        <EmptyState
          testId="memory-not-yours"
          icon={Brain}
          title="Memory is an operator screen"
          description="What the instance remembers, and the ability to make it stop remembering, belong to an owner or an admin. The bridge refuses these routes to everybody else, including an auditor."
        />
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col gap-3 overflow-y-auto p-4" data-testid="memory-view">
      <PageHeader title="Memory" description="What this instance believes, and where it came from.">
        <Button
          variant="outline"
          size="sm"
          onClick={() => void load()}
          data-testid="memory-refresh"
        >
          <RefreshCw aria-hidden className={loading ? "animate-spin" : undefined} />
          Refresh
        </Button>
      </PageHeader>

      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="relative flex min-w-0 flex-1 items-center sm:max-w-sm">
          <Search
            aria-hidden
            className="pointer-events-none absolute left-2 size-3.5 text-muted-foreground"
          />
          <Input
            data-testid="memory-query"
            aria-label="Search facts"
            placeholder="Search facts"
            value={queryDraft}
            onChange={(event) => setQueryDraft(event.target.value)}
            className="h-8 w-full pl-7 text-sm"
          />
        </span>
        <Input
          data-testid="memory-entity"
          aria-label="Filter by entity"
          placeholder="Entity"
          value={entityDraft}
          onChange={(event) => setEntityDraft(event.target.value)}
          className="h-8 min-w-[120px] max-w-[200px] text-sm"
        />
        <div
          role="group"
          aria-label="Fact state"
          className="flex shrink-0 items-center gap-1 rounded-md border border-border p-0.5"
        >
          {ACTIVE_FILTERS.map((filter) => (
            <button
              key={filter.id}
              type="button"
              aria-pressed={active === filter.id}
              data-testid={`memory-active-${filter.id}`}
              onClick={() => {
                setActive(filter.id);
                setLimit(PAGE_LIMIT);
              }}
              className={`rounded px-2 py-1 text-xs transition-colors ${
                active === filter.id
                  ? "bg-primary/15 text-foreground"
                  : "text-muted-foreground hover:bg-accent/60"
              }`}
            >
              {filter.label}
            </button>
          ))}
        </div>
      </div>

      {searching ? (
        <p data-testid="memory-search-note" className="max-w-3xl text-[11px] text-muted-foreground">
          A search is one ranked page, not a paged list — relevance has no place to resume from, so
          there is no next page. Widen it to rank more candidates instead.
          {canWiden ? (
            <>
              {" "}
              <button
                type="button"
                data-testid="memory-widen"
                onClick={() => setLimit(WIDE_LIMIT)}
                className="underline underline-offset-2 hover:text-foreground"
              >
                Rank {WIDE_LIMIT} candidates
              </button>
            </>
          ) : null}
        </p>
      ) : null}

      {error ? (
        <p
          data-testid="memory-error"
          className="max-w-3xl rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive"
        >
          {error}
        </p>
      ) : null}

      {body}

      {Object.keys(drafts).some((id) => !facts.some((fact) => fact.id === Number(id))) ? (
        <p className="text-xs text-muted-foreground">
          An unsaved draft is outside this list. Clear the filter or refresh to find its current fact.
        </p>
      ) : null}

      <div className="flex min-w-0 flex-col gap-2">
        {facts.map((fact) => {
          const id = String(fact.id);
          const preview = previews[fact.id];
          const reason = reasons[fact.id] ?? "";
          const trimmed = reason.trim().length;
          const reasonOk = trimmed >= REASON_MIN && reason.length <= REASON_MAX;
          const draft = drafts[fact.id];
          const withdrawnMessage = withdrawnReceipts[fact.id];
          const canForgetReplaced = !fact.isActive && fact.canForgetReplaced &&
            fact.supersededBy !== null && fact.readStamp !== null;

          return (
            <div
              key={fact.id}
              data-testid={`memory-fact-${fact.id}`}
              className="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border bg-card p-3"
            >
              <div className="flex min-w-0 flex-wrap items-start gap-2">
                <p className="min-w-0 flex-1 break-words text-sm text-foreground">
                  {fact.factText}
                </p>
                {!fact.isActive ? (
                  <span
                    data-testid={`memory-inactive-${fact.id}`}
                    className="shrink-0 rounded-full border border-warning/30 bg-warning/10 px-2 py-0.5 text-[10px] font-medium text-warning"
                  >
                    inactive
                  </span>
                ) : null}
                {fact.operatorConfirmed ? (
                  <span
                    data-testid={`memory-confirmed-${fact.id}`}
                    title={[
                      fact.operatorConfirmed.by,
                      fact.operatorConfirmed.at ? when(fact.operatorConfirmed.at) : null,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                    className="shrink-0 rounded-full border border-primary/30 bg-primary/10 px-2 py-0.5 text-[10px] font-medium text-primary"
                  >
                    Operator-confirmed
                  </span>
                ) : null}
                {fact.embeddingStale ? (
                  <span
                    data-testid={`memory-index-pending-${fact.id}`}
                    className="min-w-0 break-words text-[10px] text-muted-foreground"
                  >
                    search index pending: ranked by the previous wording until re-indexed
                  </span>
                ) : null}
              </div>

              <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                {fact.entities.map((name) => (
                  <span
                    key={name}
                    data-testid={`memory-chip-${fact.id}-${name}`}
                    className="rounded-full border border-border bg-muted px-2 py-0.5 text-[10px] text-muted-foreground"
                  >
                    {name}
                  </span>
                ))}
                {fact.source ? (
                  <span className="text-[10px] text-muted-foreground">via {fact.source}</span>
                ) : null}
                {fact.confidence !== null ? (
                  <span className="text-[10px] text-muted-foreground">
                    {Math.round(fact.confidence * 100)}% confidence
                  </span>
                ) : null}
              </div>

              <p className="text-[10px] text-muted-foreground/80">
                Recorded {when(fact.createdAt)}
                {fact.validFrom ? ` · valid from ${when(fact.validFrom)}` : ""}
                {fact.validTo ? ` · bounded ${when(fact.validTo)}` : ""}
              </p>

              {fact.supersededBy !== null ? (
                <button
                  type="button"
                  data-testid={`memory-superseded-${fact.id}`}
                  onClick={() => {
                    // Not a link: the newer fact is a row in this same list, so
                    // the honest move is to go and find it rather than to
                    // navigate somewhere that does not exist.
                    setQueryDraft("");
                    setEntityDraft("");
                    setActive("all");
                  }}
                  className="self-start text-[11px] text-muted-foreground underline underline-offset-2 hover:text-foreground"
                >
                  Superseded by fact #{fact.supersededBy}
                </button>
              ) : null}

              {withdrawnMessage !== undefined ? (
                <p data-testid={`memory-withdrawn-${fact.id}`} className="text-[11px] text-muted-foreground">
                  {withdrawnMessage}
                </p>
              ) : null}

              {rowErrors[id] ? (
                <p data-testid={`memory-error-${fact.id}`} className="text-[11px] text-destructive">
                  {rowErrors[id]}
                </p>
              ) : null}

              {(fact.isActive || canForgetReplaced) && !preview && !draft ? (
                <div className="flex items-center gap-2 pt-0.5">
                  {fact.isActive ? (
                    <Button
                      variant="outline"
                      size="sm"
                      data-testid={`memory-edit-${fact.id}`}
                      disabled={busyRow === id}
                      onClick={() => openEditor(fact)}
                    >
                      Edit
                    </Button>
                  ) : null}
                  <Button
                    variant="outline"
                    size="sm"
                    data-testid={`memory-forget-${fact.id}`}
                    disabled={busyRow === id}
                    onClick={() => openPreview(fact)}
                  >
                    {busyRow === id ? "Checking…" : "Forget"}
                  </Button>
                </div>
              ) : null}

              {draft ? (
                <FactEditor
                  id={fact.id}
                  draft={draft}
                  current={fact}
                  inactive={!fact.isActive}
                  onChange={(change) => updateDraft(fact.id, change)}
                  onSave={() => saveEdit(fact.id)}
                  onReview={() => {
                    if (!fact.isActive || !fact.readStamp || fact.readStamp === draft.opened.readStamp) return;
                    updateDraft(fact.id, reviewedDraft(draft, fact));
                    clearRow(id);
                  }}
                  onCancel={() => closeEditor(fact.id)}
                  reasonRef={(element) => {
                    editReasonRefs.current[fact.id] = element;
                  }}
                  textRef={(element) => {
                    editTextRefs.current[fact.id] = element;
                  }}
                />
              ) : null}

              {preview ? (
                <div
                  data-testid={`memory-confirm-${fact.id}`}
                  className="flex min-w-0 flex-col gap-2 rounded-md border border-border bg-muted/40 p-3"
                >
                  <p className="text-[11px] font-medium text-foreground">
                    Forget “{preview.fact?.factText ?? fact.factText}”?
                  </p>
                  <p className="text-[11px] text-muted-foreground">
                    {preview.replaced
                      ? "This records a forget for the previously replaced input. Its existing end date stays the same."
                      : "This marks the fact inactive and gives it an end date."} Nothing is deleted.
                    Linked generated summaries and episodes may also become inactive. Insights can be
                    withdrawn if the model saw this fact, even if they did not cite it.
                    Automatic copies from the same message can also become inactive.
                    Independent facts stay available. Earlier inputs folded into a
                    withdrawn summary may stop appearing in current recall. The change would affect{" "}
                    {preview.wouldDeactivate.length === 1
                      ? "one fact row"
                      : `${preview.wouldDeactivate.length} fact rows`}.
                  </p>
                  <p className="text-[11px] text-muted-foreground">
                    Filed under {preview.references.entities.join(", ") || "no entity"} ·{" "}
                    {preview.references.episodes} episode
                    {preview.references.episodes === 1 ? "" : "s"} linked to this evidence
                    {preview.references.insights !== null
                      ? ` · ${preview.references.insights} active insight${preview.references.insights === 1 ? "" : "s"} linked to this evidence`
                      : ""}
                  </p>

                  {preview.references.archivedInputs !== null && preview.references.archivedInputs > 0 ? (
                    <p
                      data-testid={`memory-archived-inputs-${fact.id}`}
                      className="min-w-0 break-words text-[11px] text-muted-foreground"
                    >
                      At least {preview.references.archivedInputs} other archived input
                      {preview.references.archivedInputs === 1 ? "" : "s"} contributed to the summaries
                      affected by this change.{" "}
                      {preview.references.archivedInputs === 1 ? "It" : "They"} will remain archived.
                    </p>
                  ) : null}

                  {preview.references.blocksScanned && preview.references.blocks.length > 0 ? (
                    <p
                      data-testid={`memory-blocks-warning-${fact.id}`}
                      className="rounded-md border border-warning/30 bg-warning/10 p-2 text-[11px] text-warning"
                    >
                      This wording appears in {preview.references.blocks.length} memory block
                      {preview.references.blocks.length === 1 ? "" : "s"} (
                      {preview.references.blocks.join(", ")}). A change to shared evidence
                      refreshes generated working context.
                      Check manual notes and other blocks for copies.
                    </p>
                  ) : null}

                  {!preview.references.blocksScanned ? (
                    <p
                      data-testid={`memory-blocks-unscanned-${fact.id}`}
                      className="text-[11px] text-muted-foreground"
                    >
                      Too short to check against the memory blocks — a fragment this small matches
                      almost any text, so the bridge does not guess.
                    </p>
                  ) : null}

                  {preview.alreadyInactive ? (
                    <p
                      data-testid={`memory-already-inactive-${fact.id}`}
                      className="text-[11px] text-muted-foreground"
                    >
                      This fact is already inactive; there is nothing left to forget.
                    </p>
                  ) : null}

                  {!preview.fact?.readStamp || preview.fact.id !== fact.id ? (
                    <p className="text-[11px] text-destructive">
                      This preview cannot confirm the current fact. Refresh before forgetting it.
                    </p>
                  ) : null}

                  <div className="flex min-w-0 flex-col gap-1">
                    <Input
                      data-testid={`memory-reason-${fact.id}`}
                      aria-label="Reason for forgetting"
                      placeholder="Why is this being forgotten? (recorded in the audit log)"
                      value={reason}
                      ref={(element) => {
                        reasonRefs.current[fact.id] = element;
                      }}
                      onChange={(event) =>
                        setReasons((previous) => ({ ...previous, [fact.id]: event.target.value }))
                      }
                      className="h-8 w-full text-sm"
                    />
                    <span
                      data-testid={`memory-reason-count-${fact.id}`}
                      className={`text-[10px] ${
                        reason.length > REASON_MAX ? "text-destructive" : "text-muted-foreground"
                      }`}
                    >
                      {reason.length} / {REASON_MAX} — at least {REASON_MIN} characters
                    </span>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      data-testid={`memory-confirm-go-${fact.id}`}
                      disabled={!reasonOk || busyRow === id || !preview.fact?.readStamp ||
                        preview.fact.id !== fact.id || preview.alreadyInactive ||
                        (!preview.fact.isActive && !preview.replaced)}
                      onClick={() => confirmForget(fact.id)}
                    >
                      {busyRow === id ? "Forgetting…" : "Forget this fact"}
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      data-testid={`memory-confirm-cancel-${fact.id}`}
                      onClick={() => closePreview(fact.id)}
                    >
                      Cancel
                    </Button>
                  </div>
                </div>
              ) : null}
            </div>
          );
        })}
      </div>

      {showPager ? (
        <div className="flex justify-center pb-2">
          <Button
            variant="outline"
            size="sm"
            data-testid="memory-load-more"
            disabled={paging}
            onClick={() => void load(nextCursor ?? undefined)}
          >
            {paging ? "Loading…" : "Load more"}
          </Button>
        </div>
      ) : null}

      <p className="max-w-3xl pb-2 text-[11px] text-muted-foreground">
        Forgetting an active fact gives it an end date. Forgetting a replaced original keeps its
        existing end date and can withdraw linked generated statements. Neither deletes the row.
        Editing keeps the original text in the
        fact&rsquo;s history and marks the fact operator-confirmed. Either way the audit record
        carries the fact id and the reason — never the text.
      </p>
    </div>
  );
}

interface FactEditorProps {
  id: number;
  draft: EditDraft;
  current: Fact;
  inactive: boolean;
  onChange: (change: Partial<EditDraft>) => void;
  onSave: () => void;
  onReview: () => void;
  onCancel: () => void;
  reasonRef: (element: HTMLInputElement | null) => void;
  textRef: (element: HTMLTextAreaElement | null) => void;
}

/** One fact's inline editor. The draft lives in the view; this only renders it. */
function FactEditor({
  id,
  draft,
  current,
  inactive,
  onChange,
  onSave,
  onReview,
  onCancel,
  reasonRef,
  textRef,
}: FactEditorProps) {
  const busy = draft.saving;
  const chips = draftEntities(draft);
  // Counted trimmed, as the bridge counts it.
  const text = draft.text.trim();
  const textOk = text.length > 0 && text.length <= FACT_TEXT_MAX;
  const entitiesNote =
    chips.length > ENTITIES_MAX
      ? `A fact may carry at most ${ENTITIES_MAX} entities.`
      : chips.some((name) => name.length > ENTITY_CHARS_MAX)
        ? `An entity name may be at most ${ENTITY_CHARS_MAX} characters.`
        : null;
  const reasonLength = draft.reason.trim().length;
  const reasonOk = reasonLength >= REASON_MIN && draft.reason.length <= REASON_MAX;

  return (
    <div
      data-testid={`memory-editor-${id}`}
      className="flex min-w-0 flex-col gap-2 rounded-md border border-border bg-muted/40 p-3"
    >
      <p className="text-[11px] text-muted-foreground">
        The current text is kept in the fact&rsquo;s history before it changes, and the fact is
        marked operator-confirmed.
      </p>
      {draft.reviewRequired ? (
        <div className="space-y-1.5 border-l-2 border-primary/40 pl-2 text-xs text-foreground">
          {current.readStamp && current.readStamp !== draft.opened.readStamp && current.isActive ? (
            <>
              <p className="font-medium text-foreground">Current saved fact</p>
              <p className="break-words">{current.factText}</p>
              {current.entities.length > 0 ? (
                <ul aria-label="Current linked names" className="list-disc break-words pl-4">
                  {current.entities.map((name) => (
                    <li key={name}>{name}</li>
                  ))}
                </ul>
              ) : (
                <p>No linked names</p>
              )}
              <p>
                Keep your edits and use the latest values for fields you left unchanged. Check both
                fields before saving.
              </p>
              <Button
                size="sm"
                variant="outline"
                className="h-auto max-w-full whitespace-normal py-1.5"
                onClick={onReview}
              >
                Review current fact
              </Button>
            </>
          ) : (
            <p>Refresh to see the latest version. Your draft and reason are still here.</p>
          )}
        </div>
      ) : null}
      {!draft.opened.readStamp ? (
        <p className="text-[11px] text-destructive">
          This fact has no verified version. Refresh before editing it.
        </p>
      ) : null}
      {inactive ? (
        <p data-testid={`memory-edit-inactive-${id}`} className="text-[11px] text-muted-foreground">
          This fact became inactive. Your unsent draft remains for comparison.
        </p>
      ) : null}
      <textarea
        data-testid={`memory-edit-text-${id}`}
        aria-label="Fact text"
        value={draft.text}
        readOnly={busy}
        ref={textRef}
        rows={3}
        onChange={(event) => onChange({ text: event.target.value })}
        className="w-full min-w-0 resize-y rounded-md border border-input bg-background px-2 py-1.5 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      />
      {!textOk ? (
        <span data-testid={`memory-edit-text-note-${id}`} className="text-[10px] text-destructive">
          {text.length === 0
            ? "A fact cannot be edited into nothing — forget it instead."
            : `A fact may be at most ${FACT_TEXT_MAX} characters (${text.length} now).`}
        </span>
      ) : null}

      <div className="flex min-w-0 flex-col gap-1">
        <Input
          data-testid={`memory-edit-entities-${id}`}
          aria-label="Entities, separated by commas"
          placeholder="Entities, separated by commas"
          value={draft.entities ?? draft.opened.entities.join(", ")}
          readOnly={busy}
          onChange={(event) => {
            const raw = event.target.value;
            onChange({ entities: raw === draft.opened.entities.join(", ") ? null : raw });
          }}
          className="h-8 w-full text-sm"
        />
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          {chips.length === 0 ? (
            <span className="text-[10px] text-muted-foreground">Filed under no entity</span>
          ) : (
            chips.map((name) => (
              <span
                key={name}
                data-testid={`memory-edit-chip-${id}-${name}`}
                className="rounded-full border border-border bg-muted px-2 py-0.5 text-[10px] text-muted-foreground"
              >
                {name}
              </span>
            ))
          )}
        </div>
        {entitiesNote ? (
          <span
            data-testid={`memory-edit-entities-note-${id}`}
            className="text-[10px] text-destructive"
          >
            {entitiesNote}
          </span>
        ) : null}
      </div>

      <div className="flex min-w-0 flex-col gap-1">
        <Input
          data-testid={`memory-edit-reason-${id}`}
          aria-label="Reason for the edit"
          placeholder="Why is this being corrected? (recorded in the audit log)"
          value={draft.reason}
          readOnly={busy}
          ref={reasonRef}
          onChange={(event) => onChange({ reason: event.target.value })}
          className="h-8 w-full text-sm"
        />
        <span
          data-testid={`memory-edit-reason-count-${id}`}
          className={`text-[10px] ${
            draft.reason.length > REASON_MAX ? "text-destructive" : "text-muted-foreground"
          }`}
        >
          {draft.reason.length} / {REASON_MAX} — at least {REASON_MIN} characters
        </span>
      </div>

      <p className="text-xs text-muted-foreground">
        Changing the text also retires matching automatic copies and linked summaries.
        Independent facts stay available.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          data-testid={`memory-edit-save-${id}`}
          disabled={
            !textOk ||
            entitiesNote !== null ||
            !reasonOk ||
            busy ||
            !draft.opened.readStamp ||
            draft.reviewRequired ||
            inactive
          }
          onClick={onSave}
        >
          {busy ? "Saving…" : "Save"}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          data-testid={`memory-edit-cancel-${id}`}
          disabled={busy}
          onClick={onCancel}
        >
          Cancel
        </Button>
      </div>
    </div>
  );
}

export default MemoryView;
