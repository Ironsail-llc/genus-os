import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { focusManager } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { AssistantPlace } from "../assistant-place";
import { BROKEN, DOWN, MODEL_WAITING, NOT_ANSWERING, NOT_FAILED, NOT_FINISHED, ROLE_REFUSAL } from "./real-answers";
import { A, B, NEW, chat, fakeServer, refuse, reply, said } from "./server";

vi.mock("@/hooks/use-throttle", () => ({ useThrottle: <T,>(value: T) => value }));
vi.mock("next-auth/react", () => ({
  useSession: () => ({ data: { user: { name: "Alice Example" } }, status: "authenticated" }),
}));

let server: ReturnType<typeof fakeServer>;
const open = (search = "?v=assistant") => {
  window.history.replaceState(null, "", `/${search}`);
  return render(<AssistantPlace visible />);
};
const main = () => screen.getByRole("region", { name: "Conversation" });
const box = () => within(main()).getByRole("textbox", { name: "Message" });
const sendButton = () => within(main()).getByRole("button", { name: "Send" });
const write = (text: string) => fireEvent.change(box(), { target: { value: text } });
const goTo = async (name: string) =>
  fireEvent.click(await within(screen.getByRole("navigation", { name: "Your chats" })).findByRole("link", { name }));
const stream = async (id: string, n = 1) => {
  await waitFor(() => expect(server.answers(id)).toHaveLength(n));
  return server.answers(id)[n - 1];
};
/** Somebody comes back to this tab, and what it shows is read again. */
const comeBack = () =>
  act(async () => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
const posts = () => server.calls.filter((c) => c.method === "POST").map((c) => c.path);

beforeEach(() => {
  server = fakeServer();
  server.state.chats = [chat(A, "Late orders"), chat(B, "Price sheet")];
  server.state.messages = {
    [A]: [said(1, "user", "Which orders are late?"), said(2, "assistant", "**Three** are late.")],
    [B]: [said(3, "user", "What does ink cost?"), said(4, "assistant", "Twelve.")],
  };
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  focusManager.setFocused(undefined);
  window.history.replaceState(null, "", "/");
});

describe("the opening screen", () => {
  it("greets the person, says whose name it works under and who can read it", async () => {
    open();
    expect(screen.getByRole("heading", { level: 1, name: "What do you need done, Alice?" })).toBeVisible();
    expect(within(main()).getByText("Working as Alice Example")).toBeVisible();
    expect(within(main()).getByText("Only you can open your chats.")).toBeVisible();
    expect(sendButton()).toBeDisabled();
  });

  it("puts a suggestion in the message box and sends nothing", async () => {
    server.state.prompts = [{ id: "p", title: "Sum up my notes", body: "Sum up these notes" }];
    open();
    fireEvent.click(await within(main()).findByRole("button", { name: /Sum up my notes/ }));
    expect(box()).toHaveValue("Sum up these notes");
    expect(box()).toHaveFocus();
    expect(posts()).toEqual([]);
  });

  it("starts a chat, opens it and writes the answer as it comes", async () => {
    open();
    write("Which orders are late?");
    fireEvent.keyDown(box(), { key: "Enter" });
    await waitFor(() => expect(window.location.search).toBe(`?v=assistant&chat=${NEW}`));
    expect(posts()).toEqual(["/chats", `/chats/${NEW}/messages`]);
    const answer = await stream(NEW);
    expect(within(main()).getByText("Which orders are late?")).toBeVisible();
    act(() => answer.say("step", { id: "s1", label: "Looked at 214 orders", state: "done" }));
    act(() => answer.say("delta", { text: "Three are " }));
    expect(await within(main()).findByText("Three are")).toBeVisible();
    expect(within(main()).getByText("Looked at 214 orders")).toBeVisible();
    act(() => server.finish(NEW, said(9, "assistant", "Three are late.")));
    expect(await within(main()).findByText("Three are late.")).toBeVisible();
    expect(within(main()).queryByText("Three are")).toBeNull();
    expect(box()).toHaveFocus();
  });

  it("starts one chat for two quick presses", async () => {
    open();
    write("Hello");
    fireEvent.click(sendButton());
    fireEvent.click(sendButton());
    await stream(NEW);
    expect(posts()).toEqual(["/chats", `/chats/${NEW}/messages`]);
  });

  it("keeps the words when a chat could not be started", async () => {
    server.on("POST /chats", () => reply({}, 500));
    open();
    write("Hello");
    fireEvent.click(sendButton());
    expect(await within(main()).findByRole("alert")).toHaveTextContent("was not sent");
    expect(box()).toHaveValue("Hello");
  });

  it("says why to somebody whose role only reads", async () => {
    server.on("POST /chats", () => reply(ROLE_REFUSAL, 403));
    open();
    write("Hello");
    fireEvent.click(sendButton());
    expect(await within(main()).findByRole("alert")).toHaveTextContent(
      "Your message was not sent. Your role does not allow this. An administrator can change that.",
    );
    expect(box()).toHaveValue("Hello");
  });

  it("does not pull back somebody who has moved on while it started", async () => {
    let start!: () => void;
    server.on("POST /chats", () => {
      const wait = new Promise<void>((done) => (start = done));
      return wait.then(() => reply(chat(NEW, ""), 201));
    });
    open();
    write("Hello");
    fireEvent.click(sendButton());
    await goTo("Price sheet");
    await act(async () => start());
    await waitFor(() => expect(posts()).toContain(`/chats/${NEW}/messages`));
    expect(window.location.search).toBe(`?v=assistant&chat=${B}`);
    expect(await within(main()).findByText("What does ink cost?")).toBeVisible();
  });
});

describe("a conversation", () => {
  it("shows the chat and its answers as formatted text", async () => {
    open(`?v=assistant&chat=${A}`);
    expect(screen.getByRole("status", { name: "Loading this chat" })).toBeInTheDocument();
    expect(await within(main()).findByText("Three")).toContainHTML("<strong>Three</strong>");
    expect(screen.getByRole("heading", { level: 1, name: "Late orders" })).toBeVisible();
  });

  it("says a chat is not there, whoever it belongs to, and offers a new one", async () => {
    open(`?v=assistant&chat=${NEW}`);
    expect(await within(main()).findByRole("heading", { name: "This chat is not here" })).toBeVisible();
    expect(within(main()).queryByRole("textbox")).toBeNull();
    fireEvent.click(within(main()).getByRole("button", { name: "New chat" }));
    expect(window.location.search).toBe("?v=assistant");
  });

  it("says when a chat could not be read, and reads it again", async () => {
    let down = true;
    server.on(`GET /chats/${A}`, () => (down ? reply({}, 503) : undefined));
    open(`?v=assistant&chat=${A}`);
    expect(await within(main()).findByText("This chat could not be loaded.")).toBeVisible();
    down = false;
    fireEvent.click(within(main()).getByRole("button", { name: "Try again" }));
    expect(await within(main()).findByText("Which orders are late?")).toBeVisible();
  });

  it("waits for the answer before taking the next message, and keeps what is typed", async () => {
    server.state.running[A] = true;
    open(`?v=assistant&chat=${A}`);
    await stream(A);
    write("And the rest?");
    await within(main()).findByRole("button", { name: "Stop" });
    fireEvent.keyDown(box(), { key: "Enter" });
    expect(posts()).toEqual([]);
    expect(box()).toHaveValue("And the rest?");
    act(() => server.finish(A, said(5, "assistant", "Done.")));
    await waitFor(() => expect(sendButton()).toBeEnabled());
  });

  it("gives the words back when a message was refused, and sends the same one again", async () => {
    let down = true;
    server.on(`POST /chats/${A}/messages`, () => (down ? refuse(503, "unavailable", "The assistant is not ready yet. Try again.") : undefined));
    open(`?v=assistant&chat=${A}`);
    await within(main()).findByText("Which orders are late?");
    write("And the rest?");
    fireEvent.click(sendButton());
    expect(await within(main()).findByRole("alert")).toHaveTextContent("The assistant is not ready yet.");
    expect(box()).toHaveValue("And the rest?");
    down = false;
    fireEvent.click(sendButton());
    await stream(A);
    const sent = server.calls.filter((c) => c.method === "POST" && c.path.endsWith("/messages"));
    expect(sent.map((c) => c.body)).toEqual([{ content: "And the rest?" }, { content: "And the rest?" }]);
  });

  it("ticks a step once it has worked, and only then", async () => {
    server.state.running[A] = true;
    open(`?v=assistant&chat=${A}`);
    const live = await stream(A);
    const step = (label: string) => within(main()).findByText(label).then((words) => words.closest("li")!);
    act(() => live.say("step", { id: "s1", label: "Looking at tasks", state: "running" }));
    expect((await step("Looking at tasks")).dataset.state).toBe("running");
    act(() => live.say("step", { id: "s1", label: "Looked at tasks", state: "done" }));
    expect((await step("Looked at tasks")).dataset.state).toBe("done");
    expect(within(main()).queryByText("Looking at tasks")).toBeNull();
    act(() => live.say("step", { id: "s2", label: "Using Tracker", state: "running" }));
    act(() => live.say("step", { id: "s2", label: "Tracker was busy", state: "failed" }));
    expect((await step("Tracker was busy")).dataset.state).toBe("failed");
  });
});

describe("a model that is busy", () => {
  const BUSY = "The AI model is busy. Still trying.";
  const seen = () => within(main()).queryAllByText(BUSY).filter((e) => !e.closest("[role=status]"));
  const heard = () => within(main()).queryAllByText(BUSY).filter((e) => e.closest("[role=status]"));
  const wait = async () => {
    server.state.running[A] = true;
    open(`?v=assistant&chat=${A}`);
    const live = await stream(A);
    expect(seen()).toHaveLength(0);
    act(() => live.say("model_waiting", MODEL_WAITING));
    await waitFor(() => expect(seen()).toHaveLength(1));
    return live;
  };

  it("is said in one quiet line, without a count", async () => {
    await wait();
    expect(seen()[0]).toBeVisible();
    expect(main()).not.toHaveTextContent(/second/);
    expect(within(main()).queryByRole("alert")).toBeNull();
  });

  it("is heard once, however many pauses there are", async () => {
    const live = await wait();
    expect(seen()[0].closest("[aria-hidden=true]")).not.toBeNull();
    const [region] = heard();
    const changed = vi.fn();
    const watch = new MutationObserver(changed);
    watch.observe(region, { childList: true, characterData: true, subtree: true });
    act(() => live.say("model_waiting", { ...MODEL_WAITING, seconds: 8 }));
    act(() => live.say("progress", { event: "progress" }));
    act(() => live.say("model_waiting", MODEL_WAITING));
    await act(() => new Promise((done) => setTimeout(done, 50)));
    watch.disconnect();
    expect(seen()).toHaveLength(1);
    expect(heard()).toEqual([region]);
    expect(changed).not.toHaveBeenCalled();
  });

  it.each([
    ["words", "delta", { text: "Three are" }],
    ["a step", "step", { id: "s1", label: "Looking at tasks", state: "running" }],
  ])("is over when %s come", async (_, event, data) => {
    const live = await wait();
    act(() => live.say(event, data));
    await waitFor(() => expect(seen()).toHaveLength(0));
    expect(heard()).toHaveLength(0);
    expect(screen.getByTestId("live-answer")).toBeVisible();
  });

  it("can still be stopped", async () => {
    await wait();
    fireEvent.click(within(main()).getByRole("button", { name: /Stop/ }));
    await waitFor(() => expect(posts()).toContain(`/chats/${A}/stop`));
    act(() => server.finish(A, said(5, "assistant", "Stopped."), "stopped"));
    expect(await within(main()).findByText("Stopped.")).toBeVisible();
    expect(seen()).toHaveLength(0);
  });
});

describe("an answer that failed", () => {
  const again = () => within(main()).getByRole("button", { name: "Ask again" });
  const noAgain = () => expect(within(main()).queryByRole("button", { name: "Ask again" })).toBeNull();
  const RETRY = `/chats/${A}/messages/5/retry`;
  const question = () => within(main()).getAllByText("Which orders are late?");
  /** A question whose answer failed, as the chat is found later. */
  const openFailed = async (why: typeof DOWN | typeof BROKEN = DOWN) => {
    server.state.messages[A] = [said(1, "user", "Which orders are late?"), said(5, "assistant", "", why)];
    open(`?v=assistant&chat=${A}`);
    await within(main()).findByText(why.content);
  };

  it.each([DOWN, BROKEN])("says the server's sentence and offers it again, now and after reopening ($failed)", async (why) => {
    server.state.messages[A] = [said(1, "user", "Which orders are late?")];
    server.state.running[A] = true;
    const view = open(`?v=assistant&chat=${A}`);
    const live = await stream(A);
    act(() => {
      live.say("delta", { text: "Three are late, and " });
      server.finish(A, said(5, "assistant", "", why));
    });
    const same = async () => {
      const alert = await within(main()).findByRole("alert");
      expect(alert).toHaveTextContent(new RegExp(`^${why.content}\\s*Ask again$`));
      expect(within(main()).getAllByText(why.content)).toHaveLength(1);
      expect(within(main()).queryByText(/Three are late, and|No answer came back|stopped before/)).toBeNull();
    };
    await waitFor(() => expect(screen.queryByTestId("live-answer")).toBeNull());
    await same();
    await comeBack();
    await same();
    view.unmount();
    open(`?v=assistant&chat=${A}`);
    await same();
  });

  it("is asked for again in its place, without the question twice", async () => {
    await openFailed();
    write("Next question");
    fireEvent.click(again());
    const live = await stream(A);
    expect(posts()).toEqual([RETRY]);
    await waitFor(() => expect(within(main()).queryByText(NOT_ANSWERING)).toBeNull());
    noAgain();
    act(() => live.say("delta", { text: "Three are" }));
    expect(await within(main()).findByText("Three are")).toBeVisible();
    // The failed one is stored until the new one is: reading the chat now does not bring it back.
    await comeBack();
    expect(within(main()).queryByText(NOT_ANSWERING)).toBeNull();
    expect(within(main()).getByText("Three are")).toBeVisible();
    act(() => server.finish(A, said(5, "assistant", "Three are late.")));
    expect(await within(main()).findByText("Three are late.")).toBeVisible();
    expect(screen.queryByTestId("live-answer")).toBeNull();
    expect(question()).toHaveLength(1);
    expect(within(main()).queryByRole("alert")).toBeNull();
    expect(box()).toHaveValue("Next question");
    await comeBack();
    expect(within(main()).getByText("Three are late.")).toBeVisible();
    noAgain();
  });

  it("can fail again, and be asked for again", async () => {
    await openFailed(BROKEN);
    fireEvent.click(again());
    await stream(A);
    act(() => server.finish(A, said(5, "assistant", "", DOWN)));
    expect(await within(main()).findByText(NOT_ANSWERING)).toBeVisible();
    expect(within(main()).queryByText(NOT_FINISHED)).toBeNull();
    fireEvent.click(again());
    await stream(A, 2);
    expect(posts()).toEqual([RETRY, RETRY]);
    expect(question()).toHaveLength(1);
  });

  it("keeps its place when something else has come after it", async () => {
    server.state.messages[A] = [
      said(1, "user", "Which orders are late?"), said(5, "assistant", "", DOWN),
      said(6, "assistant", "Shipping agent has finished.", { kind: "handoff_answer" }),
    ];
    open(`?v=assistant&chat=${A}`);
    await within(main()).findByText(NOT_ANSWERING);
    fireEvent.click(again());
    await stream(A);
    act(() => server.finish(A, said(5, "assistant", "Three are late.")));
    const answer = await within(main()).findByText("Three are late.");
    const after = within(main()).getByText("Shipping agent has finished.");
    expect(answer.compareDocumentPosition(after) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(question()[0].compareDocumentPosition(answer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("is only offered for the last question", async () => {
    server.state.messages[A] = [
      said(1, "user", "Which orders are late?"), said(5, "assistant", "", DOWN),
      said(6, "user", "Never mind"), said(7, "assistant", "All right."),
    ];
    open(`?v=assistant&chat=${A}`);
    expect(await within(main()).findByText(NOT_ANSWERING)).toBeVisible();
    noAgain();
    expect(within(main()).queryByRole("alert")).toBeNull();
  });

  it("shows the new answer when it came before anybody looked", async () => {
    await openFailed();
    server.on(`POST ${RETRY}`, () => {
      server.state.messages[A][1] = said(5, "assistant", "Three are late.");
      return new Response(`event: turn\ndata: ${JSON.stringify({ chatId: A, message: server.state.messages[A][0], replaces: 5 })}\n\n`);
    });
    fireEvent.click(again());
    expect(await within(main()).findByText("Three are late.")).toBeVisible();
    await waitFor(() => expect(screen.queryByTestId("live-answer")).toBeNull());
    expect(within(main()).queryByText(NOT_ANSWERING)).toBeNull();
  });

  it.each([
    ["another tab had asked", () => refuse(409, "busy", "The assistant is still answering in this chat.")],
    ["the reply was lost", () => Promise.reject(new TypeError("offline"))],
  ])("shows the answer being written when %s", async (_, answer) => {
    await openFailed();
    server.on(`POST ${RETRY}`, () => {
      server.state.running[A] = true;
      server.state.replaces[A] = 5;
      return answer();
    });
    fireEvent.click(again());
    const live = await stream(A);
    act(() => live.say("delta", { text: "Three are" }));
    expect(await within(main()).findByText("Three are")).toBeVisible();
    expect(within(main()).queryByRole("alert")).toBeNull();
    expect(within(main()).queryByText(NOT_ANSWERING)).toBeNull();
  });

  it("is not shown to somebody who comes back while the new one is written", async () => {
    await openFailed();
    fireEvent.click(again());
    await stream(A);
    await goTo("Price sheet");
    await within(main()).findByText("What does ink cost?");
    await goTo("Late orders");
    const live = await stream(A, 2);
    act(() => live.say("model_waiting", MODEL_WAITING));
    await waitFor(() => expect(screen.getByTestId("live-answer")).toHaveTextContent("The AI model is busy. Still trying."));
    expect(within(main()).queryByText(NOT_ANSWERING)).toBeNull();
    expect(question()).toHaveLength(1);
    noAgain();
    act(() => server.finish(A, said(5, "assistant", "", DOWN)));
    expect(await within(main()).findByText(NOT_ANSWERING)).toBeVisible();
    expect(again()).toBeEnabled();
  });

  it("is offered again when the request never arrived", async () => {
    await openFailed();
    server.on(`POST ${RETRY}`, () => Promise.reject(new TypeError("offline")));
    fireEvent.click(again());
    await waitFor(() => expect(posts()).toEqual([RETRY]));
    expect(await within(main()).findByText(NOT_ANSWERING)).toBeVisible();
    expect(again()).toBeEnabled();
  });

  it("says why it was refused, and offers it still", async () => {
    await openFailed();
    server.on(`POST ${RETRY}`, () => refuse(503, "unavailable", "The assistant is not ready yet. Try again."));
    fireEvent.click(again());
    expect(await within(main()).findByText("It was not asked again. The assistant is not ready yet. Try again.")).toBeVisible();
    expect(within(main()).getByText(NOT_ANSWERING)).toBeVisible();
    expect(again()).toBeEnabled();
  });

  it("reads the chat again when it is not a failed answer any more", async () => {
    await openFailed();
    server.on(`POST ${RETRY}`, () => {
      server.state.messages[A][1] = said(5, "assistant", "Three are late.");
      return reply(NOT_FAILED, 422);
    });
    fireEvent.click(again());
    expect(await within(main()).findByText("Three are late.")).toBeVisible();
    expect(within(main()).queryByRole("alert")).toBeNull();
    noAgain();
  });
});

describe("an answer nobody is writing any more", () => {
  it("is said to be missing, and can be asked for again", async () => {
    server.state.messages[A] = [said(1, "user", "Which orders are late?")];
    open(`?v=assistant&chat=${A}`);
    expect(await within(main()).findByRole("alert")).toHaveTextContent("No answer came back.");
    fireEvent.click(within(main()).getByRole("button", { name: "Ask again" }));
    const again = await stream(A);
    await waitFor(() => expect(within(main()).queryByRole("alert")).toBeNull());
    act(() => again.say("delta", { text: "Three are" }));
    expect(await within(main()).findByText("Three are")).toBeVisible();
  });

  it("keeps the words that had come", async () => {
    server.state.messages[A] = [said(1, "user", "Which orders are late?")];
    server.state.running[A] = true;
    open(`?v=assistant&chat=${A}`);
    const first = await stream(A);
    act(() => first.say("delta", { text: "Three are late, and" }));
    await within(main()).findByText("Three are late, and");
    server.state.running[A] = false;
    act(() => first.close());
    expect(await within(main()).findByRole("alert")).toHaveTextContent("The answer stopped before it was finished.");
    expect(within(main()).getByText("Three are late, and")).toBeVisible();
    // Reading the chat again changes nothing.
    await comeBack();
    expect(within(main()).getByText("Three are late, and")).toBeVisible();
  });

  it("is not missing when it could not be looked for", async () => {
    server.state.messages[A] = [said(1, "user", "Which orders are late?")];
    let reads = 0;
    server.on(`GET /chats/${A}/messages`, () => ((reads += 1) > 1 ? reply({}, 503) : undefined));
    open(`?v=assistant&chat=${A}`);
    await waitFor(() => expect(reads).toBe(2));
    await act(async () => {});
    expect(within(main()).queryByText("No answer came back.")).toBeNull();
  });
});

describe("an answer with other things going on", () => {
  it("goes on showing when a job's answer lands in the chat", async () => {
    server.state.messages[A] = [said(1, "user", "Which orders are late?")];
    server.state.running[A] = true;
    open(`?v=assistant&chat=${A}`);
    const live = await stream(A);
    act(() => live.say("delta", { text: "Three are" }));
    await within(main()).findByText("Three are");
    server.state.messages[A].push(said(2, "assistant", "Shipping agent has finished.", { kind: "handoff_answer" }));
    await comeBack();
    expect(await within(main()).findByText("Shipping agent has finished.")).toBeVisible();
    expect(within(main()).getByText("Three are")).toBeVisible();
  });

  it("shows in a second tab, which sees the question first", async () => {
    open(`?v=assistant&chat=${A}`);
    await within(main()).findByText("Which orders are late?");
    server.state.messages[A].push(said(5, "user", "And the rest?"));
    server.state.running[A] = true;
    await comeBack();
    expect(await within(main()).findByText("And the rest?")).toBeVisible();
    const live = await stream(A);
    act(() => live.say("delta", { text: "The rest are fine" }));
    expect(await within(main()).findByText("The rest are fine")).toBeVisible();
  });

  it("tells somebody who cannot see it that it has finished", async () => {
    server.state.running[A] = true;
    open(`?v=assistant&chat=${A}`);
    await stream(A);
    expect(within(main()).queryByText("Answer finished")).toBeNull();
    act(() => server.finish(A, said(5, "assistant", "Done.")));
    expect((await within(main()).findByText("Answer finished")).closest("[role=status]")).toBeInTheDocument();
  });

  it("leaves what waits in the box alone when it is asked for again", async () => {
    server.on("POST /files", () => reply({ id: "f1", name: "notes.txt", type: "text/plain", size: 5, state: "ready", detail: "", projectId: null, preview: null }, 201));
    server.state.messages[A] = [said(1, "user", "Which orders are late?")];
    open(`?v=assistant&chat=${A}`);
    await within(main()).findByRole("alert");
    write("Next question");
    fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["words"], "notes.txt")] } });
    await within(main()).findByRole("button", { name: "Remove notes.txt" });
    fireEvent.click(within(main()).getByRole("button", { name: "Ask again" }));
    await stream(A);
    expect(server.calls.find((c) => c.method === "POST" && c.path.endsWith("/messages"))?.body).toEqual({ content: "Which orders are late?" });
    expect(within(main()).getByRole("button", { name: "Remove notes.txt" })).toBeVisible();
    expect(box()).toHaveValue("Next question");
  });
});

describe("what is typed while a message is on its way", () => {
  const FILE = { id: "f1", name: "notes.txt", type: "text/plain", size: 5, state: "ready", detail: "", projectId: null, preview: null };
  /** Holds the reply to a route until the test gives it. */
  const held = (route: string) => {
    let give: ((answer: Response) => void) | undefined;
    server.on(route, () => new Promise<Response>((done) => (give = done)));
    return async (answer: Response) => {
      await waitFor(() => expect(give).toBeDefined());
      await act(async () => give!(answer));
    };
  };

  it("is kept after the words that were refused, with their file", async () => {
    server.on("POST /files", () => reply(FILE, 201));
    const answer = held(`POST /chats/${A}/messages`);
    open(`?v=assistant&chat=${A}`);
    await within(main()).findByText("Which orders are late?");
    fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["words"], "notes.txt")] } });
    await within(main()).findByRole("button", { name: "Remove notes.txt" });
    write("Sum this up");
    fireEvent.click(sendButton());
    write("And be brief");
    await answer(refuse(503, "unavailable", "Try again."));
    expect(await within(main()).findByRole("alert")).toHaveTextContent("was not sent");
    expect(box()).toHaveValue("Sum this up\n\nAnd be brief");
    expect(within(main()).getByRole("button", { name: "Remove notes.txt" })).toBeVisible();
  });

  it("stays in the box when the message was taken", async () => {
    const answer = held(`POST /chats/${A}/messages`);
    open(`?v=assistant&chat=${A}`);
    await within(main()).findByText("Which orders are late?");
    write("And the rest?");
    fireEvent.click(sendButton());
    write("Next question");
    const message = said(5, "user", "And the rest?");
    server.state.messages[A].push(message);
    server.state.running[A] = true;
    await answer(new Response(`event: turn\ndata: ${JSON.stringify({ chatId: A, message })}\n\n`));
    expect(within(main()).getAllByText("And the rest?")).toHaveLength(1);
    expect(box()).toHaveValue("Next question");
  });

  it("goes along to a chat that is being started", async () => {
    const answer = held("POST /chats");
    open();
    write("Hello");
    fireEvent.click(sendButton());
    write("Hello and one more thing");
    server.state.chats.push(chat(NEW, ""));
    await answer(reply(chat(NEW, ""), 201));
    await waitFor(() => expect(window.location.search).toBe(`?v=assistant&chat=${NEW}`));
    await stream(NEW);
    expect(server.calls.find((c) => c.path === `/chats/${NEW}/messages`)?.body).toEqual({ content: "Hello" });
    expect(box()).toHaveValue("and one more thing");
  });
});

