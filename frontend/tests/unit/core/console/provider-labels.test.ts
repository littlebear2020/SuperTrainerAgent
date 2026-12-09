import { describe, expect, it } from "vitest";

import { providerLabel } from "@/core/console/provider-labels";
import { translations } from "@/core/i18n/translations";

/** 名册里工具类能力的价目键（与后端 `schemas.COMBOS` 的 `pricing_provider` 一致）：成本页不能把它们原样显示成一串下划线键。 */
const ROSTER_TOOL_KEYS = [
  "qihu_tts",
  "qihu_search",
  "qihu_fetch",
  "qihu_asr",
  "deepseek_search",
  "deepseek_fetch",
  "deepseek_ocr",
  "deepseek_asr",
  "deepseek_tts",
  "doubao_search",
  "doubao_fetch",
  "doubao_asr",
];

describe("providerLabel", () => {
  it.each(Object.entries(translations))(
    "$0：名册里的工具类价目键都有显示名",
    (_locale, bundle) => {
      for (const key of ROSTER_TOOL_KEYS) {
        const label = providerLabel(key, bundle.console);
        expect(label, key).not.toBe(key);
        expect(label.trim().length, key).toBeGreaterThan(0);
      }
    },
  );

  it("不认识的键原样返回：新接入一家渠道而这里没登记时，至少还看得出它是谁", () => {
    expect(
      providerLabel("some_new_vendor", translations["zh-CN"].console),
    ).toBe("some_new_vendor");
  });
});
