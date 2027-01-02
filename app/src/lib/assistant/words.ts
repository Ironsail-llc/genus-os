import { AssistantError } from "./api";

export const MODEL_BUSY = "The AI model is busy. Still trying.";

/** Why a message was not sent, for the person who wrote it. */
export function notSent(error: unknown): string {
  const status = error instanceof AssistantError ? error.status : -1;
  if (status === 0) {
    return "There was no answer, and your message was not sent.";
  }
  if (status === 401) return "Your message was not sent. Sign in again, then send it.";
  // What a server says while failing is for its log, not for the reader; 503 is a refusal it chose.
  const said = error instanceof AssistantError && (status < 500 || status === 503) ? error.said : null;
  return `Your message was not sent.${said ? ` ${said}` : ""}`;
}
