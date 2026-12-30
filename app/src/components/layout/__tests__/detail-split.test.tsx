import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import { DetailSplit } from "../places/detail-split";

describe("DetailSplit", () => {
  it("shows only the list until something is open", () => {
    render(<DetailSplit list={<p>List</p>} detail={null} label="Main" onClose={vi.fn()} />);
    expect(screen.getByText("List")).toBeVisible();
    expect(screen.queryByTestId("detail-panel")).toBeNull();
  });

  /**
   * The list keeps 560px beside a 390px panel, so the panel sits beside it
   * from 950px of ITS OWN width, whatever the window is. Narrower, it covers
   * the list, which stays laid out (its scroll survives) but out of reach.
   */
  it("measures its own width to choose between beside and over", () => {
    render(<DetailSplit list={<p>List</p>} detail={<p>Detail</p>} label="Main" onClose={vi.fn()} />);
    expect(screen.getByTestId("detail-split").className).toContain("@container/split");
    const panel = screen.getByRole("complementary", { name: "Main" });
    expect(panel.className).toContain("absolute");
    expect(panel.className).toContain("@min-[950px]/split:static");
    expect(panel.className).toContain("@min-[950px]/split:w-[390px]");
    const list = screen.getByText("List").parentElement!;
    expect(list.className).toContain("invisible");
    expect(list.className).toContain("@min-[950px]/split:visible");
  });

  it("goes back from its button and from Escape", () => {
    const onClose = vi.fn();
    render(<DetailSplit list={null} detail={<p>Detail</p>} label="Main" onClose={onClose} />);
    const back = screen.getByRole("button", { name: "Back" });
    expect(document.activeElement).toBe(back);
    fireEvent.click(back);
    fireEvent.keyDown(screen.getByTestId("detail-panel"), { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});
