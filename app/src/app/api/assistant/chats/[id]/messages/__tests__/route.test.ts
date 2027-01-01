/** Sending a message: the answer comes back as a stream, so it is passed on as one. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/bridge-auth", () => ({ bridgeAuthHeaders: async () => ({ "X-Test": "alice" }) }));
vi.mock("@/lib/services/registry", () => ({ getServiceUrl: () => "http://bridge.test/" }));

import { POST } from "../route";

const CHAT = "11111111-1111-4111-8111-111111111111";
const fetchMock = vi.fn();
const post = (id = CHAT, body = '{"content":"Hello"}') =>
  POST(new Request(`http://app.test/api/assistant/chats/${id}/messages`, { method: "POST", body }), {
    params: Promise.resolve({ id }),
  });

beforeEach(() => vi.stubGlobal("fetch", fetchMock));
afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("POST /api/assistant/chats/{id}/messages", () => {
  it("passes the words on as the signed-in person, and the answer back as it comes", async () => {
    fetchMock.mockResolvedValue(new Response("event: turn\ndata: {}\n\n", { headers: { "content-type": "text/event-stream" } }));
    const res = await post();
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(`http://bridge.test/api/assistant/chats/${CHAT}/messages`);
    expect(init).toMatchObject({ method: "POST", body: '{"content":"Hello"}', headers: { "X-Test": "alice" } });
    expect(res.headers.get("content-type")).toBe("text/event-stream");
    expect(await res.text()).toContain("event: turn");
  });

  it("carries a refusal's status and the words meant for the person", async () => {
    const detail = { error: "busy", message: "The assistant is still answering in this chat.", field: null };
    fetchMock.mockResolvedValue(Response.json({ detail }, { status: 409 }));
    const res = await post();
    expect(res.status).toBe(409);
    expect(await res.json()).toEqual({ detail });
  });

  it("asks nothing for an id that is not one, and says when the bridge is down", async () => {
    expect((await post("../x")).status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock.mockRejectedValue(new TypeError("down"));
    expect((await post()).status).toBe(502);
  });
});
