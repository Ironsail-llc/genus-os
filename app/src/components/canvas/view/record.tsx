"use client";

import { useState } from "react";
import { ArrowLeft, ExternalLink, SearchX, X } from "lucide-react";
import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { Button } from "@/components/ui/button";
import { formatCell } from "@/lib/views/format";
import { recordLink } from "@/lib/records/ref";
import { isPlainClick, navigateTo } from "@/lib/rooms/navigate";
import { SOURCE_OF, refKey } from "@/lib/views/record";
import type { QueryParams, RecordRef, ViewAction, ViewBlock, ViewColumn } from "@/lib/views/types";
import { ActionDialog, ActionForm, fits, needsForm, useRunAction, type RecordRow } from "./action-form";
import { BlockError, BlockHeading } from "./block-state";
import { CellText, EditableCell } from "./cell";
import { editInput, isRecord, nameFrom, offered, useCellSave } from "./live-table";
import { useViewQuery } from "./use-view-data";

const one = (ref: RecordRef): QueryParams => ({ filters: [{ field: "id", op: "eq", value: ref.id }], limit: 1 });

/** One record: its fields, each changeable where it stands, and its actions. */
export function RecordFields({
  source,
  params,
  columns,
  allow,
  heading,
}: {
  source: string;
  params: QueryParams;
  /** The fields to show; left out, every one. */
  columns?: string[];
  allow?: string[];
  /** Draws the record's name; the detail panel puts it in its own header. */
  heading?: (name: string, row: RecordRow) => React.ReactNode;
}) {
  const query = useViewQuery(source, params);
  const saveCell = useCellSave();
  const run = useRunAction();
  const [dialog, setDialog] = useState<ViewAction | null>(null);
  const [notice, setNotice] = useState<{ text: string; bad: boolean } | null>(null);
  const [running, setRunning] = useState(false);

  if (query.isError) return <BlockError error={query.error} onRetry={() => void query.refetch()} />;
  // Another record's fields never stand in for this one while it loads.
  const data = query.data && !query.isPlaceholderData ? query.data : undefined;
  if (!data) return <div aria-busy="true" data-testid="view-loading-record"><ListSkeleton testId="view-skeleton" label="Loading the record" rows={4} /></div>;
  const row = data.rows.find(isRecord);
  if (!row) {
    return (
      <EmptyState
        testId="view-missing"
        icon={SearchX}
        title="This record is not here"
        description="It was removed, or your role cannot see it. Go back to the list to pick another."
      />
    );
  }
  const byKey = new Map(data.columns.map((c) => [c.key, c]));
  const fields = (columns ?? data.columns.map((c) => c.key)).map((k) => byKey.get(k)).filter((c): c is ViewColumn => !!c);
  const actions = offered({ actions: allow }, data.actions);
  const buttons = actions.filter((a) => fits(a, row));
  const name = nameFrom(data)(row);

  const start = async (action: ViewAction) => {
    setNotice(null);
    if (needsForm(action)) return setDialog(action);
    setRunning(true);
    const result = await run(action.id, [row], {});
    setRunning(false);
    setNotice(result.failed[0] ? { bad: true, text: result.failed[0].message } : { bad: false, text: result.message });
  };

  return (
    <div className="flex flex-col gap-3" data-testid="record-fields">
      {heading ? heading(name, row) : <p className="font-medium">{name}</p>}
      {buttons.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {buttons.map((action) => (
            <Button
              key={action.id}
              size="sm"
              variant={action.style === "destructive" ? "destructive" : action.style === "primary" ? "default" : "outline"}
              disabled={running}
              onClick={() => void start(action)}
            >
              {action.label}
            </Button>
          ))}
        </div>
      )}
      <p role={notice?.bad ? "alert" : "status"} className={notice ? (notice.bad ? "text-sm text-destructive" : "text-sm text-muted-foreground") : "sr-only"}>
        {notice?.text}
      </p>
      <dl className="flex flex-col divide-y divide-border">
        {fields.map((column) => {
          const input = editInput(column, actions, row);
          const text = <CellText column={column} value={row.cells[column.key]} />;
          return (
            <div key={column.key} className="grid grid-cols-[7rem_minmax(0,1fr)] gap-2 py-2 text-sm">
              <dt className="text-muted-foreground">{column.label}</dt>
              <dd className="min-w-0 break-words">
                {input ? (
                  <EditableCell column={column} value={row.cells[column.key]} input={input} onSave={(value) => saveCell(column, row, value)}>
                    {text}
                  </EditableCell>
                ) : (
                  <span className="whitespace-pre-wrap">{text}</span>
                )}
              </dd>
            </div>
          );
        })}
      </dl>
      {dialog && (
        <ActionDialog
          action={dialog}
          rows={[row]}
          nameOf={() => name}
          onClose={() => setDialog(null)}
          onDone={(result) => {
            setDialog(null);
            setNotice({ bad: false, text: result.message });
          }}
        />
      )}
    </div>
  );
}

