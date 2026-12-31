"use client";

import { useState } from "react";
import dynamic from "next/dynamic";
import { withSurfaceBoundary } from "@/components/surface-boundary";
import { DetailSplit } from "./detail-split";
import { ViewLoading } from "./lazy-view";
import { isOperatorRole } from "@/components/layout/nav-config";
import { PlaceFrame } from "./place-frame";
import { useShell } from "./shell-context";

const AgentsView = withSurfaceBoundary(
  "Agents",
  dynamic(() => import("@/components/views/agents-view").then((m) => m.AgentsView), { ssr: false, loading: ViewLoading }),
);
const AutomationsView = withSurfaceBoundary(
  "Automations",
  dynamic(() => import("@/components/views/automations-view").then((m) => m.AutomationsView), { ssr: false, loading: ViewLoading }),
);
const MarketplaceView = withSurfaceBoundary(
  "Marketplace",
  dynamic(() => import("@/components/views/marketplace-view").then((m) => m.MarketplaceView), { ssr: false, loading: ViewLoading }),
);
const AgentActivity = dynamic(
  () => import("@/components/views/agents/agent-activity").then((m) => m.AgentActivity),
  { ssr: false, loading: ViewLoading },
);

/** Who works here (with each agent's activity), what runs on a schedule, and where to find more. */
export function AgentsPlace({ visible }: { visible: boolean }) {
  const { agents, navigate, role, roleLoading } = useShell();
  const [activity, setActivity] = useState<{ id: string; name: string } | null>(null);
  return (
    <PlaceFrame
      place="agents"
      visible={visible}
      views={{
        team: (showing) => (
          <div className="h-full" style={{ display: showing ? "block" : "none" }}>
            <DetailSplit
              label={activity?.name ?? ""}
              onClose={() => setActivity(null)}
              detail={
                activity && (
                  <AgentActivity
                    key={activity.id}
                    agentId={activity.id}
                    name={activity.name}
                    onOpenRun={(run) => navigate("admin", "runs", { run })}
                  />
                )
              }
              list={
                <AgentsView
                  visible={showing}
                  agents={agents.agents}
                  summary={agents.summary}
                  isLoading={agents.isLoading}
                  role={role}
                  roleLoading={roleLoading}
                  // An agent's runs answer only an owner or admin.
                  onOpenActivity={isOperatorRole(role) ? setActivity : undefined}
                />
              }
            />
          </div>
        ),
        automations: (showing) => <AutomationsView visible={showing} role={role} roleLoading={roleLoading} />,
        marketplace: (showing) => <MarketplaceView visible={showing} />,
      }}
    />
  );
}
