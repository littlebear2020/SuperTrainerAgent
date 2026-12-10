import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

/**
 * 行为锁（L-3，2026-12-10 评审复核）：video-gen 的每个 mutation 都是 `networkMode: "always"`。
 *
 * 默认 `"online"` 时，离线点一下 mutation 会被 TanStack 暂停（mutationFn 一次都不调），恢复联网后自动补发：
 * 非幂等的增删帧会在用户毫无预期时执行；带乐观更新的写（改帧 / 重排）看起来像已保存。
 * 付费 mutation 已在 2026-12-09 复核批（M8/N5）改完，本批补齐其余全部写操作。
 *
 * 用源码文本锁而非逐个行为测试：要锁的不变量（"每个 mutation 都带 networkMode"）本身是源码结构属性；
 * 代表性的行为断言（非幂等删除离线不补发、乐观更新离线回滚并提示）在
 * src/core/video-gen/hooks-network-mode.dom.test.tsx。
 */
describe("video-gen mutation 离线语义覆盖", () => {
  const hooksSrc = readFileSync(
    join(process.cwd(), "src/core/video-gen/hooks.ts"),
    "utf-8",
  );

  /** 所有以 `return useMutation({` 开头的顶层 hook。 */
  function mutationHooks(): { name: string; body: string }[] {
    return hooksSrc
      .split(/(?=^export function )/m)
      .filter((b) => /^ {2}return useMutation\(\{$/m.test(b))
      .map((b) => ({
        name: /^export function (\w+)/.exec(b)?.[1] ?? "<unknown>",
        body: b,
      }));
  }

  it("切块没漏掉任何 useMutation 调用（防正则失配导致假绿）", () => {
    const calls = hooksSrc.match(/return useMutation\(\{/g) ?? [];
    expect(mutationHooks().length).toBe(calls.length);
    expect(mutationHooks().length).toBeGreaterThan(0);
  });

  it('所有 mutation hook 都是 networkMode: "always"（防新增 hook 再次遗漏）', () => {
    const missing = mutationHooks()
      .filter(({ body }) => !body.includes('networkMode: "always"'))
      .map(({ name }) => name);
    expect(missing).toEqual([]);
  });
});