export function RecordBlock({ block }: { block: ViewBlock }) {
  const params = { ...block.source!.params, limit: 1 };
  const total = useViewQuery(block.source!.name, params).data?.total ?? 0;
  return (
    <section className="flex flex-col gap-2">
      <BlockHeading title={block.props?.title} />
      <RecordFields source={block.source!.name} params={params} columns={block.props?.columns as string[] | undefined} allow={block.actions} />
      {total > 1 && <p className="text-xs text-muted-foreground">The first of {total.toLocaleString()} that match.</p>}
    </section>
  );
}

/** The one detail panel. `covering`: it stands over the list, so it says Back. */
export function RecordPanel({ target, covering, onClose }: { target: RecordRef; covering: boolean; onClose: () => void }) {
  const source = SOURCE_OF[target.type];
  const link = recordLink(target);
  return (
    <aside
      aria-label="Details"
      data-testid="record-panel"
      data-covering={covering}
      tabIndex={-1}
      ref={focusOnMount}
      className="flex h-full min-h-0 w-full flex-col overflow-y-auto bg-background p-4 outline-none"
      onKeyDown={(e) => {
        if (e.key === "Escape" && !e.defaultPrevented && e.currentTarget.contains(e.target as Node)) onClose();
      }}
    >
      <div className="mb-3 flex items-center gap-2">
        {covering && (
          <Button variant="ghost" size="sm" onClick={onClose}>
            <ArrowLeft aria-hidden /> Back
          </Button>
        )}
        {link && (
          <Button asChild variant="ghost" size="sm" className="ml-auto">
            <a
              href={link}
              onClick={(event) => {
                if (!isPlainClick(event)) return;
                event.preventDefault();
                navigateTo(link);
              }}
            >
              <ExternalLink aria-hidden /> Open page
            </a>
          </Button>
        )}
        {!covering && (
          <Button variant="ghost" size="icon-sm" className={link ? undefined : "ml-auto"} aria-label="Close details" onClick={onClose}>
            <X aria-hidden />
          </Button>
        )}
      </div>
      {source ? (
        <RecordFields
          key={refKey(target)}
          source={source}
          params={one(target)}
          heading={(name) => <h2 className="text-base font-semibold tracking-tight text-foreground">{name}</h2>}
        />
      ) : (
        <EmptyState title="Open this on its own page" description="Its details are not shown here." />
      )}
    </aside>
  );
}

function focusOnMount(node: HTMLElement | null) {
  node?.focus({ preventScroll: true });
}

/** A form block: one action on one record. */
export function FormBlock({ block }: { block: ViewBlock }) {
  const { title, action: actionId, target } = (block.props ?? {}) as { title?: string; action: string; target: RecordRef };
  const source = SOURCE_OF[target?.type];
  const query = useViewQuery(source ?? "", one(target));
  const [sent, setSent] = useState<{ message: string; count: number } | null>(null);
  const row = query.data?.rows.find(isRecord);
  const action = query.data?.actions.find((a) => a.id === actionId);
  const name = query.data && row ? nameFrom(query.data)(row) : "";

  let body: React.ReactNode;
  if (query.isError) body = <BlockError error={query.error} onRetry={() => void query.refetch()} />;
  else if (!query.data) body = <ListSkeleton testId="view-skeleton" label="Loading the form" rows={3} />;
  else if (!row) body = <EmptyState testId="view-missing" icon={SearchX} title="This record is not here" description="It was removed, or your role cannot see it." />;
  else if (!action) body = <EmptyState testId="view-no-access" title="You can't do this" description="Your role does not allow it. Ask an owner or admin if you need it." />;
  else if (!fits(action, row)) body = <p className="text-sm text-muted-foreground">Nothing to do here now: {formatCell(query.data.columns.find((c) => c.key === action.when?.field), row.cells[action.when!.field]).toLowerCase()}.</p>;
  else
    body = (
      <>
        {action.confirm && <p className="text-sm text-muted-foreground">{action.confirm.body}</p>}
        <ActionForm
          // After it is sent, start again from what the record holds now.
          key={sent?.count ?? 0}
          action={action}
          rows={[row]}
          nameOf={() => name}
          onDone={(result) => setSent((s) => ({ message: result.message, count: (s?.count ?? 0) + 1 }))}
        />
      </>
    );
  return (
    <section className="flex flex-col gap-3 rounded-lg border border-border p-4" data-testid="view-form">
      <BlockHeading title={title ?? action?.label} />
      {name && <p className="text-sm text-muted-foreground">{name}</p>}
      {body}
      <p role="status" className={sent ? "text-sm text-muted-foreground" : "sr-only"}>{sent?.message}</p>
    </section>
  );
}
