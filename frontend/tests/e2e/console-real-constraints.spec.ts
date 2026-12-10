import { expect, test, type Page } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

const scope = {
  is_admin: true,
  all_users: true,
  user_id: null,
};

async function setupConsoleMocks(page: Page) {
  mockLangGraphAPI(page);
  const requests: Array<{ path: string; searchParams: URLSearchParams }> = [];

  await page.route("**/api/console/**", async (route) => {
    const url = new URL(route.request().url());
    requests.push({ path: url.pathname, searchParams: url.searchParams });

    if (url.pathname.endsWith("/stats")) {
      await route.fulfill({
        json: {
          total_runs: 42,
          active_runs: 1,
          failed_runs: 2,
          total_tokens: 1_500_000,
          total_cost: 12.5,
          total_cost_all: 30.9,
          cost_breakdown: { llm: 25.0, media: 5.9 },
          unpriced_calls: 3,
          currency: "CNY",
          over_threshold_runs: 1,
          scope,
        },
      });
      return;
    }
    if (url.pathname.endsWith("/usage")) {
      await route.fulfill({
        json: {
          days: [
            {
              date: "2026-12-03",
              total_tokens: 1000,
              chat_tokens: 600,
              llm_tokens: 400,
              runs: 2,
              cost: 1.2,
            },
          ],
          by_model: {
            "deepseek-v3": {
              runs: 2,
              tokens: 1000,
              input_tokens: 800,
              output_tokens: 200,
              cache_read_tokens: 0,
              cost: 1.2,
            },
          },
          total_tokens: 1000,
          total_runs: 2,
          total_cost: 1.2,
          total_cost_all: 7.1,
          cost_breakdown: { llm: 1.2, media: 5.9 },
          unpriced_calls: 3,
          currency: "CNY",
          subagent_tokens: 0,
          scope,
        },
      });
      return;
    }
    if (url.pathname.endsWith("/external-calls")) {
      await route.fulfill({
        json: {
          total_calls: 3,
          by_provider: [
            {
              provider: "qihu",
              calls: 2,
              cost_real: 3.0,
              cost_estimated: null,
              cost: 3.0,
              priced: true,
              unit: "per_video",
              media_type: "video",
            },
            {
              provider: "qihu",
              calls: 1,
              cost_real: 0.5,
              cost_estimated: null,
              cost: 0.5,
              priced: true,
              unit: "per_image",
              media_type: "image",
            },
          ],
          by_date: [
            { date: "2026-12-03", calls: 3, cost_real: 3.5, cost_estimated: 0 },
          ],
          by_type: [
            { media_type: "video", calls: 2, cost: 3.0 },
            { media_type: "image", calls: 1, cost: 0.5 },
          ],
          unpriced_calls: 0,
          scope,
        },
      });
      return;
    }
    if (url.pathname.endsWith("/llm-usage")) {
      await route.fulfill({
        json: {
          domains: [
            {
              domain: "video_gen",
              calls: 5,
              failed_calls: 0,
              tokens: 5000,
              cost: 0.4,
            },
          ],
          total_cost: 0.4,
          currency: "CNY",
          scope,
        },
      });
      return;
    }
    if (url.pathname.endsWith("/users")) {
      await route.fulfill({
        json: {
          users: [
            {
              user_id: "u-2",
              email: "bob@example.com",
              system_role: "user",
              total_runs: 12,
              total_tokens: 450_000,
            },
          ],
        },
      });
      return;
    }
    if (url.pathname.endsWith("/runs")) {
      await route.fulfill({
        json: {
          runs: [
            {
              run_id: "run-1",
              thread_id: "thread-1",
              thread_title: "课程脚本",
              assistant_id: "lead",
              user_id: "u-2",
              user_email: "bob@example.com",
              status: "success",
              model_name: "deepseek-v3",
              created_at: "2026-12-03T10:00:00Z",
              updated_at: "2026-12-03T10:05:00Z",
              duration_seconds: 300,
              total_tokens: 12000,
              subagent_tokens: 0,
              message_count: 4,
              cost: 0.5,
              error: null,
              stop_reason: null,
              over_threshold: false,
            },
          ],
          has_more: true,
          scope,
        },
      });
      return;
    }
    await route.continue();
  });

  await page.route("**/api/admin/model-pricing**", async (route) => {
    await route.fulfill({
      json: {
        pricing: {
          "deepseek-v3": {
            currency: "CNY",
            input_per_million: 2,
            output_per_million: 8,
            input_cache_hit_per_million: null,
            source: "db",
            updated_at: null,
            updated_by: "",
          },
        },
      },
    });
  });

  await page.route("**/api/admin/media-pricing**", async (route) => {
    await route.fulfill({
      json: {
        pricing: [
          {
            provider: "seedream",
            model_id: null,
            media_type: "image",
            unit: "per_image",
            unit_price: 0.5,
            currency: "CNY",
            updated_at: null,
            updated_by: "",
            source: "default",
          },
        ],
      },
    });
  });

  return { requests };
}

