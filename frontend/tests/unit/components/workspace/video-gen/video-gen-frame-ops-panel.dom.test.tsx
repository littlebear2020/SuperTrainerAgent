/**
 * E5（2026-11-24 前端可靠性批，PR1）：帧面板「重生画面」的付费前守卫。
 *
 * 事故：画面提示词 / 视觉来源改了没保存就点「重生画面」——后端拿旧参数付费重生，
 * 用户以为改完直接出图。与 T12（F6）的 narrationDirty 分开：旁白未保存只挡
 * 「重生配音」，画面参数未保存只挡「重生画面」，互不误伤。守卫只对
 * ai_image/ai_video/ai_visual 生效，ViMax 保持原按钮规则。
 *
 * 仓库无 @testing-library/react：createRoot + act + happy-dom 手写 harness。
 * VisualSourceSwitcher 是 Radix Select（happy-dom 无法驱动指针开合），这里换成
 * 原生 select 桩——被测的是面板的 dirty 判定，不是切换器本身。
 */

import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  regenMut: { mutate: vi.fn(), isPending: false },
  updateMut: {
    mutate: vi.fn(),
    reset: vi.fn(),
    isError: false,
    data: undefined,
  },
  uploadMut: { mutate: vi.fn(), isPending: false },
}));

vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock("@/core/video-gen/hooks", () => ({
  useRegenerateFrame: () => h.regenMut,
  // 帧身份计划 PR5：点击时生成重生 variables（帧 index + 帧 id + 新 op id）；帧缺 id → null（同真实实现）
  useRegenVars:
    () => (frame: { index: number; id?: string | null }, mode: string) =>
      frame.id
        ? { frameIndex: frame.index, frameId: frame.id, opId: "op-1", mode }
        : null,
  // PR3：放弃重生 hook——mock 缺它会整体炸
  useDismissFrameRegen: () => ({ mutate: vi.fn(), isPending: false }),
  useUpdateStoryboardFrame: () => h.updateMut,
  useUploadFrameVisual: () => h.uploadMut,
}));
vi.mock("@/core/video-gen/api", () => ({
  getFrameVisualUrl: (taskId: string, i: number, v: number) =>
    `/api/video/tasks/${taskId}/frames/${i}/visual?v=${v}`,
}));
vi.mock("@/components/workspace/video-gen/visual-source-switcher", () => ({
  VisualSourceSwitcher: (props: {
    value: string | null | undefined;
    onChange: (value: string) => void;
    disabled?: boolean;
  }) => (
    <select
      data-testid="visual-source"
      value={props.value ?? ""}
      disabled={props.disabled}
      onChange={(e) => props.onChange(e.target.value)}
    >
      <option value="ai_image">AI 生图</option>
      <option value="ai_video">AI 生视频</option>
    </select>
  ),
}));

import { FrameOpsPanel } from "@/components/workspace/video-gen/video-gen-frame-ops-panel";
import type { StoryboardFrameData } from "@/core/video-gen/types";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const FRAME: StoryboardFrameData = {
  index: 0,
  id: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  narration: "已保存的旁白",
  image_prompt: "已保存的提示词",
  visual_source: "ai_image",
  duration: 3,
};

const GUARDED_TYPES = ["ai_image", "ai_video", "ai_visual"] as const;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

function renderPanel(
  opts: {
    videoType?: string;
    taskStatus?: string;
    frame?: StoryboardFrameData;
    regenPending?: boolean;
    batchAudioRunning?: boolean;
  } = {},
) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => {
    root!.render(
      (
        <FrameOpsPanel
          taskId="vg_1"
          frame={opts.frame ?? FRAME}
          taskStatus={opts.taskStatus ?? "ready"}
          onClose={() => undefined}
          thumbVersion={1}
          refRecord={undefined}
          onVisualChanged={() => undefined}
          regenPending={opts.regenPending ?? false}
          batchAudioRunning={opts.batchAudioRunning}
          videoType={opts.videoType}
        />
      ) as ReactElement,
    );
  });
}

/** 同一 root 重渲（模拟父组件切换选中帧 / 帧数据更新）。 */
function rerenderPanel(frame: StoryboardFrameData) {
  act(() => {
    root!.render(
      (
        <FrameOpsPanel
          taskId="vg_1"
          frame={frame}
          taskStatus="ready"
          onClose={() => undefined}
          thumbVersion={1}
          refRecord={undefined}
          onVisualChanged={() => undefined}
          regenPending={false}
        />
      ) as ReactElement,
    );
  });
}

function findButton(text: string): HTMLButtonElement {
  const btn = Array.from(container!.querySelectorAll("button")).find((b) =>
    b.textContent?.includes(text),
  );
  expect(btn, `找不到按钮「${text}」`).toBeTruthy();
  return btn!;
}

