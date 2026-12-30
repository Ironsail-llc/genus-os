"use client";

import { useEffect, useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { Input } from "@/components/ui/input";
import { defaultQuery, fetchCompaniesPage } from "@/lib/records/api";
import { useAppQueryClient } from "@/lib/query/query-client";

export interface PickedCompany {
  id: string;
  name: string;
}

/** The value once it has stood still for a moment, so typing sends one question. */
export function useSettled<T>(value: T, ms = 250): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

/** Finds one company by name on the server: a tenant can have more than fit in a menu. */
export function CompanyPicker({ onPick }: { onPick: (company: PickedCompany) => void }) {
  const id = useId();
  const [text, setText] = useState("");
  const search = useSettled(text);
  const found = useQuery(
    {
      queryKey: ["records", "company-picker", search],
      queryFn: ({ signal }) =>
        fetchCompaniesPage({ ...defaultQuery("companies"), search, sort: "name", direction: "asc" }, 0, signal, 8),
      staleTime: 15_000,
    },
    useAppQueryClient(),
  );
  const rows = found.data?.rows ?? [];
  return (
    <div className="space-y-2">
      <label htmlFor={id} className="text-sm">
        Find a company
      </label>
      <Input id={id} type="search" autoFocus value={text} onChange={(e) => setText(e.target.value)} />
      <div className="max-h-56 overflow-y-auto rounded-md border border-border" aria-busy={found.isFetching}>
        {rows.map((c) => (
          <button
            key={c.id}
            type="button"
            className="block w-full px-3 py-2 text-left text-sm hover:bg-accent focus-visible:bg-accent"
            onClick={() => onPick({ id: c.id, name: c.name })}
          >
            {c.name}
            {(c.parentName || c.domainName) && (
              <span className="block text-xs text-muted-foreground">{c.parentName || c.domainName}</span>
            )}
          </button>
        ))}
        {!rows.length && (
          <p role="status" className="px-3 py-2 text-sm text-muted-foreground">
            {found.isError ? "Companies could not be loaded." : found.isPending ? "Looking…" : "No company matches."}
          </p>
        )}
      </div>
    </div>
  );
}
