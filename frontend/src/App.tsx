/* 路由表：/login 公开学生登录（默认访问入口）；业务页面（首页、对话、档案、进度、五项服务、知识库、精选链接、保研定位、反馈、关于）
   由 AuthGuard 保护；/admin/login 为公开管理员登录，/admin/* 由 AdminGuard + AdminLayout 保护（独立管理员 token）；
   未知路径兜底重定向到首页。 */
import { Navigate, Route, Routes } from 'react-router-dom';
import Layout from './components/Layout';
import { AuthGuard } from './components/CredibilityBadge';
import AdminLayout, { AdminGuard } from './components/AdminLayout';
import About from './pages/About';
import Admissions from './pages/Admissions';
import Chat from './pages/Chat';
import Email from './pages/Email';
import Feedback from './pages/Feedback';
import HelpPublish from './pages/HelpPublish';
import Home from './pages/Home';
import KnowledgeHub from './pages/KnowledgeHub';
import Login from './pages/Login';
import Mentors from './pages/Mentors';
import Policy from './pages/Policy';
import Positioning from './pages/Positioning';
import PositioningHub from './pages/PositioningHub';
import Profile from './pages/Profile';
import ProfileCompletionPage from './pages/ProfileCompletionPage';
import Progress from './pages/Progress';
import AdminAbout from './pages/admin/AdminAbout';
import AdminAudit from './pages/admin/AdminAudit';
import AdminDepartmentReviews from './pages/admin/AdminDepartmentReviews';
import AdminExperienceAnalysis from './pages/admin/AdminExperienceAnalysis';
import AdminFeedback from './pages/admin/AdminFeedback';
import AdminKnowledge from './pages/admin/AdminKnowledge';
import AdminLinks from './pages/admin/AdminLinks';
import AdminLogin from './pages/admin/AdminLogin';
import AdminMonitor from './pages/admin/AdminMonitor';
import AdminOverview from './pages/admin/AdminOverview';
import AdminPublish from './pages/admin/AdminPublish';
import AdminRuntimeConfig from './pages/admin/AdminRuntimeConfig';
import AdminSources from './pages/admin/AdminSources';
import AdminSync from './pages/admin/AdminSync';
import AdminUserAnalysis from './pages/admin/AdminUserAnalysis';
import VoteExplore from './pages/VoteExplore';
import VoteExploreDetail from './pages/VoteExploreDetail';

/** 应用路由表：学生登录页 + AuthGuard 保护的业务页面 + 独立的运营控制台路由 + 未知路径兜底。 */
export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      {/* 老用户学籍补齐页：独立于业务外壳，未补齐账号由 AuthGuard 引导至此 */}
      <Route path="/complete-profile" element={<ProfileCompletionPage />} />
      <Route element={<AuthGuard />}>
        <Route element={<Layout />}>
          <Route path="/" element={<Home />} />
          <Route path="/chat" element={<Chat />} />
          <Route path="/chat/:id" element={<Chat />} />
          <Route path="/profile" element={<Profile />} />
          <Route path="/progress" element={<Progress />} />
          <Route path="/policy" element={<Policy />} />
          <Route path="/positioning" element={<Positioning />} />
          <Route path="/admissions" element={<Admissions />} />
          <Route path="/mentors" element={<Mentors />} />
          <Route path="/email" element={<Email />} />
          {/* 知识库中心统一入口（原精选链接并入评价视图）；旧 /links 路由兼容重定向 */}
          <Route path="/knowledge" element={<KnowledgeHub />} />
          <Route path="/links" element={<Navigate to="/knowledge?tab=reviews" replace />} />
          {/* 保研定位为页内模式页面，旧 /help-publish 路由重定向到保研定位 */}
          <Route path="/help-publish" element={<Navigate to="/vote-explore" replace />} />
          <Route path="/vote-explore" element={<PositioningHub />} />
          <Route path="/vote-explore/:id" element={<VoteExploreDetail />} />
          {/* 本轮新增：学生反馈与关于页 */}
          <Route path="/feedback" element={<Feedback />} />
          <Route path="/about" element={<About />} />
        </Route>
      </Route>
      {/* 运营控制台：独立管理员登录与权限守卫，不依赖学生登录态 */}
      <Route path="/admin/login" element={<AdminLogin />} />
      <Route path="/admin" element={<AdminGuard />}>
        <Route element={<AdminLayout />}>
          <Route index element={<AdminOverview />} />
          <Route path="monitor" element={<AdminMonitor />} />
          <Route path="user-analysis" element={<AdminUserAnalysis />} />
          <Route path="knowledge" element={<AdminKnowledge />} />
          <Route path="links" element={<AdminLinks />} />
          <Route path="departments" element={<AdminDepartmentReviews />} />
          <Route path="experience-analysis" element={<AdminExperienceAnalysis />} />
          <Route path="sources" element={<AdminSources />} />
          <Route path="sync" element={<AdminSync />} />
          <Route path="publish" element={<AdminPublish />} />
          <Route path="config" element={<AdminRuntimeConfig />} />
          <Route path="audit" element={<AdminAudit />} />
          <Route path="feedback" element={<AdminFeedback />} />
          <Route path="about" element={<AdminAbout />} />
        </Route>
      </Route>
      {/* 未匹配路径统一重定向到首页，避免空白页 */}
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
