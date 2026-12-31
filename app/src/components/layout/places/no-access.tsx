import { Lock } from "lucide-react";
import { EmptyState } from "@/components/business/empty-state";

/** A link led to a screen this person's role does not have. */
export function NoAccess({ testId = "place-no-access" }: { testId?: string }) {
  return (
    <EmptyState
      testId={testId}
      icon={Lock}
      title="You don't have access to this"
      description="It is for an owner or admin of your company. Ask one of them if you need it."
    />
  );
}
