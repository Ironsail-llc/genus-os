"use client";

import { useCallback, useMemo, useState } from "react";
import type { QueryParams, ViewBlock, ViewSpec } from "./types";

/** What a person changed in one block: how it is read, or which columns show. */
export interface BlockChange {
  params?: QueryParams;
  columns?: string[];
}

interface Edit {
  /** The view's own value when the change was made. */
  base: string;
  value: unknown;
}

const json = (value: unknown): string => JSON.stringify(value ?? null);
const PLACE_IN_LIST = "offset";

function original(block: ViewBlock, key: string): unknown {
  if (key === "columns") return block.props?.columns;
  // A page number means nothing once the list itself is another list.
  if (key === PLACE_IN_LIST) return block.source?.params;
  return block.source?.params?.[key as keyof QueryParams];
}

function apply(block: ViewBlock, edits: Record<string, Edit> | undefined): ViewBlock {
  if (!edits || !block.source) return block;
  const live = Object.entries(edits).filter(([key, edit]) => edit.base === json(original(block, key)));
  if (live.length === 0) return block;
  const params: Record<string, unknown> = { ...block.source.params };
  let props = block.props;
  for (const [key, { value }] of live) {
    if (key === "columns") props = { ...props, columns: value };
    else params[key] = value;
  }
  return { ...block, source: { ...block.source, params }, ...(props ? { props } : {}) };
}

/**
 * A view with this person's own sorting, filters and columns on top. Each
 * change stands until the view itself changes the same thing, so when the
 * assistant narrows a list the sort chosen by hand stays.
 */
export function useViewEdits(spec: ViewSpec) {
  const [edits, setEdits] = useState<Record<string, Record<string, Edit>>>({});
  const shown = useMemo<ViewSpec>(
    () => ({ ...spec, blocks: spec.blocks.map((block) => apply(block, edits[block.id])) }),
    [spec, edits],
  );

  const change = useCallback(
    (blockId: string, { params, columns }: BlockChange) => {
      const block = spec.blocks.find((b) => b.id === blockId);
      if (!block) return;
      setEdits((all) => {
        const next = { ...all[blockId] };
        const values: Record<string, unknown> = { ...params, ...(columns ? { columns } : {}) };
        for (const [key, value] of Object.entries(values)) {
          const own = key === PLACE_IN_LIST ? (block.source?.params?.offset ?? 0) : original(block, key);
          if (json(value) === json(own)) delete next[key];
          else next[key] = { base: json(original(block, key)), value };
        }
        return { ...all, [blockId]: next };
      });
    },
    [spec],
  );

  const reset = useCallback(() => setEdits({}), []);
  /** The view as it would be kept: the page somebody is on is not part of it. */
  const toSave = useMemo<ViewSpec>(
    () => ({
      ...shown,
      blocks: shown.blocks.map((block, i) =>
        block.source
          ? {
              ...block,
              source: {
                ...block.source,
                params: { ...block.source.params, offset: spec.blocks[i].source?.params?.offset ?? 0 },
              },
            }
          : block,
      ),
    }),
    [shown, spec],
  );
  const dirty = useMemo(() => json(toSave.blocks.map(comparable)) !== json(spec.blocks.map(comparable)), [toSave, spec]);
  return { spec: shown, change, reset, dirty, toSave };
}

/** A block for comparison: key order and an unset first page do not count. */
function comparable(block: ViewBlock): unknown {
  const params = { ...block.source?.params, offset: block.source?.params?.offset ?? 0 };
  return [block.id, Object.entries(params).sort(([a], [b]) => a.localeCompare(b)), block.props?.columns ?? null];
}
