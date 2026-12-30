/* 学生一次性密码重置对话框：支持自动生成强密码或管理员手动设定；
   新密码仅在当次响应显示一次，关闭后清空；不写入 localStorage 或 URL，不渲染图片。 */
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { adminPost } from '../api/adminClient';
import { ApiError } from '../api/client';

interface ResetUser {
  id: string;
  username: string;
}

interface ResetResult {
  ok: boolean;
  user_id: string;
  username: string;
  temporary_password: string;
  notice: string;
}

interface StudentResetDialogProps {
  open: boolean;
  user: ResetUser | null;
  onClose: () => void;
  onResetSuccess?: () => void;
}

/** 一次性密码重置弹窗。 */
export default function StudentResetDialog({ open, user, onClose, onResetSuccess }: StudentResetDialogProps) {
  const [mode, setMode] = useState<'generate' | 'manual'>('generate');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<ResetResult | null>(null);
  const [copyHint, setCopyHint] = useState('');

  const resetAll = useCallback(() => {
    setMode('generate');
    setNewPassword('');
    setConfirmPassword('');
    setSubmitting(false);
    setError('');
    setResult(null);
    setCopyHint('');
  }, []);

  const handleClose = useCallback(() => {
    resetAll();
    onClose();
  }, [onClose, resetAll]);

  useEffect(() => {
    if (!open) resetAll();
  }, [open, resetAll]);

  useEffect(() => {
    if (!open) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') handleClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, handleClose]);

  if (!open || !user) return null;

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    if (mode === 'manual') {
      if (newPassword.length < 8 || newPassword.length > 128) {
        setError('手动设定的新密码长度需为 8-128 位');
        return;
      }
      if (newPassword !== confirmPassword) {
        setError('两次输入的新密码不一致');
        return;
      }
    }
    setSubmitting(true);
    try {
      const res = await adminPost<ResetResult>(`/admin/students/${user.id}/reset-password`, {
        mode,
        new_password: mode === 'manual' ? newPassword : null,
      });
      setResult(res);
      setNewPassword('');
      setConfirmPassword('');
      setCopyHint('');
      onResetSuccess?.();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '密码重置失败，请稍后重试');
    } finally {
      setSubmitting(false);
    }
  };

  const handleCopy = async () => {
    if (!result?.temporary_password) return;
    setCopyHint('');
    try {
      if (!navigator.clipboard?.writeText) throw new Error('clipboard_unavailable');
      await navigator.clipboard.writeText(result.temporary_password);
      setCopyHint('已复制新密码');
    } catch {
      setCopyHint('浏览器不允许自动复制，请手动选择上方密码文本复制。');
    }
  };

  return (
    <div
      className="account-modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) handleClose();
      }}
    >
      <div className="account-modal card reset-dialog" role="dialog" aria-modal="true" aria-labelledby="reset-dialog-title">
        <div className="account-modal-head">
          <h2 id="reset-dialog-title">重置学生密码</h2>
          <button type="button" className="btn btn-ghost btn-sm" onClick={handleClose}>
            关闭
          </button>
        </div>

        {!result ? (
          <form className="form-stack" onSubmit={handleSubmit} aria-label="重置学生密码表单">
            <p className="muted small">
              账号：<strong>{user.username}</strong>。系统只保存不可逆哈希，无法查看原密码，只能重置为新密码；
              新密码仅在提交成功后的本次界面中显示一次。
            </p>
            <fieldset className="reset-mode-group">
              <legend>重置方式</legend>
              <label className="inline-check">
                <input
                  type="radio"
                  name="reset-mode"
                  value="generate"
                  checked={mode === 'generate'}
                  onChange={() => setMode('generate')}
                />
                自动生成强密码
              </label>
              <label className="inline-check">
                <input
                  type="radio"
                  name="reset-mode"
                  value="manual"
                  checked={mode === 'manual'}
                  onChange={() => setMode('manual')}
                />
                管理员手动设定
              </label>
            </fieldset>
            {mode === 'manual' && (
              <>
                <label className="field">
                  <span>新密码</span>
                  <input
                    type="password"
                    autoComplete="new-password"
                    value={newPassword}
                    onChange={(event) => setNewPassword(event.target.value)}
                    placeholder="8-128 位"
                  />
                </label>
                <label className="field">
                  <span>确认新密码</span>
                  <input
                    type="password"
                    autoComplete="new-password"
                    value={confirmPassword}
                    onChange={(event) => setConfirmPassword(event.target.value)}
                  />
                </label>
              </>
            )}
            <div className="alert alert-warning">
              旧密码将在重置后立即失效；新密码只显示一次，请通过安全渠道转交学生。
            </div>
            {error && (
              <div className="alert alert-error" role="alert">
                {error}
              </div>
            )}
            <div className="inline-actions">
              <button type="submit" className="btn btn-primary btn-sm" disabled={submitting}>
                {submitting ? '正在重置…' : '确认重置密码'}
              </button>
            </div>
          </form>
        ) : (
          <div className="form-stack reset-result">
            <div className="alert alert-success" role="status">
              已为账号 <strong>{result.username}</strong> 重置密码。新密码仅在本次显示，关闭后无法再次查看。
            </div>
            <div className="reset-password-box">
              <span className="muted small">一次性新密码</span>
              <code className="reset-password-value">{result.temporary_password}</code>
            </div>
            <p className="muted small">{result.notice}</p>
            {copyHint && <div className="alert alert-info">{copyHint}</div>}
            <div className="inline-actions">
              <button type="button" className="btn btn-primary btn-sm" onClick={() => void handleCopy()}>
                复制密码
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={handleClose}>
                我已保存，关闭
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
