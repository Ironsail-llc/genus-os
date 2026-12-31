"use client";

import { ComponentLoading, ComponentRenderer } from "@/components/component-renderer";
import { EmptyState } from "@/components/business/empty-state";
import { formatCell, formatDate } from "@/lib/views/format";
import { refKey } from "@/lib/views/record";
import type { QueryResult, ViewBlock } from "@/lib/views/types";
import { BlockError } from "./block-state";
import { useViewQuery } from "./use-view-data";

/**
 * Numbers, charts and timelines over live rows. They are drawn by the same
 * components as a report's own, from the props those already take.
 */
export function LiveFigure({ block }: { block: ViewBlock }) {
  const source = block.source!;
  const query = useViewQuery(source.name, source.params ?? {});
  const data = query.data?.source === source.name ? query.data : undefined;
  if (query.isError) return <BlockError error={query.error} onRetry={() => void query.refetch()} />;
  if (!data) return <ComponentLoading />;
  if (data.rows.length === 0 && block.component !== "render_metric_card") {
    return <EmptyState testId="view-empty" title="Nothing to show yet" description="Numbers appear here once there are records to count." />;
  }
  const props = figureProps(block, data);
  const left = leftOut(block, data, props);
  return (
    <div className="flex flex-col gap-1">
      <ComponentRenderer toolName={block.component} props={props} />
      {left && <p className="text-xs text-muted-foreground">{left}</p>}
    </div>
  );
}

/** What is not drawn, in words: a part must not pass for the whole. */
function leftOut(block: ViewBlock, data: QueryResult, props: Record<string, unknown>): string | null {
  if (block.component === "render_metric_card") return null; // a number is of every record
  const total = data.total.toLocaleString();
  if (block.component === "render_timeline") {
    const drawn = (props.events as unknown[]).length;
    return drawn < data.total ? `Showing ${drawn} of ${total}. The rest are further on or have no date.` : null;
  }
  return data.rows.length < data.total ? `Showing ${data.rows.length} of ${total} groups.` : null;
}

export function figureProps(block: ViewBlock, data: QueryResult): Record<string, unknown> {
  const props = block.props ?? {};
  const group = block.source?.params?.group;
  const words = data.source.charAt(0).toUpperCase() + data.source.slice(1);
  const title = typeof props.title === "string" && props.title ? props.title : words;

  if (block.component === "render_metric_card") {
    const value = group ? data.rows[0]?.cells.value : data.total;
    return { title, value: value == null ? "None" : value.toLocaleString(), ...(props.description ? { description: props.description } : {}) };
  }
  if (block.component === "render_timeline") {
    const text = (key: unknown, row: QueryResult["rows"][number]) =>
      typeof key === "string" ? formatCell(data.columns.find((c) => c.key === key), row.cells[key]) : "";
    const date = typeof props.date === "string" ? props.date : data.dateField;
    return {
      title,
      events: data.rows
        .filter((row) => row.cells[date])
        .map((row, i) => ({
          id: row.ref ? refKey(row.ref) : String(i),
          timestamp: String(row.cells[date]),
          title: text(props.heading ?? data.titleField, row) || "Untitled",
          description: text(props.detail, row) || undefined,
        })),
    };
  }

  const field = group?.field ?? "";
  const column = data.columns.find((c) => c.key === field);
  const points = data.rows.map((row) => {
    const at = row.cells[field];
    const name = group?.bucket && typeof at === "string" ? formatDate(at.slice(0, 10)) : formatCell(column, at);
    return { name: name || "Not set", value: Number(row.cells.value ?? 0) };
  });
  if (block.component === "render_metric_grid") {
    return { metrics: points.map((p) => ({ title: p.name, value: p.value.toLocaleString() })) };
  }
  if (block.component === "render_pie_chart") return { title, data: points };
  return { title, data: points, dataKey: "value" };
}
