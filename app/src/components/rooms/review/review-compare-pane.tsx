"use client";

import { ArrowUpRight, ExternalLink, Sparkles, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { ReviewItem, ReviewSchema } from "@/lib/rooms/review";

export interface ReviewComparePaneProps {
  schema: ReviewSchema;
  items: ReviewItem[];
  onOpenItem: (itemId: string) => void;
  onClose: () => void;
}

interface EvidenceLink {
  label: string;
  url: string;
  note?: string;
}

function statusLabel(schema: ReviewSchema, statusId: string): string {
  return schema.statuses.find((s) => s.id === statusId)?.label ?? statusId;
}

function formatValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "number") return Number.isInteger(value) ? String(value) : value.toFixed(1);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

function isSafeHttpUrl(raw: unknown): raw is string {
  if (typeof raw !== "string" || !raw.trim()) return false;
  try {
    const parsed = new URL(raw.trim());
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

function extractEvidenceLinks(item: ReviewItem): EvidenceLink[] {
  const out: EvidenceLink[] = [];
  const seen = new Set<string>();
  for (const sec of item.sections) {
    if (sec.kind !== "evidence_links") continue;
    for (const link of sec.links) {
      if (!isSafeHttpUrl(link.url) || seen.has(link.url)) continue;
      seen.add(link.url);
      out.push(link);
      if (out.length >= 5) return out;
    }
  }
  return out;
}

function collectComparableFieldKeys(schema: ReviewSchema, items: ReviewItem[]): Array<{ key: string; label: string }> {
  const entries: Array<{ key: string; label: string }> = [];
  const seen = new Set<string>();
  for (const ef of schema.editable_fields ?? []) {
    seen.add(ef.key);
    entries.push({ key: ef.key, label: ef.label });
  }
  for (const item of items) {
    for (const key of Object.keys(item.suggestedFields ?? {})) {
      if (!seen.has(key)) {
        seen.add(key);
        entries.push({ key, label: key.replace(/_/g, " ") });
      }
    }
  }
  return entries;
}

/**
 * Side-by-side comparison surface for 2–3 selected review items.
 */
export function ReviewComparePane({ schema, items, onOpenItem, onClose }: ReviewComparePaneProps) {
  const comparableFields = collectComparableFieldKeys(schema, items);
  const gridCols = items.length >= 3 ? "md:grid-cols-3" : "md:grid-cols-2";

  return (
    <div className="flex h-full min-h-0 flex-col bg-background" data-testid="review-compare-pane">
      <header className="flex shrink-0 items-center justify-between gap-2 border-b border-border px-4 py-2.5">
        <div className="flex items-center gap-2">
          <h2 className="text-sm font-semibold text-foreground">Compare ({items.length})</h2>
          <span className="text-xs text-muted-foreground">Side-by-side comparison</span>
        </div>
        <Button size="xs" variant="outline" data-testid="review-compare-close" onClick={onClose}>
          <X className="mr-1 size-3" aria-hidden />
          Close compare
        </Button>
      </header>

      <div className="min-h-0 flex-1 overflow-auto p-4">
        {items.length < 2 ? (
          <div className="flex h-full items-center justify-center text-xs text-muted-foreground">
            Select 2 to 3 items to compare side by side.
          </div>
        ) : (
          <div className={`grid grid-cols-1 gap-4 ${gridCols}`}>
            {items.slice(0, 3).map((item) => {
              const evidence = extractEvidenceLinks(item);
              return (
                <article
                  key={item.id}
                  data-testid={`review-compare-col-${item.id}`}
                  className="flex flex-col gap-3 rounded-lg border border-border bg-card p-3"
                >
                  <div className="flex items-start justify-between gap-2 border-b border-border pb-2.5">
                    <div className="min-w-0">
                      <h3 className="truncate text-sm font-semibold text-foreground">{item.title}</h3>
                      {item.subtitle && (
                        <p className="truncate text-xs text-muted-foreground">{item.subtitle}</p>
                      )}
                      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                        <Badge variant="outline" className="text-[10px]">
                          {statusLabel(schema, item.status)}
                        </Badge>
                        {item.priorityScore !== null && (
                          <Badge variant="secondary" className="font-mono text-[10px]">
                            Score {formatValue(item.priorityScore)}
                          </Badge>
                        )}
                      </div>
                    </div>
                    <Button
                      size="xs"
                      variant="outline"
                      data-testid={`review-compare-open-${item.id}`}
                      onClick={() => onOpenItem(item.id)}
                    >
                      Open detail
                      <ArrowUpRight className="ml-1 size-3" aria-hidden />
                    </Button>
                  </div>

                  <section data-testid={`review-compare-columns-${item.id}`}>
                    <h4 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                      Columns
                    </h4>
                    <dl className="grid grid-cols-[minmax(5rem,auto)_1fr] gap-x-2 gap-y-1 text-xs">
                      {schema.columns.map((col) => {
                        const raw = item.fields[col.key];
                        return (
                          <div key={col.key} className="contents">
                            <dt className="text-muted-foreground">{col.label}</dt>
                            <dd className="min-w-0 truncate text-foreground">
                              {col.type === "link" && isSafeHttpUrl(raw) ? (
                                <a
                                  href={raw}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="inline-flex items-center gap-1 text-primary hover:underline"
                                >
                                  {raw}
                                  <ExternalLink className="size-3" aria-hidden />
                                </a>
                              ) : (
                                formatValue(raw)
                              )}
                            </dd>
                          </div>
                        );
                      })}
                    </dl>
                  </section>

                  <section data-testid={`review-compare-fields-${item.id}`}>
                    <h4 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                      Confirmed vs Suggested
                    </h4>
                    {comparableFields.length === 0 ? (
                      <p className="text-xs text-muted-foreground">No reviewer fields configured.</p>
                    ) : (
                      <ul className="space-y-1.5 text-xs">
                        {comparableFields.map(({ key, label }) => {
                          const confirmed = item.fields[key];
                          const suggested = item.suggestedFields?.[key];
                          return (
                            <li
                              key={key}
                              className="rounded-md border border-border/70 bg-muted/20 px-2 py-1.5"
                            >
                              <div className="font-medium text-foreground">{label}</div>
                              <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px]">
                                <span className="text-foreground">
                                  Confirmed: {formatValue(confirmed)}
                                </span>
                                {suggested !== undefined && suggested !== null && suggested !== "" && (
                                  <span className="inline-flex items-center gap-1 text-muted-foreground">
                                    <Sparkles className="size-3 text-primary" aria-hidden />
                                    Suggested: {formatValue(suggested)}
                                  </span>
                                )}
                              </div>
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </section>

                  <section data-testid={`review-compare-evidence-${item.id}`}>
                    <h4 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                      Top evidence
                    </h4>
                    {evidence.length === 0 ? (
                      <p className="text-xs text-muted-foreground">No evidence links.</p>
                    ) : (
                      <ul className="space-y-1 text-xs">
                        {evidence.map((link, idx) => (
                          <li key={`${link.url}-${idx}`} className="truncate">
                            <a
                              href={link.url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 font-medium text-primary hover:underline"
                            >
                              <ExternalLink className="size-3 shrink-0" aria-hidden />
                              <span className="truncate">{link.label}</span>
                            </a>
                            {link.note && (
                              <span className="ml-1 text-[11px] text-muted-foreground">
                                — {link.note}
                              </span>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>
                </article>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
