/** Somebody has to look before anything is said about what was asked for: the reply to it was lost. */
import { AssistantError } from "./api";

/** How long to wait before the nth try. */
const WAITS_MS = [0, 1_000, 2_000, 5_000, 10_000];
export const nextTry = (tries: number) => new Promise((next) => setTimeout(next, WAITS_MS[Math.min(tries, WAITS_MS.length - 1)]));

/** Nobody answered, or a proxy did for a server that may have gone on. */
export const noAnswer = (error: unknown) => error instanceof AssistantError && [0, 502, 504].includes(error.status);

export const signedOut = (error: unknown) => error instanceof AssistantError && [401, 403].includes(error.status);

/** Looks until there is something to see. `unseen` is told each time there is not, in words. Not there at all is an answer too. */
export async function look<T>(read: () => Promise<T>, whether: string, unseen: (words: string) => void): Promise<T> {
  for (let tries = 1; ; tries += 1) {
    try {
      return await read();
    } catch (error) {
      if (error instanceof AssistantError && error.status === 404) throw error;
      unseen(`There was no answer. ${signedOut(error) ? `Sign in again to see whether ${whether}.` : `Nobody knows yet whether ${whether}; looking again.`}`);
      await nextTry(tries);
    }
  }
}
