"use client";

import dynamic from "next/dynamic";
import { withSurfaceBoundary } from "@/components/surface-boundary";
import { isAuditReaderRole } from "@/components/layout/nav-config";
import { ViewLoading } from "./lazy-view";
import { PlaceFrame } from "./place-frame";
import { useShell } from "./shell-context";

const CommandCentreView = withSurfaceBoundary(
  "Command centre",
  dynamic(() => import("@/components/views/command-centre-view").then((m) => m.CommandCentreView), { ssr: false, loading: ViewLoading }),
);
const RunsView = withSurfaceBoundary(
  "Runs",
  dynamic(() => import("@/components/views/runs-view").then((m) => m.RunsView), { ssr: false, loading: ViewLoading }),
);
const FleetView = withSurfaceBoundary(
  "Fleet",
  dynamic(() => import("@/components/views/fleet-view").then((m) => m.FleetView), { ssr: false, loading: ViewLoading }),
);
const MemoryView = withSurfaceBoundary(
  "Memory",
  dynamic(() => import("@/components/views/memory-view").then((m) => m.MemoryView), { ssr: false, loading: ViewLoading }),
);
const AuditView = withSurfaceBoundary(
  "Audit",
  dynamic(() => import("@/components/views/audit-view").then((m) => m.AuditView), { ssr: false, loading: ViewLoading }),
);
const LogsView = withSurfaceBoundary(
  "Logs",
  dynamic(() => import("@/components/views/logs-view").then((m) => m.LogsView), { ssr: false, loading: ViewLoading }),
);
const HealthView = withSurfaceBoundary(
  "Health",
  dynamic(() => import("@/components/views/health-view").then((m) => m.HealthView), { ssr: false, loading: ViewLoading }),
);
const SettingsView = withSurfaceBoundary(
  "Settings",
  dynamic(() => import("@/components/views/settings-view").then((m) => m.SettingsView), { ssr: false, loading: ViewLoading }),
);

/**
 * System screens and settings. Each screen is handed the role because a tab
 * stays mounted once opened: without it a member's Helm would keep an
 * operator-gated read on the bridge going for a screen they may not see.
 */
export function AdminPlace({ visible }: { visible: boolean }) {
  const { route, navigate, openLogs, role, roleLoading, rootAtHome, navContext } = useShell();
  return (
    <PlaceFrame
      place="admin"
      visible={visible}
      views={{
        org: (showing) => <CommandCentreView visible={showing} />,
        runs: (showing) => (
          <RunsView
            visible={showing}
            runId={route.run}
            onRunChange={(run) => navigate("admin", "runs", run ? { run } : {})}
            // Only a role that may open Logs is offered the link.
            openLogs={isAuditReaderRole(role) ? openLogs : undefined}
          />
        ),
        fleet: (showing) => <FleetView visible={showing} />,
        memory: (showing) => <MemoryView visible={showing} role={role} roleLoading={roleLoading} />,
        audit: (showing) => <AuditView visible={showing} role={role} roleLoading={roleLoading} />,
        logs: (showing) => (
          <LogsView
            visible={showing}
            role={role}
            roleLoading={roleLoading}
            rootAtHome={rootAtHome}
            hasChildTenants={Boolean(navContext.hasChildTenants)}
            query={route.query}
            since={route.since}
          />
        ),
        health: (showing) => <HealthView visible={showing} />,
        settings: (showing) => (
          <SettingsView
            visible={showing}
            page={route.settingsPage}
            onPageChange={(settingsPage) => navigate("admin", "settings", { settingsPage })}
            role={role}
            roleLoading={roleLoading}
          />
        ),
      }}
    />
  );
}
