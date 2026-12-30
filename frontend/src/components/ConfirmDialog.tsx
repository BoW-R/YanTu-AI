/* 确认对话框组件：用于删除/下架等不可逆操作前的二次确认，支持加载态与取消。 */
interface Props {
  open: boolean;
  title: string;
  message: string;
  confirmText?: string;
  onConfirm: () => void;
  onCancel: () => void;
  busy?: boolean;
}

/** 模态确认框：仅在 open 时渲染；点击遮罩或取消按钮关闭，可用于软下架/删除操作确认。 */
export default function ConfirmDialog({ open, title, message, confirmText = '确认', onConfirm, onCancel, busy }: Props) {
  if (!open) return null;
  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label={title}>
      <div className="modal-card">
        <h3>{title}</h3>
        <p>{message}</p>
        <div className="inline-actions">
          <button className="btn btn-primary btn-sm" onClick={onConfirm} disabled={busy}>
            {busy ? '处理中…' : confirmText}
          </button>
          <button className="btn btn-ghost btn-sm" onClick={onCancel} disabled={busy}>
            取消
          </button>
        </div>
      </div>
    </div>
  );
}
