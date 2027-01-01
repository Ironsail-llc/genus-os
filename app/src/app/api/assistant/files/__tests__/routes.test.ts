/** Files cross the dashboard as bytes: the bridge proxy would read them as text. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/bridge-auth", () => ({ bridgeAuthHeaders: async () => ({ "X-Test": "alice" }) }));
vi.mock("@/lib/services/registry", () => ({ getServiceUrl: () => "http://bridge.test" }));

import { POST } from "../route";
import { GET } from "../[id]/route";

const FILE = "11111111-1111-4111-8111-111111111111";
const BYTES = new Uint8Array([0xff, 0xfe, 0x00, 0x80]);
const fetchMock = vi.fn();
beforeEach(() => vi.stubGlobal("fetch", fetchMock));
afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});
const download = (id = FILE) => GET(new Request("http://app.test/"), { params: Promise.resolve({ id }) });

describe("POST /api/assistant/files", () => {
  it("passes the bytes on untouched, as the signed-in person", async () => {
    fetchMock.mockResolvedValue(Response.json({ id: FILE }, { status: 201 }));
    const type = "multipart/form-data; boundary=x";
    const res = await POST(new Request("http://app.test/", { method: "POST", body: BYTES, headers: { "content-type": type } }));
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://bridge.test/api/assistant/files");
    expect(init.headers).toMatchObject({ "X-Test": "alice", "Content-Type": type });
    expect(new Uint8Array(await new Response(init.body).arrayBuffer())).toEqual(BYTES);
    expect(res.status).toBe(201);
    expect(await res.json()).toEqual({ id: FILE });
  });

  it("refuses one that says it is too large before reading it, in words", async () => {
    const send = (length: number) =>
      POST(new Request("http://app.test/", { method: "POST", body: "x", headers: { "content-length": String(length) } }));
    const res = await send(26 * 1024 * 1024 + 1);
    expect(res.status).toBe(413);
    expect((await res.json()).detail.message).toBe("It is larger than 25 MB.");
    expect(fetchMock).not.toHaveBeenCalled();
    // A file at the limit, with the form around it.
    fetchMock.mockResolvedValue(Response.json({ id: FILE }, { status: 201 }));
    expect((await send(25 * 1024 * 1024 + 300)).status).toBe(201);
  });

  it("carries the reason for a refusal", async () => {
    const detail = { error: "too_large", message: "That file is too large.", field: null };
    fetchMock.mockResolvedValue(Response.json({ detail }, { status: 413 }));
    const res = await POST(new Request("http://app.test/", { method: "POST", body: "x" }));
    expect(res.status).toBe(413);
    expect(await res.json()).toEqual({ detail });
  });
});

describe("GET /api/assistant/files/{id}", () => {
  it("saves the file under its name, and never shows it as a page", async () => {
    fetchMock.mockResolvedValue(
      new Response(BYTES, { headers: { "content-type": "text/html", "content-disposition": 'attachment; filename="a.html"', "set-cookie": "a=b" } }),
    );
    const res = await download();
    expect(fetchMock.mock.calls[0][0]).toBe(`http://bridge.test/api/assistant/files/${FILE}?download=1`);
    expect(new Uint8Array(await res.arrayBuffer())).toEqual(BYTES);
    expect(res.headers.get("content-disposition")).toBe('attachment; filename="a.html"');
    expect(res.headers.get("content-type")).toBe("application/octet-stream");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(res.headers.get("set-cookie")).toBeNull();
  });

  it("is a download even when the bridge forgot to say so", async () => {
    fetchMock.mockResolvedValue(new Response(BYTES));
    expect((await download()).headers.get("content-disposition")).toBe("attachment");
  });

  it("refuses an id that is not one, and keeps a refusal's status", async () => {
    expect((await download("..")).status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock.mockResolvedValue(new Response("{}", { status: 404 }));
    expect((await download()).status).toBe(404);
  });
});
