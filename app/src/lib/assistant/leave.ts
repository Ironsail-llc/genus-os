/** Sends the browser to another site's sign-in page. Web addresses only: it came from a server, but it is still a link. */
export function leaveFor(address: string, page: Window = window) {
  const { protocol, href } = new URL(address);
  if (protocol !== "https:" && protocol !== "http:") throw new TypeError("Not a web address");
  page.location.assign(href);
}

/**
 * The same in a tab of its own, so that this page stays as it is. Call it while
 * the person's press is being handled, or the browser opens nothing; the
 * address may come later. Where no tab was opened, this page goes there.
 */
export function leaveInNewTab() {
  const tab = window.open("", "_blank");
  // The other site gets no hold on this page.
  if (tab) tab.opener = null;
  return {
    go: (address: string) => leaveFor(address, tab ?? window),
    close: () => tab?.close(),
  };
}
