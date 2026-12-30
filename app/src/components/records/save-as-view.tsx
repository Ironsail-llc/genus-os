"use client";

import { useState } from "react";
import { LayoutList } from "lucide-react";
import { VIEW_LIST_KEY } from "@/components/canvas/view/views-menu";
import { Button } from "@/components/ui/button";
import { goToWork } from "@/components/work/work-route";
import { useAppQueryClient } from "@/lib/query/query-client";
import type { RecordsQuery } from "@/lib/records/api";
import { createView } from "@/lib/views/api";
import type { ViewSpec } from "@/lib/views/types";

/** The orders a view has too. */
const SORT_FIELDS: Readonly<Record<string, string>> = { updated: "updated_at", created: "created_at", name: "name" };

/**
 * The list on screen as a view, or null when a view would show other rows.
 *
 * A view has no word for this screen's filters: a role, a company link and the
 * last contact are not fields of its lists, and its search does not look
 * through linked companies.
 */
export function viewOf(query: RecordsQuery): ViewSpec | null {
  const field = SORT_FIELDS[query.sort];
  const narrowed =
    query.search.trim() || query.role || query.company || query.activeWithinDays || query.withoutPeople;
  if (!field || narrowed) return null;
  return {
    version: 1,
    title: query.kind === "people" ? "People" : "Companies",
    blocks: [
      {
        id: "list",
        component: "render_data_table",
        source: { name: query.kind, params: { sort: [{ field, dir: query.direction }] } },
      },
    ],
  };
}

/** Keeps the list as a saved view and opens it, to filter, rename or share there. */
export function SaveAsView({ query }: { query: RecordsQuery }) {
  const client = useAppQueryClient();
  const [state, setState] = useState<"idle" | "busy" | "failed">("idle");
  const spec = viewOf(query);
  if (!spec) return null;

  const save = async () => {
    setState("busy");
    try {
      const view = await createView(spec);
      setState("idle");
      void client.invalidateQueries({ queryKey: VIEW_LIST_KEY });
      goToWork({ tab: "views", view: view.id });
    } catch {
      setState("failed");
    }
  };
  return (
    <>
      {state === "failed" && (
        <span role="alert" className="text-xs text-destructive">
          The view could not be saved. Try again.
        </span>
      )}
      <Button size="sm" variant="ghost" disabled={state === "busy"} onClick={() => void save()}>
        <LayoutList aria-hidden /> Save as view
      </Button>
    </>
  );
}
