/**
 * A text that is kept with its history: what was typed is never lost, whatever
 * happens to the text in force meanwhile. The server in these tests keeps the
 * text and refuses a change made from another one, as the engine does.
 */
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useKeptText, type KeptText, type KeptVersion } from "../kept-text";

const URL = "/api/bridge/api/notes/1";
const OLD = { stamp: "20261120T090000.000000Z", text: "Old." };

function server(text = "In force.") {
  const held = {
    text,
    saves: 0,
    reads: 0,
    lose: false,
    down: false,
    refuse: null as unknown,
    history: [] as { stamp: string }[],
    wait: Promise.resolve(),
  };
  const doc = () => ({ text: held.text, read_stamp: `of ${held.text}` });
  const reply = (body: unknown, status = 200) =>
    ({ ok: status < 400, status, json: async () => body }) as Response;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (held.down) throw new TypeError("Failed to fetch");
      const path = String(input).slice(URL.length);
      if (path === "/history") return reply({ history: held.history });
      if (path.startsWith("/history/")) return reply(OLD);
      if (!init?.method) {
        held.reads += 1;
        const now = doc();
        await held.wait;
        return reply(now);
      }
      const body = JSON.parse(String(init.body)) as KeptText;
      await held.wait;
      if (held.refuse) return reply({ detail: held.refuse }, 422);
      if (body.read_stamp !== doc().read_stamp) return reply({ detail: "it changed" }, 409);
      held.text = body.text;
      held.saves += 1;
      return held.lose ? reply({ error: "Bridge service unavailable" }, 502) : reply(doc());
    })
  );
  return held;
}

async function open() {
  const { result, rerender } = renderHook(
    ({ shown }) => useKeptText<KeptText, KeptVersion>(URL, "the note", shown),
    { initialProps: { shown: true } }
  );
  await waitFor(() => expect(result.current.saved).not.toBeNull());
  const save = () => {
    const { text } = result.current;
    return result.current.change({ method: "PUT", body: { text }, text, done: () => "Saved." });
  };
  const restore = () =>
    result.current.change({ method: "PUT", body: OLD, text: OLD.text, done: () => "Restored." });
  const reopen = async () => {
    rerender({ shown: false });
    await act(async () => rerender({ shown: true }));
  };
  return { kept: result, save, restore, reopen };
}

afterEach(() => vi.unstubAllGlobals());

describe("what was typed", () => {
  it("while a save is on its way stays, and the page says it is not saved", async () => {
    const held = server();
    const { kept, save } = await open();
    let answer = () => {};
    held.wait = new Promise<void>((resolve) => (answer = resolve));
    act(() => kept.current.type("First."));
    let saving: Promise<unknown> = Promise.resolve();
    act(() => void (saving = save()));
    act(() => kept.current.type("First. And more."));
    answer();
    await act(() => saving);

    expect(held.text).toBe("First.");
    expect(kept.current.text).toBe("First. And more.");
    expect(kept.current.unsaved).toBe(true);
    expect(kept.current.notice).toMatch(/^Saved\. .*still in the box/);

    await act(save);
    expect(held.text).toBe("First. And more.");
    expect(kept.current.notice).toBe("Saved.");
  });

  it("stays when an earlier version is restored", async () => {
    const held = server();
    const { kept, restore } = await open();
    act(() => kept.current.type("Mine."));
    await act(restore);
    expect(held.text).toBe(OLD.text);
    expect(kept.current.saved?.text).toBe(OLD.text);
    expect(kept.current.text).toBe("Mine.");
    expect(kept.current.notice).toMatch(/^Restored\. .*still in the box/);
  });

  it("stays when the connection is lost, and can be saved once it is back", async () => {
    const held = server();
    const { kept, save } = await open();
    act(() => kept.current.type("Mine."));
    held.down = true;
    await act(save);
    expect(kept.current.error?.msg).toMatch(/could not reach the bridge/);
    expect(kept.current.text).toBe("Mine.");

    held.down = false;
    await act(save);
    expect(held.text).toBe("Mine.");
    expect(kept.current.error).toBeNull();
  });

  it("is not called somebody else's change when only the answer to its save was lost", async () => {
    const held = server();
    const { kept, save } = await open();
    act(() => kept.current.type("Mine."));
    held.lose = true;
    await act(save);
    expect(kept.current.error?.msg).toBe("Bridge service unavailable");

    held.lose = false;
    await act(save);
    expect(kept.current.newer).toBeNull();
    expect(kept.current.notice).toBe("Saved.");
    expect(kept.current.unsaved).toBe(false);
    expect(held.saves).toBe(1);
  });

  it("goes only when it is discarded, and that can be undone", async () => {
    server();
    const { kept } = await open();
    expect(kept.current.discarded).toBeNull();
    act(() => kept.current.type("Mine."));
    act(() => kept.current.discard());
    expect(kept.current.text).toBe("In force.");
    expect(kept.current.unsaved).toBe(false);
    act(() => kept.current.putBack());
    expect(kept.current.text).toBe("Mine.");
    expect(kept.current.discarded).toBeNull();
  });
});

