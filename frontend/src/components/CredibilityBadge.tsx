/* 通用鉴权与可信度组件：CredibilityBadge 展示五类可信度中文标记（与后端映射一致），
   AuthGuard 负责登录态加载与未登录重定向。 */
import { Navigate, Outlet, useLocation } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';

/** 五类可信度代码到中文标记的映射，必须与后端 services/credibility.py 保持一致。 */
export const CREDIBILITY_LABELS: Record<string, string> = {
  official_verified: '【官方已核验】',
  historical_reference: '【历史数据，仅供参考】',
  pending_verification: '【待核验】',
  ai_suggestion: '【AI分析建议】',
  missing_info: '【信息暂缺】',
};

interface Props {
  credibility?: string | null;
  label?: string | null;
  className?: string;
}

/** 展示可信度徽章：优先使用后端返回的 label（如带“非当年，历史参考”后缀），
 * 缺失时按代码映射，未知代码兜底为【待核验】。
 */
export default function CredibilityBadge({ credibility, label, className = '' }: Props) {
  const code = credibility || 'pending_verification';
  const text = label || CREDIBILITY_LABELS[code] || '【待核验】';
  return (
    <span className={`badge badge-${code} ${className}`.trim()} data-credibility={code}>
      {text}
    </span>
  );
}

/** 路由保护组件：加载登录态期间显示占位，无 token 时重定向到 /login 并记录来源，
 * 已登录但学籍四字段未补齐时强制跳转 /complete-profile，补齐后正常渲染子路由（Outlet）。
 */
export function AuthGuard() {
  const { token, loading, user } = useAuth();
  const location = useLocation();
  if (loading) {
    return <div className="page-loading">正在加载登录状态…</div>;
  }
  if (!token) {
    return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  }
  if (user?.requires_profile_completion === true) {
    return (
      <Navigate
        to="/complete-profile"
        replace
        state={{ from: location.pathname + location.search }}
      />
    );
  }
  return <Outlet />;
}
