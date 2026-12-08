import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { VoiceSelector } from "@/components/workspace/voice-twin/voice-selector";
import type { PresetVoice } from "@/core/voice-twin/types";

const h = vi.hoisted(() => ({ voices: [] as PresetVoice[] }));

vi.mock("@/core/i18n/hooks", () => ({
  useI18n: () => ({ t: { voiceTwin: { selectVoice: "选择音色" } } }),
}));

vi.mock("@/core/voice-twin/hooks", () => ({
  useVoiceTwins: () => ({ data: [], isError: false }),
  usePresetVoices: () => ({ data: h.voices, isLoading: false, isError: false }),
  useVoicePreview: () => ({
    playingId: null,
    loadingId: null,
    toggle: vi.fn(),
  }),
}));

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const DOUBAO_VOICE: PresetVoice = {
  id: "doubao:zh_female_vv_uranus_bigtts",
  name: "Vivi2.0",
  gender: "female",
  locale: "zh-CN",
  provider: "doubao",
  description: "高自然度女声",
  scenario: ["培训讲解"],
  tone: ["知性"],
};

/** 名册里上架的渠道音色：/preset-voices 给的形态（没有标签与样例）。 */
const CHANNEL_VOICE: PresetVoice = {
  id: "qihu:zh_female_vv_uranus_bigtts",
  name: "灿灿 2.0",
  gender: "female",
  locale: "zh-CN",
  provider: "qihu",
  description: "模型渠道「企业网关」上架的音色",
  scenario: [],
  tone: [],
  preview_url: null,
};

let root: Root | null = null;
let container: HTMLDivElement | null = null;

async function render(value: string, onChange: (id: string) => void) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root!.render(<VoiceSelector value={value} onChange={onChange} />);
  });
  return container.querySelector("button[role='combobox']")!;
}

afterEach(async () => {
  await act(async () => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

describe("VoiceSelector 渠道音色", () => {
  it("名册里上架的渠道音色列得出来、选得上：自带渠道名，选中后回传它的 id", async () => {
    h.voices = [DOUBAO_VOICE, CHANNEL_VOICE];
    const onChange = vi.fn();
    const trigger = await render("", onChange);
    await act(async () => {
      trigger.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }));
      trigger.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });

    const rows = Array.from(
      document.querySelectorAll<HTMLElement>('[role="option"]'),
    );
    const channelRow = rows.find((row) =>
      row.textContent?.includes("灿灿 2.0"),
    );

    expect(channelRow).toBeDefined();
    // 组头与行内徽标都是渠道的显示名（名称里不带「360」，不会撞上）
    expect(channelRow?.previousElementSibling?.textContent).toBe("360");
    expect(channelRow?.textContent).toContain("360");
    expect(document.body.textContent).toContain("豆包 seed-tts-2.0");

    await act(async () => channelRow?.click());
    expect(onChange).toHaveBeenCalledWith(CHANNEL_VOICE.id);
  });

  it("当前值是渠道音色时显示它的名称，不当成已停用", async () => {
    h.voices = [CHANNEL_VOICE];
    const trigger = await render(CHANNEL_VOICE.id, vi.fn());

    expect(trigger.textContent).toContain("灿灿 2.0");
    expect(trigger.textContent).not.toContain("已停用");
  });
});
