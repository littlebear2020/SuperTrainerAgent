/**
 * A deliberately loose "does this look like an email address" check (`x@y.z`, no whitespace) for the
 * forms that ask for one — the gateway is the real validator. Kept in one place so the login,
 * first-admin and create-user forms can never disagree about what counts as a typo.
 */
const EMAIL_SHAPE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/** Whitespace around the address is ignored, like every form here does when it submits. */
export function looksLikeEmail(value: string): boolean {
  return EMAIL_SHAPE.test(value.trim());
}
