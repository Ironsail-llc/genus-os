import { render, screen } from "@testing-library/react";
import { describe, it, expect } from "vitest";
import { SrcdocRenderer } from "../srcdoc-renderer";

const srcdocOf = (html: string): string => {
  render(<SrcdocRenderer html={html} />);
  return screen.getByTestId("srcdoc-renderer").getAttribute("srcdoc") ?? "";
};

describe("canvas isolation invariants", () => {
  it("the iframe is allow-scripts only, never allow-same-origin", () => {
    render(<SrcdocRenderer html="<div>x</div>" />);
    expect(screen.getByTestId("srcdoc-renderer").getAttribute("sandbox")).toBe("allow-scripts");
  });

  it("the srcdoc keeps connect-src 'none' (no network from inside the frame)", () => {
    expect(srcdocOf("<div>x</div>")).toMatch(/connect-src 'none'/);
  });

  it("the only script in it is our own: no page can read or propose anything", () => {
    const srcdoc = srcdocOf(`<div data-read="get_fleet" data-propose="set_flag" onclick="x()">x</div><script>alert(2)</script>`);
    expect(srcdoc.match(/<script/g)).toHaveLength(1);
    expect(srcdoc).not.toMatch(/window\.robothor|data-read|data-propose|onclick|alert\(2\)/);
  });
});
