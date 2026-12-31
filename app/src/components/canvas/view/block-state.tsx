import { AlertTriangle, Lock, SearchX } from "lucide-react";
import { EmptyState } from "@/components/business/empty-state";
import { ViewError } from "@/lib/views/api";

/** Why there is nothing to show, and what to do about it. */
export function BlockError({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const refused = error instanceof ViewError ? error : null;
  if (refused?.noAccess) {
    return (
      <EmptyState
        testId="view-no-access"
        icon={Lock}
        title="You don't have access to this"
        description="Your role cannot see this list. Ask an owner or admin if you need it."
      />
    );
  }
  if (refused?.status === 404) {
    return (
      <EmptyState
        testId="view-missing"
        icon={SearchX}
        title="This is no longer here"
        description="It was removed, or it is no longer shared with you."
      />
    );
  }
  return (
    <EmptyState
      testId="view-error"
      icon={AlertTriangle}
      title="This could not be loaded"
      description={refused?.message ?? "Something went wrong."}
      action={{ label: "Try again", onClick: onRetry }}
    />
  );
}

export function BlockHeading({ title }: { title?: unknown }) {
  return typeof title === "string" && title ? <h3 className="text-sm font-medium text-foreground">{title}</h3> : null;
}
