"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import dynamic from "next/dynamic";
import { useSession } from "next-auth/react";
import { Plus } from "lucide-react";

import { PageHeader } from "@/components/business/page-header";
import { isOperatorRole } from "@/components/layout/nav-config";
import { AddRecordDialog } from "@/components/records/record-dialogs";
import { RecordPanel } from "@/components/records/record-panel";
import { RecordsList, type ViewMenuProps } from "@/components/records/records-list";
import { PANEL_WIDTH, panelFitsBeside, useElementWidth } from "@/components/records/use-element-width";
import { useRecordsRoute, type RecordsTab } from "@/components/records/use-records-route";
import { Button } from "@/components/ui/button";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAppQueryClient } from "@/lib/query/query-client";
import { defaultQuery, type RecordKind, type RecordsQuery } from "@/lib/records/api";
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
export function RecordsView({
  visible,
  viewMenu,
}: {
  visible: boolean;
  /** The slot for the saved-view menu, at the end of the toolbar. */
  viewMenu?: (props: ViewMenuProps) => ReactNode;
}) {
  const { data: session, status } = useSession();
  const role = session?.role;
  const operator = isOperatorRole(role);
  const canWrite = WRITERS.has(role ?? "");
  const { tab, open, showTab, show } = useRecordsRoute();
  const kind: RecordKind = tab === "companies" ? "companies" : "people";
  const client = useAppQueryClient();

  const [lists, setLists] = useState<Record<RecordKind, ListState>>(() => ({
    people: { query: defaultQuery("people"), offset: 0 },
    companies: { query: defaultQuery("companies"), offset: 0 },
  }));
  const setList = (next: Partial<ListState>, of: RecordKind = kind) =>
    setLists((prev) => ({ ...prev, [of]: { ...prev[of], ...next } }));
  const [adding, setAdding] = useState(false);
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

  const tabs: { id: RecordsTab; label: string }[] = [
    { id: "people", label: "People" },
    { id: "companies", label: "Companies" },
    ...(operator || tab === "knowledge" ? [{ id: "knowledge" as const, label: "Knowledge" }] : []),
  ];
  const addLabel = kind === "people" ? "Add person" : "Add company";

  return (
    <div className={cn("flex h-full min-h-0 flex-col", !visible && "hidden")} data-testid="records-view">
      <div className={cn("space-y-3 border-b border-border px-4 pt-4", fullScreen && "hidden")}>
        <PageHeader title="Records" description="People, companies and what we know">
          {tab !== "knowledge" && canWrite && (
            <Button size="sm" onClick={() => setAdding(true)}>
              <Plus aria-hidden /> {addLabel}
            </Button>
          )}
        </PageHeader>
        <Tabs value={tab} onValueChange={(next) => showTab(next as RecordsTab)}>
          <TabsList variant="line" aria-label="Records">
            {tabs.map((t) => (
              <TabsTrigger key={t.id} value={t.id}>
                {t.label}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
      </div>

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
              onOpen={(id) => show(kind === "people" ? "person" : "company", id)}
              onAdd={canWrite ? () => setAdding(true) : undefined}
              enabled={visible}
              viewMenu={viewMenu}
            />
          </div>
          {open && (
            <div
              className={covering ? "absolute inset-0" : "shrink-0 border-l border-border"}
              style={covering ? undefined : { width: PANEL_WIDTH }}
            >
              <RecordPanel
                key={`${open.type}:${open.id}`}
                open={open}
                enabled={visible}
                canWrite={canWrite}
                covering={covering}
                onClose={close}
                show={show}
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
          onClose={() => setAdding(false)}
          onSaved={(id) => {
            setAdding(false);
            void client.invalidateQueries({ queryKey: ["records"] });
            if (id) show(kind === "people" ? "person" : "company", id);
          }}
        />
      )}
    </div>
  );
}
