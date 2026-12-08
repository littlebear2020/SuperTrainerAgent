/** 视频任务的统一目录过滤与退役音色判定；后端仍是提交前的权威门禁。 */

import { isRetiredVoiceId } from "@/core/voice-twin/types";

export interface VoiceOption {
  id: string;
  name: string;
  gender?: string;
  provider?: string;
}

/**
 * 所有任务类型共用同一目录：内置豆包音色 + 已上架的渠道音色；退役当前值由调用方保留为禁用项。
 * 渠道音色 = provider 不是内置的 doubao、且 id 以这个渠道为前缀（`<渠道>:<音色 id>`）。
 *
 * 这里只校验形状，「上没上架」完全由后端保证：`/voices` 只返回启用且上架的渠道音色。列表拿到之后绑定被停用的话，
 * 这里仍会列出来，提交时由后端拒绝（后端才是提交前的权威门禁）。
 */
export function filterSupportedVoices<T extends VoiceOption>(voices: T[]): T[] {
  return voices.filter(
    (voice) =>
      !isRetiredVoiceId(voice.id) &&
      // 没有 provider 的（克隆音色）与内置豆包直接放行
      (!voice.provider ||
        voice.provider === "doubao" ||
        voice.id.startsWith(`${voice.provider}:`)),
  );
}

export function retiredVoiceBlocked(
  voiceId: string | null | undefined,
): boolean {
  return isRetiredVoiceId(voiceId);
}