describe("reading it", () => {
  it("happens again when it is opened again", async () => {
    const held = server();
    const { kept, reopen } = await open();
    held.text = "Somebody else's.";
    await reopen();
    expect(kept.current.text).toBe("Somebody else's.");
    expect(held.reads).toBe(2);
  });

  it("takes the history with it, and what was said about the last change is gone", async () => {
    const held = server();
    const { kept, restore, reopen } = await open();
    await act(async () => kept.current.toggleHistory());
    expect(kept.current.history).toEqual([]);
    held.history = [OLD];
    await act(restore);
    expect(kept.current.history).toEqual([OLD]);
    expect(kept.current.notice).toBe("Restored.");
    held.history = [OLD, OLD];
    await reopen();
    expect(kept.current.history).toHaveLength(2);
    expect(kept.current.notice).toBeNull();
  });

  it("does not bring back the text a save has just replaced", async () => {
    const held = server();
    const { kept, save, reopen } = await open();
    const { wait } = held;
    let answer = () => {};
    held.wait = new Promise<void>((resolve) => (answer = resolve));
    await reopen(); // still being read …
    held.wait = wait;
    act(() => kept.current.type("Mine."));
    await act(save); // … when this is saved
    await act(async () => answer());
    expect(kept.current.text).toBe("Mine.");
    expect(kept.current.saved?.text).toBe("Mine.");
  });

  it("does not happen while it is closed", () => {
    const held = server();
    renderHook(() => useKeptText<KeptText, KeptVersion>(URL, "the note", false));
    expect(held.reads).toBe(0);
  });

  it("leaves what was typed, which is still not saved over somebody else's text", async () => {
    const held = server();
    const { kept, save, reopen } = await open();
    act(() => kept.current.type("Mine."));
    held.refuse = [{ msg: "line 8: a colon is missing", line: 8 }];
    await act(save);
    held.refuse = null;
    held.text = "Somebody else's.";
    await reopen();
    expect(kept.current.text).toBe("Mine.");
    expect(kept.current.error?.line).toBe(8);
    await act(save);
    expect(held.text).toBe("Somebody else's.");
    expect(kept.current.newer?.text).toBe("Somebody else's.");

    act(() => kept.current.discard());
    await reopen();
    expect(kept.current.text).toBe("Somebody else's.");
    expect(kept.current.newer).toBeNull();
  });

  it("leaves what is typed before the answer is here", async () => {
    const held = server();
    const { kept, save, reopen } = await open();
    held.text = "Somebody else's.";
    let answer = () => {};
    held.wait = new Promise<void>((resolve) => (answer = resolve));
    await reopen();
    act(() => kept.current.type("Mine."));
    await act(async () => answer());
    expect(kept.current.text).toBe("Mine.");
    await act(save);
    expect(held.text).toBe("Somebody else's.");
  });
});

it("a refusal names the text and the line it is about, until the next save", async () => {
  const held = server();
  const { kept, save } = await open();
  act(() => kept.current.type("Mine."));
  held.refuse = [{ msg: "line 8: a colon is missing", line: 8 }];
  expect(await act(save)).toBe(false);
  expect(kept.current.error).toEqual({
    msg: "line 8: a colon is missing",
    line: 8,
    text: "Mine.",
  });
  expect(kept.current.text).toBe("Mine.");
  expect(held.text).toBe("In force.");

  held.refuse = null;
  expect(await act(save)).toBe(true);
  expect(kept.current.error).toBeNull();
});

it("an answer without a text is an empty one, wherever it comes in", async () => {
  // What the page showed before it shared this: the rest of the page stands.
  const without = { ok: true, status: 200, json: async () => ({}) } as Response;
  const conflict = { ok: false, status: 409, json: async () => ({}) } as Response;
  let refuse = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_: string, init?: RequestInit) => (init?.method && refuse ? conflict : without))
  );
  const { kept, save } = await open();
  expect(kept.current.text).toBe("");
  expect(kept.current.unsaved).toBe(false);

  await act(() => kept.current.compare("20261222T190501.000000Z"));
  expect(kept.current.compared?.text).toBe("");

  act(() => kept.current.type("Mine."));
  refuse = true;
  await act(save);
  expect(kept.current.newer?.text).toBe("");
  refuse = false;
  await act(save);
  expect(kept.current.text).toBe("Mine.");
  expect(kept.current.unsaved).toBe(false);
});

it("a box nobody typed in takes the restored text", async () => {
  server();
  const { kept, restore } = await open();
  await act(restore);
  expect(kept.current.text).toBe(OLD.text);
  expect(kept.current.notice).toBe("Restored.");
});
