/** 前端外链与站内跳转安全校验工具：仅允许 http/https 外链与站内绝对路径，防止 javascript:/data: 等危险协议。 */

/** 校验并返回合法的 http/https 外链；非法、空值或含控制字符/反斜杠时返回 null。
 *  返回去除首尾空白后的原始合法 URL，保持既有链接展示与测试断言不变。
 */
export function safeHttpUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 2000) return null;
  // 拒绝空白、控制字符与反斜杠，避免协议混淆或畸形链接
  if (/\s/.test(trimmed) || /[\u0000-\u001f\u007f\\]/.test(trimmed)) return null;
  try {
    const base = typeof window !== 'undefined' && window.location ? window.location.origin : 'https://example.invalid';
    const parsed = new URL(trimmed, base);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
    if (!parsed.hostname) return null;
    return trimmed;
  } catch {
    return null;
  }
}

/** 校验登录后回跳路径：仅允许以单个 `/` 开头的站内路径，拒绝 `//evil.example` 等站外跳转。 */
export function safeInternalPath(value: unknown, fallback: string): string {
  if (typeof value !== 'string') return fallback;
  const trimmed = value.trim();
  if (!trimmed.startsWith('/') || trimmed.startsWith('//') || trimmed.startsWith('/\\')) return fallback;
  if (/[\u0000-\u001f\u007f]/.test(trimmed)) return fallback;
  return trimmed;
}
