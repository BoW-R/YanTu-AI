/* 学生端与运营控制台共享账户弹窗：展示账户信息并修改密码；不展示密码哈希、令牌或任何敏感凭证，
   不把输入写入 localStorage 或 URL；管理员改密使用 skipAuthRedirect 避免当前密码错误时被登出。 */
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { formatLocalDateTime } from '../utils/time';
import { adminFetch } from '../api/adminClient';
import { ApiError, postJson } from '../api/client';

export interface StudentAccountInfo {
  student_no?: string | null;
  full_name?: string | null;
  college?: string | null;
  major?: string | null;
}

interface AdminAccountInfo {
  username?: string;
  role?: string;
  is_active?: boolean;
  created_at?: string | null;
  last_login_at?: string | null;
}

interface AccountModalProps {
  open: boolean;
  variant: 'student' | 'admin';
  username?: string | null;
  createdAt?: string | null;
  admin?: AdminAccountInfo | null;
  studentInfo?: StudentAccountInfo | null;
  onClose: () => void;
}

function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalDateTime(value);
}

/** 账户信息与修改密码弹窗。 */
export default function AccountModal({
  open,
  variant,
  username,
  createdAt,
  admin,
  studentInfo,
  onClose,
}: AccountModalProps) {
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const resetForm = useCallback(() => {
    setCurrentPassword('');
    setNewPassword('');
    setConfirmPassword('');
    setSubmitting(false);
    setError('');
    setSuccess('');
  }, []);

  const handleClose = useCallback(() => {
    resetForm();
    onClose();
  }, [onClose, resetForm]);

  useEffect(() => {
    if (!open) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') handleClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, handleClose]);

  useEffect(() => {
    if (!open) resetForm();
  }, [open, resetForm]);

  if (!open) return null;

  const isAdmin = variant === 'admin';
  const displayName = isAdmin ? admin?.username || username || '' : username || '';
  const minLength = isAdmin ? 12 : 8;
  const typeLabel = isAdmin ? '管理员' : '学生';

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setSuccess('');
    if (!currentPassword) {
      setError('请输入当前密码');
      return;
    }
    if (newPassword.length < minLength || newPassword.length > 128) {
      setError(`新密码长度需为 ${minLength}-128 位`);
      return;
    }
    if (newPassword !== confirmPassword) {
      setError('两次输入的新密码不一致');
      return;
    }
    setSubmitting(true);
    try {
      if (isAdmin) {
        await adminFetch(
          '/admin/auth/change-password',
          {
            method: 'POST',
            body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
          },
          { skipAuthRedirect: true },
        );
      } else {
        await postJson('/auth/change-password', {
          current_password: currentPassword,
          new_password: newPassword,
        });
      }
      setCurrentPassword('');
      setNewPassword('');
      setConfirmPassword('');
      setSuccess(isAdmin ? '管理员密码已修改' : '密码已修改');
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '修改密码失败，请稍后重试');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="account-modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) handleClose();
      }}
    >
      <div
        className="account-modal card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="account-modal-title"
      >
        <div className="account-modal-head">
          <h2 id="account-modal-title">账户信息</h2>
          <button type="button" className="btn btn-ghost btn-sm" onClick={handleClose}>
            关闭
          </button>
        </div>

        <dl className="account-info-list">
          <div>
            <dt>用户名</dt>
            <dd>{displayName || '—'}</dd>
          </div>
          {!isAdmin && (
            <>
              <div>
                <dt>学号</dt>
                <dd>{studentInfo?.student_no || '—'}</dd>
              </div>
              <div>
                <dt>姓名</dt>
                <dd>{studentInfo?.full_name || '—'}</dd>
              </div>
              <div>
                <dt>学院</dt>
                <dd>{studentInfo?.college || '—'}</dd>
              </div>
              <div>
                <dt>专业</dt>
                <dd>{studentInfo?.major || '—'}</dd>
              </div>
            </>
          )}
          <div>
            <dt>账号类型</dt>
            <dd>{typeLabel}</dd>
          </div>
          {isAdmin ? (
            <>
              <div>
                <dt>角色</dt>
                <dd>{admin?.role || 'admin'}</dd>
              </div>
              <div>
                <dt>账号状态</dt>
                <dd>{admin?.is_active === false ? '已停用' : '启用'}</dd>
              </div>
              <div>
                <dt>最近登录</dt>
                <dd>{formatTime(admin?.last_login_at)}</dd>
              </div>
            </>
          ) : (
            <div>
              <dt>注册时间</dt>
              <dd>{formatTime(createdAt)}</dd>
            </div>
          )}
        </dl>

        <form className="form-stack account-password-form" onSubmit={handleSubmit} aria-label="修改密码">
          <h3>修改密码</h3>
          <label className="field">
            <span>当前密码</span>
            <input
              type="password"
              autoComplete="current-password"
              value={currentPassword}
              onChange={(event) => setCurrentPassword(event.target.value)}
            />
          </label>
          <label className="field">
            <span>新密码</span>
            <input
              type="password"
              autoComplete="new-password"
              value={newPassword}
              onChange={(event) => setNewPassword(event.target.value)}
              placeholder={`至少 ${minLength} 位`}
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
          {error && (
            <div className="alert alert-error" role="alert">
              {error}
            </div>
          )}
          {success && (
            <div className="alert alert-success" role="status">
              {success}
            </div>
          )}
          <div className="inline-actions">
            <button type="submit" className="btn btn-primary btn-sm" disabled={submitting}>
              {submitting ? '正在提交…' : '修改密码'}
            </button>
          </div>
          <p className="muted small">密码仅发送到后端并保存为不可逆哈希，不会写入浏览器存储或链接。</p>
        </form>
      </div>
    </div>
  );
}
