/** Files: added to a message, opened from an answer, kept in a project. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import type { StoredFile } from "@/lib/assistant/files";
import { AssistantPlace } from "../assistant-place";
import { FILE } from "./real-answers";
import { A, B, P, chat, fakeServer, refuse, reply, said } from "./server";

const file = (id: string, name: string, extra: Partial<StoredFile> = {}): StoredFile => ({
  ...FILE, id, name, type: "application/pdf", size: 10, detail: "12 pages", preview: null, ...extra,
});
let server: ReturnType<typeof fakeServer>;
let kept: StoredFile[];
const open = (search = `?v=assistant&chat=${A}`) => {
  window.history.replaceState(null, "", `/${search}`);
  render(<AssistantPlace visible />);
};
const pick = (name = "notes.txt") => new File(["words"], name, { type: "text/plain" });
const add = (...files: File[]) => fireEvent.change(screen.getByTestId("file-input"), { target: { files } });
const write = (text: string) => fireEvent.change(screen.getByRole("textbox", { name: "Message" }), { target: { value: text } });
const send = () => screen.getByRole("button", { name: "Send" });
const sent = () => server.calls.find((c) => c.method === "POST" && c.path.endsWith("/messages"))?.body;

beforeEach(() => {
  kept = [];
  server = fakeServer();
  server.state.chats = [chat(A, "Late orders")];
  server.state.projects = [{ id: P, name: "Handbook", instructions: "" }];
  server.state.messages[A] = [said(1, "user", "Hi"), said(2, "assistant", "Hello.")];
  let n = 0;
  server.on("POST /files", () => reply(file(`f${(n += 1)}`, n === 1 ? "notes.txt" : "more.txt"), 201));
  server.on("GET /files", () => reply({ files: kept }));
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("a document the Assistant wrote", () => {
  const show = async (format: "markdown" | "text") => {
    const text = "# Late orders\n\n**Three** are late.\n\n![Seal](https://pictures.example.net/s.png)";
    server.state.messages[A] = [said(1, "user", "Write it up"), said(2, "assistant", "Here.", { items: [{ kind: "file", id: "f9", title: "Late.docx" }] })];
    server.on("GET /files/f9", () => reply(file("f9", "Late.docx", { preview: { kind: "text", format, text, more: false } })));
    open();
    fireEvent.click(await screen.findByRole("button", { name: /Late\.docx/ }));
    return within(await screen.findByRole("complementary", { name: "Late.docx" }));
  };

  it("is drawn as one, and loads nothing", async () => {
    const sheet = await show("markdown");
    expect(await sheet.findByRole("heading", { name: "Late orders" })).toBeVisible();
    expect(sheet.getByText("Three").tagName).toBe("STRONG");
    expect(sheet.queryByRole("img")).toBeNull();
    expect(sheet.getByRole("link", { name: "Seal" })).toBeVisible();
  });

  it("is shown letter by letter when it is plain text", async () => {
    const sheet = await show("text");
    expect(await sheet.findByText(/# Late orders/)).toBeVisible();
    expect(sheet.queryByRole("heading", { name: "Late orders" })).toBeNull();
  });
});

describe("files with a message", () => {
  it("are uploaded at once, named, and go with the words", async () => {
    open();
    await screen.findByText("Hello.");
    add(pick());
    expect(await screen.findByRole("button", { name: "Remove notes.txt" })).toBeVisible();
    write("Sum this up");
    fireEvent.click(send());
    await waitFor(() => expect(sent()).toEqual({ content: "Sum this up", fileIds: ["f1"] }));
    expect(screen.queryByRole("button", { name: "Remove notes.txt" })).toBeNull();
  });

  it("can be taken off again", async () => {
    open();
    await screen.findByText("Hello.");
    add(pick());
    fireEvent.click(await screen.findByRole("button", { name: "Remove notes.txt" }));
    write("Hello");
    fireEvent.click(send());
    await waitFor(() => expect(sent()).toEqual({ content: "Hello" }));
  });

  it("hold the message back until they are up", async () => {
    let up!: () => void;
    server.on("POST /files", () => new Promise<void>((go) => (up = go)).then(() => reply(file("f1", "notes.txt"), 201)));
    open();
    await screen.findByText("Hello.");
    write("Sum this up");
    add(pick());
    expect(await screen.findByText("Adding notes.txt")).toBeVisible();
    expect(send()).toBeDisabled();
    await act(async () => up());
    await waitFor(() => expect(send()).toBeEnabled());
  });

  it("are waited for by somebody who went to another chat and came back", async () => {
    let up!: () => void;
    server.state.chats = [chat(A, "Late orders"), chat(B, "Price sheet")];
    server.on("POST /files", () => new Promise<void>((go) => (up = go)).then(() => reply(file("f1", "notes.txt"), 201)));
    open();
    await screen.findByText("Hello.");
    write("Sum this up");
    add(pick());
    await screen.findByText("Adding notes.txt");
    fireEvent.click(screen.getByRole("link", { name: "Price sheet" }));
    await waitFor(() => expect(screen.queryByText("Adding notes.txt")).toBeNull());
    fireEvent.click(screen.getByRole("link", { name: "Late orders" }));
    expect(await screen.findByText("Adding notes.txt")).toBeVisible();
    await screen.findByText("Hello.");
    expect(send()).toBeDisabled();
    await act(async () => up());
    expect(await screen.findByRole("button", { name: "Remove notes.txt" })).toBeVisible();
    fireEvent.click(send());
    await waitFor(() => expect(sent()).toEqual({ content: "Sum this up", fileIds: ["f1"] }));
  });

  it("say why one was not taken, and keep the others", async () => {
    let n = 0;
    server.on("POST /files", () => ((n += 1) === 1 ? refuse(413, "too_large", "That file is too large.") : reply(file("f2", "more.txt"), 201)));
    open();
    await screen.findByText("Hello.");
    add(pick("big.bin"), pick("more.txt"));
    expect(await screen.findByRole("alert")).toHaveTextContent("big.bin was not added. That file is too large.");
    expect(await screen.findByRole("button", { name: "Remove more.txt" })).toBeVisible();
  });

  it("are not sent at all when they are too large, and the others are", async () => {
    server.on("POST /files", () => reply(file("f2", "more.txt"), 201));
    open();
    await screen.findByText("Hello.");
    const big = pick("big.bin");
    Object.defineProperty(big, "size", { value: 25 * 1024 * 1024 + 1 });
    add(big, pick("more.txt"));
    expect(await screen.findByRole("alert")).toHaveTextContent("big.bin was not added. It is larger than 25 MB.");
    expect(await screen.findByRole("button", { name: "Remove more.txt" })).toBeVisible();
    expect(server.calls.filter((c) => c.method === "POST" && c.path === "/files")).toHaveLength(1);
  });

  it("can be dropped on the message box", async () => {
    open("?v=assistant");
    fireEvent.drop(screen.getByTestId("composer"), { dataTransfer: { files: [pick()], types: ["Files"] } });
    expect(await screen.findByRole("button", { name: "Remove notes.txt" })).toBeVisible();
  });

  it("stay with the words when a message could not be sent", async () => {
    server.on(`POST /chats/${A}/messages`, () => refuse(503, "unavailable", "Try again."));
    open();
    await screen.findByText("Hello.");
    add(pick());
    await screen.findByRole("button", { name: "Remove notes.txt" });
    write("Sum this up");
    fireEvent.click(send());
    await screen.findByRole("alert");
    expect(screen.getByRole("button", { name: "Remove notes.txt" })).toBeVisible();
  });

  it("are named under the message they went with", async () => {
    server.state.messages[A] = [said(1, "user", "Read it", { files: [{ id: "f1", name: "notes.txt" }] })];
    open();
    expect(await screen.findByText("notes.txt")).toBeVisible();
  });
});

describe("a file an answer made", () => {
  const openFile = async () => {
    server.state.messages[A] = [said(1, "user", "List them"), said(2, "assistant", "Here.", { items: [{ kind: "file", id: "f9", title: "Late.xlsx" }] })];
    open();
    fireEvent.click(await screen.findByRole("button", { name: /Late\.xlsx/ }));
    return within(await screen.findByRole("complementary", { name: "Late.xlsx" }));
  };

  it("opens as a table, with a way to keep it", async () => {
    server.on("GET /files/f9", () =>
      reply(file("f9", "Late.xlsx", { detail: "1 sheet", preview: { kind: "table", columns: ["Order", "Why"], rows: [["1042", "No label"]], more: true } })),
    );
    const sheet = await openFile();
    expect(await sheet.findByRole("columnheader", { name: "Why" })).toBeVisible();
    expect(sheet.getByRole("cell", { name: "No label" })).toBeVisible();
    expect(sheet.getByText("This is the start of the file. Download it to see the rest.")).toBeVisible();
    expect(sheet.getByRole("link", { name: "Download" })).toHaveAttribute("href", "/api/assistant/files/f9");
  });

  it("says so when it cannot be shown, and when it could not be read", async () => {
    server.on("GET /files/f9", () => reply(file("f9", "Late.xlsx")));
    const sheet = await openFile();
    expect(await sheet.findByText("This file cannot be shown here. Download it to open it.")).toBeVisible();
  });

  it("can be asked for again when it did not load", async () => {
    let down = true;
    server.on("GET /files/f9", () => (down ? reply({}, 500) : reply(file("f9", "Late.xlsx", { preview: { kind: "text", text: "Plain words", more: false } }))));
    const sheet = await openFile();
    expect(await sheet.findByText("This file could not be loaded.")).toBeVisible();
    down = false;
    fireEvent.click(sheet.getByRole("button", { name: "Try again" }));
    expect(await sheet.findByText("Plain words")).toBeVisible();
  });
});

describe("what a project always knows", () => {
  const section = async () => within(await screen.findByRole("region", { name: "It always knows" }));

  it("lists its files, and says why one cannot be read", async () => {
    kept = [file("f1", "Policy.pdf", { projectId: P }), file("f2", "Scan.pdf", { state: "failed", detail: "Password-protected" })];
    open(`?v=assistant&project=${P}`);
    const files = await section();
    expect(await files.findByText("Policy.pdf")).toBeVisible();
    expect(files.getByText("12 pages")).toBeVisible();
    expect(files.getByText("Password-protected")).toBeVisible();
    expect(server.calls.some((c) => c.path === `/files?projectId=${P}`)).toBe(true);
  });

  it("takes a file, and lets one go", async () => {
    server.on("POST /files", () => {
      kept = [file("f1", "notes.txt", { projectId: P })];
      return reply(kept[0], 201);
    });
    server.on("DELETE /files/f1", () => {
      kept = [];
      return new Response(null, { status: 204 });
    });
    open(`?v=assistant&project=${P}`);
    const files = await section();
    expect(await files.findByText("No files yet.")).toBeVisible();
    fireEvent.change(files.getByTestId("file-input"), { target: { files: [pick()] } });
    fireEvent.click(await files.findByRole("button", { name: "Remove notes.txt" }));
    expect(await files.findByText("No files yet.")).toBeVisible();
  });
});
