"use client";

import dynamic from "next/dynamic";
import { withSurfaceBoundary } from "@/components/surface-boundary";
import { ViewLoading } from "./lazy-view";
import { PlaceFrame } from "./place-frame";
import { useShell } from "./shell-context";

const KnowledgeView = withSurfaceBoundary(
  "Knowledge",
  dynamic(() => import("@/components/views/knowledge-view").then((m) => m.KnowledgeView), { ssr: false, loading: ViewLoading }),
);

export function RecordsHost({ visible }: { visible: boolean }) {
  const { role, roleLoading } = useShell();
  return (
    <PlaceFrame
      place="records"
      visible={visible}
      views={{
        knowledge: (showing) => <KnowledgeView visible={showing} role={role} roleLoading={roleLoading} />,
      }}
    />
  );
}
