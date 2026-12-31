/**
 * The detail sits beside the list only while the list keeps 560px; otherwise
 * it covers the list, which stays mounted so Back finds it as it was.
 */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DETAIL_WIDTH, LIST_MIN_WIDTH, WorkSplit } from "@/components/work/work-split";

let width: number;
let resize: () => void;

beforeEach(() => {
  resize = () => {};
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(cb: () => void) {
        resize = cb;
      }
      observe() {}
      disconnect() {}
    },
  );
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(() => ({ width }) as DOMRect);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function Harness({ full = false }: { full?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <WorkSplit
      label="Task"
      backLabel="Back to tasks"
      full={full}
      onClose={() => setOpen(false)}
      detail={open ? <p>The detail</p> : null}
    >
      <input aria-label="Search" />
      <button onClick={() => setOpen(true)}>First row</button>
    </WorkSplit>
  );
}

const list = () => screen.getByTestId("work-list");

describe("WorkSplit", () => {
  it("puts the detail beside a list that keeps 560px", () => {
    width = LIST_MIN_WIDTH + DETAIL_WIDTH;
    render(<Harness />);
    fireEvent.click(screen.getByText("First row"));
    expect(screen.getByTestId("work-detail")).toHaveAttribute("data-covers", "false");
    expect(list()).not.toHaveAttribute("inert");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByTestId("work-detail")).toBeNull();
  });

  it("covers a narrower list, and Back returns to it as it was", () => {
    width = LIST_MIN_WIDTH + DETAIL_WIDTH - 1;
    render(<Harness />);
    const search = screen.getByLabelText("Search");
    fireEvent.change(search, { target: { value: "lease" } });
    screen.getByText("First row").focus();
    fireEvent.click(screen.getByText("First row"));

    expect(screen.getByTestId("work-detail")).toHaveAttribute("data-covers", "true");
    expect(list()).toHaveAttribute("inert");
    const back = screen.getByRole("button", { name: "Back to tasks" });
    expect(back).toHaveFocus();
    fireEvent.click(back);

    expect(list()).not.toHaveAttribute("inert");
    expect(screen.getByLabelText("Search")).toBe(search);
    expect(search).toHaveValue("lease");
    expect(screen.getByText("First row")).toHaveFocus();
  });

  it("draws no focus ring on a page that opens with the detail, and moves focus once the person acts", () => {
    width = 500;
    vi.stubGlobal("navigator", { userActivation: { hasBeenActive: false } });
    const { unmount } = render(
      <WorkSplit full label="Workspace" backLabel="Back" onClose={() => {}} detail={<p>Open</p>}>
        <p>List</p>
      </WorkSplit>,
    );
    expect(document.body).toHaveFocus();
    unmount();
    vi.stubGlobal("navigator", { userActivation: { hasBeenActive: true } });
    render(<Harness />);
    fireEvent.click(screen.getByText("First row"));
    expect(screen.getByRole("button", { name: "Back to tasks" })).toHaveFocus();
  });

  it("follows its own width, not the window's", () => {
    width = 1200;
    render(<Harness />);
    fireEvent.click(screen.getByText("First row"));
    expect(screen.getByTestId("work-detail")).toHaveAttribute("data-covers", "false");
    width = 700;
    act(() => resize());
    expect(screen.getByTestId("work-detail")).toHaveAttribute("data-covers", "true");
    // Hidden with its place: no width is not a narrow width.
    width = 0;
    act(() => resize());
    width = 1200;
    act(() => resize());
    expect(screen.getByTestId("work-detail")).toHaveAttribute("data-covers", "false");
  });

  it("always covers when the detail is a whole screen", () => {
    width = 2000;
    render(<Harness full />);
    fireEvent.click(screen.getByText("First row"));
    expect(screen.getByTestId("work-detail")).toHaveAttribute("data-covers", "true");
  });
});
