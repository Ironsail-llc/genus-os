/** Sends the browser to another site's sign-in page. Web addresses only: it came from a server, but it is still a link. */
export function leaveFor(address: string) {
  const { protocol, href } = new URL(address);
  if (protocol !== "https:" && protocol !== "http:") throw new TypeError("Not a web address");
  window.location.assign(href);
}
