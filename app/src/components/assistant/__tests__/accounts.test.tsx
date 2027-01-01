/** Your accounts: the apps the Assistant may use as the person, and when it asks first. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const { leaveFor } = vi.hoisted(() => ({ leaveFor: vi.fn() }));
vi.mock("@/lib/assistant/leave", () => ({ leaveFor }));

import type { Connection } from "@/lib/assistant/connections";
import { AssistantPlace } from "../assistant-place";
import { CONNECTION, ROLE_REFUSAL } from "./real-answers";
import { A, chat, fakeServer, refuse, reply } from "./server";

const app = (connector: string, name: string, state: Connection["state"], accountLabel: string | null = null): Connection => ({
  ...CONNECTION, connector, name, state, accountLabel,
});
let server: ReturnType<typeof fakeServer>;
let apps: Connection[];
let preferences: { instructions: string; confirmChanges: boolean };
const PATH = "/api/bridge/api/connections";
const open = (address = "/account/connections") => {
  window.history.replaceState(null, "", address);
  return render(<AssistantPlace visible />);
};
const comeBack = (search: string) => open(`/connections/callback${search}`);
const page = () => screen.findByRole("region", { name: "Your accounts" });
const row = async (name: string) => within((await within(await page()).findByText(name)).closest("li")!);

beforeEach(() => {
  server = fakeServer();
  server.state.chats = [chat(A, "Late orders")];
  apps = [
    app("tracker", "Tracker", "connected", "alice@example.com"),
    app("office", "Office", "needs_sign_in", "alice@example.com"),
    app("talk", "Team talk", "not_connected"),
  ];
  preferences = { instructions: "", confirmChanges: true };
  server.on(`GET ${PATH}`, () => reply({ connections: apps }));
  server.on("GET /activity", () => reply({ activity: [] }));
  server.on("GET /preferences", () => reply(preferences));
  server.on("PATCH /preferences", (body) => reply(Object.assign(preferences, body)));
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  leaveFor.mockReset();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("your accounts", () => {
  it("says how each app stands, in words", async () => {
    open();
    expect((await row("Tracker")).getByText("Signed in as alice@example.com")).toBeVisible();
    expect((await row("Office")).getByText("Your sign-in has ended")).toBeVisible();
    expect((await row("Team talk")).getByText("Not connected")).toBeVisible();
    expect(screen.getByRole("link", { name: "Your accounts" })).toHaveAttribute("aria-current", "page");
  });

  it("goes to the app to sign in, once", async () => {
    server.on(`POST ${PATH}/talk/start`, () => reply({ authorizationUrl: "https://talk.example.com/allow", expiresAt: "" }));
    open();
    const button = (await row("Team talk")).getByRole("button", { name: "Connect Team talk" });
    fireEvent.click(button);
    fireEvent.click(button);
    await waitFor(() => expect(leaveFor).toHaveBeenCalledWith("https://talk.example.com/allow"));
    expect(server.calls.filter((c) => c.method === "POST")).toHaveLength(1);
  });

  it("says why signing in could not start", async () => {
    server.on(`POST ${PATH}/office/start`, () => refuse(503, "not_set_up", "Connecting apps is not set up here."));
    open();
    fireEvent.click((await row("Office")).getByRole("button", { name: "Sign in to Office again" }));
    expect(await within(await page()).findByRole("alert")).toHaveTextContent("Connecting apps is not set up here.");
    expect(leaveFor).not.toHaveBeenCalled();
  });

  it("disconnects, and says when the app did not confirm it", async () => {
    server.on(`DELETE ${PATH}/tracker`, () => {
      apps = [app("tracker", "Tracker", "not_connected")];
      return reply({ ok: true, revoked: false });
    });
    open();
    fireEvent.click((await row("Tracker")).getByRole("button", { name: "Disconnect Tracker" }));
    expect(await screen.findByText(/Disconnected here, but Tracker did not confirm/)).toBeVisible();
    expect((await row("Tracker")).getByText("Not connected")).toBeVisible();
  });

  it("lets somebody whose sign-in has ended disconnect as well as sign in again", async () => {
    server.on(`DELETE ${PATH}/office`, () => {
      apps = [app("office", "Office", "not_connected")];
      return reply({ ok: true, revoked: true });
    });
    open();
    expect((await row("Office")).getByRole("button", { name: "Sign in to Office again" })).toBeVisible();
    fireEvent.click((await row("Office")).getByRole("button", { name: "Disconnect Office" }));
    expect(await screen.findByText("Office is disconnected.")).toBeVisible();
  });

  it("does not say it is still connected when the reply was lost, and shows how it is", async () => {
    server.on(`DELETE ${PATH}/office`, () => Promise.reject(new TypeError("offline")));
    open();
    fireEvent.click((await row("Office")).getByRole("button", { name: "Disconnect Office" }));
    expect(await within(await page()).findByRole("alert")).toHaveTextContent(/^There was no answer, so this may have been done\./);
    await waitFor(() => expect(server.calls.filter((c) => c.method === "GET" && c.path === PATH)).toHaveLength(2));
  });

  it("says why to somebody whose role only reads", async () => {
    // What the bridge answers a viewer, before any route of its own.
    server.on(`POST ${PATH}/talk/start`, () => reply(ROLE_REFUSAL, 403));
    open();
    fireEvent.click((await row("Team talk")).getByRole("button", { name: "Connect Team talk" }));
    expect(await within(await page()).findByRole("alert")).toHaveTextContent("Your role does not allow this. An administrator can change that.");
  });

  it("says when there is nothing to connect, and when the apps could not be read", async () => {
    apps = [];
    const view = open();
    expect(await within(await page()).findByText(/No apps have been set up/)).toBeVisible();
    view.unmount();
    server.on(`GET ${PATH}`, () => reply({}, 500));
    open();
    expect(await within(await page()).findByText("Your apps could not be loaded.")).toBeVisible();
  });
});

describe("coming back from an app", () => {
  it("finishes the sign-in once, and takes its secrets out of the address first", async () => {
    let finish!: () => void;
    server.on(`GET ${PATH}/callback`, (_, url) => {
      expect(window.location.pathname + window.location.search).toBe("/account/connections");
      expect(Object.fromEntries(url.searchParams)).toEqual({ state: "s1", code: "c1" });
      return new Promise<void>((go) => (finish = go)).then(() => {
        apps = [app("talk", "Team talk", "connected", "alice")];
        return reply({ connection: apps[0] });
      });
    });
    const entries = window.history.length;
    comeBack("?state=s1&code=c1&extra=x");
    expect(window.history.length).toBe(entries);
    expect(await screen.findByText("Finishing the sign-in")).toBeVisible();
    await act(async () => finish());
    expect(await screen.findByText("Team talk is connected.")).toBeVisible();
    expect((await row("Team talk")).getByText("Signed in as alice")).toBeVisible();
    expect(server.calls.filter((c) => c.path.includes("/callback"))).toHaveLength(1);
  });

  it("says why it did not work", async () => {
    server.on(`GET ${PATH}/callback`, () => refuse(400, "sign_in_refused", "That sign-in has expired. Start again."));
    comeBack("?state=s1&error=access_denied");
    expect(await within(await page()).findByRole("alert")).toHaveTextContent("That sign-in has expired. Start again.");
  });

  it("shows what the server says about an app that is set up wrongly, as it is", async () => {
    server.on(`GET ${PATH}/callback`, () => refuse(503, "app_setup_problem", "Talk is not set up correctly. Ask your administrator."));
    comeBack("?state=s1&code=c1");
    const alert = await within(await page()).findByRole("alert");
    expect(alert).toHaveTextContent(/^Talk is not set up correctly\. Ask your administrator\.$/);
  });

  it("is an ordinary visit without anything to finish, and on any other page", async () => {
    const view = comeBack("");
    await page();
    expect(window.location.pathname).toBe("/account/connections");
    view.unmount();
    open("/account/connections?state=s1&code=c1");
    await row("Tracker");
    expect(server.calls.filter((c) => c.path.includes("/callback"))).toHaveLength(0);
  });
});

describe("when it asks first", () => {
  it("shows the choice and keeps a new one", async () => {
    open();
    expect(await screen.findByRole("radio", { name: "Show me first and wait for my OK" })).toBeChecked();
    fireEvent.click(screen.getByRole("radio", { name: "Do it and tell me after" }));
    await waitFor(() => expect(server.calls.find((c) => c.method === "PATCH")?.body).toEqual({ confirmChanges: false }));
    expect(screen.getByRole("radio", { name: "Do it and tell me after" })).toBeChecked();
  });

  it("goes back to what is stored when it was not kept", async () => {
    server.on("PATCH /preferences", () => reply({}, 500));
    open();
    await screen.findByRole("radio", { name: "Show me first and wait for my OK" });
    fireEvent.click(screen.getByRole("radio", { name: "Do it and tell me after" }));
    expect(await within(await page()).findByRole("alert")).toHaveTextContent("Your choice was not saved.");
    expect(screen.getByRole("radio", { name: "Show me first and wait for my OK" })).toBeChecked();
  });

  it("reads it again when the reply was lost: it may have been kept", async () => {
    server.on("PATCH /preferences", (body) => {
      Object.assign(preferences, body);
      return Promise.reject(new TypeError("offline"));
    });
    open();
    await screen.findByRole("radio", { name: "Show me first and wait for my OK" });
    fireEvent.click(screen.getByRole("radio", { name: "Do it and tell me after" }));
    expect(await within(await page()).findByRole("alert")).toHaveTextContent(/^There was no answer, so this may have been done\./);
    await waitFor(() => expect(screen.getByRole("radio", { name: "Do it and tell me after" })).toBeChecked());
  });
});

describe("how to work for the person", () => {
  const box = () => screen.findByRole("textbox", { name: "How to work for you" });

  it("is theirs to write, and says when it is kept", async () => {
    preferences.instructions = "Call me Al.";
    open();
    await waitFor(async () => expect(await box()).toHaveValue("Call me Al."));
    fireEvent.change(await box(), { target: { value: "Short answers. " } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved")).toBeVisible();
    expect(server.calls.find((c) => c.method === "PATCH")?.body).toEqual({ instructions: "Short answers." });
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });

  it("keeps the words when they were not saved", async () => {
    server.on("PATCH /preferences", () => reply({}, 500));
    open();
    await waitFor(async () => expect(await box()).toBeEnabled());
    fireEvent.change(await box(), { target: { value: "Short answers." } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await within(await page()).findByRole("alert")).toHaveTextContent("were not saved");
    expect(await box()).toHaveValue("Short answers.");
  });
});

describe("the way there and back", () => {
  it("is a row in the list, and a chat leads out again", async () => {
    window.history.replaceState(null, "", "/?v=assistant");
    render(<AssistantPlace visible />);
    fireEvent.click(await screen.findByRole("link", { name: "Your accounts" }));
    expect(window.location.pathname + window.location.search).toBe("/account/connections");
    await page();
    fireEvent.click(screen.getByRole("link", { name: "Late orders" }));
    expect(window.location.pathname + window.location.search).toBe(`/?v=assistant&chat=${A}`);
  });
});
