import { z } from "zod";

// ── User schema (single source of truth) ──────────────────────────

export const userSchema = z.object({
  id: z.string(),
  email: z.string().email(),
  system_role: z.enum(["admin", "user"]),
  needs_setup: z.boolean().optional().default(false),
  // Profile + forced-password-change fields (用户账号系统). Deliberately `.nullish()`
  // with NO `.default()`: under zod 3.x `.default()` turns the field into a required
  // key of `z.infer`, which breaks every `initialUser={{ id, email, system_role,
  // needs_setup }}` test fixture and the e2e synthetic user in server.ts (TS2739).
  // Read them through `core/account/profile` helpers, which normalize to null/false.
  must_change_password: z.boolean().nullish(),
  username: z.string().nullish(),
  avatar_url: z.string().nullish(),
});

export type User = z.infer<typeof userSchema>;

/**
 * What a successful login (or registration) answers with — only the parts the login page acts on.
 *
 * The two flags say whether the account must set a new password before anything else. A login
 * response also carries `expires_in` and a registration response is a whole user; neither is acted
 * on here, so unknown keys are simply ignored (zod strips them) and the two flags are optional.
 * An unreadable body is treated as "nothing pending": the workspace layout re-checks the flags on the
 * server, so that costs one extra redirect, never a bypass.
 */
export const loginResponseSchema = z.object({
  needs_setup: z.boolean().nullish(),
  must_change_password: z.boolean().nullish(),
});

// ── SSR auth result (tagged union) ────────────────────────────────

export type AuthResult =
  | { tag: "authenticated"; user: User }
  | { tag: "needs_setup"; user: User }
  | { tag: "system_setup_required" }
  | { tag: "unauthenticated" }
  | { tag: "gateway_unavailable" }
  | { tag: "config_error"; message: string };

export function assertNever(x: never): never {
  throw new Error(`Unexpected auth result: ${JSON.stringify(x)}`);
}

export function buildLoginUrl(returnPath: string): string {
  return `/login?next=${encodeURIComponent(returnPath)}`;
}

// ── Backend error response parsing ────────────────────────────────

const AUTH_ERROR_CODES = [
  "invalid_credentials",
  "token_expired",
  "token_invalid",
  "user_not_found",
  "email_already_exists",
  "provider_not_found",
  "not_authenticated",
  "system_already_initialized",
  "system_not_initialized",
  "invite_code_invalid",
  "invite_code_exhausted",
  "invite_code_expired",
  // Profile: display name and private avatar
  "username_invalid",
  "username_taken",
  "avatar_too_large",
  "avatar_unsupported_type",
  "avatar_invalid",
  "avatar_not_found",
  // Admin-created accounts, password resets and the forced password change
  "email_required",
  "initial_password_invalid",
  "admin_target_forbidden",
  "password_change_required",
  "password_setup_not_required",
  "password_reuse",
  "password_state_conflict",
] as const;

export type AuthErrorCode = (typeof AUTH_ERROR_CODES)[number];

export interface AuthErrorResponse {
  code: AuthErrorCode;
  message: string;
}

const AuthErrorSchema = z.object({
  code: z.enum(AUTH_ERROR_CODES),
  message: z.string(),
});

const ErrorDetailSchema = z.object({
  msg: z.string(),
  type: z.enum(["value_error"]),
  loc: z.array(z.string()),
});

export function parseAuthError(data: unknown): AuthErrorResponse {
  // Try top-level {code, message} first
  const parsed = AuthErrorSchema.safeParse(data);
  if (parsed.success) return parsed.data;

  // Unwrap FastAPI's {detail: {code, message}} envelope
  if (typeof data === "object" && data !== null && "detail" in data) {
    const detail = (data as Record<string, unknown>).detail;
    const nested = AuthErrorSchema.safeParse(detail);
    if (nested.success) return nested.data;
    // Legacy string-detail responses
    if (typeof detail === "string") {
      return { code: "invalid_credentials", message: detail };
    } else if (Array.isArray(detail)) {
      // Handle list of error details (e.g. from Pydantic validation)
      const firstDetail = detail[0];
      if (typeof firstDetail === "object" && firstDetail !== null) {
        const errorDetail = ErrorDetailSchema.safeParse(firstDetail);
        if (errorDetail.success) {
          return { code: "invalid_credentials", message: errorDetail.data.msg };
        }
      }
    } else if (typeof detail === "object" && detail !== null) {
      const errorDetail = ErrorDetailSchema.safeParse(detail);
      if (errorDetail.success) {
        return { code: "invalid_credentials", message: errorDetail.data.msg };
      }
    }
  }

  return { code: "invalid_credentials", message: "Authentication failed" };
}
