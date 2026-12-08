import { describe, expect, it } from "vitest";

import {
  type PresetVoice,
  VOICE_PROVIDER_LABELS,
} from "@/core/voice-twin/types";
import {
  collectLocales,
  EMPTY_VOICE_FILTERS,
  filterCatalogVoices,
  groupCatalogVoices,
  loadVoiceFilters,
  saveVoiceFilters,
  toggleInList,
} from "@/core/voice-twin/voice-filters";

type VoiceFixture = Omit<PresetVoice, "provider"> & { provider: string };

function voice(partial: Partial<VoiceFixture> & { id: string }): PresetVoice {
  return {
    name: partial.id,
    gender: "female",
    locale: "zh-CN",
    provider: "doubao",
    description: "",
    scenario: [],
    tone: [],
    ...partial,
  } as PresetVoice;
}

const DOUBAO_IDS = [
  "doubao:zh_female_vv_uranus_bigtts",
  "doubao:zh_female_yingyujiaoxue_uranus_bigtts",
  "doubao:zh_male_m191_uranus_bigtts",
  "doubao:zh_male_liufei_uranus_bigtts",
];

const CATALOG: PresetVoice[] = [
  voice({ id: DOUBAO_IDS[0]!, scenario: ["培训讲解"], tone: ["知性"] }),
  voice({ id: DOUBAO_IDS[1]!, scenario: ["多语种"], tone: ["亲切"] }),
  voice({
    id: DOUBAO_IDS[2]!,
    gender: "male",
    scenario: ["培训讲解"],
    tone: ["沉稳"],
  }),
  voice({
    id: DOUBAO_IDS[3]!,
    gender: "male",
    scenario: ["广告配音"],
    tone: ["磁性"],
  }),
  voice({
    id: "preset:146",
    provider: "qihu",
    scenario: ["培训讲解"],
    tone: ["知性"],
  }),
  voice({
    id: "edge:en-US-AriaNeural",
    provider: "edge-tts",
    locale: "en-US",
    scenario: ["多语种"],
  }),
];

describe("filterCatalogVoices", () => {
  it("空筛选也只返回 4 个字节目录音色", () => {
    expect(
      filterCatalogVoices(CATALOG, EMPTY_VOICE_FILTERS).map((v) => v.id),
    ).toEqual(DOUBAO_IDS);
  });

  it("语言筛选不会复活退役语言条目", () => {
    expect(
      filterCatalogVoices(CATALOG, {
        ...EMPTY_VOICE_FILTERS,
        locales: ["en-US"],
      }),
    ).toEqual([]);
    expect(
      filterCatalogVoices(CATALOG, {
        ...EMPTY_VOICE_FILTERS,
        locales: ["zh-CN"],
      }).map((v) => v.id),
    ).toEqual(DOUBAO_IDS);
  });

  it("按性别匹配", () => {
    const out = filterCatalogVoices(CATALOG, {
      ...EMPTY_VOICE_FILTERS,
      genders: ["male"],
    });
    expect(out.map((v) => v.id)).toEqual([DOUBAO_IDS[2], DOUBAO_IDS[3]]);
  });

  it("scenario 任一命中即保留（多选为 OR）", () => {
    const out = filterCatalogVoices(CATALOG, {
      ...EMPTY_VOICE_FILTERS,
      scenarios: ["培训讲解", "广告配音"],
    });
    expect(out.map((v) => v.id)).toEqual([
      DOUBAO_IDS[0],
      DOUBAO_IDS[2],
      DOUBAO_IDS[3],
    ]);
  });

  it("多维度为 AND 组合", () => {
    const out = filterCatalogVoices(CATALOG, {
      locales: ["zh-CN"],
      genders: ["female"],
      scenarios: ["培训讲解"],
      tones: ["知性"],
    });
    expect(out.map((v) => v.id)).toEqual([DOUBAO_IDS[0]]);
  });
});

describe("groupCatalogVoices", () => {
  it("只生成豆包分组", () => {
    const groups = groupCatalogVoices(CATALOG);
    expect(groups.map((group) => group.provider)).toEqual(["doubao"]);
    expect(groups[0]?.voices.map((v) => v.id)).toEqual(DOUBAO_IDS);
  });

  it("退役组不返回", () => {
    expect(groupCatalogVoices(CATALOG.slice(4))).toEqual([]);
  });
});

describe("collectLocales", () => {
  it("去重且保持出现顺序", () => {
    expect(collectLocales(CATALOG)).toEqual(["zh-CN", "en-US"]);
  });
});

