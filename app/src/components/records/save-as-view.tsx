"use client";

import { useState } from "react";
import { LayoutList } from "lucide-react";
import { VIEW_LIST_KEY } from "@/components/canvas/view/views-menu";
import { Button } from "@/components/ui/button";
import { goToWork } from "@/components/work/work-route";
import { useAppQueryClient } from "@/lib/query/query-client";
import type { Organization, RecordsQuery } from "@/lib/records/api";
import { createView } from "@/lib/views/api";
import type { ViewFilter, ViewSpec } from "@/lib/views/types";

/** Each order of the Records lists, by the view field that has it. */
const SORT_FIELDS: Readonly<Record<string, string>> = {
  updated: "updated_at",
  created: "created_at",
  name: "name",
  company: "company",
  lastActivity: "last_activity_at",
  people: "people",
};
const TITLE_CHARS = 200;

/** The list on screen as a view: the same rows, in the same order. */
export function viewOf(query: RecordsQuery): ViewSpec {
  const people = query.kind === "people";
  const filters: ViewFilter[] = [];
  let title = people ? "People" : "Companies";
  if (people) {
    if (query.role) {
      filters.push({ field: "role", op: "eq", value: query.role });
      title += `: ${query.role.replace(/_/g, " ")}`;
    }
    if (query.company === "none") {
      filters.push({ field: "company_id", op: "is_null", value: true });
      title += " with no company";
    } else if (query.company) {
      filters.push({ field: "company_id", op: "eq", value: query.company.id });
      title += ` at ${query.company.name}`;
    }
    if (query.activeWithinDays) {
      filters.push({ field: "last_activity_at", op: "gte", value: `now-${query.activeWithinDays}d` });
      title += ` active in the last ${query.activeWithinDays} days`;
    }
  } else if (query.withoutPeople) {
    filters.push({ field: "people", op: "eq", value: 0 });
    title += " without people";
  }
  const search = query.search.trim();
  if (search) title += ` matching “${search}”`;
  return {
    version: 1,
    title: title.length > TITLE_CHARS ? `${title.slice(0, TITLE_CHARS - 1)}…` : title,
    blocks: [
      {
        id: "list",
        component: "render_data_table",
        source: {
          name: query.kind,
          params: {
            sort: [{ field: SORT_FIELDS[query.sort] ?? "updated_at", dir: query.direction }],
            ...(filters.length > 0 ? { filters } : {}),
            ...(search ? { search } : {}),
          },
        },
        // The columns a person filtered on, beside the usual ones.
        ...(people && (query.role || query.activeWithinDays || query.sort === "lastActivity")
          ? { props: { columns: ["name", "company", "role", "email", "last_activity_at"] } }
          : {}),
      },
    ],
  };
}

/**
 * Keeps the list as a saved view and opens it, to filter, rename or share there.
 * A view reads the one organization acted in, so a list that holds others is
 * not saved as something that would show fewer rows: it says how to save one.
 */
export function SaveAsView({ query, organizations }: { query: RecordsQuery; organizations: Organization[] }) {
  const client = useAppQueryClient();
  const [state, setState] = useState<"idle" | "busy" | "failed" | "several">("idle");
  const [own] = organizations;
  const several = organizations.length > 1 && query.organization?.id !== own.id;

  const save = async () => {
    if (several) return setState("several");
    setState("busy");
    try {
      const view = await createView(viewOf(query));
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
      {state === "several" && several && (
        <span role="alert" className="max-w-72 text-xs text-muted-foreground">
          A view shows one organization&apos;s records. Choose {own.name} under Organization to save its list.
        </span>
      )}
      <Button size="sm" variant="ghost" disabled={state === "busy"} onClick={() => void save()}>
        <LayoutList aria-hidden /> Save as view
      </Button>
    </>
  );
}
