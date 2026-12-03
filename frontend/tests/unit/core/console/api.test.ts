import { afterEach, describe, expect, it, vi } from "vitest";

const fetchMock = vi.fn();

vi.mock("@/core/api/fetcher", () => ({
  fetch: (...args: unknown[]) => fetchMock(...args),
}));

import { fetchConsoleLlmUsage } from "@/core/console/api";
import { localTzOffsetMinutes } from "@/core/console/format";

describe("console api transport", () => {
  afterEach(() => {
    fetchMock.mockReset();
  });

  it("sends tz_offset_minutes and days on fetchConsoleLlmUsage", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          domains: [],
          total_cost: null,
          currency: null,
          scope: { is_admin: true, all_users: true, user_id: null },
        }),
        { status: 200 },
      ),
    );

    await fetchConsoleLlmUsage({ days: 90, userId: "u-1" });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const url = String(fetchMock.mock.calls[0]?.[0] ?? "");
    const parsed = new URL(url, "http://localhost");
    expect(parsed.pathname).toBe("/api/console/llm-usage");
    expect(parsed.searchParams.get("days")).toBe("90");
    expect(parsed.searchParams.get("user_id")).toBe("u-1");
    expect(parsed.searchParams.get("tz_offset_minutes")).toBe(
      String(localTzOffsetMinutes()),
    );
  });
});
