/* 应用外壳布局：左侧全局导航（知识库中心已并入私人评价链接，保留保研定位、反馈与关于入口）、
   侧栏底部账户区（打开唯一账户信息/修改密码弹窗）与退出登录，右侧渲染子路由页面。 */
import { useState } from 'react';
import { NavLink, Outlet, useNavigate } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import AccountFooter from './AccountFooter';
import AccountModal from './AccountModal';
import Icon, { type IconName } from './Icon';

/** 左侧导航项：与 App.tsx 路由一一对应（首页、对话、档案、进度、五项服务、
 * 知识库中心（含私人评价链接）、保研定位、反馈与关于入口）。 */
const NAV_ITEMS: { to: string; label: string; icon: IconName; end?: boolean }[] = [
  { to: '/', label: '首页', icon: 'home', end: true },
  { to: '/chat', label: '智能对话', icon: 'chat' },
  { to: '/profile', label: '个人背景档案', icon: 'profile' },
  { to: '/progress', label: '我的保研进度', icon: 'progress' },
  { to: '/policy', label: '苏大政策咨询', icon: 'policy' },
  { to: '/positioning', label: '院校智能定位', icon: 'positioning' },
  { to: '/admissions', label: '夏令营/预推免', icon: 'admissions' },
  { to: '/mentors', label: '寻找目标导师', icon: 'mentors' },
  { to: '/email', label: '导师套磁辅导', icon: 'email' },
  { to: '/knowledge', label: '知识库中心', icon: 'knowledge' },
  { to: '/vote-explore', label: '保研定位', icon: 'explore' },
  { to: '/feedback', label: '反馈', icon: 'feedback' },
  { to: '/about', label: '关于', icon: 'about' },
];

/** 全局页面外壳：展示品牌、导航、当前用户名与退出按钮，并通过 Outlet 渲染当前页面。 */
export default function Layout() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const [accountOpen, setAccountOpen] = useState(false);

  const handleLogout = () => {
    logout();
    navigate('/login', { replace: true });
  };

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="sidebar-decor" aria-hidden="true" />
        <div className="brand">
          <span className="brand-logo">研</span>
          <div>
            <div className="brand-title">研途智策</div>
            <div className="brand-sub">YanTu AI · 保研规划</div>
          </div>
        </div>
        <nav className="nav">
          {NAV_ITEMS.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
            >
              <span className="nav-icon" aria-hidden="true">
                <Icon name={item.icon} />
              </span>
              <span className="nav-label">{item.label}</span>
            </NavLink>
          ))}
        </nav>
        <AccountFooter
          username={user?.username}
          onLogout={handleLogout}
          role="学生"
          onOpenAccount={() => setAccountOpen(true)}
        />
      </aside>
      <main className="main-content">
        <div className="main-decor" aria-hidden="true" />
        <Outlet />
      </main>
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
