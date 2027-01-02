import { AssistantError } from "./api";

export const MODEL_BUSY = "The AI model is busy. Still trying.";

/** Why a message was not sent, for the person who wrote it. */
export function notSent(error: unknown): string {
  const status = error instanceof AssistantError ? error.status : -1;
  if (status === 0) {
    return "There was no answer, and your message was not sent.";
  }
  if (status === 401) return "Your message was not sent. Sign in again, then send it.";
  return `Your message was not sent.${because(error)}`;
}

/** Why an answer was not asked for again. */
export function notAskedAgain(error: unknown): string {
  if (error instanceof AssistantError && error.status === 401) return "It was not asked again. Sign in again, then ask again.";
  return `It was not asked again.${because(error)}`;
}

/** What a server says while failing is for its log, not for the reader; 503 is a refusal it chose. */
function because(error: unknown): string {
  const said = error instanceof AssistantError && (error.status < 500 || error.status === 503) ? error.said : null;
  return said ? ` ${said}` : "";
}
