/* 登录态上下文：初始化时从 localStorage 读取 token 并调用 /api/auth/me 恢复用户；
   提供 login/register/logout；监听 401 事件清理登录态。 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { apiFetch, getToken, postJson, setToken } from '../api/client';
import type { AuthResponse, CompleteProfilePayload, RegisterPayload, User } from '../api/types';

/** 登录态上下文对外暴露的值与操作：user/token/loading 与 login/register/logout。 */
interface AuthContextValue {
  user: User | null;
  token: string | null;
  loading: boolean;
  login: (username: string, password: string) => Promise<User>;
  register: (payload: RegisterPayload) => Promise<User>;
  completeProfile: (payload: CompleteProfilePayload) => Promise<User>;
  refreshUser: () => Promise<User | null>;
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

/** 登录态 Provider：启动时若有本地 token 则请求 /api/auth/me 校验并恢复用户，
 * 失败时自动退出；监听 apiFetch 派发的 yantu:unauthorized 事件同步清理状态。
 */
export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setTokenState] = useState<string | null>(() => getToken());
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState<boolean>(() => Boolean(getToken()));

  const logout = useCallback(() => {
    setToken(null);
    setTokenState(null);
    setUser(null);
  }, []);

  useEffect(() => {
    const handler = () => logout();
    window.addEventListener('yantu:unauthorized', handler);
    return () => window.removeEventListener('yantu:unauthorized', handler);
  }, [logout]);

  useEffect(() => {
    if (!token) {
      setLoading(false);
      setUser(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    apiFetch<User>('/auth/me')
      .then((me) => {
        if (!cancelled) {
          setUser(me);
        }
      })
      .catch(() => {
        if (!cancelled) {
          logout();
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [token, logout]);

  // 登录与注册认证流程：成功后保存 token 与 user，返回用户对象供调用方按补齐状态跳转
  const login = useCallback(async (username: string, password: string) => {
    const result = await postJson<AuthResponse>('/auth/login', { username, password });
    setToken(result.token);
    setTokenState(result.token);
    setUser(result.user);
    return result.user;
  }, []);

  const register = useCallback(async (payload: RegisterPayload) => {
    const result = await postJson<AuthResponse>('/auth/register', payload);
    setToken(result.token);
    setTokenState(result.token);
    setUser(result.user);
    return result.user;
  }, []);

  const completeProfile = useCallback(async (payload: CompleteProfilePayload) => {
    const result = await postJson<User>('/auth/complete-profile', payload);
    setUser(result);
    return result;
  }, []);

  const refreshUser = useCallback(async () => {
    if (!getToken()) {
      setTokenState(null);
      setUser(null);
      return null;
    }
    try {
      const me = await apiFetch<User>('/auth/me');
      setUser(me);
      return me;
    } catch {
      // 401 由 apiFetch 派发 yantu:unauthorized 登出；其他错误保留当前登录态
      return null;
    }
  }, []);

  const changePassword = useCallback(async (currentPassword: string, newPassword: string) => {
    await postJson('/auth/change-password', {
      current_password: currentPassword,
      new_password: newPassword,
    });
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({ user, token, loading, login, register, completeProfile, refreshUser, changePassword, logout }),
    [user, token, loading, login, register, completeProfile, refreshUser, changePassword, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

/** 读取登录态上下文；在 AuthProvider 之外调用时报错以防误用。 */
export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth 必须在 AuthProvider 内使用');
  }
  return ctx;
}
