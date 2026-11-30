/**
 * Account API (用户账号系统): current-user profile/avatar and the admin user console.
 *
 * Everything goes through `core/api/fetcher`, which adds `credentials: "include"` and the
 * `X-CSRF-Token` header on writes. multipart bodies never set `Content-Type` by hand — the
 * browser has to add the boundary. Every failure becomes an `AccountApiError`; the response
 * body is only trusted after it parses against its zod schema.
 */

import { z } from "zod";

import { fetch, readCsrfCookie } from "@/core/api/fetcher";
import { type User, userSchema } from "@/core/auth/types";

import {
  type AdminUser,
  type AdminUserList,
  adminUserListSchema,
  adminUserSchema,
} from "./types";

const ME_URL = "/api/v1/auth/me";
const ADMIN_USERS_URL = "/api/v1/auth/admin/users";
const COMPLETE_PASSWORD_SETUP_URL = "/api/v1/auth/complete-password-setup";

/**
 * A failed account request.
 *
 * `code` is the gateway's structured code when it sent one (`username_taken`, `avatar_too_large`,
 * ...); otherwise `request_failed` (plain-string `detail`, Pydantic's list-shaped 422, an HTML error
 * page from nginx), `network_error` (no response, status 0) or `invalid_response` (2xx that does not
 * match the schema). `status` is the HTTP status, so callers can still branch on 403/413.
 */
export class AccountApiError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(code: string, status: number, message: string) {
    super(message);
    this.name = "AccountApiError";
    this.code = code;
    this.status = status;
  }
}

async function readError(res: Response): Promise<AccountApiError> {
  // An nginx error page (HTML) is not JSON: swallow the parse failure instead of throwing it.
  const body: unknown = await res.json().catch(() => null);
  const detail =
    body !== null && typeof body === "object"
      ? (body as { detail?: unknown }).detail
      : undefined;

  if (detail !== null && typeof detail === "object" && !Array.isArray(detail)) {
    const { code, message } = detail as { code?: unknown; message?: unknown };
    if (typeof code === "string" && code) {
      return new AccountApiError(
        code,
        res.status,
        typeof message === "string" && message ? message : `HTTP ${res.status}`,
      );
    }
  }
  return new AccountApiError(
    "request_failed",
    res.status,
    typeof detail === "string" && detail ? detail : `HTTP ${res.status}`,
  );
}

function isAbortError(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

/** How a request is sent: the fetcher by default (credentials, CSRF, and "401 → /login"). */
type Transport = (url: string, init: RequestInit) => Promise<Response>;

async function request<S extends z.ZodTypeAny>(
  url: string,
  init: RequestInit,
  schema: S,
  send: Transport = fetch,
): Promise<z.infer<S>> {
  let res: Response;
  try {
    res = await send(url, init);
  } catch (err) {
    // A cancelled request is the caller's own doing, and the fetcher's 401 handling
    // (redirect to /login) throws "Unauthorized" — neither is a network failure to report.
    if (isAbortError(err)) throw err;
    if (err instanceof Error && err.message === "Unauthorized") throw err;
    throw new AccountApiError(
      "network_error",
      0,
      err instanceof Error ? err.message : "Network error",
    );
  }

  if (!res.ok) throw await readError(res);

  const data: unknown = await res.json().catch(() => null);
  const parsed = schema.safeParse(data);
  if (!parsed.success) {
    throw new AccountApiError(
      "invalid_response",
      res.status,
      "Unexpected response from the server",
    );
  }
  return parsed.data as z.infer<S>;
}

function jsonBody(method: "PATCH" | "POST", payload: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  };
}

function fileBody(file: File): RequestInit {
  const form = new FormData();
  form.append("file", file);
  // No Content-Type header on purpose: the browser sets multipart/form-data with the boundary.
  return { method: "POST", body: form };
}

// ── Current user ──────────────────────────────────────────────────────────

export function updateMyUsername(username: string): Promise<User> {
  return request(ME_URL, jsonBody("PATCH", { username }), userSchema);
}

export function uploadMyAvatar(file: File): Promise<User> {
  return request(`${ME_URL}/avatar`, fileBody(file), userSchema);
}

