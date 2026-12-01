/**
 * ProfileEditor 的无障碍语义（PR #77 评审跟进）：个人资料页与管理员编辑弹窗共用这个组件，
 * 二者可能同时挂载（弹窗叠在账号页之上）；用户名输入框的 id 不得重复，
 * 且每个 label 必须指向自己所在表单里的输入框。
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { ProfileEditor } from "@/components/workspace/settings/profile-editor";
import { I18nProvider } from "@/core/i18n/context";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const noopWrite = () => Promise.resolve();

describe("ProfileEditor username field", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
  });

  it("gives every mounted editor its own input id, and each label points at its own input", async () => {
    await act(async () => {
      root.render(
        <I18nProvider initialLocale="en-US">
          <ProfileEditor
            subject={{ email: "alice@example.com", username: "alice" }}
            onSaveUsername={noopWrite}
            onUploadAvatar={noopWrite}
            onRemoveAvatar={noopWrite}
          />
          <ProfileEditor
            subject={{ email: "bob@example.com", username: "bob" }}
            onSaveUsername={noopWrite}
            onUploadAvatar={noopWrite}
            onRemoveAvatar={noopWrite}
          />
        </I18nProvider>,
      );
    });

    const inputs = Array.from(
      container.querySelectorAll<HTMLInputElement>(
        "[data-testid='profile-username-input']",
      ),
    );
    expect(inputs).toHaveLength(2);

    const ids = inputs.map((input) => input.id);
    expect(ids.every((id) => id.length > 0)).toBe(true);
    expect(new Set(ids).size).toBe(2);

    for (const input of inputs) {
      const label = input.closest("form")!.querySelector("label")!;
      expect(label.htmlFor).toBe(input.id);
    }
  });
});
