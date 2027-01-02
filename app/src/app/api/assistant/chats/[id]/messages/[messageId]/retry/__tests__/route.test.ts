/** Asking for a failed answer again: the new one comes back as a stream, so it is passed on as one. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/bridge-auth", () => ({ bridgeAuthHeaders: async () => ({ "X-Test": "alice" }) }));
vi.mock("@/lib/services/registry", () => ({ getServiceUrl: () => "http://bridge.test/" }));

const CHAT = "11111111-1111-4111-8111-111111111111";
const fetchMock = vi.fn();
async function post(id = CHAT, messageId = "12") {
  const { POST } = await import("../route");
  return POST(new Request("http://app.test/", { method: "POST" }), { params: Promise.resolve({ id, messageId }) });
}

beforeEach(() => vi.stubGlobal("fetch", fetchMock));
afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("POST /api/assistant/chats/{id}/messages/{messageId}/retry", () => {
  it("asks as the signed-in person, and passes the answer on as it is written", async () => {
    let write!: (text: string) => void;
    const body = new ReadableStream({
      start: (c) => {
        write = (text) => c.enqueue(new TextEncoder().encode(text));
      },
    });
    fetchMock.mockResolvedValue(new Response(body, { headers: { "content-type": "text/event-stream" } }));
    const res = await post();
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(`http://bridge.test/api/assistant/chats/${CHAT}/messages/12/retry`);
    expect(init).toMatchObject({ method: "POST", headers: { "X-Test": "alice" } });
    expect(init.body).toBeUndefined();
    expect(res.headers.get("content-type")).toBe("text/event-stream");
    const reader = res.body!.getReader();
    write("event: turn\n");
    // Read while the answer is still open: nothing waits for its end.
    expect(new TextDecoder().decode((await reader.read()).value)).toBe("event: turn\n");
  });

  it.each([409, 422])("carries a refusal's status (%i) and the words meant for the person", async (status) => {
    const detail = { error: "refused", message: "There is no failed answer here to ask for again.", field: null };
    fetchMock.mockResolvedValue(Response.json({ detail }, { status }));
    const res = await post();
    expect(res.status).toBe(status);
    expect(await res.json()).toEqual({ detail });
  });

  it("asks nothing for ids that are not ones", async () => {
    expect((await post("../x")).status).toBe(404);
    expect((await post(CHAT, "../12")).status).toBe(404);
    expect((await post(CHAT, "local-1")).status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
