/* 客户端内网页转接面板：在页内以受限 iframe 展示目标站点网页，不读取、不解析、不缓存其正文。
   目标地址仅来自后端本地运行配置并经 http/https 校验；不向目标站点传递本平台学生 JWT、站点 Hash 或 Cookie。
   站点不可达、超时、不允许页内嵌入或地址非法时给出明确中文提示、站点地址与重试/新标签/复制等兜底动作，
   不展示任何猜测内容，也不包含图片元素。 */
import { useCallback, useEffect, useRef, useState } from 'react';
import SafeLink from './SafeLink';
import { safeHttpUrl } from '../utils/url';

export interface SiteTransferPanelProps {
  title: string;
  targetUrl: string;
  description?: string;
  openLabel?: string;
  fallbackNotice?: string;
  defaultExpanded?: boolean;
  onFallback?: () => void;
  id?: string;
  /** 由外部触发“页内显示异常”的动作信号（数值变化时进入 fallback 面板）。 */
  forceFallbackSignal?: number;
}

type TransferStatus = 'idle' | 'loading' | 'loaded' | 'fallback';

// 真实目标站点首屏静态资源在弱网/跨境链路上可能需要 20 秒以上，超时提示放宽到 30 秒；
// 仍可随时点击“页内显示异常”手动进入中文兜底。
const LOAD_TIMEOUT_MS = 30000;
const TRUSTED_EMBED_SUFFIX = 'vote.axi404.top';
const DEFAULT_DESCRIPTION =
  '在客户端内打开目标站点网页；如无法加载，可在新标签打开或复制链接。';
const DEFAULT_FALLBACK_NOTICE =
  '目标网页暂时无法在客户端内加载，请使用下方“在新标签打开”或“复制链接”访问站点地址。';

/** 判断目标主机是否属于受信任嵌入站点（仅 vote 原站及其子域，拒绝 IP/localhost/私网）。 */
export function isTrustedEmbedOrigin(hostname: string): boolean {
  const host = (hostname || '').trim().toLowerCase().replace(/\.$/, '');
  if (!host) return false;
  if (host === 'localhost' || host.endsWith('.local') || host.endsWith('.internal')) return false;
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(host) || host.includes(':')) return false;
  return host === TRUSTED_EMBED_SUFFIX || host.endsWith(`.${TRUSTED_EMBED_SUFFIX}`);
}

/** 校验目标地址能否用于页内嵌入：仅 https 地址允许挂载 iframe，http 地址仅作为外链兜底。 */
function resolveTransferTarget(targetUrl: string): {
  safeUrl: string | null;
  canEmbed: boolean;
  sameOrigin: boolean;
  relaxedLogin: boolean;
} {
  const safeUrl = safeHttpUrl(targetUrl);
  if (!safeUrl) return { safeUrl: null, canEmbed: false, sameOrigin: false, relaxedLogin: false };
  try {
    const parsed = new URL(safeUrl);
    const currentOrigin =
      typeof window !== 'undefined' && window.location?.origin ? window.location.origin : '';
    const sameOrigin = Boolean(currentOrigin) && parsed.origin === currentOrigin;
    const trusted = isTrustedEmbedOrigin(parsed.hostname);
    return {
      safeUrl,
      canEmbed: parsed.protocol === 'https:',
      sameOrigin,
      relaxedLogin: trusted && !sameOrigin,
    };
  } catch {
    return { safeUrl: null, canEmbed: false, sameOrigin: false, relaxedLogin: false };
  }
}

/** 受限 iframe sandbox：仅受信任的 https 跨源站点放宽 allow-same-origin 以支持自身 Hash 登录态；
 *  同源页面与非白名单跨源目标不授予 allow-same-origin；永远不授予 allow-top-navigation。 */
export function buildSandbox(sameOrigin: boolean, relaxedLogin = false): string {
  const tokens = ['allow-scripts', 'allow-forms'];
  if (relaxedLogin && !sameOrigin) tokens.push('allow-same-origin');
  tokens.push('allow-popups', 'allow-popups-to-escape-sandbox');
  return tokens.join(' ');
}

