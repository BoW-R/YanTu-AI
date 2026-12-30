/* 统一 HTTP 客户端：本地存储 JWT、自动附加 Authorization: Bearer、JSON 编解码、
   统一解析 {error:{code,message,details}} 错误体、401 时清除 token 并跳转登录页。 */
/** 统一 API 错误：保留 HTTP 状态码、后端错误码与详情，供页面展示中文错误消息。 */
export class ApiError extends Error {
  status: number;
  code?: string;
  details?: Record<string, unknown>;

  constructor(message: string, status: number, code?: string, details?: Record<string, unknown>) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

/** localStorage 中保存 JWT 的键名（仅存 token，不保存密码）。 */
export const TOKEN_KEY = 'yantu_token';

/** 当前应用部署子路径；由 Vite BASE_URL 在构建时注入。 */
const APP_BASE_PATH = import.meta.env.BASE_URL.replace(/\/$/, '');
const APP_LOGIN_PATH = `${APP_BASE_PATH}/login`;

/** 读取本地 JWT；存储不可用（隐私模式等）时返回 null。 */
export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

/** 写入或清除本地 JWT；存储异常时静默忽略以免阻断页面。 */
export function setToken(token: string | null): void {
  try {
    if (token) {
      localStorage.setItem(TOKEN_KEY, token);
    } else {
      localStorage.removeItem(TOKEN_KEY);
    }
  } catch {
    // 忽略存储异常（隐私模式等）
  }
}

/** 发起 /api 请求：自动补 JSON Content-Type 与 Bearer token，解析 JSON 与统一错误体；
 * 401 时清除 token、派发 yantu:unauthorized 事件并跳转登录页；网络异常抛出 ApiError(status=0)。
 */
export async function apiFetch<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (!headers.has('Content-Type') && options.body && !(options.body instanceof FormData)) {
    headers.set('Content-Type', 'application/json');
  }
  const token = getToken();
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  let response: Response;
  try {
    response = await fetch(`${APP_BASE_PATH}/api${path}`, { ...options, headers });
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
    const code = data?.error?.code as string | undefined;
    // vote /explore 的业务错误（站点会话、注册、上游异常等）不意味着研途智策学生登录失效，不清除学生 token
    const isVoteSessionError =
      path.startsWith('/vote-explore/') &&
      (code === 'vote_session_required' ||
        code === 'vote_session_expired' ||
        code === 'vote_hash_invalid' ||
        code === 'vote_saved_hash_missing' ||
        code === 'vote_saved_hash_unavailable' ||
        code === 'vote_register_failed' ||
        code === 'vote_register_unavailable' ||
        code === 'vote_rate_limited' ||
        code === 'vote_upstream_error' ||
        code === 'vote_upstream_timeout' ||
        code === 'vote_upstream_response_too_large');
    // 401：登录态失效，清理本地 token 并通知 AuthContext / 跳转登录页（已在 /login 时不重复跳转）
    if (response.status === 401 && !isVoteSessionError) {
      setToken(null);
      if (typeof window !== 'undefined' && !window.location.pathname.startsWith(APP_LOGIN_PATH)) {
        window.dispatchEvent(new CustomEvent('yantu:unauthorized'));
        try {
          window.location.assign(APP_LOGIN_PATH);
        } catch {
          // 测试或受限环境下忽略跳转异常
        }
      }
    }
    const message = data?.error?.message || `请求失败（${response.status}）`;
    throw new ApiError(message, response.status, code, data?.error?.details);
  }
  return data as T;
}

/** 以当前登录态下载二进制文件（如保研进度材料）：返回 Blob 与响应头文件名。 */
export async function apiFetchBlob(path: string): Promise<{ blob: Blob; filename: string | null }> {
  const headers = new Headers();
  const token = getToken();
  if (token) headers.set('Authorization', `Bearer ${token}`);
  let response: Response;
  try {
    response = await fetch(`${APP_BASE_PATH}/api${path}`, { headers });
  } catch {
    throw new ApiError('网络异常，无法连接后端服务，请稍后重试', 0, 'network_error');
  }
  if (!response.ok) {
    let message = `下载失败（${response.status}）`;
    let code: string | undefined;
    try {
      const data = await response.json();
      message = data?.error?.message || message;
      code = data?.error?.code;
    } catch {
      // 非 JSON 错误体
    }
    throw new ApiError(message, response.status, code);
  }
  const disposition = response.headers.get('Content-Disposition') || '';
  const match = /filename\*?=(?:UTF-8''|")?([^";]+)/i.exec(disposition);
  let filename: string | null = null;
  if (match?.[1]) {
    try {
      filename = decodeURIComponent(match[1].replace(/"/g, ''));
    } catch {
      filename = match[1];
    }
  }
  return { blob: await response.blob(), filename };
}

/** POST JSON 便捷方法：用于登录、注册与对话、七项服务接口。 */
export function postJson<T = any>(path: string, body: unknown): Promise<T> {
  return apiFetch<T>(path, { method: 'POST', body: JSON.stringify(body) });
}

/** PUT JSON 便捷方法：用于保存学生档案（字段级合并）。 */
export function putJson<T = any>(path: string, body: unknown): Promise<T> {
  return apiFetch<T>(path, { method: 'PUT', body: JSON.stringify(body) });
}

/** PATCH JSON 便捷方法：用于手动更新保研进度项。 */
export function patchJson<T = any>(path: string, body: unknown): Promise<T> {
  return apiFetch<T>(path, { method: 'PATCH', body: JSON.stringify(body) });
}
