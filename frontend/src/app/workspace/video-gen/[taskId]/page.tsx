import { VideoGenDetailPage } from "@/components/workspace/video-gen/video-gen-detail";

// Next.js 16 async params（与 storyboard 路由页同款）：以 taskId 作 key 强制换任务时重挂载——
// 同一动态路由在任务间切换时实例不重建，确认窗/基线等按帧 index 存的 ref 会串到新任务同 index 帧上
// （旧任务的 10 秒确认窗到期后可能对新任务弹「未送达」并释放等待）。
export default async function Page({
  params,
}: {
  params: Promise<{ taskId: string }>;
}) {
  const { taskId } = await params;
  return <VideoGenDetailPage key={taskId} />;
}
