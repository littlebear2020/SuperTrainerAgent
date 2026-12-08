/** 视频任务的统一目录过滤与退役音色判定；后端仍是提交前的权威门禁。 */

import { isRetiredVoiceId } from "@/core/voice-twin/types";

export interface VoiceOption {
  id: string;
  name: string;
  gender?: string;
  provider?: string;
}

/** 渠道音色：模型渠道在名册里上架的 TTS 绑定，id 的前缀就是它的渠道（provider）。 */
export function isChannelVoice(
  voice: Pick<VoiceOption, "id" | "provider">,
): boolean {
  return (
    !!voice.provider &&
    voice.provider !== "doubao" &&
    voice.id.startsWith(`${voice.provider}:`)
  );
}

/**
 * 所有任务类型共用同一目录：内置豆包音色 + 已上架的渠道音色（后端只列上架的）；
 * 退役当前值由调用方保留为禁用项。
 */
export function filterSupportedVoices<T extends VoiceOption>(voices: T[]): T[] {
  return voices.filter(
    (voice) =>
      !isRetiredVoiceId(voice.id) &&
      (!voice.provider || voice.provider === "doubao" || isChannelVoice(voice)),
  );
}

export function retiredVoiceBlocked(
  voiceId: string | null | undefined,
): boolean {
  return isRetiredVoiceId(voiceId);
}