export function deleteMyAvatar(): Promise<User> {
  return request(`${ME_URL}/avatar`, { method: "DELETE" }, userSchema);
}

// ── Admin: user console ───────────────────────────────────────────────────

export function listUsers(
  params: { q: string; page: number; pageSize: number },
  signal?: AbortSignal,
): Promise<AdminUserList> {
  const query = new URLSearchParams();
  const q = params.q.trim();
  if (q) query.set("q", q);
  query.set("page", String(params.page));
  query.set("page_size", String(params.pageSize));
  // The list holds every user's email: never serve it from a cache.
  return request(
    `${ADMIN_USERS_URL}?${query.toString()}`,
    { cache: "no-store", signal },
    adminUserListSchema,
  );
}

function adminUserUrl(userId: string): string {
  return `${ADMIN_USERS_URL}/${encodeURIComponent(userId)}`;
}

export function updateUserUsername(
  userId: string,
  username: string,
): Promise<AdminUser> {
  return request(
    adminUserUrl(userId),
    jsonBody("PATCH", { username }),
    adminUserSchema,
  );
}

export function uploadUserAvatar(
  userId: string,
  file: File,
): Promise<AdminUser> {
  return request(
    `${adminUserUrl(userId)}/avatar`,
    fileBody(file),
    adminUserSchema,
  );
}

export function deleteUserAvatar(userId: string): Promise<AdminUser> {
  return request(
    `${adminUserUrl(userId)}/avatar`,
    { method: "DELETE" },
    adminUserSchema,
  );
}

export interface NewAccount {
  email: string;
  /** Set by the admin; the user must change it at first sign-in. Sent once and never kept. */
  initialPassword: string;
  /** `null` leaves the username unset. */
  username: string | null;
}

/**
 * Create a plain-user account with an admin-chosen initial password. The answer is the new
 * account — whose `email` is the normalized login address (domain lower-cased) and the one to hand
 * over, not what was typed. The password is in the request only: the response never carries it.
 */
export function createUserByAdmin(account: NewAccount): Promise<AdminUser> {
  return request(
    ADMIN_USERS_URL,
    jsonBody("POST", {
      email: account.email,
      initial_password: account.initialPassword,
      username: account.username,
    }),
    adminUserSchema,
  );
}

const temporaryPasswordSchema = z.object({
  temporary_password: z.string().min(1),
});

/**
 * Reset a plain user's password and return the one-time temporary password — the only time the
 * gateway ever shows it. Never cached; pass `signal` to drop the answer when the dialog closes.
 */
export async function resetUserPassword(
  userId: string,
  signal?: AbortSignal,
): Promise<string> {
  const { temporary_password } = await request(
    `${adminUserUrl(userId)}/reset-password`,
    { method: "POST", cache: "no-store", signal },
    temporaryPasswordSchema,
  );
  return temporary_password;
}

// ── Forced password change ────────────────────────────────────────────────

/**
 * POST with credentials and the CSRF header like the fetcher does — but a 401 stays an error here
 * instead of sending the whole page to /login (see `completePasswordSetup`).
 */
function sendKeepingUnauthorized(
  url: string,
  init: RequestInit,
): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = readCsrfCookie();
  if (token && !headers.has("X-CSRF-Token")) headers.set("X-CSRF-Token", token);
  return globalThis.fetch(url, { ...init, headers, credentials: "include" });
}

/**
 * Finish the forced password change: set the new password for the signed-in account. Only
 * `new_password` is sent (the session is the proof of identity) and the gateway rejects it when it
 * equals the current one (`password_reuse`).
 *
 * A 401 is an *expected* answer here — an administrator reset the account again, or it signed out
 * elsewhere, while the form was open — and the page has to say so, so unlike every other call in
 * this module it is reported instead of redirecting to /login.
 */
export function completePasswordSetup(newPassword: string): Promise<User> {
  return request(
    COMPLETE_PASSWORD_SETUP_URL,
    jsonBody("POST", { new_password: newPassword }),
    userSchema,
    sendKeepingUnauthorized,
  );
}
