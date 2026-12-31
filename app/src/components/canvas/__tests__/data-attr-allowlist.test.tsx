import { render } from "@testing-library/react";
import { describe, it, expect } from "vitest";
import { SrcdocRenderer } from "../srcdoc-renderer";

function srcdocOf(html: string): string {
  const { container } = render(<SrcdocRenderer html={html} />);
  return (container.querySelector("iframe") as HTMLIFrameElement).getAttribute("srcdoc") ?? "";
}

describe("canvas data-attr allowlist", () => {
  it("strips every data-* attribute", () => {
    const s = srcdocOf(`<div data-read="get_fleet" data-evil="1" data-x="2" data-onload="hack"></div>`);
    expect(s).not.toContain("data-evil");
    expect(s).not.toContain("data-x");
    expect(s).not.toContain("data-read");
    expect(s).not.toContain("data-onload");
  });
  it("still strips scripts and event handlers", () => {
    const s = srcdocOf(`<div onclick="alert(1)" data-read="get_fleet"></div><script>alert(2)</script>`);
    expect(s).not.toContain("onclick");
    expect(s).not.toMatch(/<script>alert\(2\)/);
  });
});
