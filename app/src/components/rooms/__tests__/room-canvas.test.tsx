/**
 * A view an agent draws in a workspace opens beside that conversation when
 * both fit, and over it when they do not. Nothing typed is lost either way.
 */
import { useContext } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ShowViewContext } from "@/components/canvas/show-view-context";
import { messageContext } from "@/lib/views/on-screen";
import { RoomCanvas } from "../room-canvas";

vi.mock("@/components/canvas/view-pane", () => ({
  ViewPane: ({ viewId, onClose, closeButton }: { viewId: string; onClose: () => void; closeButton: boolean }) => (
    <div data-testid="view-pane">
      {viewId}
      {closeButton && <button onClick={onClose}>Close view</button>}
    </div>
  ),
}));

let width: number;
beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => width);
});
afterEach(() => vi.restoreAllMocks());

function Conversation() {
  const show = useContext(ShowViewContext);
  return (
    <>
      <input aria-label="Message" />
      <button onClick={() => show?.({ viewId: "v1", rev: 1, title: "Open tasks" })}>Show</button>
    </>
  );
}

async function open(at: number, alone = false) {
  width = at;
  render(
    <RoomCanvas alone={alone}>
      <Conversation />
    </RoomCanvas>,
  );
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "half a thought" } });
  fireEvent.click(screen.getByText("Show"));
  expect(await screen.findByTestId("view-pane")).toHaveTextContent("v1");
  return screen.getByRole("region", { name: "Open tasks" });
}
const conversation = () => screen.getByLabelText("Message").closest("[inert]");

describe("a view drawn in a workspace", () => {
  it("opens beside the conversation while the view keeps 560px", async () => {
    expect(await open(1000)).toHaveAttribute("data-covers", "false");
    expect(conversation()).toBeNull();
    fireEvent.click(screen.getByText("Close view"));
    expect(screen.queryByTestId("view-pane")).toBeNull();
    expect(messageContext("r1")).toBeUndefined();
    expect(screen.getByLabelText("Message")).toHaveValue("half a thought");
  });

  it.each([[999, false], [1600, true]])("covers it at %ipx (whole width needed: %s), with a way back", async (at, alone) => {
    expect(await open(at, alone)).toHaveAttribute("data-covers", "true");
    expect(conversation()).not.toBeNull();
    const back = screen.getByRole("button", { name: "Back to the conversation" });
    expect(back).toHaveFocus();
    fireEvent.click(back);
    expect(screen.queryByTestId("view-pane")).toBeNull();
    // What they write next may be about it, until another view is up.
    expect(messageContext("r1")?.viewId).toBe("v1");
    fireEvent.click(screen.getByText("Show"));
    expect(messageContext("r1")).toBeUndefined();
    fireEvent.click(screen.getByRole("button", { name: "Back to the conversation" }));
    expect(conversation()).toBeNull();
    expect(screen.getByLabelText("Message")).toHaveValue("half a thought");
  });
});