describe("a message whose reply was lost", () => {
  const lose = (kept: boolean) =>
    server.on(`POST /chats/${A}/messages`, (body) => {
      if (kept) {
        server.state.messages[A].push(said(5, "user", String(body.content)));
        server.state.running[A] = true;
      }
      return Promise.reject(new TypeError("offline"));
    });
  const sendIt = async () => {
    open(`?v=assistant&chat=${A}`);
    await within(main()).findByText("Which orders are late?");
    write("And the rest?");
    fireEvent.click(sendButton());
  };

  it("is found in the chat and not offered again", async () => {
    lose(true);
    await sendIt();
    await stream(A, 1 + server.answers(A).length);
    expect(within(main()).getAllByText("And the rest?")).toHaveLength(1);
    expect(box()).toHaveValue("");
    expect(within(main()).queryByRole("alert")).toBeNull();
  });

  // A proxy gives up on a server that went on and kept it.
  it.each([502, 504])("is found after a %i too", async (status) => {
    server.on(`POST /chats/${A}/messages`, (body) => {
      server.state.messages[A].push(said(5, "user", String(body.content)));
      server.state.running[A] = true;
      return reply({}, status);
    });
    await sendIt();
    await stream(A);
    expect(within(main()).getAllByText("And the rest?")).toHaveLength(1);
    expect(box()).toHaveValue("");
    expect(within(main()).queryByRole("alert")).toBeNull();
  });

  it("is given back when the chat does not have it", async () => {
    lose(false);
    await sendIt();
    expect(await within(main()).findByRole("alert")).toHaveTextContent("was not sent");
    expect(box()).toHaveValue("And the rest?");
  });

  describe("while the chat cannot be read either", () => {
    let down: boolean;
    beforeEach(async () => {
      down = false;
      server.on(`GET /chats/${A}/messages`, () => (down ? reply({}, 503) : undefined));
    });
    const sendLost = async (kept: boolean) => {
      server.on(`POST /chats/${A}/messages`, (body) => {
        down = true;
        if (kept) server.state.messages[A].push(said(5, "user", String(body.content)));
        return Promise.reject(new TypeError("offline"));
      });
      await sendIt();
      expect(await within(main()).findByRole("alert")).toHaveTextContent("There was no answer. Nobody knows yet whether your message arrived; looking again.");
    };
    const LOOKS = { timeout: 4_000 };
    const sends = () => posts().filter((p) => p.endsWith("/messages"));

    it("nobody says it was not sent, and it is not offered again", async () => {
      await sendLost(true);
      expect(within(main()).getByText("And the rest?")).toBeVisible();
      expect(box()).toHaveValue("");
      write("Next question");
      expect(sendButton()).toBeDisabled();
      // As it was left, for somebody who comes back to it.
      await goTo("Price sheet");
      await within(main()).findByText("What does ink cost?");
      await goTo("Late orders");
      expect(await within(main()).findByRole("alert")).toHaveTextContent("Nobody knows yet");
      expect(sendButton()).toBeDisabled();
      server.state.running[A] = true;
      down = false;
      await waitFor(() => expect(within(main()).queryByRole("alert")).toBeNull(), LOOKS);
      expect(within(main()).getAllByText("And the rest?")).toHaveLength(1);
      expect(box()).toHaveValue("Next question");
      expect(sends()).toHaveLength(1);
    });

    it("is seen in the stream of its answer", async () => {
      await sendLost(true);
      server.state.running[A] = true;
      await goTo("Price sheet");
      await within(main()).findByText("What does ink cost?");
      await goTo("Late orders");
      await stream(A);
      await waitFor(() => expect(within(main()).queryByRole("alert")).toBeNull(), LOOKS);
      expect(within(main()).getAllByText("And the rest?")).toHaveLength(1);
      expect(box()).toHaveValue("");
    });

    it("gives it back once the chat is seen not to have it", async () => {
      await sendLost(false);
      down = false;
      await waitFor(() => expect(within(main()).getByRole("alert")).toHaveTextContent("was not sent"), LOOKS);
      expect(box()).toHaveValue("And the rest?");
      expect(sendButton()).toBeEnabled();
      expect(sends()).toHaveLength(1);
    });

    it("leads to a chat that was just started", async () => {
      server.on(`GET /chats/${NEW}/messages`, () => reply({}, 503));
      server.on(`POST /chats/${NEW}/messages`, () => Promise.reject(new TypeError("offline")));
      open();
      write("Hello");
      fireEvent.click(sendButton());
      await waitFor(() => expect(window.location.search).toBe(`?v=assistant&chat=${NEW}`));
    });
  });
});

