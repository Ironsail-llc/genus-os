"use client";

import { useState } from "react";
import { Check, ExternalLink, History, Loader2, Mail, Sparkles, UserRound } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type {
  DecidePayload,
  ReviewAction,
  ReviewDecision,
  ReviewEditableField,
  ReviewItem,
  ReviewSchema,
  ReviewSection,
} from "@/lib/rooms/review";

export interface ReviewItemPaneProps {
  schema: ReviewSchema;
  item: ReviewItem | null;
  decisions: ReviewDecision[];
  canDecide: boolean;
  onDecide: (payload: DecidePayload) => Promise<{ ok: boolean; error?: string; conflict?: boolean }>;
  onReload?: () => void;
}

function buttonVariant(style: ReviewAction["style"]): "default" | "outline" | "destructive" {
  if (style === "primary") return "default";
  if (style === "destructive") return "destructive";
  return "outline";
}

function SectionBlock({ section }: { section: ReviewSection }) {
  if (section.kind === "summary") {
    return (
      <section className="rounded-lg border border-border bg-card p-3">
        {section.title && <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{section.title}</h3>}
        <p className="whitespace-pre-wrap text-sm text-foreground">{section.text}</p>
      </section>
    );
  }
  if (section.kind === "reasons") {
    return (
      <section className="rounded-lg border border-border bg-card p-3">
        {section.title && <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{section.title}</h3>}
        <ul className="list-disc space-y-1 pl-4 text-xs text-foreground">
          {section.items.map((line, i) => (
            <li key={i}>{line}</li>
          ))}
        </ul>
      </section>
    );
  }
  if (section.kind === "evidence_links") {
    return (
      <section className="rounded-lg border border-border bg-card p-3">
        {section.title && <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{section.title}</h3>}
        <ul className="space-y-1.5 text-xs">
          {section.links.map((link, i) => (
            <li key={i} className="flex flex-wrap items-center gap-2">
              <a
                href={link.url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 font-medium text-primary hover:underline"
              >
                <ExternalLink className="size-3" aria-hidden />
                {link.label}
              </a>
              {link.note && <span className="text-muted-foreground">— {link.note}</span>}
            </li>
          ))}
        </ul>
      </section>
    );
  }
  if (section.kind === "draft_email") {
    return (
      <section className="rounded-lg border border-border bg-card p-3" data-testid="review-section-draft">
        <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
          <Mail className="size-3.5" aria-hidden />
          {section.title || "Draft email"}
        </div>
        <dl className="mb-2 grid grid-cols-[5rem_1fr] gap-y-1 text-xs">
          {section.from && (
            <>
              <dt className="text-muted-foreground">From</dt>
              <dd className="text-foreground">{section.from}</dd>
            </>
          )}
          {section.reply_to && (
            <>
              <dt className="text-muted-foreground">Reply-To</dt>
              <dd className="text-foreground">{section.reply_to}</dd>
            </>
          )}
          {section.to && section.to.length > 0 && (
            <>
              <dt className="text-muted-foreground">To</dt>
              <dd className="text-foreground">{section.to.join(", ")}</dd>
            </>
          )}
          {section.subject && (
            <>
              <dt className="text-muted-foreground">Subject</dt>
              <dd className="font-medium text-foreground">{section.subject}</dd>
            </>
          )}
        </dl>
        <pre className="whitespace-pre-wrap rounded-md border border-border bg-muted/40 p-2.5 font-sans text-xs text-foreground">
          {section.body}
        </pre>
      </section>
    );
  }
  if (section.kind === "metrics") {
    return (
      <section className="rounded-lg border border-border bg-card p-3">
        {section.title && <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{section.title}</h3>}
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {section.items.map((m, i) => (
            <div key={i} className="rounded-md border border-border/70 bg-muted/20 p-2">
              <div className="text-[11px] text-muted-foreground">{m.label}</div>
              <div className="font-mono text-sm font-semibold text-foreground">{m.value}</div>
              {m.note && <div className="text-[10px] text-muted-foreground">{m.note}</div>}
            </div>
          ))}
        </div>
      </section>
    );
  }
  if (section.kind === "key_value") {
    return (
      <section className="rounded-lg border border-border bg-card p-3">
        {section.title && <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{section.title}</h3>}
        <dl className="grid grid-cols-[8rem_1fr] gap-y-1 text-xs">
          {section.rows.map((r, i) => (
            <div key={i} className="contents">
              <dt className="text-muted-foreground">{r.label}</dt>
              <dd className="text-foreground">{r.value}</dd>
            </div>
          ))}
        </dl>
      </section>
    );
  }
  return (
    <section className="rounded-lg border border-border bg-card p-3">
      {section.title && <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{section.title}</h3>}
      <p className="whitespace-pre-wrap text-xs text-foreground">{section.content}</p>
    </section>
  );
}

/**
 * Fixed detail & human-decision surface for one review item.
 * Layout and button mechanics stay fixed; AI only supplies suggestions & evidence.
 */
export function ReviewItemPane({
  schema,
  item,
  decisions,
  canDecide,
  onDecide,
  onReload,
}: ReviewItemPaneProps) {
  const [draftFields, setDraftFields] = useState<Record<string, unknown>>({});
  const [reason, setReason] = useState("");
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);

  const editableFields = schema.editable_fields ?? [];
  const itemKey = item ? `${item.id}:${item.rev}` : "";
  const [trackedItemKey, setTrackedItemKey] = useState(itemKey);

  if (itemKey !== trackedItemKey) {
    setTrackedItemKey(itemKey);
    const initial: Record<string, unknown> = {};
    if (item) {
      for (const ef of editableFields) {
        if (item.fields[ef.key] !== undefined) initial[ef.key] = item.fields[ef.key];
      }
    }
    setDraftFields(initial);
    setReason("");
    setError(null);
    setConflict(false);
  }

  if (!item) {
    return (
      <div className="flex h-full items-center justify-center p-6 text-xs text-muted-foreground" data-testid="review-item-empty">
        Select an item from the list to inspect evidence and record a decision.
      </div>
    );
  }

  function missingRequiredFields(action: ReviewAction): string[] {
    return (action.requires_fields ?? []).filter((key) => {
      const val = draftFields[key];
      return val === undefined || val === null || val === "";
    });
  }

  async function handleAction(action: ReviewAction) {
    if (!item || !canDecide || busyAction) return;
    const missing = missingRequiredFields(action);
    if (missing.length > 0) {
      setError(`Confirm required fields first: ${missing.join(", ")}`);
      return;
    }
    if (action.requires_reason && !reason.trim()) {
      setError(`Please enter a short reason before choosing "${action.label}".`);
      return;
    }
    setBusyAction(action.id);
    setError(null);
    setConflict(false);
    try {
      const res = await onDecide({
        actionId: action.id,
        expectedRev: item.rev,
        reason: reason.trim(),
        fields: draftFields,
      });
      if (!res.ok) {
        setError(res.error || "Decision could not be recorded.");
        setConflict(Boolean(res.conflict));
      } else {
        setReason("");
      }
    } finally {
      setBusyAction(null);
    }
  }

  function renderEditableInput(ef: ReviewEditableField) {
    const current = draftFields[ef.key];
    const suggested = item?.suggestedFields?.[ef.key];
    const hasSuggestion = suggested !== undefined && suggested !== null && suggested !== "";

    return (
      <div key={ef.key} className="flex flex-col gap-1 rounded-md border border-border/80 bg-muted/20 p-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label className="text-xs font-medium text-foreground">{ef.label}</label>
          {hasSuggestion && (
            <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <Sparkles className="size-3 text-primary" aria-hidden />
              <span>Suggested: {String(suggested)}</span>
              {canDecide && current !== suggested && (
                <Button
                  size="xs"
                  variant="outline"
                  data-testid={`accept-suggestion-${ef.key}`}
                  onClick={() => setDraftFields((prev) => ({ ...prev, [ef.key]: suggested }))}
                >
                  <Check className="size-3" aria-hidden />
                  Accept
                </Button>
              )}
            </div>
          )}
        </div>
        {ef.type === "select" && ef.options ? (
          <div className="flex flex-wrap gap-1.5">
            {ef.options.map((opt) => {
              const active = current === opt;
              return (
                <button
                  key={String(opt)}
                  type="button"
                  disabled={!canDecide}
                  data-testid={`field-${ef.key}-opt-${String(opt)}`}
                  onClick={() => setDraftFields((prev) => ({ ...prev, [ef.key]: opt }))}
                  className={`rounded-md border px-2 py-1 text-xs transition-colors ${
                    active
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-border bg-background text-foreground hover:bg-accent"
                  }`}
                >
                  {String(opt)}
                </button>
              );
            })}
          </div>
        ) : (
          <Input
            disabled={!canDecide}
            value={current === undefined || current === null ? "" : String(current)}
            onChange={(e) =>
              setDraftFields((prev) => ({
                ...prev,
                [ef.key]: ef.type === "number" ? Number(e.target.value) : e.target.value,
              }))
            }
            className="h-8 text-xs"
            data-testid={`field-${ef.key}-input`}
          />
        )}
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col bg-background" data-testid="review-item-pane">
      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        <div className="mx-auto flex max-w-3xl flex-col gap-4">
          <header className="flex flex-wrap items-start justify-between gap-2 border-b border-border pb-3">
            <div className="min-w-0">
              <h2 className="text-base font-semibold text-foreground">{item.title}</h2>
              <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                {item.priorityScore !== null && (
                  <span className="font-mono font-semibold text-foreground">
                    Score {item.priorityScore}
                  </span>
                )}
                {item.subtitle && <span>· {item.subtitle}</span>}
                <Badge variant="outline">{item.status}</Badge>
                {item.crmPersonId && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-border px-2 py-0.5 text-[11px]">
                    <UserRound className="size-3" aria-hidden />
                    CRM linked
                  </span>
                )}
              </div>
            </div>
            <span className="font-mono text-[11px] text-muted-foreground">rev {item.rev}</span>
          </header>

          {editableFields.length > 0 && (
            <section className="flex flex-col gap-2" data-testid="review-editable-fields">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                Reviewer ratings &amp; fields
              </h3>
              <div className="grid gap-2">{editableFields.map(renderEditableInput)}</div>
            </section>
          )}

          {item.sections.map((section, idx) => (
            <SectionBlock key={idx} section={section} />
          ))}

          {decisions.length > 0 && (
            <section className="rounded-lg border border-border bg-card p-3" data-testid="review-decision-history">
              <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                <History className="size-3.5" aria-hidden />
                Decision history
              </div>
              <ul className="space-y-2 text-xs">
                {decisions.map((d) => (
                  <li key={d.id} className="border-l-2 border-border pl-2.5">
                    <div className="font-medium text-foreground">
                      {d.actionId} ({d.fromStatus} → {d.toStatus})
                    </div>
                    {d.reason && <div className="text-muted-foreground">{d.reason}</div>}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      </div>

      <footer className="shrink-0 border-t border-border bg-card/60 p-3">
        <div className="mx-auto flex max-w-3xl flex-col gap-2">
          {error && (
            <div className="flex items-center justify-between gap-2 text-xs text-destructive" role="alert" data-testid="review-decision-error">
              <span>{error}</span>
              {conflict && onReload && (
                <Button size="xs" variant="outline" onClick={onReload}>
                  Reload item
                </Button>
              )}
            </div>
          )}
          <Input
            disabled={!canDecide || busyAction !== null}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Reason or note (required for Hold / Reject)…"
            className="h-8 text-xs"
            data-testid="review-decision-reason"
          />
          <div className="flex flex-wrap items-center justify-end gap-2">
            {schema.actions.map((action) => {
              const missing = missingRequiredFields(action);
              const disabled = !canDecide || busyAction !== null || missing.length > 0;
              return (
                <Button
                  key={action.id}
                  size="sm"
                  variant={buttonVariant(action.style)}
                  disabled={disabled}
                  title={missing.length > 0 ? `Confirm ${missing.join(", ")} first` : undefined}
                  data-testid={`review-action-${action.id}`}
                  onClick={() => void handleAction(action)}
                >
                  {busyAction === action.id && <Loader2 className="mr-1 size-3 animate-spin" aria-hidden />}
                  {action.label}
                </Button>
              );
            })}
          </div>
        </div>
      </footer>
    </div>
  );
}