/** 页内转接面板：受限 iframe + 加载状态 + 超时/失败降级与可执行动作。 */
export default function SiteTransferPanel({
  title,
  targetUrl,
  description = DEFAULT_DESCRIPTION,
  openLabel = '在新标签打开目标网页',
  fallbackNotice = DEFAULT_FALLBACK_NOTICE,
  defaultExpanded = false,
  onFallback,
  id,
  forceFallbackSignal = 0,
}: SiteTransferPanelProps) {
  const { safeUrl, canEmbed, sameOrigin, relaxedLogin } = resolveTransferTarget(targetUrl);
  const iframeSandbox = buildSandbox(sameOrigin, relaxedLogin);
  const [expanded, setExpanded] = useState(defaultExpanded && canEmbed);
  const [status, setStatus] = useState<TransferStatus>(defaultExpanded && canEmbed ? 'loading' : 'idle');
  const [reloadKey, setReloadKey] = useState(0);
  const [copied, setCopied] = useState(false);
  const [copyHint, setCopyHint] = useState('');
  const timerRef = useRef<number | null>(null);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const enterFallback = useCallback(() => {
    clearTimer();
    setStatus('fallback');
    onFallback?.();
  }, [clearTimer, onFallback]);

  // 外部“页内显示异常”动作信号：展开并进入 fallback 面板
  useEffect(() => {
    if (!forceFallbackSignal || !canEmbed) return;
    setExpanded(true);
    enterFallback();
  }, [forceFallbackSignal, canEmbed, enterFallback]);

  // 展开或重试时挂载 iframe 并启动加载超时计时；不读取 iframe DOM 或内容。
  useEffect(() => {
    if (!expanded || !canEmbed) return undefined;
    setStatus('loading');
    clearTimer();
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      setStatus('fallback');
      onFallback?.();
    }, LOAD_TIMEOUT_MS);
    return clearTimer;
  }, [expanded, canEmbed, reloadKey, safeUrl, clearTimer, onFallback]);

  const startLoad = () => {
    setCopyHint('');
    if (!canEmbed) return;
    setExpanded(true);
    setReloadKey((value) => value + 1);
  };

  const handleRetry = () => {
    setCopyHint('');
    setExpanded(true);
    setReloadKey((value) => value + 1);
  };

  const handleCollapse = () => {
    clearTimer();
    setExpanded(false);
    setStatus('idle');
  };

  const handleCopy = async () => {
    if (!safeUrl) return;
    setCopyHint('');
    try {
      if (!navigator.clipboard?.writeText) throw new Error('clipboard_unavailable');
      await navigator.clipboard.writeText(safeUrl);
      setCopied(true);
    } catch {
      setCopied(false);
      setCopyHint(`浏览器不允许自动复制，请手动复制站点地址：${safeUrl}`);
    }
  };

  const actionRow = (showRetry: boolean) => (
    <div className="site-transfer-actions inline-actions">
      {showRetry && (
        <button type="button" className="btn btn-primary btn-sm" onClick={handleRetry}>
          重试加载
        </button>
      )}
      {safeUrl && (
        <SafeLink className="btn btn-secondary btn-sm" href={safeUrl}>
          {openLabel}
        </SafeLink>
      )}
      {safeUrl && (
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => void handleCopy()}>
          {copied ? '已复制链接' : '复制链接'}
        </button>
      )}
      {expanded && (
        <button type="button" className="btn btn-ghost btn-sm" onClick={handleCollapse}>
          收起页内视图
        </button>
      )}
    </div>
  );

  return (
    <section className="card site-transfer-panel" id={id} aria-labelledby={`${id || 'site-transfer'}-heading`}>
      <div className="site-transfer-head">
        <div>
          <h2 id={`${id || 'site-transfer'}-heading`}>{title}</h2>
          <p className="muted small">{description}</p>
        </div>
        <span className="pill-badge site-transfer-badge">客户端内网页转接</span>
      </div>

      <div className="site-transfer-target">
        <span className="kv-label">目标站点地址</span>
        {safeUrl ? (
          <code className="site-transfer-url">{safeUrl}</code>
        ) : (
          <span className="muted small">站点暂不可用</span>
        )}
      </div>

      {!safeUrl && (
        <div className="alert alert-warning" role="alert">
          站点暂不可用。
        </div>
      )}

      {safeUrl && !canEmbed && (
        <div className="alert alert-warning" role="alert">
          当前地址无法在页内加载，请使用下方按钮在新标签打开站点地址。
        </div>
      )}

      {safeUrl && canEmbed && !expanded && (
        <div className="site-transfer-idle">
          <p className="muted small">
            点击下方按钮在客户端内加载目标网页；如页内显示异常或站点不允许嵌入，可随时在新标签打开或复制站点地址。
          </p>
          <div className="inline-actions">
            <button type="button" className="btn btn-primary btn-sm" onClick={startLoad}>
              在客户端内打开目标网页
            </button>
            <SafeLink className="btn btn-ghost btn-sm" href={safeUrl}>
              {openLabel}
            </SafeLink>
          </div>
        </div>
      )}

      {safeUrl && canEmbed && expanded && (
        <div className="site-transfer-stage">
          {(status === 'loading' || status === 'loaded') && (
            <div className="site-transfer-frame-wrap">
              {status === 'loading' && (
                <div className="site-transfer-loading" role="status">
                  正在客户端内加载目标网页…（若长时间无响应将自动给出提示）
                </div>
              )}
              <iframe
                key={reloadKey}
                className="site-transfer-frame"
                title={`${title}页内视图`}
                src={safeUrl}
                sandbox={iframeSandbox}
                referrerPolicy="strict-origin-when-cross-origin"
                loading="lazy"
                onLoad={() => {
                  clearTimer();
                  setStatus('loaded');
                }}
                onError={enterFallback}
              />
            </div>
          )}

          {status === 'fallback' && (
            <div className="alert alert-warning site-transfer-fallback" role="alert">
              <strong>页内加载失败或显示异常</strong>
              <p>{fallbackNotice}</p>
              {actionRow(true)}
            </div>
          )}

          {status === 'loaded' && (
            <div className="site-transfer-tips">
              <span className="muted small">
                页内显示不正常？可能目标站点限制了页内嵌入，或浏览器阻断了跨站登录状态；可直接在新标签打开站点地址。
              </span>
              <div className="inline-actions site-transfer-actions">
                <button type="button" className="btn btn-ghost btn-sm" onClick={enterFallback}>
                  页内显示异常
                </button>
                {safeUrl && (
                  <SafeLink className="btn btn-secondary btn-sm" href={safeUrl}>
                    {openLabel}
                  </SafeLink>
                )}
                {safeUrl && (
                  <button type="button" className="btn btn-ghost btn-sm" onClick={() => void handleCopy()}>
                    {copied ? '已复制链接' : '复制链接'}
                  </button>
                )}
                <button type="button" className="btn btn-ghost btn-sm" onClick={handleCollapse}>
                  收起页内视图
                </button>
                <button type="button" className="btn btn-ghost btn-sm" onClick={handleRetry}>
                  重试加载
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {copyHint && <div className="alert alert-info">{copyHint}</div>}
    </section>
  );
}
