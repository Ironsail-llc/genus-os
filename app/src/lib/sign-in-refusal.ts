/**
 * The one sign-in refusal the bridge names: this instance admits invited
 * people only, and the sign-in did not match a live invitation. The bridge
 * answers it for every refused account alike, so it says nothing about
 * whether the address is known.
 */
export const INVITATION_REQUIRED = "invitation_required";

/** Whether `value` (an error, or a bridge error body) carries that refusal. */
export function isInvitationRequired(value: unknown): boolean {
  return (value as { code?: unknown } | null | undefined)?.code === INVITATION_REQUIRED;
}
