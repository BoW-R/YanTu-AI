/* 运营控制台外壳组件：独立侧栏导航（概览、监控、用户分析、知识条目、私人评价链接、数据源、同步任务、
   发布记录、运行配置、审计日志、反馈管理与关于管理），当前管理员与退出按钮，
   以及 AdminGuard 权限守卫（未登录访问 /admin/* 重定向 /admin/login）。 */
import { useState } from 'react';
import { NavLink, Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useAdminAuth } from '../context/AdminAuthContext';
import AccountFooter from './AccountFooter';
import AccountModal from './AccountModal';
import Icon, { type IconName } from './Icon';

interface AdminNavItem {
  to: string;
  label: string;
  icon: IconName;
  end?: boolean;
}

/** 控制台侧栏导航分组：仅展示层分组，14 项路由与 App.tsx 中 /admin 子路由一一对应。 */
const ADMIN_NAV_GROUPS: { title: string; items: AdminNavItem[] }[] = [
  {
    title: '总览',
    items: [
      { to: '/admin', label: '概览', icon: 'overview', end: true },
      { to: '/admin/monitor', label: '监控', icon: 'monitor' },
      { to: '/admin/user-analysis', label: '用户分析', icon: 'userAnalysis' },
    ],
  },
  {
    title: '内容与同步',
    items: [
      { to: '/admin/knowledge', label: '知识条目', icon: 'knowledge' },
      { to: '/admin/links', label: '导师评价', icon: 'links' },
      { to: '/admin/departments', label: '院校评价', icon: 'departments' },
      { to: '/admin/experience-analysis', label: '经验分析', icon: 'experience' },
      { to: '/admin/sources', label: '数据源配置', icon: 'sources' },
      { to: '/admin/sync', label: '信息更新', icon: 'sync' },
    ],
  },
  {
    title: '平台治理',
    items: [
      { to: '/admin/publish', label: '定位投稿记录', icon: 'publish' },
      { to: '/admin/config', label: '运行配置', icon: 'settings' },
      { to: '/admin/audit', label: '审计日志', icon: 'audit' },
    ],
  },
  {
    title: '站点运营',
    items: [
      { to: '/admin/feedback', label: '反馈管理', icon: 'feedback' },
      { to: '/admin/about', label: '关于管理', icon: 'about' },
    ],
  },
];

/** 管理员路由守卫：加载登录态期间显示占位；无管理员 token 时重定向到 /admin/login 并记录来源。 */
export function AdminGuard() {
  const { token, loading } = useAdminAuth();
  const location = useLocation();
  if (loading) {
    return <div className="page-loading">正在校验管理员登录状态…</div>;
  }
  if (!token) {
    return <Navigate to="/admin/login" replace state={{ from: location.pathname + location.search }} />;
  }
  return <Outlet />;
}

/** 管理控制台布局：左侧导航与管理员信息，右侧渲染子路由页面。 */
export default function AdminLayout() {
  const { admin, logout } = useAdminAuth();
  const navigate = useNavigate();
  const [accountOpen, setAccountOpen] = useState(false);
  const handleLogout = () => {
    logout();
    navigate('/admin/login', { replace: true });
  };
  return (
    <div className="admin-shell">
      <aside className="admin-sidebar">
        <div className="sidebar-decor sidebar-decor-admin" aria-hidden="true" />
        <div className="brand">
          <span className="brand-logo">运</span>
          <div>
            <div className="brand-title">运营控制台</div>
            <div className="brand-sub">研途智策 · 管理员</div>
          </div>
        </div>
        <nav className="admin-nav" aria-label="控制台导航">
          {ADMIN_NAV_GROUPS.map((group) => (
            <div className="admin-nav-group" key={group.title}>
              <div className="admin-nav-group-title">{group.title}</div>
              {group.items.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.end}
                  className={({ isActive }) => `admin-nav-item ${isActive ? 'active' : ''}`}
                >
                  <span className="nav-icon" aria-hidden="true">
                    <Icon name={item.icon} />
                  </span>
                  <span className="nav-label">{item.label}</span>
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
        <AccountFooter
          username={admin?.username}
          onLogout={handleLogout}
          role="管理员"
          onOpenAccount={() => setAccountOpen(true)}
        />
      </aside>
      <main className="admin-main">
        <div className="main-decor" aria-hidden="true" />
        <Outlet />
      </main>
      <AccountModal
        open={accountOpen}
        variant="admin"
        username={admin?.username}
        admin={admin}
        onClose={() => setAccountOpen(false)}
      />
    </div>
  );
}