test.describe("Admin console real constraints", () => {
  test("verifies 4 modules, 90d tz_offset_minutes, drill-down, provider rows, and pricing views", async ({
    page,
  }) => {
    const { requests } = await setupConsoleMocks(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/workspace/console");

    // 管理员默认落在「模型」页：总览内容要点了才出来
    await page.getByTestId("console-tab-overview").click();
    await expect(page.getByTestId("stat-card-cost-all")).toBeVisible({
      timeout: 15_000,
    });
    await expect(page.getByTestId("console-users-table")).toBeVisible();

    // Switch window to 90 days
    await page.getByTestId("console-window-picker").click();
    await page.getByRole("option", { name: /90/ }).click();

    // Switch to cost module and verify 90d + exact tz_offset_minutes on llm-usage
    await page.getByTestId("console-tab-cost").click();
    await expect(page.getByTestId("composition-panel")).toBeVisible();

    const expectedTz = await page.evaluate(
      () => -new Date().getTimezoneOffset(),
    );
    await expect
      .poll(() =>
        requests.some(
          (r) =>
            r.path.endsWith("/llm-usage") &&
            r.searchParams.get("days") === "90" &&
            r.searchParams.get("tz_offset_minutes") === String(expectedTz),
        ),
      )
      .toBe(true);

    // Provider tab renders 2 rows for qihu (video + image)
    await page.getByTestId("composition-tab-provider").click();
    await expect(
      page.locator('[data-testid="external-calls-panel"] tbody tr'),
    ).toHaveCount(2);

    // Switch to pricing (收在「高级配置」下): no user picker / refresh / freshness; zero users calls while in pricing
    const usersCountBeforePricing = requests.filter((r) =>
      r.path.endsWith("/users"),
    ).length;
    await page.getByTestId("console-tab-advanced").click();
    await page.getByTestId("console-tab-pricing").click();
    await expect(page.getByTestId("pricing-section-model")).toBeVisible();
    await expect(page.getByTestId("pricing-section-media")).not.toBeVisible();
    await expect(page.getByTestId("console-user-picker")).toHaveCount(0);
    await expect(page.getByTestId("console-refresh")).toHaveCount(0);
    await expect(page.getByTestId("console-freshness")).toHaveCount(0);

    // Edit model input, switch to media, switch back -> draft preserved
    const modelInput = page
      .locator('[data-testid="pricing-section-model"] tbody input')
      .first();
    await modelInput.fill("12.34");
    await page.getByTestId("pricing-view-media").click();
    await expect(page.getByTestId("pricing-section-media")).toBeVisible();
    await expect(page.getByTestId("pricing-section-model")).not.toBeVisible();
    await page.getByTestId("pricing-view-model").click();
    await expect(modelInput).toHaveValue("12.34");

    expect(requests.filter((r) => r.path.endsWith("/users")).length).toBe(
      usersCountBeforePricing,
    );

    // Drill-down from overview users table -> runs module + offset=20 pagination
    await page.getByTestId("console-tab-overview").click();
    await page.getByTestId("console-user-row-u-2").click();
    await expect(page.getByTestId("console-window-picker")).toHaveCount(0);
    await page.getByRole("button", { name: /下一页|Next/ }).click();
    await expect
      .poll(() =>
        requests.some(
          (r) =>
            r.path.endsWith("/runs") && r.searchParams.get("offset") === "20",
        ),
      )
      .toBe(true);

    // 390px narrow viewport check: tabs reachable, no document-level overflow
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByTestId("console-tab-overview")).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1,
    );
    expect(overflow).toBe(false);
  });
});
