/* 前端应用入口：挂载 React 根节点，依次包裹 BrowserRouter、学生 AuthProvider 与管理员 AdminAuthProvider
   （两套登录态相互隔离），并加载全局样式。 */
import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import App from './App';
import { AdminAuthProvider } from './context/AdminAuthContext';
import { AuthProvider } from './context/AuthContext';
import './styles/global.css';

const APP_BASENAME = import.meta.env.BASE_URL.replace(/\/$/, '') || '/';

// 将应用根组件挂载到 index.html 的 #root；学生与管理员登录态 Provider 并存但 token 键隔离
ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter basename={APP_BASENAME}>
      <AuthProvider>
        <AdminAuthProvider>
          <App />
        </AdminAuthProvider>
      </AuthProvider>
    </BrowserRouter>
  </React.StrictMode>,
);
