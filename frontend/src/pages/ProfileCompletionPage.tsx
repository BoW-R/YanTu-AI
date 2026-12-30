/* 老用户学籍补齐页：未补齐学号/学院/专业/姓名的已登录账号在此完成补录后才能继续使用业务页面。
   补齐前仍可使用“修改密码”和“退出登录”；页面不显示业务侧栏导航。 */
import { useEffect, useState, type FormEvent } from 'react';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import { ApiError } from '../api/client';
import AccountModal from '../components/AccountModal';
import { useAuth } from '../context/AuthContext';
import { safeInternalPath } from '../utils/url';
import { STUDENT_FIELD_LABELS, validateStudentProfileFields } from '../utils/studentProfileValidation';

/** 补齐学籍信息页面组件：回填已有字段，提交 `/auth/complete-profile` 后返回来源页或首页。 */
export default function ProfileCompletionPage() {
  const { token, loading, user, completeProfile, logout } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [studentNo, setStudentNo] = useState('');
  const [college, setCollege] = useState('');
  const [major, setMajor] = useState('');
  const [fullName, setFullName] = useState('');
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);

  const rawFrom = (location.state as { from?: string } | null)?.from;
  const safeFrom = safeInternalPath(rawFrom, '/');
  const target = safeFrom === '/complete-profile' || safeFrom === '/login' ? '/' : safeFrom;

  useEffect(() => {
    document.title = '补齐学籍信息 · 研途智策';
  }, []);

  // 登录态恢复后回填后端返回的已有学籍字段，避免覆盖用户已输入内容
  useEffect(() => {
    if (!user) return;
    setStudentNo((prev) => prev || user.student_no || '');
    setCollege((prev) => prev || user.college || '');
    setMajor((prev) => prev || user.major || '');
    setFullName((prev) => prev || user.full_name || '');
  }, [user]);

  if (loading) {
    return <div className="page-loading">正在加载登录状态…</div>;
  }
  if (!token) {
    return (
      <Navigate
        to="/login"
        replace
        state={{ from: location.pathname + location.search }}
      />
    );
  }
  if (user && user.requires_profile_completion !== true) {
    return <Navigate to={target} replace />;
  }

  const missingFields = user?.missing_required_fields || [];

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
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
    setSubmitting(true);
    try {
      await completeProfile({
        student_no: studentNo.trim(),
        full_name: fullName.trim(),
        college: college.trim(),
        major: major.trim(),
      });
      navigate(target, { replace: true });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '补齐学籍失败，请稍后重试');
    } finally {
      setSubmitting(false);
    }
  };

  const handleLogout = () => {
    logout();
    navigate('/login', { replace: true });
  };

  return (
    <div className="auth-page profile-completion-page">
      <div className="auth-aurora" aria-hidden="true">
        <span className="aurora-orb aurora-orb-1" />
        <span className="aurora-orb aurora-orb-2" />
        <span className="aurora-orb aurora-orb-3" />
        <span className="aurora-grid" />
      </div>
      <div className="auth-card profile-completion-card">
        <div className="auth-brand">
          <span className="brand-logo">研</span>
          <div>
            <h1>补齐学籍信息</h1>
            <p>为持续使用研途智策，请先补全学号、学院、专业、姓名</p>
          </div>
        </div>
        <p className="muted small profile-completion-account">
          当前登录账号：<strong>{user?.username || '—'}</strong>
        </p>
        {missingFields.length > 0 && (
          <div className="alert alert-info" role="status">
            待补齐字段：{missingFields.map((key) => STUDENT_FIELD_LABELS[key] || key).join('、')}
          </div>
        )}
        <form className="form-stack" onSubmit={handleSubmit}>
          <label className="field">
            <span>
              学号{missingFields.includes('student_no') && <em className="profile-missing-tag">待补齐</em>}
            </span>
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
            <span>
              学院{missingFields.includes('college') && <em className="profile-missing-tag">待补齐</em>}
            </span>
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
            <span>
              专业{missingFields.includes('major') && <em className="profile-missing-tag">待补齐</em>}
            </span>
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
            <span>
              姓名{missingFields.includes('full_name') && <em className="profile-missing-tag">待补齐</em>}
            </span>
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
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          <button className="btn btn-primary btn-block" type="submit" disabled={submitting}>
            {submitting ? '正在提交…' : '提交并继续使用'}
          </button>
        </form>
        <div className="inline-actions profile-completion-actions">
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setAccountOpen(true)}>
            修改密码
          </button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={handleLogout}>
            退出登录
          </button>
        </div>
      </div>
      <AccountModal
        open={accountOpen}
        variant="student"
        username={user?.username}
        createdAt={user?.created_at}
        studentInfo={{
          student_no: user?.student_no,
          full_name: user?.full_name,
          college: user?.college,
          major: user?.major,
        }}
        onClose={() => setAccountOpen(false)}
      />
    </div>
  );
}
