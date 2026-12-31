"use client";

import { useContext, useLayoutEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useSession } from "next-auth/react";
import { Plus } from "lucide-react";

import { visiblePlaces, type PlaceTab } from "@/components/layout/nav-config";
import { PlaceTabs } from "@/components/layout/places/place-tabs";
import { ShellContext } from "@/components/layout/places/shell-context";
import { AddRecordDialog } from "@/components/records/record-dialogs";
import { RecordPanel } from "@/components/records/record-panel";
import { RecordsList } from "@/components/records/records-list";
import { SaveAsView } from "@/components/records/save-as-view";
import { PANEL_WIDTH, panelFitsBeside, useElementWidth } from "@/components/records/use-element-width";
import { useRecordsRoute, type RecordsTab } from "@/components/records/use-records-route";
import { Button } from "@/components/ui/button";
import { useAppQueryClient } from "@/lib/query/query-client";
import { defaultQuery, type Organization, type RecordKind, type RecordsQuery } from "@/lib/records/api";
import { cn } from "@/lib/utils";

const KnowledgeView = dynamic(() => import("@/components/views/knowledge-view").then((m) => m.KnowledgeView), {
  ssr: false,
});

/** The roles the bridge gives `bridge:write`. The bridge decides; this only hides dead buttons. */
const WRITERS = new Set(["owner", "admin", "member", "user"]);

interface ListState {
  query: RecordsQuery;
  offset: number;
}

/**
 * Records: people, companies and what the organization knows.
 *
 * Self-contained: it reads its tab and its open record from the URL
 * (`lib/records/ref.ts`) and its role from the session, and takes only
 * `visible`. While hidden it asks for nothing and keeps what was on screen.
 */
export function RecordsView({ visible }: { visible: boolean }) {
  const { data: session, status } = useSession();
  const role = session?.role;
  const canWrite = WRITERS.has(role ?? "");
  const { tab, open, showTab, show } = useRecordsRoute(session?.tenantId);
  const kind: RecordKind = tab === "companies" ? "companies" : "people";
  const client = useAppQueryClient();

  const [lists, setLists] = useState<Record<RecordKind, ListState>>(() => ({
    people: { query: defaultQuery("people"), offset: 0 },
    companies: { query: defaultQuery("companies"), offset: 0 },
  }));
  const setList = (next: Partial<ListState>, of: RecordKind = kind) =>
    setLists((prev) => ({ ...prev, [of]: { ...prev[of], ...next } }));
  const [adding, setAdding] = useState(false);
  // Which organizations the lists cover, as the server last said.
  const [organizations, setOrganizations] = useState<Organization[]>([]);
  // Knowledge keeps an unsaved draft, so once opened it stays mounted.
  const [knowledgeOpened, setKnowledgeOpened] = useState(false);
  if (tab === "knowledge" && !knowledgeOpened) setKnowledgeOpened(true);

  const [splitRef, width] = useElementWidth();
  const beside = panelFitsBeside(width);
  const covering = open !== null && !beside;
  // On a phone the record takes the whole screen, page header included.
  const fullScreen = covering && width < 640;

  // Closing puts the keyboard back on the row that was open.
  const listRef = useRef<HTMLDivElement>(null);
  const returnTo = useRef<string | null>(null);
  useLayoutEffect(() => {
    if (open || !returnTo.current) return;
    listRef.current?.querySelector<HTMLElement>(`[data-record-id="${returnTo.current}"] button`)?.focus();
    returnTo.current = null;
  }, [open]);
  const close = () => {
    returnTo.current = open?.id ?? null;
    showTab(tab);
  };

  const place = visiblePlaces(role).find((p) => p.id === "records")!;
  const badges = useContext(ShellContext)?.tabBadges;
  const addLabel = kind === "people" ? "Add person" : "Add company";

  return (
    <div className={cn("flex h-full min-h-0 flex-col", !visible && "hidden")} data-testid="records-view">
      {!fullScreen && (
        <PlaceTabs
          label={place.label}
          tabs={place.tabs as Array<PlaceTab & { id: RecordsTab }>}
          active={tab}
          onSelect={showTab}
          badges={badges}
        >
          {tab !== "knowledge" && canWrite && (
            <Button size="sm" variant="outline" onClick={() => setAdding(true)}>
              <Plus aria-hidden /> {addLabel}
            </Button>
          )}
        </PlaceTabs>
      )}

      {tab !== "knowledge" && (
        <div ref={splitRef} className="relative flex min-h-0 flex-1">
          {/* Hidden, not removed, while a record covers it: scroll and filters stay put. */}
          <div
            ref={listRef}
            data-testid="records-list"
            className="min-w-0 flex-1"
            style={covering ? { visibility: "hidden" } : undefined}
          >
            <RecordsList
              key={kind}
              query={lists[kind].query}
              offset={lists[kind].offset}
              onQuery={(query) => setList({ query, offset: 0 })}
              onOffset={(offset) => setList({ offset })}
              openId={open?.id ?? null}
              onOpen={(id, org) => show(kind === "people" ? "person" : "company", id, org)}
              onOrganizations={setOrganizations}
              onAdd={canWrite ? () => setAdding(true) : undefined}
              enabled={visible}
              actions={canWrite && <SaveAsView query={lists[kind].query} organizations={organizations} />}
            />
          </div>
          {open && (
            <div
              className={covering ? "absolute inset-0" : "shrink-0 border-l border-border"}
              style={covering ? undefined : { width: PANEL_WIDTH }}
            >
              <RecordPanel
                key={`${open.type}:${open.id}:${open.org ?? ""}`}
                open={open}
                enabled={visible}
                canWrite={canWrite}
                covering={covering}
                onClose={close}
                organizations={organizations}
                // What a record links to is in the same organization.
                show={(type, id) => show(type, id, open.org)}
                onSeePeople={(company) => {
                  setList({ query: { ...defaultQuery("people"), company }, offset: 0 }, "people");
                  showTab("people");
                }}
              />
            </div>
          )}
        </div>
      )}
      {knowledgeOpened && (
        <div className={cn("min-h-0 flex-1", tab !== "knowledge" && "hidden")}>
          <KnowledgeView
            visible={visible && tab === "knowledge"}
            role={role}
            roleLoading={status === "loading"}
          />
        </div>
      )}
      {adding && (
        <AddRecordDialog
          kind={kind}
          organizations={organizations}
          onClose={() => setAdding(false)}
          onSaved={(id, org) => {
            setAdding(false);
            void client.invalidateQueries({ queryKey: ["records"] });
            if (id) show(kind === "people" ? "person" : "company", id, org);
          }}
        />
      )}
    </div>
  );
}
