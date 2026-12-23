/** What a change of a long text looks like: the lines that change, and where they are. */
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { LineDiff } from "../kept-text";

const LINES = Array.from({ length: 100 }, (_, index) => `line ${index + 1}`);
const TEXT = LINES.join("\n");

function rows(before: string, after: string): string[] {
  render(<LineDiff before={before} after={after} testId="diff" />);
  return within(screen.getByTestId("diff"))
    .getAllByText(/./)
    .filter((row) => row.hasAttribute("data-kind"))
    .map((row) => `${row.getAttribute("data-kind")}: ${row.textContent}`);
}

describe("LineDiff", () => {
  it("shows three lines around a change, and how many it leaves out", () => {
    expect(rows(TEXT, TEXT.replace("line 50\n", "line fifty\n"))).toEqual([
      "left-out: 46 unchanged lines",
      "same: line 47",
      "same: line 48",
      "same: line 49",
      "removed: line 50",
      "added: line fifty",
      "same: line 51",
      "same: line 52",
      "same: line 53",
      "left-out: 47 unchanged lines",
    ]);
  });

  it("does not leave out a single line, which would take as much room", () => {
    const after = LINES.map((line) => (line === "line 1" || line === "line 9" ? "new" : line));
    const shown = rows(LINES.slice(0, 9).join("\n"), after.slice(0, 9).join("\n"));
    expect(shown.filter((row) => row.startsWith("same"))).toHaveLength(7);
    expect(shown.some((row) => row.startsWith("left-out"))).toBe(false);
  });

  it("keeps the spaces a line starts and ends with", () => {
    render(<LineDiff before="" after={"  - id: ask  "} testId="diff" />);
    expect(screen.getByTestId("diff").querySelector('[data-kind="added"]')?.textContent).toBe(
      "  - id: ask  "
    );
  });

  it("says so when nothing changes", () => {
    render(<LineDiff before={TEXT} after={TEXT} testId="diff" />);
    expect(screen.getByTestId("diff")).toHaveTextContent("No difference.");
    expect(screen.queryByText("line 1")).not.toBeInTheDocument();
  });
});
