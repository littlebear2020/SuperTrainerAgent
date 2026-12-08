/** 媒体类型的显示名与页签，成本相关的三个面板共用（与后端 `METHOD_TO_MEDIA_TYPE` 的取值一致）。 */

import type { Translations } from "@/core/i18n/locales/types";

/** 外部调用面板的类型页签：生图 / 生视频 / 配音 + 名册接进来的搜索 / 抓取 / 文档识别 / 语音识别。 */
export const MEDIA_TYPE_TABS = [
  "image",
  "video",
  "tts",
  "search",
  "fetch",
  "ocr",
  "asr",
] as const;
export type MediaType = (typeof MEDIA_TYPE_TABS)[number];

/** 后端新增类型而这里没登记时显示类型本身（与原来的兜底一致）。 */
export function mediaTypeLabel(
  mediaType: string | undefined,
  c: Translations["console"],
): string {
  if (!mediaType) return "—";
  switch (mediaType) {
    case "image":
      return c.externalCallsTabImage;
    case "video":
      return c.externalCallsTabVideo;
    case "tts":
      return c.externalCallsTabTts;
    case "search":
      return c.externalCallsTabSearch;
    case "fetch":
      return c.externalCallsTabFetch;
    case "ocr":
      return c.externalCallsTabOcr;
    case "asr":
      return c.externalCallsTabAsr;
    default:
      return mediaType;
  }
}
