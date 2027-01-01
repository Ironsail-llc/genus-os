import { describe, expect, it } from "vitest";

import nextConfig from "../../next.config";
import { MAX_FILE_BYTES } from "../../src/lib/assistant/file-limit";
import { MAX_SEND_BODY_BYTES } from "../../src/lib/chat/attachments";

/**
 * `/api/chat/send` runs behind the proxy (`src/proxy.ts`), and Next buffers a
 * proxied body only up to `experimental.proxyClientMaxBodySize` (10 MB by
 * default), forwarding the rest truncated. A turn with three files at the limit
 * is larger than that, and so is one file for the Assistant. The proxy's
 * ceiling is made from the routes' own, so there are no numbers to keep in step.
 */
describe("the proxy lets a full chat turn through", () => {
  const ceiling = Number(nextConfig.experimental?.proxyClientMaxBodySize);

  it("holds the largest chat turn", () => {
    expect(ceiling).toBeGreaterThanOrEqual(MAX_SEND_BODY_BYTES);
  });

  it("holds the largest file for the Assistant, with the form around it", () => {
    expect(MAX_FILE_BYTES).toBe(25 * 1024 * 1024);
    expect(ceiling).toBeGreaterThan(MAX_FILE_BYTES);
  });

  it("is above Next's 10 MB default, which a full turn exceeds", () => {
    expect(MAX_SEND_BODY_BYTES).toBeGreaterThan(10 * 1024 * 1024);
  });
});