/** 名册里上架的渠道音色：/preset-voices 给的是与内置音色同形的条目，没有标签。 */
const CHANNEL_VOICE = voice({
  id: "qihu:zh_female_vv_uranus_bigtts",
  provider: "qihu",
  description: "模型渠道「360 TTS · 360 女声」上架的音色",
});

describe("渠道音色（名册里上架的 TTS 绑定）", () => {
  it("空筛选下进得了目录；带标签筛选时它没有标签，自然被筛掉", () => {
    const catalog = [...CATALOG, CHANNEL_VOICE];

    expect(
      filterCatalogVoices(catalog, EMPTY_VOICE_FILTERS).map((v) => v.id),
    ).toEqual([...DOUBAO_IDS, CHANNEL_VOICE.id]);
    expect(
      filterCatalogVoices(catalog, {
        ...EMPTY_VOICE_FILTERS,
        scenarios: ["培训讲解"],
      }).map((v) => v.id),
    ).toEqual([DOUBAO_IDS[0], DOUBAO_IDS[2]]);
    // 语种 / 性别筛选照常作用于它
    expect(
      filterCatalogVoices(catalog, {
        ...EMPTY_VOICE_FILTERS,
        locales: ["zh-CN"],
        genders: ["female"],
      }).map((v) => v.id),
    ).toEqual([DOUBAO_IDS[0], DOUBAO_IDS[1], CHANNEL_VOICE.id]);
  });

  it("按渠道分组，豆包组排最前", () => {
    const groups = groupCatalogVoices([CHANNEL_VOICE, ...CATALOG]);

    expect(groups.map((group) => group.provider)).toEqual(["doubao", "qihu"]);
    expect(groups[0]?.voices.map((v) => v.id)).toEqual(DOUBAO_IDS);
    expect(groups[1]?.voices.map((v) => v.id)).toEqual([CHANNEL_VOICE.id]);
  });

  it("退役的前缀进不了任何组", () => {
    const retired = voice({ id: "preset:146", provider: "qihu" });

    expect(
      groupCatalogVoices([retired, CHANNEL_VOICE]).map(
        (group) => group.provider,
      ),
    ).toEqual(["qihu"]);
  });

  it("渠道显示名：登记过的用登记名，没登记的显示前缀本身", () => {
    expect(VOICE_PROVIDER_LABELS.doubao).toBe("豆包 seed-tts-2.0");
    expect(VOICE_PROVIDER_LABELS.qihu).toBe("360");
    expect(VOICE_PROVIDER_LABELS.volcengine).toBe("火山引擎");
    expect(VOICE_PROVIDER_LABELS["channel-1a2b3c4d"]).toBe("channel-1a2b3c4d");
  });
});

function makeStorage(entries: Record<string, string> = {}): Storage {
  const store = new Map<string, string>(Object.entries(entries));
  return {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => void store.set(key, value),
    removeItem: (key: string) => void store.delete(key),
    clear: () => store.clear(),
    key: (index: number) => [...store.keys()][index] ?? null,
    get length() {
      return store.size;
    },
  } as Storage;
}

describe("localStorage 持久化", () => {
  it("save→load 往返一致", () => {
    const storage = makeStorage();
    const filters = {
      locales: ["zh-CN"],
      genders: ["female" as const],
      scenarios: ["培训讲解"],
      tones: [],
    };
    saveVoiceFilters(filters, storage);
    expect(loadVoiceFilters(storage)).toEqual(filters);
  });

  it("损坏 JSON 回退空筛选（不抛）", () => {
    const storage = makeStorage({ "voice-twin:selector-filters": "{broken" });
    expect(loadVoiceFilters(storage)).toEqual(EMPTY_VOICE_FILTERS);
  });

  it("非法字段类型被过滤", () => {
    const storage = makeStorage({
      "voice-twin:selector-filters": JSON.stringify({
        locales: "zh-CN",
        genders: ["male", "x"],
        tones: 42,
      }),
    });
    expect(loadVoiceFilters(storage)).toEqual({
      locales: [],
      genders: ["male"],
      scenarios: [],
      tones: [],
    });
  });
});

describe("toggleInList", () => {
  it("切换成员", () => {
    expect(toggleInList(["a"], "b")).toEqual(["a", "b"]);
    expect(toggleInList(["a", "b"], "a")).toEqual(["b"]);
  });
});
