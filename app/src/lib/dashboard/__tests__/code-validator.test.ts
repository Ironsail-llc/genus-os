import { describe, it, expect } from "vitest";
import { validateDashboardCode } from "../code-validator";

describe("code-validator on a read-only page", () => {
  it("blocks network, storage, navigation and every robothor.* call", () => {
    for (const body of [
      `fetch("/api/controls")`,
      `parent.postMessage({},"*")`,
      `robothor.action("x")`,
      `robothor.read("get_fleet")`,
      `window.robothor.propose("set_flag",{})`,
      `new XMLHttpRequest()`,
      `localStorage.getItem("t")`,
      `window.location="x"`,
    ]) {
      expect(validateDashboardCode(`<div>${body}</div>`).valid, body).toBe(false);
    }
  });

  it("blocks a script tag whatever is in it", () => {
    expect(validateDashboardCode(`<div></div><script>1</script>`).valid).toBe(false);
  });

  it("takes plain HTML", () => {
    expect(validateDashboardCode(`<div>12 open tasks</div>`).valid).toBe(true);
  });
});
