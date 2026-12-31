"use client";

import { useCallback, useState, useSyncExternalStore } from "react";

import { followHref, openRecord, parseRecordHref, type RecordRef } from "@/lib/records/ref";

export type RecordsTab = "people" | "companies" | "knowledge";
const TABS = new Set<string>(["people", "companies", "knowledge"]);

export interface OpenRecord extends RecordRef {
  type: "person" | "company";
}

const subscribe = (onChange: () => void) => {
  window.addEventListener("popstate", onChange);
  return () => window.removeEventListener("popstate", onChange);
};

/**
 * Which tab and which record the URL names. The URL is the only place they
 * live, so a link, a reload, Back and a click all go the same way. While the
 * page shows another place, the last answer is held rather than dropped.
 * `ownOrganization` is the one acted in: a link that names it opens as any other.
 */
export function useRecordsRoute(ownOrganization?: string | null) {
  const search = useSyncExternalStore(subscribe, () => window.location.search, () => "");
  const [held, setHeld] = useState(search);
  if (search !== held && new URLSearchParams(search).get("v") === "records") setHeld(search);

  const ref = parseRecordHref(held);
  const open: OpenRecord | null =
    ref?.type === "person" || ref?.type === "company"
      ? { type: ref.type, id: ref.id, ...(ref.org && ref.org !== ownOrganization ? { org: ref.org } : {}) }
      : null;
  const asked = new URLSearchParams(held).get("tab") ?? "";
  const tab: RecordsTab = open
    ? open.type === "person"
      ? "people"
      : "companies"
    : TABS.has(asked)
      ? (asked as RecordsTab)
      : "people";

  const showTab = useCallback((next: RecordsTab) => followHref(`?v=records&tab=${next}`), []);
  const show = useCallback(
    (type: "person" | "company", id: string, org?: string) => openRecord({ type, id, ...(org ? { org } : {}) }),
    [],
  );
  return { tab, open, showTab, show };
}
