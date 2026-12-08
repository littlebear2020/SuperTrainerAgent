import { describe, expect, it } from "vitest";

import {
  filterSupportedVoices,
  isChannelVoice,
  retiredVoiceBlocked,
} from "@/core/video-gen/voice-filtering";

const DOUBAO_VOICES = [
  {
    id: "doubao:zh_female_vv_uranus_bigtts",
    name: "Vivi2.0",
    gender: "Female",
    provider: "doubao",
  },
  {
    id: "doubao:zh_female_yingyujiaoxue_uranus_bigtts",
    name: "Tina2.0",
    gender: "Female",
    provider: "doubao",
  },
  {
    id: "doubao:zh_male_m191_uranus_bigtts",
    name: "云舟2.0",
    gender: "Male",
    provider: "doubao",
  },
  {
    id: "doubao:zh_male_liufei_uranus_bigtts",
    name: "刘飞2.0",
    gender: "Male",
    provider: "doubao",
  },
];

/** 名册里上架的渠道音色：/api/video/voices 的形态，与内置豆包条目同形（性别首字母大写）。 */
const CHANNEL_VOICES = [
  {
    id: "qihu:zh_female_vv_uranus_bigtts",
    name: "360 女声",
    gender: "Female",
    provider: "qihu",
  },
];

const VOICES = [
  ...CHANNEL_VOICES,
  { id: "preset:146", name: "旧 360 女声", gender: "Female", provider: "qihu" },
  {
    id: "edge:zh-CN-XiaoxiaoNeural",
    name: "旧 Edge 女声",
    provider: "edge-tts",
  },
  {
    id: "zh-CN-YunjianNeural",
    name: "旧裸 Edge 男声",
    gender: "Male",
    provider: "edge-tts",
  },
  ...DOUBAO_VOICES,
];

describe("filterSupportedVoices", () => {
  it("内置豆包与已上架的渠道音色都保留，退役条目剔除", () => {
    const out = filterSupportedVoices(VOICES);
    expect(out.map((v) => v.id)).toEqual(
      [...CHANNEL_VOICES, ...DOUBAO_VOICES].map((v) => v.id),
    );
  });

  it("前缀与渠道对不上的条目不放行：渠道音色只认 <渠道>:<音色 id>", () => {
    const odd = [
      { id: "deepseek:female", name: "前缀不是它的渠道", provider: "qihu" },
      { id: "qihu_custom", name: "没有冒号分隔", provider: "qihu" },
    ];
    expect(filterSupportedVoices(odd)).toEqual([]);
  });

  it("没有 provider 的条目（克隆音色）照旧保留", () => {
    const clones = [{ id: "clone:user-voice", name: "我的克隆" }];
    expect(filterSupportedVoices(clones)).toEqual(clones);
  });
});

describe("isChannelVoice", () => {
  it("非豆包、且 id 以自己的渠道为前缀才算", () => {
    expect(isChannelVoice(CHANNEL_VOICES[0]!)).toBe(true);
    expect(isChannelVoice(DOUBAO_VOICES[0]!)).toBe(false);
    expect(isChannelVoice({ id: "clone:user-voice" })).toBe(false);
    expect(isChannelVoice({ id: "qihu_custom", provider: "qihu" })).toBe(false);
  });
});

describe("退役音色提交阻断", () => {
  it("所有任务类型的 preset/Edge 残留均阻断", () => {
    expect(retiredVoiceBlocked("preset:332")).toBe(true);
    expect(retiredVoiceBlocked("edge:zh-CN-XiaoxiaoNeural")).toBe(true);
    expect(retiredVoiceBlocked("zh-CN-YunjianNeural")).toBe(true);
  });

  it("字节、克隆与默认空值放行", () => {
    expect(retiredVoiceBlocked(DOUBAO_VOICES[0]!.id)).toBe(false);
    expect(retiredVoiceBlocked("clone:user-voice")).toBe(false);
    expect(retiredVoiceBlocked(null)).toBe(false);
    expect(retiredVoiceBlocked("")).toBe(false);
  });
});
