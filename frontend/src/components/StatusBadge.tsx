/* 通用状态徽标组件：将同步状态/发布状态/展示状态等英文枚举映射为中文标签并展示。 */
const STATUS_LABELS: Record<string, string> = {
  success: '成功',
  failed: '失败',
  partial: '部分成功',
  skipped: '已跳过',
  running: '进行中',
  never: '从未同步',
  visible: '展示中',
  hidden: '已隐藏',
  offline: '已下架',
  draft: '草稿待确认',
  manual_pending: '待人工发布（未自动提交）',
  submitted: '提交中',
  succeeded: '发布成功',
  recorded_manual: '已记录人工回执',
  manual: '手动触发',
  scheduled: '定时任务',
  retry: '重试',
};

/** 状态徽标：未知状态原样展示，提供统一颜色类名便于样式区分。 */
export default function StatusBadge({ status, label }: { status: string; label?: string }) {
  const text = label || STATUS_LABELS[status] || status;
  return (
    <span className={`status-badge status-badge-${status}`} data-status={status}>
      {text}
    </span>
  );
}
