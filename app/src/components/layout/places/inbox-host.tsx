"use client";

import dynamic from "next/dynamic";
import { withSurfaceBoundary } from "@/components/surface-boundary";
import { PageTitleShown } from "@/components/business/page-header";
import { ViewBoundary, ViewLoading } from "./lazy-view";
import { useShell } from "./shell-context";

const InboxView = withSurfaceBoundary(
  "Inbox",
  dynamic(() => import("@/components/views/inbox-view").then((m) => m.InboxView), { ssr: false, loading: ViewLoading }),
);

/** The Inbox over the shell's one poll, so its list and the badge cannot disagree. */
export function InboxHost({ visible }: { visible: boolean }) {
  const { inbox, navigate, role, roleLoading } = useShell();
  return (
    <PageTitleShown value>
      <ViewBoundary visible={visible}>
        <InboxView
          visible={visible}
          items={inbox.items}
          isLoading={inbox.isLoading}
          error={inbox.error}
          unrenderable={inbox.unrenderable}
          refusedAsNonOperator={inbox.refusedAsNonOperator}
          onRefresh={() => void inbox.refresh()}
          onAnswer={inbox.answer}
          onOpenRuns={() => navigate("admin", "runs")}
          role={role}
          roleLoading={roleLoading}
        />
      </ViewBoundary>
    </PageTitleShown>
  );
}