describe("more of a conversation", () => {
  it("stops an answer, and keeps what was said", async () => {
    server.state.running[A] = true;
    open(`?v=assistant&chat=${A}`);
    const answer = await stream(A);
    act(() => answer.say("delta", { text: "Once upon" }));
    fireEvent.click(await within(main()).findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(posts()).toEqual([`/chats/${A}/stop`]));
    act(() => server.finish(A, said(5, "assistant", "Once upon"), "stopped"));
    expect(await within(main()).findByRole("button", { name: "Send" })).toBeInTheDocument();
    expect(within(main()).getByText("Once upon")).toBeVisible();
    expect(within(main()).queryByRole("alert")).toBeNull();
  });

  it("brings in earlier messages above the ones on screen", async () => {
    server.state.earlier[A] = [said(0, "user", "The very first thing")];
    open(`?v=assistant&chat=${A}`);
    fireEvent.click(await within(main()).findByRole("button", { name: "Show earlier messages" }));
    const first = await within(main()).findByText("The very first thing");
    expect(first.compareDocumentPosition(within(main()).getByText("Which orders are late?"))).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(within(main()).queryByRole("button", { name: "Show earlier messages" })).toBeNull();
  });
});

describe("earlier messages", () => {
  it("stay when the chat was being read again meanwhile", async () => {
    server.state.earlier[A] = [said(0, "user", "The very first thing")];
    open(`?v=assistant&chat=${A}`);
    await within(main()).findByText("Which orders are late?");
    let arrive!: () => void;
    server.on(`GET /chats/${A}/messages`, (_, url) =>
      url.searchParams.has("before")
        ? undefined
        : new Promise<void>((done) => (arrive = done)).then(() => reply({ messages: server.state.messages[A], hasMore: true })),
    );
    await comeBack();
    await waitFor(() => expect(arrive).toBeDefined());
    fireEvent.click(within(main()).getByRole("button", { name: "Show earlier messages" }));
    await within(main()).findByText("The very first thing");
    await act(async () => arrive());
    expect(within(main()).getByText("The very first thing")).toBeVisible();
  });
});

