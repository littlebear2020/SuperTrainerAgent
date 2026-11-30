/**
 * Account API (用户账号系统): current-user profile/avatar and the admin user console.
 *
 * Everything goes through `core/api/fetcher`, which adds `credentials: "include"` and the
 * `X-CSRF-Token` header on writes. multipart bodies never set `Content-Type` by hand — the
 * browser has to add the boundary. Every failure becomes an `AccountApiError`; the response
 * body is only trusted after it parses against its zod schema.
 */

import { type z } from "zod";

import { fetch } from "@/core/api/fetcher";
import { type User, userSchema } from "@/core/auth/types";

import {
  type AdminUser,
  type AdminUserList,
  adminUserListSchema,
  adminUserSchema,
} from "./types";

const ME_URL = "/api/v1/auth/me";
const ADMIN_USERS_URL = "/api/v1/auth/admin/users";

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

async function request<S extends z.ZodTypeAny>(
  url: string,
  init: RequestInit,
  schema: S,
): Promise<z.infer<S>> {
  let res: Response;
  try {
    res = await fetch(url, init);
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

function jsonBody(method: "PATCH", payload: unknown): RequestInit {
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
