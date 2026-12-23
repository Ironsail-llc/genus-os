import { person, type Mark } from "@/lib/automations/workflow-state";
import { absoluteTime, relativeTime } from "@/lib/inbox/pending";

/** When something was done: never "in a minute", which a browser clock behind the server's gives. */
export const ago = (iso: string) => relativeTime(iso, Math.max(Date.now(), Date.parse(iso) + 1));

/** What somebody did to a workflow, and when. */
export function Who({ did, mark, you }: { did: string; mark: Mark; you: string }) {
  return (
    <span title={absoluteTime(mark.at)}>
      {did} by {person(mark.by, mark.by_name, you)}, {ago(mark.at)}
    </span>
  );
}