function typeInto(el: HTMLTextAreaElement, value: string) {
  act(() => {
    el.value = value;
    // React 的 value tracker 认为值没变时不触发 onChange：重置它（同
    // frame-ops-narration-guard 的写法），让「改回原值」也能被听到。
    (
      el as HTMLTextAreaElement & {
        _valueTracker?: { setValue(v: string): void };
      }
    )._valueTracker?.setValue("");
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

/** 第二个 textarea = 画面提示词（面板顺序固定：[0] 旁白，[1] 画面提示词）。 */
function typePrompt(value: string) {
  const tas = container!.querySelectorAll("textarea");
  typeInto(tas[1]!, value);
}

function typeNarration(value: string) {
  const tas = container!.querySelectorAll("textarea");
  typeInto(tas[0]!, value);
}

function pickSource(value: string) {
  const select = container!.querySelector<HTMLSelectElement>(
    '[data-testid="visual-source"]',
  )!;
  expect(select, "视觉来源切换器桩未渲染").toBeTruthy();
  act(() => {
    select.value = value;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

function click(el: HTMLElement) {
  act(() => {
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
}

beforeEach(() => vi.clearAllMocks());
afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
});

describe("E5 帧面板未保存编辑禁止付费重生", () => {
  it.each(GUARDED_TYPES)(
    "%s：画面提示词未保存 → 「重生画面」禁用并提示先保存，点击不发付费 mutation",
    (videoType) => {
      renderPanel({ videoType });
      typePrompt("改了还没保存的提示词");
      const btn = findButton("重生画面");
      expect(btn.hasAttribute("disabled")).toBe(true);
      expect(btn.getAttribute("title")).toContain("请先保存");
      click(btn);
      expect(h.regenMut.mutate).not.toHaveBeenCalled();
    },
  );

  it.each(GUARDED_TYPES)(
    "%s：视觉来源未保存 → 「重生画面」禁用并提示先保存",
    (videoType) => {
      renderPanel({ videoType });
      pickSource("ai_video");
      const btn = findButton("重生画面");
      expect(btn.hasAttribute("disabled")).toBe(true);
      expect(btn.getAttribute("title")).toContain("请先保存");
      click(btn);
      expect(h.regenMut.mutate).not.toHaveBeenCalled();
    },
  );

  it("仅旁白未保存 → 「重生画面」可点、「重生配音」禁用（narrationDirty 只挡配音）", () => {
    renderPanel({ videoType: "ai_image" });
    typeNarration("改了还没保存的旁白");
    expect(findButton("重生画面").hasAttribute("disabled")).toBe(false);
    expect(findButton("重生配音").hasAttribute("disabled")).toBe(true);
  });

  it("仅画面提示词未保存 → 「重生配音」可点（visualDirty 不误挡配音）", () => {
    renderPanel({ videoType: "ai_image" });
    typePrompt("改了还没保存的提示词");
    expect(findButton("重生配音").hasAttribute("disabled")).toBe(false);
    expect(findButton("重生配音").getAttribute("title")).not.toContain(
      "请先保存",
    );
  });

  it("旁白与画面提示词都未保存 → 两个重生按钮都禁用", () => {
    renderPanel({ videoType: "ai_image" });
    typeNarration("改了旁白");
    typePrompt("改了提示词");
    expect(findButton("重生画面").hasAttribute("disabled")).toBe(true);
    expect(findButton("重生配音").hasAttribute("disabled")).toBe(true);
  });

  it("未保存的提示词改回原值 → 「重生画面」恢复可点", () => {
    renderPanel({ videoType: "ai_image" });
    typePrompt("改了还没保存的提示词");
    expect(findButton("重生画面").hasAttribute("disabled")).toBe(true);
    typePrompt(FRAME.image_prompt!);
    expect(findButton("重生画面").hasAttribute("disabled")).toBe(false);
  });

  it("failed 态同样受守卫（canRegen 含 failed）", () => {
    renderPanel({ videoType: "ai_image", taskStatus: "failed" });
    typePrompt("改了还没保存的提示词");
    expect(findButton("重生画面").hasAttribute("disabled")).toBe(true);
    expect(findButton("重生画面").getAttribute("title")).toContain("请先保存");
  });

  it("draft 态本就不可重生：未保存提示词时不套守卫提示（OCR 第 2 轮）", () => {
    renderPanel({ videoType: "ai_image", taskStatus: "draft" });
    typePrompt("改了还没保存的提示词");
    const btn = findButton("重生画面");
    expect(btn.hasAttribute("disabled")).toBe(true);
    expect(btn.getAttribute("title")).toBe("仅 ready/failed 可重生");
    expect(
      container!.querySelector('[data-testid="frame-regen-visual-hint"]'),
    ).toBeNull();
  });

  // 触屏收不到 title：被守卫挡住时要有可见文字说明下一步（OCR 第 1 轮）
  it.each(GUARDED_TYPES)(
    "%s：被守卫禁用时显示可见的「先保存」提示，恢复后消失",
    (videoType) => {
      renderPanel({ videoType });
      const hint = () =>
        container!.querySelector('[data-testid="frame-regen-visual-hint"]');
      expect(hint()).toBeNull();

      typePrompt("改了还没保存的提示词");
      expect(hint()?.textContent).toContain("请先保存");

      typePrompt(FRAME.image_prompt!);
      expect(hint()).toBeNull();
    },
  );

  it("操作指引写明先保存再重生；vimax 不出现守卫提示", () => {
    renderPanel({ videoType: "ai_image" });
    expect(container!.textContent).toContain("先「保存修改」再点「重生画面」");

    renderPanel({ videoType: "vimax" });
    typePrompt("改了还没保存的提示词");
    expect(
      container!.querySelector('[data-testid="frame-regen-visual-hint"]'),
    ).toBeNull();
  });

  it("vimax：提示词与视觉来源都未保存时「重生画面」保持可点（原按钮规则）", () => {
    renderPanel({ videoType: "vimax" });
    typePrompt("改了还没保存的提示词");
    pickSource("ai_video");
    const btn = findButton("重生画面");
    expect(btn.hasAttribute("disabled")).toBe(false);
    click(btn);
    expect(h.regenMut.mutate).toHaveBeenCalledTimes(1);
    expect(h.regenMut.mutate.mock.calls[0]![0]).toMatchObject({
      frameIndex: 0,
      mode: "visual_only",
    });
  });

  it("不传 videoType（既有调用零改动）→ 不启用守卫", () => {
    renderPanel();
    typePrompt("改了还没保存的提示词");
    expect(findButton("重生画面").hasAttribute("disabled")).toBe(false);
  });

  it("对照组：无未保存编辑时点「重生画面」发 visual_only mutation", () => {
    renderPanel({ videoType: "ai_image" });
    click(findButton("重生画面"));
    expect(h.regenMut.mutate).toHaveBeenCalledTimes(1);
    expect(h.regenMut.mutate.mock.calls[0]![0]).toMatchObject({
      frameIndex: 0,
      mode: "visual_only",
    });
  });
});

describe("在途重生期间「上传替换」禁用（Trae 审查发现 2：后端对在途帧 409）", () => {
  it("regenPending=true → 上传按钮禁用；false → 可点", () => {
    renderPanel({ videoType: "ai_image", regenPending: true });
    expect(findButton("上传替换").hasAttribute("disabled")).toBe(true);
    act(() => root?.unmount());
    renderPanel({ videoType: "ai_image", regenPending: false });
    expect(findButton("上传替换").hasAttribute("disabled")).toBe(false);
  });

  it("批量重生配音在途（batchAudioRunning）→ 上传按钮禁用并给出原因", () => {
    renderPanel({ videoType: "ai_image", batchAudioRunning: true });
    const upload = findButton("上传替换");
    expect(upload.hasAttribute("disabled")).toBe(true);
    expect(upload.parentElement?.getAttribute("title")).toContain(
      "批量重生配音进行中",
    );
  });
});

describe("放弃重生的二次确认按「帧 + 失败时间戳」记（OCR 第 2 轮）", () => {
  const errorFrame = (index: number, at: string): StoryboardFrameData => ({
    ...FRAME,
    index,
    regen_state: "error",
    regen_error: `第 ${index + 1} 镜画面重生失败`,
    regen_failed_stage: "visual",
    visual_committed: false,
    regen_state_at: at,
  });
  const confirmRow = () =>
    container!.querySelector('[data-testid="frame-regen-dismiss-confirm"]');
  const dismissBtn = () =>
    container!.querySelector('[data-testid="frame-regen-dismiss"]');

  it("帧 A 进入二次确认后切到同为 error 态的帧 B：不复用确认态", () => {
    renderPanel({ frame: errorFrame(0, "2026-11-30T00:00:00Z") });
    click(dismissBtn() as HTMLElement);
    expect(confirmRow()).toBeTruthy();
    rerenderPanel(errorFrame(1, "2026-11-30T00:00:00Z"));
    expect(confirmRow()).toBeNull();
    expect(dismissBtn()).toBeTruthy();
  });

  it("同一帧进入新一轮失败（regen_state_at 变化）：确认态复位", () => {
    renderPanel({ frame: errorFrame(0, "2026-11-30T00:00:00Z") });
    click(dismissBtn() as HTMLElement);
    expect(confirmRow()).toBeTruthy();
    rerenderPanel(errorFrame(0, "2026-11-30T00:05:00Z"));
    expect(confirmRow()).toBeNull();
    // 同一轮内重渲（父组件其他状态变化）不丢确认态
    click(dismissBtn() as HTMLElement);
    rerenderPanel(errorFrame(0, "2026-11-30T00:05:00Z"));
    expect(confirmRow()).toBeTruthy();
  });
});
