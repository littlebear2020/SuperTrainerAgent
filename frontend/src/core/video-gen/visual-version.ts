/**
 * 本地帧缩略图版本号（2026-07-27 预览缓存不刷新回归修复；2026-12-03 分镜画面隔离并入本地路径）。
 *
 * 历史：预览本地化后同名文件被覆盖（visuals/img_NNNN.png）且 local_visual_path 保持——`?v=`
 * 若只挂 state 版本号，预览完成后 src 不变、<img> 不重取，用户看到旧图。frame.visual_url 每次
 * 重生成必变（新 TOS URL），用它派生版本号：url 变 → 版本变 → 浏览器重取；url 不变 → 版本稳定。
 * 上传路径（不产生新 URL）用 uploadTick 兜底（调用方在上传成功时 +1）。
 *
 * 现状：预览与重生都落操作专属路径（img_NNNN_<tag>），local_visual_path 每次提交必变；而
 * Provider 可能对两次生成返回相同 URL（URL 尾段不变 → 旧图缓存命中）。调用方传入本地路径时，
 * 版本并入路径尾段：同 URL 新本地路径 → 版本变 → 重取；同 URL 同路径 → 稳定。旧后端（固定
 * 文件名、路径不变）下行为与今天一致，无部署顺序约束。
 *
 * 实现取尾段而非 hash——TOS 签名参数在 URL 尾部且每次重生成必变；
 * 32 位 hash 理论碰撞即版本不变=回归重现，尾段截取零碰撞成本（评审 P1-4）。
 */
export function visualUrlVersion(
  url: string | null | undefined,
  uploadTick: number,
  localVisualPath?: string | null,
): string {
  if (!url && !localVisualPath) {
    return `tick-${uploadTick}`;
  }
  // 尾段去非字母数字字符（&/= 等会污染 query 解析）
  const urlTail = url ? url.slice(-32).replace(/[^a-zA-Z0-9]/g, "") : "";
  // 路径尾段取 48 字符：img_NNNN_<32hex>.png 整段进版本
  const pathTail = localVisualPath
    ? localVisualPath.slice(-48).replace(/[^a-zA-Z0-9]/g, "")
    : "";
  return `${urlTail}${urlTail && pathTail ? "-" : ""}${pathTail}-${uploadTick}`;
}
