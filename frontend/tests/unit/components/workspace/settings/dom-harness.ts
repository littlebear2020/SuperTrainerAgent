/**
 * Shared helpers for the account/settings DOM tests (用户账号系统 PR B/C).
 *
 * The repo has no @testing-library/react: tests drive `createRoot` + `act` by hand. These helpers
 * keep the fiddly parts — typing into a controlled input, flushing promises, and a tiny
 * route-by-path `fetch` stub — in one place instead of five copies. Not a test file (no `.test.`
 * infix), so vitest does not collect it.
 */

import { act } from "react";
import { vi } from "vitest";

/** Type into a React-controlled input the way a browser would (native setter + `input` event). */
export async function typeInto(input: HTMLInputElement, value: string) {
  const descriptor = Object.getOwnPropertyDescriptor(
    HTMLInputElement.prototype,
    "value",
  )!;
  await act(async () => {
    descriptor.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

/** Let pending promises (fetch → json → setState) settle inside `act`. */
export async function flush() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

export async function click(element: HTMLElement) {
  await act(async () => {
    element.click();
  });
}

export function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

export function structuredError(
  status: number,
  code: string,
  message = code,
): Response {
  return jsonResponse(status, { detail: { code, message } });
}

/** A promise settled from the outside: lets a test hold a response "in flight" and release it later. */
export function deferred<T = Response>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

export interface RecordedCall {
  method: string;
  /** Path without the query string. */
  path: string;
  query: URLSearchParams;
  init: RequestInit;
}

type Handler = (call: RecordedCall) => Response | Promise<Response>;

function requestUrl(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.href;
  return input.url;
}

/**
 * A `fetch` stub that routes by `METHOD path` (query ignored for matching, kept on the call).
 * Unmatched requests get `404 {}`, so a mistyped route fails the test instead of passing on a
 * silent 200. The AuthProvider's csrf-token bootstrap never looks at the status, so it needs no stub.
 */
export function createFetchRouter() {
  const handlers = new Map<string, Handler>();
  const calls: RecordedCall[] = [];

  const fetchMock = vi.fn(
    (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      const parsed = new URL(requestUrl(input), "http://localhost");
      const call: RecordedCall = {
        method: (init?.method ?? "GET").toUpperCase(),
        path: parsed.pathname,
        query: parsed.searchParams,
        init: init ?? {},
      };
      calls.push(call);
      const handler = handlers.get(`${call.method} ${call.path}`);
      return Promise.resolve(handler ? handler(call) : jsonResponse(404, {}));
    },
  );

  return {
    fetchMock,
    calls,
    install() {
      vi.stubGlobal("fetch", fetchMock);
    },
    on(method: string, path: string, handler: Handler) {
      handlers.set(`${method.toUpperCase()} ${path}`, handler);
    },
    /** Calls matching `METHOD path`, oldest first. */
    callsTo(method: string, path: string): RecordedCall[] {
      return calls.filter(
        (c) => c.method === method.toUpperCase() && c.path === path,
      );
    },
  };
}

/** A request body that must have been sent as a JSON string. */
export function jsonBodyOf(call: RecordedCall): unknown {
  if (typeof call.init.body !== "string") {
    throw new Error(
      `Expected a JSON string body for ${call.method} ${call.path}`,
    );
  }
  return JSON.parse(call.init.body);
}
