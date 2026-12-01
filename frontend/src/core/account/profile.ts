/**
 * Shared identity helpers (用户账号系统).
 *
 * One place for "what do we call this user" and "which avatar may we render", so the
 * sidebar, the settings pages and the admin list never grow their own email-prefix or
 * avatar-URL rules. Everything here is pure and tolerant of the old `/me` shape
 * (the new fields may be missing, null or false).
 */

/** The identity fields any surface may have: a full `User`, an admin list row, or nothing. */
export interface IdentityUser {
  email?: string | null;
  username?: string | null;
  avatar_url?: string | null;
}

/** What an identity with neither a username nor an email is called (also the sidebar tooltip). */
export const GUEST_NAME = "guest";

/** Username length bounds, in Unicode code points — the same count the gateway enforces. */
export const USERNAME_MIN_LENGTH = 2;
export const USERNAME_MAX_LENGTH = 32;

/**
 * Length in Unicode code points (`Array.from`), not UTF-16 units: an astral character counts once.
 * This is how the gateway counts (Python `len`, Pydantic `min_length` / `max_length`), so every
 * client-side length rule — a username, a password — has to count the same way: 4 emoji are 4 long.
 */
export function codePointLength(value: string): number {
  return Array.from(value).length;
}

/** Username length, in the gateway's unit (see `codePointLength`). */
export function usernameLength(value: string): number {
  return codePointLength(value);
}

// The gateway builds `/api/v1/auth/users/<uuid>/avatar?v=<32hex>`; anything else — an
// external address, a `javascript:`/`data:` URL, traversal, extra query — is never rendered.
// Full-string match on purpose (not `startsWith`). `v` is lowercase hex only.
const SAFE_AVATAR_URL_RE =
  /^\/api\/v1\/auth\/users\/[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\/avatar\?v=[0-9a-f]{32}$/;

function emailPrefix(email: string | null | undefined): string | null {
  // Same rule the sidebar always used: the first non-empty part of the split on "@".
  return (
    (email ?? "")
      .trim()
      .split("@")
      .find((part) => part.length > 0) ?? null
  );
}

function resolveName(user: IdentityUser | null | undefined): {
  name: string;
  isGuest: boolean;
} {
  const username = user?.username?.trim();
  if (username) return { name: username, isGuest: false };
  const prefix = emailPrefix(user?.email);
  if (prefix) return { name: prefix, isGuest: false };
  return { name: GUEST_NAME, isGuest: true };
}

/** Username when set, else the email prefix, else "guest". Never empty. */
export function getDisplayName(user: IdentityUser | null | undefined): string {
  return resolveName(user).name;
}

/** First character (code point) of the display name; "?" only for the guest fallback. */
export function getAvatarInitial(
  user: IdentityUser | null | undefined,
): string {
  const { name, isGuest } = resolveName(user);
  if (isGuest) return "?";
  const first = Array.from(name)[0] ?? "?";
  const upper = first.toUpperCase();
  // `ß` upper-cases to "SS": keep a single character in the badge.
  return Array.from(upper).length === 1 ? upper : first;
}

/** The avatar URL if (and only if) it is exactly the gateway's protected, versioned form. */
export function getSafeAvatarUrl(
  user: Pick<IdentityUser, "avatar_url"> | null | undefined,
): string | null {
  const url = user?.avatar_url;
  return typeof url === "string" && SAFE_AVATAR_URL_RE.test(url) ? url : null;
}

/**
 * True while the account must set a new password before using the system: either the
 * admin-created/admin-reset marker or the legacy `needs_setup` (CLI reset, first boot).
 */
export function requiresPasswordSetup(
  user:
    | { needs_setup?: boolean | null; must_change_password?: boolean | null }
    | null
    | undefined,
): boolean {
  return Boolean(user?.needs_setup) || Boolean(user?.must_change_password);
}
