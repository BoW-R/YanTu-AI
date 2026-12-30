/* 运营控制台专用 HTTP 客户端：独立管理员 token（localStorage key: yantu_admin_token），
   不读取也不清除学生 token；请求 /api/admin 接口自动附加 Authorization: Bearer；
   401 时清除管理员 token、派发 yantu:admin-unauthorized 事件并跳转 /admin/login（不触发学生登出逻辑）。 */
import { ApiError } from './client';

/** localStorage 中保存管理员 JWT 的独立键名，与学生 `yantu_token` 完全隔离。 */
export const ADMIN_TOKEN_KEY = 'yantu_admin_token';

/** 当前应用部署子路径；由 Vite BASE_URL 在构建时注入。 */
const ADMIN_APP_BASE_PATH = import.meta.env.BASE_URL.replace(/\/$/, '');
const ADMIN_LOGIN_PATH = `${ADMIN_APP_BASE_PATH}/admin/login`;

/** 读取管理员 token；存储不可用时返回 null。 */
export function getAdminToken(): string | null {
  try {
    return localStorage.getItem(ADMIN_TOKEN_KEY);
  } catch {
    return null;
  }
}

/** 写入或清除管理员 token；不触及学生 token。 */
export function setAdminToken(token: string | null): void {
  try {
    if (token) {
      localStorage.setItem(ADMIN_TOKEN_KEY, token);
    } else {
      localStorage.removeItem(ADMIN_TOKEN_KEY);
    }
  } catch {
    // 忽略隐私模式等存储异常
  }
}

/** 管理员请求可选行为：`skipAuthRedirect=true` 时 401 不清理 token、不跳转登录页（用于改密校验）。 */
export interface AdminFetchBehavior {
  skipAuthRedirect?: boolean;
}

/** 发起管理接口请求：自动补 JSON 与管理员 Bearer token，统一解析错误体；
 * 401 时清理管理员 token 并派发 yantu:admin-unauthorized，由 AdminAuthContext 跳转管理登录页；
 * 403 时保留 token 并抛出“需要管理员权限”错误供页面展示。
 */
export async function adminFetch<T = any>(
  path: string,
  options: RequestInit = {},
  behavior: AdminFetchBehavior = {},
): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (!headers.has('Content-Type') && options.body && !(options.body instanceof FormData)) {
    headers.set('Content-Type', 'application/json');
  }
  const token = getAdminToken();
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  let response: Response;
  try {
    response = await fetch(`${ADMIN_APP_BASE_PATH}/api${path}`, { ...options, headers });
  } catch {
    throw new ApiError('网络异常，无法连接后端服务，请稍后重试', 0, 'network_error');
  }
  const text = await response.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!response.ok) {
    if (response.status === 401 && !behavior.skipAuthRedirect) {
      setAdminToken(null);
      if (typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('yantu:admin-unauthorized'));
        if (!window.location.pathname.startsWith(ADMIN_LOGIN_PATH)) {
          try {
            window.location.assign(ADMIN_LOGIN_PATH);
          } catch {
            // 测试或受限环境下忽略跳转异常
          }
        }
      }
    }
    const message =
      response.status === 403
        ? data?.error?.message || '需要管理员权限'
        : data?.error?.message || `请求失败（${response.status}）`;
    throw new ApiError(message, response.status, data?.error?.code, data?.error?.details);
  }
  return data as T;
}

/** 管理接口上传文件（multipart/form-data）便捷方法。 */
export function adminUpload<T = any>(path: string, form: FormData): Promise<T> {
  return adminFetch<T>(path, { method: 'POST', body: form });
}

/** 管理接口 POST JSON 便捷方法。 */
export function adminPost<T = any>(path: string, body: unknown): Promise<T> {
  return adminFetch<T>(path, { method: 'POST', body: JSON.stringify(body) });
}

/** 管理接口 PUT JSON 便捷方法。 */
export function adminPut<T = any>(path: string, body: unknown): Promise<T> {
  return adminFetch<T>(path, { method: 'PUT', body: JSON.stringify(body) });
}

/** 管理接口 PATCH JSON 便捷方法。 */
export function adminPatch<T = any>(path: string, body: unknown): Promise<T> {
  return adminFetch<T>(path, { method: 'PATCH', body: JSON.stringify(body) });
}

/** 管理接口 DELETE 便捷方法。 */
export function adminDelete<T = any>(path: string): Promise<T> {
  return adminFetch<T>(path, { method: 'DELETE' });
}
