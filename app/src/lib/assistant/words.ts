import { AssistantError } from "./api";

/** Why a message was not sent, for the person who wrote it. */
export function notSent(error: unknown): string {
  const status = error instanceof AssistantError ? error.status : -1;
  if (status === 0) {
    return "There was no answer, so your message may not have been sent. Send it again; it will not arrive twice.";
  }
  if (status === 401) return "Your message was not sent. Sign in again, then send it.";
  // What a server says while failing is for its log, not for the reader; 503 is a refusal it chose.
  const said = error instanceof AssistantError && (status < 500 || status === 503) ? error.said : null;
  return `Your message was not sent.${said ? ` ${said}` : ""}`;
}