describe("answers and chats never mix", () => {
  it("leaves one chat's answer out of the other, both ways", async () => {
    server.state.running = { [A]: true, [B]: true };
    open(`?v=assistant&chat=${A}`);
    const first = await stream(A);
    act(() => first.say("delta", { text: "Answer for A" }));
    expect(await within(main()).findByText("Answer for A")).toBeVisible();

    await goTo("Price sheet");
    const other = await stream(B);
    expect(first.left()).toBe(true);
    expect(screen.queryByText("Answer for A")).toBeNull();
    act(() => other.say("delta", { text: "Answer for B" }));
    expect(await within(main()).findByText("Answer for B")).toBeVisible();

    await goTo("Late orders");
    const again = await stream(A, 2);
    expect(screen.queryByText("Answer for B")).toBeNull();
    // The stream starts from the first word again, so nothing is doubled.
    act(() => again.say("delta", { text: "Answer for A, whole" }));
    expect(await within(main()).findByText("Answer for A, whole")).toBeVisible();
  });

  it("puts a late reply to a message in the chat it was sent in", async () => {
    let arrive!: () => void;
    server.on(`POST /chats/${A}/messages`, () =>
      new Promise<void>((done) => (arrive = done)).then(() => new Response(`event: turn\ndata: ${JSON.stringify({ chatId: A, message: said(5, "user", "Only for A") })}\n\n`)),
    );
    open(`?v=assistant&chat=${A}`);
    await within(main()).findByText("Which orders are late?");
    write("Only for A");
    fireEvent.click(sendButton());
    await goTo("Price sheet");
    await within(main()).findByText("What does ink cost?");
    await act(async () => arrive());
    expect(within(main()).queryByText("Only for A")).toBeNull();
  });

  it("keeps an unsent message with its own chat", async () => {
    open(`?v=assistant&chat=${A}`);
    await within(main()).findByText("Which orders are late?");
    write("Half a thought");
    await goTo("Price sheet");
    await within(main()).findByText("What does ink cost?");
    expect(box()).toHaveValue("");
    await goTo("Late orders");
    expect(box()).toHaveValue("Half a thought");
  });
});

