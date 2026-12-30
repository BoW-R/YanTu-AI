/* 登录/注册页：同一表单切换登录与注册模式；注册需填写学号、学院、专业、姓名、用户名与密码。
   已登录用户访问时：学籍未补齐跳转 /complete-profile，否则重定向回来源页或首页。 */
import { useEffect, useState, type FormEvent } from 'react';
import { Navigate, Link, useLocation, useNavigate } from 'react-router-dom';
import { ApiError } from '../api/client';
import type { User } from '../api/types';
import { useAuth } from '../context/AuthContext';
import { safeInternalPath } from '../utils/url';
import { validateStudentProfileFields } from '../utils/studentProfileValidation';

/** 登录/注册页面组件：管理模式切换与表单状态，提交后保存 token 并跳回来源页或首页。 */
export default function Login() {
  const { token, loading, user, login, register } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [studentNo, setStudentNo] = useState('');
  const [college, setCollege] = useState('');
  const [major, setMajor] = useState('');
  const [fullName, setFullName] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const from = safeInternalPath((location.state as { from?: string } | null)?.from, '/');

  useEffect(() => {
    document.title = '登录 · 研途智策';
  }, []);

  // 已登录用户不再展示登录页：学籍待补齐进入补录页，其余跳回受保护页
  if (token && loading) {
    return <div className="page-loading">正在加载登录状态…</div>;
  }
  if (token) {
    if (user?.requires_profile_completion === true) {
      return <Navigate to="/complete-profile" replace state={{ from }} />;
    }
    return <Navigate to={from} replace />;
  }

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    let nextUser: User | null = null;
    if (mode === 'register') {
      const validationError = validateStudentProfileFields({
        student_no: studentNo,
        college,
        major,
        full_name: fullName,
      });
      if (validationError) {
        setError(validationError);
        return;
      }
      if (password.length < 8) {
        setError('密码长度至少 8 位');
        return;
      }
    }
    setSubmitting(true);
    try {
      if (mode === 'login') {
        nextUser = await login(username.trim(), password);
      } else {
        nextUser = await register({
          username: username.trim(),
          password,
          student_no: studentNo.trim(),
          college: college.trim(),
          major: major.trim(),
          full_name: fullName.trim(),
        });
      }
      if (nextUser?.requires_profile_completion === true) {
        navigate('/complete-profile', { replace: true, state: { from } });
      } else {
        navigate(from, { replace: true });
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '操作失败，请稍后重试');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="auth-page">
      <div className="auth-aurora" aria-hidden="true">
        <span className="aurora-orb aurora-orb-1" />
        <span className="aurora-orb aurora-orb-2" />
        <span className="aurora-orb aurora-orb-3" />
        <span className="aurora-grid" />
      </div>
      <aside className="auth-showcase" aria-hidden="true">
        <span className="auth-showcase-kicker">YanTu AI · 保研规划</span>
        <h2>把保研准备，拆解成清晰的每一步</h2>
        <p>背景评估、推免政策、院校定位、夏令营信息、导师匹配与套磁草稿，一站式整理你的保研路径。</p>
        <div className="auth-showcase-points">
          <span>官方来源可追溯</span>
          <span>多源信息整理</span>
          <span>进度持续追踪</span>
        </div>
        <div className="auth-showcase-rings" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
      </aside>
      <div className="auth-card">
        <div className="auth-brand">
          <span className="brand-logo">研</span>
          <div>
            <h1>研途智策</h1>
            <p>YanTu AI · 你的 AI 保研规划师</p>
          </div>
        </div>
        <div className="auth-tabs">
          <button className={mode === 'login' ? 'active' : ''} onClick={() => { setMode('login'); setError(''); }} type="button">
            登录
          </button>
          <button className={mode === 'register' ? 'active' : ''} onClick={() => { setMode('register'); setError(''); }} type="button">
            注册
          </button>
        </div>
        <form onSubmit={handleSubmit} className="form-stack">
          {mode === 'register' && (
            <>
              <label className="field">
                <span>学号</span>
                <input
                  name="student_no"
                  value={studentNo}
                  onChange={(e) => setStudentNo(e.target.value)}
                  placeholder="4-24 位字母或数字，例如 20260001"
                  autoComplete="off"
                  maxLength={24}
                  required
                />
              </label>
              <label className="field">
                <span>学院</span>
                <input
                  name="college"
                  value={college}
                  onChange={(e) => setCollege(e.target.value)}
                  placeholder="请填写学院全称，例如 计算机科学与技术学院"
                  autoComplete="organization"
                  maxLength={64}
                  required
                />
              </label>
              <label className="field">
                <span>专业</span>
                <input
                  name="major"
                  value={major}
                  onChange={(e) => setMajor(e.target.value)}
                  placeholder="请填写专业全称，例如 计算机科学与技术"
                  autoComplete="off"
                  maxLength={64}
                  required
                />
              </label>
              <label className="field">
                <span>姓名</span>
                <input
                  name="full_name"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="请填写真实姓名"
                  autoComplete="name"
                  maxLength={32}
                  required
                />
              </label>
            </>
          )}
          <label className="field">
            <span>用户名</span>
            <input
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="1-32 个字符，不能为空"
              autoComplete="username"
              required
              minLength={1}
              maxLength={32}
            />
          </label>
          <label className="field">
            <span>密码</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="至少 8 位"
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              required
              minLength={mode === 'register' ? 8 : 1}
            />
          </label>
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          <button className="btn btn-primary btn-block" type="submit" disabled={submitting}>
            {submitting ? '请稍候…' : mode === 'login' ? '登录' : '注册并开始规划'}
          </button>
        </form>
        {/* 运营控制台入口：独立管理员身份与 token，不暴露学生数据 */}
        <p className="auth-note">
          <Link to="/admin/login">运营控制台（管理员入口）</Link>
        </p>
      </div>
    </div>
  );
}
