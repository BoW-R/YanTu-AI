/* 运营控制台登录页：管理员独立身份表单（与学生登录互不共用 token），
   登录成功跳转控制台首页，失败时展示面向使用者的中文错误提示。 */
import { useEffect, useState, type FormEvent } from 'react';
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom';
import { ApiError } from '../../api/client';
import { useAdminAuth } from '../../context/AdminAuthContext';
import { safeInternalPath } from '../../utils/url';

/** 管理员登录组件：提交用户名与密码，错误时展示中文原因，已登录自动重定向到控制台。 */
export default function AdminLogin() {
  const { token, login } = useAdminAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const from = safeInternalPath((location.state as { from?: string } | null)?.from, '/admin');

  useEffect(() => {
    document.title = '运营控制台登录 · 研途智策';
  }, []);

  if (token) {
    return <Navigate to={from} replace />;
  }

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setSubmitting(true);
    try {
      await login(username.trim(), password);
      navigate(from, { replace: true });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '登录失败，请稍后重试');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="auth-page auth-page-admin">
      <div className="auth-aurora" aria-hidden="true">
        <span className="aurora-orb aurora-orb-1" />
        <span className="aurora-orb aurora-orb-2" />
        <span className="aurora-orb aurora-orb-3" />
        <span className="aurora-grid" />
      </div>
      <aside className="auth-showcase auth-showcase-admin" aria-hidden="true">
        <span className="auth-showcase-kicker">YanTu Admin · 运营控制台</span>
        <h2>知识库、数据源与发布记录统一管理</h2>
        <p>管理员独立身份认证，与学生的学习空间隔离；凭证仅显示配置状态，关键操作全程审计留痕。</p>
        <div className="auth-showcase-points">
          <span>独立鉴权边界</span>
          <span>凭证脱敏展示</span>
          <span>操作审计记录</span>
        </div>
        <div className="auth-showcase-rings" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
      </aside>
      <div className="auth-card admin-login-card">
        <div className="auth-brand">
          <span className="brand-logo">运</span>
          <div>
            <h1>运营控制台</h1>
            <p>研途智策 · 管理员登录</p>
          </div>
        </div>
        <form onSubmit={handleSubmit} className="form-stack">
          <label className="field">
            <span>管理员用户名</span>
            <input
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="username"
              required
              aria-label="管理员用户名"
            />
          </label>
          <label className="field">
            <span>管理员密码</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              required
              aria-label="管理员密码"
            />
          </label>
          {error && (
            <div className="alert alert-error" role="alert">
              {error}
            </div>
          )}
          <button className="btn btn-primary btn-block" type="submit" disabled={submitting}>
            {submitting ? '登录中…' : '登录运营控制台'}
          </button>
        </form>
        <p className="auth-note">
          <Link to="/login">返回学生登录页</Link>
        </p>
      </div>
    </div>
  );
}