describe("leaving and coming back", () => {
  it("lets go of the answer while another place has the screen, and picks it up again", async () => {
    server.state.running[A] = true;
    window.history.replaceState(null, "", `/?v=assistant&chat=${A}`);
    const view = render(<AssistantPlace visible />);
    const first = await stream(A);
    view.rerender(<AssistantPlace visible={false} />);
    await waitFor(() => expect(first.left()).toBe(true));
    view.rerender(<AssistantPlace visible />);
    const second = await stream(A, 2);
    act(() => second.say("delta", { text: "Still here" }));
    expect(await within(main()).findByText("Still here")).toBeVisible();
  });

  it("shows an answer that finished meanwhile", async () => {
    server.state.running[A] = true;
    window.history.replaceState(null, "", `/?v=assistant&chat=${A}`);
    const view = render(<AssistantPlace visible />);
    await stream(A);
    view.rerender(<AssistantPlace visible={false} />);
    server.state.messages[A].push(said(7, "assistant", "Finished while away."));
    server.state.running[A] = false;
    view.rerender(<AssistantPlace visible />);
    expect(await within(main()).findByText("Finished while away.")).toBeVisible();
  });

  it("connects again when the line drops, without doubling what was written", async () => {
    server.state.running[A] = true;
    open(`?v=assistant&chat=${A}`);
    const first = await stream(A);
    act(() => first.say("delta", { text: "Three are" }));
    await within(main()).findByText("Three are");
    act(() => first.close());
    const second = await stream(A, 2);
    act(() => second.say("delta", { text: "Three are late" }));
    expect(await within(main()).findByText("Three are late")).toBeVisible();
    expect(within(main()).queryByText("Three are")).toBeNull();
  });

  it.each([401, 403])("stops and asks for a sign-in when that has ended (%i), and goes on after it", async (status) => {
    server.state.running[A] = true;
    open(`?v=assistant&chat=${A}`);
    const first = await stream(A);
    act(() => first.say("delta", { text: "Three are" }));
    await within(main()).findByText("Three are");
    let out = true;
    let asked = 0;
    server.on(`GET /chats/${A}/stream`, () => {
      asked += 1;
      return out ? reply({}, status) : undefined;
    });
    act(() => first.close());
    expect(await within(main()).findByRole("alert")).toHaveTextContent("You are signed out. Sign in again to see the answer.");
    expect(screen.queryByTestId("live-answer")).toBeNull();
    // Nothing goes on asking, and the box is free.
    await act(() => new Promise((done) => setTimeout(done, 1_300)));
    expect(asked).toBe(1);
    write("Next question");
    expect(sendButton()).toBeEnabled();
    out = false;
    fireEvent.click(within(main()).getByRole("button", { name: "Try again" }));
    const second = await stream(A, 2);
    act(() => second.say("delta", { text: "Three are late" }));
    expect(await within(main()).findByText("Three are late")).toBeVisible();
    expect(within(main()).queryByRole("alert")).toBeNull();
  });

  it("shows the stored answer when the line dropped at its very end", async () => {
    server.state.running[A] = true;
    open(`?v=assistant&chat=${A}`);
    const first = await stream(A);
    server.state.messages[A].push(said(7, "assistant", "The whole answer."));
    server.state.running[A] = false;
    act(() => first.close());
    expect(await within(main()).findByText("The whole answer.")).toBeVisible();
    await waitFor(() => expect(sendButton()).toBeInTheDocument());
    expect(server.answers(A)).toHaveLength(1);
  });
});
