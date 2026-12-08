"use client";

import { useCallback, useState } from "react";

// 纯函数（可单测，无需 testing-library —— 项目刻意未装 @testing-library/react）
export function trackFrame<K extends string | number>(
  pending: Set<K>,
  key: K,
): Set<K> {
  const n = new Set(pending);
  n.add(key);
  return n;
}

export function releaseFrame<K extends string | number>(
  pending: Set<K>,
  key: K,
): Set<K> {
  const n = new Set(pending);
  n.delete(key);
  return n;
}

/**
 * M1-3: per-frame preview pending tracker。键的类型由调用方定（帧身份计划 PR4：分镜页的预览以帧 id 为键，
 * 增删帧后重排也不串；重生页在迁到轮次协议之前仍用帧序号）。
 *
 * 一个共享的 usePreviewFrame (React Query v5) 实例只跟踪最新一次 mutate() ——
 * 连点 #1/#2/#3 时，点 #2 会让 #1 的 isPending/variables 假，spinner 消失
 * （HTTP 请求未取消，图终会出，但视觉上像"停了/串行"）。改用本 tracker 的 Set
 * 驱动每帧 spinner：点 #2 track(2) 不影响 #1 的 pending.has(1)，各帧独立转圈到
 * 各自 onSettled release。
 */
export function usePreviewTracker<K extends string | number = number>() {
  const [pending, setPending] = useState<Set<K>>(new Set());
  const track = useCallback(
    (key: K) => setPending((s) => trackFrame(s, key)),
    [],
  );
  const release = useCallback(
    (key: K) => setPending((s) => releaseFrame(s, key)),
    [],
  );
  return { pending, track, release };
}
