/** The server cannot see the window: the page it sends must hydrate on every width. */
import { act } from "react";
import { hydrateRoot } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { afterEach, expect, it, vi } from "vitest";
import { useScreenSize } from "../use-mobile";

function Probe() {
  return <p>{useScreenSize()}</p>;
}

afterEach(() => vi.unstubAllGlobals());

it.each([[390, "mobile"], [800, "tablet"], [1440, "desktop"]])("hydrates at %ipx without a mismatch, then reads %s", async (width, size) => {
  vi.stubGlobal("matchMedia", () => ({ addEventListener: () => {}, removeEventListener: () => {} }));
  const container = document.createElement("div");
  const browser = globalThis.window;
  vi.stubGlobal("window", undefined);
  container.innerHTML = renderToString(<Probe />);
  vi.stubGlobal("window", browser);
  window.innerWidth = width;

  const onRecoverableError = vi.fn();
  await act(async () => {
    hydrateRoot(container, <Probe />, { onRecoverableError });
  });
  expect(onRecoverableError).not.toHaveBeenCalled();
  expect(container).toHaveTextContent(size);
});
