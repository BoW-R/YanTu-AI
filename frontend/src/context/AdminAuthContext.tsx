/* 管理员独立登录态上下文：与学生的 AuthContext 完全隔离（token 键 yantu_admin_token），
   提供 login/logout 与启动时通过 /admin/auth/me 恢复管理员信息；监听 adminFetch 的 401 事件。 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { adminFetch, adminPost, getAdminToken, setAdminToken } from '../api/adminClient';
import type { AdminAuthResponse, AdminUser } from '../api/adminTypes';

/** 管理员登录态上下文值：admin/token/loading 与 login/logout。 */
interface AdminAuthContextValue {
  admin: AdminUser | null;
  token: string | null;
  loading: boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => void;
}

const AdminAuthContext = createContext<AdminAuthContextValue | undefined>(undefined);

/** 管理员认证 Provider：初始化读取管理员 token 并请求 /admin/auth/me 校验；
 * 收到 yantu:admin-unauthorized 事件时清理管理员状态（不触碰学生登录态）。
 */
export function AdminAuthProvider({ children }: { children: ReactNode }) {
  const [token, setTokenState] = useState<string | null>(() => getAdminToken());
  const [admin, setAdmin] = useState<AdminUser | null>(null);
  const [loading, setLoading] = useState<boolean>(() => Boolean(getAdminToken()));

  const logout = useCallback(() => {
    setAdminToken(null);
    setTokenState(null);
    setAdmin(null);
  }, []);

  useEffect(() => {
    const handler = () => logout();
    window.addEventListener('yantu:admin-unauthorized', handler);
    return () => window.removeEventListener('yantu:admin-unauthorized', handler);
  }, [logout]);

  useEffect(() => {
    if (!token) {
      setLoading(false);
      setAdmin(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    adminFetch<AdminUser>('/admin/auth/me')
      .then((me) => {
        if (!cancelled) setAdmin(me);
      })
      .catch(() => {
        if (!cancelled) logout();
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [token, logout]);

  const login = useCallback(async (username: string, password: string) => {
    const result = await adminPost<AdminAuthResponse>('/admin/auth/login', { username, password });
    setAdminToken(result.token);
    setTokenState(result.token);
    setAdmin(result.admin);
  }, []);

  const value = useMemo<AdminAuthContextValue>(
    () => ({ admin, token, loading, login, logout }),
    [admin, token, loading, login, logout],
  );
  return <AdminAuthContext.Provider value={value}>{children}</AdminAuthContext.Provider>;
}

/** 读取管理员登录态；在 AdminAuthProvider 外调用时报错。 */
export function useAdminAuth(): AdminAuthContextValue {
  const ctx = useContext(AdminAuthContext);
  if (!ctx) {
    throw new Error('useAdminAuth 必须在 AdminAuthProvider 内使用');
  }
  return ctx;
}
