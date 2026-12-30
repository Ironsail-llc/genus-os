import { afterEach, describe, expect, it, vi } from "vitest";

import { RoomRequestError } from "@/lib/rooms/api";
import { bulkDecideReviewItems } from "@/lib/rooms/review";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("bulkDecideReviewItems", () => {
  it("posts bulk decision payload to the review bulk-decide endpoint", async () => {
    const mockResult = {
      decided: [
        {
          itemId: "item-1",
          item: { id: "item-1", status: "hold", rev: 2 },
          decision: { id: "dec-1", itemId: "item-1", actionId: "hold" },
        },
      ],
      conflicts: [{ itemId: "item-2", expectedRev: 1, currentRev: 3 }],
      errors: [],
    };
    const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
      async () =>
        new Response(JSON.stringify(mockResult), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const res = await bulkDecideReviewItems("room-1", {
      items: [
        { itemId: "item-1", expectedRev: 1 },
        { itemId: "item-2", expectedRev: 1 },
      ],
      actionId: "hold",
      reason: "Needs follow-up",
    });

    expect(res.decided).toHaveLength(1);
    expect(res.conflicts).toEqual([{ itemId: "item-2", expectedRev: 1, currentRev: 3 }]);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/bridge/api/rooms/room-1/review/items/bulk-decide",
      expect.objectContaining({
        method: "POST",
        headers: { "Content-Type": "application/json" },
      }),
    );
    const firstCall = fetchMock.mock.calls[0];
    const body = JSON.parse(String(firstCall?.[1]?.body));
    expect(body).toEqual({
      items: [
        { itemId: "item-1", expectedRev: 1 },
        { itemId: "item-2", expectedRev: 1 },
      ],
      actionId: "hold",
      reason: "Needs follow-up",
    });
  });

  it("throws RoomRequestError on 400 or 403 refusals", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({ detail: { error: "forbidden", message: "Your role cannot do this." } }),
          { status: 403, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    await expect(
      bulkDecideReviewItems("room-1", {
        items: [{ itemId: "item-1", expectedRev: 1 }],
        actionId: "hold",
        reason: "Check",
      }),
    ).rejects.toBeInstanceOf(RoomRequestError);
  });
});
