/** The bridge lets some roles write nothing, so the Assistant is not theirs, however they came to it. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

import { AssistantPlace } from "../assistant-place";
import { A, chat, fakeServer } from "./server";

const session = vi.hoisted(() => ({ role: undefined as string | undefined, status: "authenticated" }));
vi.mock("next-auth/react", () => ({
  useSession: () => ({ data: session.status === "loading" ? undefined : { role: session.role, user: { name: "Alice Example" } }, status: session.status }),
}));

let server: ReturnType<typeof fakeServer>;
const LINE = "The Assistant is not available for your role.";
const open = (address: string) => {
  window.history.replaceState(null, "", address);
  return render(<AssistantPlace visible />);
};
beforeEach(() => {
  session.status = "authenticated";
  server = fakeServer();
  server.state.chats = [chat(A, "Late orders")];
  vi.stubGlobal("fetch", server.fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

it.each(["viewer", "auditor"].flatMap((role) => ["/?v=assistant", `/?v=assistant&chat=${A}`, "/account/connections"].map((at) => [role, at])))(
  "tells a %s at %s so in a line, and asks for nothing",
  (role, address) => {
    session.role = role;
    open(address);
    expect(screen.getByText(LINE)).toBeVisible();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
    expect(server.calls).toEqual([]);
  },
);

it("waits to know the role, and opens for everybody else", async () => {
  session.status = "loading";
  const view = open("/?v=assistant");
  expect(screen.queryByText(LINE)).toBeNull();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(server.calls).toEqual([]);
  session.status = "authenticated";
  session.role = "member";
  view.rerender(<AssistantPlace visible />);
  expect(await screen.findByRole("textbox", { name: "Message" })).toBeVisible();
});
