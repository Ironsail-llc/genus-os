import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/bridge-auth", () => ({ bridgeAuthHeaders: async () => ({ Authorization: "Bearer test" }) }));
vi.mock("@/lib/services/registry", () => ({ getServiceUrl: () => "http://bridge.test" }));

const CHAT = "11111111-1111-4111-8111-111111111111";
const fetchMock = vi.fn();

async function get(id: string, signal?: AbortSignal) {
  const { GET } = await import("../route");
  return GET(new Request("http://app.test/", { signal }), { params: Promise.resolve({ id }) });
}

beforeEach(() => vi.stubGlobal("fetch", fetchMock));
afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("GET /api/assistant/chats/{id}/stream", () => {
  it("passes the answer on as it is written, as the signed-in person", async () => {
    let write!: (text: string) => void;
    const body = new ReadableStream({
      start: (c) => {
        write = (text) => c.enqueue(new TextEncoder().encode(text));
      },
    });
    fetchMock.mockResolvedValueOnce(new Response(body, { headers: { "content-type": "text/event-stream" } }));
    const res = await get(CHAT);
    expect(fetchMock.mock.calls[0][0]).toBe(`http://bridge.test/api/assistant/chats/${CHAT}/stream`);
    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe("Bearer test");
    expect(res.headers.get("content-type")).toBe("text/event-stream");
    expect(res.headers.get("cache-control")).toContain("no-transform");
    const reader = res.body!.getReader();
    write("event: delta\n");
    // Read while the answer is still open: nothing waits for its end.
    expect(new TextDecoder().decode((await reader.read()).value)).toBe("event: delta\n");
  });

  it("lets go of the bridge when the reader leaves", async () => {
    fetchMock.mockResolvedValueOnce(new Response("", { headers: { "content-type": "text/event-stream" } }));
    const leaving = new AbortController();
    await get(CHAT, leaving.signal);
    leaving.abort();
    expect(fetchMock.mock.calls[0][1].signal.aborted).toBe(true);
  });

  it("keeps a refusal's status and passes nothing else on", async () => {
    fetchMock.mockResolvedValueOnce(new Response('{"detail":"internal"}', { status: 404 }));
    const res = await get(CHAT);
    expect(res.status).toBe(404);
    expect(await res.text()).not.toContain("internal");
  });

  it("asks for nothing when the id is not one, and says when the bridge is away", async () => {
    expect((await get("../../vault")).status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock.mockRejectedValueOnce(new TypeError("refused"));
    expect((await get(CHAT)).status).toBe(502);
  });

  it("is not fooled by a page that answers 200", async () => {
    fetchMock.mockResolvedValueOnce(new Response("<html>", { headers: { "content-type": "text/html" } }));
    expect((await get(CHAT)).status).toBe(502);
  });
});
