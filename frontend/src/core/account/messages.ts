import { type Translations } from "@/core/i18n/locales/types";

import { AccountApiError } from "./api";

/**
 * The localized message for a failed account request — the one mapping from the gateway's
 * structured codes (and plain HTTP statuses) to text, shared by the profile page and the
 * admin pages so they can never word the same failure differently.
 *
 * `password_state_conflict`, `password_setup_not_required` and `password_change_required` are
 * deliberately not mapped (they fall through to `generic`): the two 409s are consumed by the
 * forced-change page itself before it asks for text, and `password_change_required` — the
 * middleware's 403 for a forced session — cannot normally reach a page this serves: the server-side
 * gate sends a forced account to /setup, and every way an account becomes forced also revokes its
 * existing sessions (a 401, not a 403).
 */
export function describeAccountError(error: unknown, t: Translations): string {
  if (error instanceof AccountApiError) {
    switch (error.code) {
      case "username_invalid":
        return t.account.errors.usernameInvalid;
      case "username_taken":
        return t.account.errors.usernameTaken;
      case "avatar_too_large":
        return t.account.errors.avatarTooLarge;
      case "avatar_unsupported_type":
        return t.account.errors.avatarUnsupportedType;
      case "avatar_invalid":
        return t.account.errors.avatarInvalid;
      case "user_not_found":
        return t.account.errors.notFound;
      case "email_required":
        return t.auth.emailRequired;
      case "initial_password_invalid":
        return t.account.errors.initialPasswordInvalid;
      case "email_already_exists":
        return t.account.errors.emailAlreadyExists;
      case "admin_target_forbidden":
        return t.account.errors.adminTargetForbidden;
      case "password_reuse":
        return t.auth.passwordReuse;
      case "network_error":
        return t.auth.networkError;
    }
    // Responses without a structured code: the admin gate's plain-string 403, and nginx's
    // HTML 413 when an upload exceeds its body limit before the gateway sees it.
    if (error.status === 413) return t.account.errors.avatarTooLarge;
    if (error.status === 403) return t.account.errors.forbidden;
    if (error.status === 404) return t.account.errors.notFound;
  }
  return t.account.errors.generic;
}
