"use client";

import { use } from "react";

import { RemotionCourseStoryboard } from "@/components/workspace/video-gen/remotion-course-storyboard";
import { StoryboardRouteSplit } from "@/components/workspace/video-gen/storyboard-route-split";
import { VideoGenStoryboard } from "@/components/workspace/video-gen/video-gen-storyboard";

export default function Page({
  params,
}: {
  params: Promise<{ taskId: string }>;
}) {
  // Next.js 16 async params — unwrap with React.use() in client component
  return <StoryboardPageWrapper params={params} />;
}

function StoryboardPageWrapper({
  params,
}: {
  params: Promise<{ taskId: string }>;
}) {
  const { taskId } = use(params);
  // P0-1: scoped scroll container (matches chats page pattern). SidebarInset is
  // flex-1 inside h-screen SidebarProvider, so h-full = viewport height →
  // overflow-y-auto scrolls long storyboard. Does NOT touch global SidebarInset
  // (which wraps all workspace pages → avoids cross-page regression, reviewer #9).
  // 2026-12-07 加固批 P0-3：以 taskId 作 key——同一动态路由在任务间切换时实例不重建，编辑器组件
  //（含按帧 index 存的受理闸门 / 基线 ref）会跨任务复用、串到新任务同 index 的帧上。
  return (
    <div className="scrollbar-none h-full overflow-y-auto">
      <StoryboardRouteSplit
        key={taskId}
        taskId={taskId}
        renderCourse={(id) => <RemotionCourseStoryboard taskId={id} />}
        renderDefault={(id) => <VideoGenStoryboard taskId={id} />}
      />
    </div>
  );
}
