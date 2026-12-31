/** `/?v=work&room=<id>&item=<id>` opens a review list on the item it names, not on the first. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ReviewWorkspace } from "@/components/rooms/review/review-workspace";
import { reply, room } from "@/lib/rooms/__tests__/fixtures";

vi.mock("@/lib/event-bus/use-event-stream", () => ({
  useEventStream: () => ({ events: [], connected: true, synced: true }),
}));
vi.mock("next-auth/react", () => ({ useSession: () => ({ data: { user: { id: "user-1" } } }) }));
vi.mock("@/components/chat-panel", () => ({ ChatPanel: () => null }));
afterEach(() => vi.unstubAllGlobals());

const item = (id: string) => ({
  id, roomId: "room-1", externalKey: id, itemKind: "generic.item", title: `Vendor ${id}`, status: "new",
  subtitle: "", needsDecision: true, fields: {}, suggestedFields: {}, sections: [], rev: 1, createdAt: "2026-12-30T10:00:00Z", updatedAt: "2026-12-30T10:00:00Z",
});
const ITEMS = [item("a"), item("b"), item("c")];

it.each([["b", "b"], [undefined, "a"], ["gone", "a"]])("a link naming %s opens %s", async (named, opened) => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    const one = ITEMS.find((i) => url.endsWith(`/review/items/${i.id}`));
    if (one) return reply({ item: one, decisions: [] });
    return url.includes("/review/items") ? reply({ items: ITEMS }) : reply({ views: [] });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ReviewWorkspace
        room={room({ kind: "review" })}
        initialItemId={named}
        canPost
        canDecide
        archived={false}
        chatRefresh={0}
        onActivityRead={vi.fn()}
      />
    </QueryClientProvider>,
  );
  expect(await screen.findByTestId(`review-row-${opened}`)).toHaveAttribute("aria-selected", "true");
});
