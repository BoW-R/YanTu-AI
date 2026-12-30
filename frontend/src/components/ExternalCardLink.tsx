/* 整卡外链组件：信息卡片整体可点击并在新窗口打开官网页面，同时保留卡片内可见的来源与链接文字。
   - mode="wrap"：卡片内无独立交互控件，整个卡片渲染为安全外链 <a>；
   - mode="stretch"：卡片内含按钮/展开面板等交互控件，使用覆盖整卡的透明链接，
     内部交互控件通过 .card-link-interactive 置于点击层之上，互不误触。
   非法或空链接不渲染可点击链接，退化为普通容器。 */
import type { ReactNode } from 'react';
import { safeHttpUrl } from '../utils/url';

interface ExternalCardLinkProps {
  href?: string | null;
  children: ReactNode;
  className?: string;
  ariaLabel?: string;
  mode?: 'wrap' | 'stretch';
}

/** 整卡外链：仅对通过 safeHttpUrl 校验的 http/https 地址启用整卡跳转。 */
export default function ExternalCardLink({
  href,
  children,
  className = '',
  ariaLabel,
  mode = 'wrap',
}: ExternalCardLinkProps) {
  const safe = safeHttpUrl(href);
  if (!safe) {
    if (mode === 'stretch') {
      return <article className={className}>{children}</article>;
    }
    return <div className={className}>{children}</div>;
  }
  if (mode === 'wrap') {
    return (
      <a
        className={`info-card-link ${className}`.trim()}
        href={safe}
        target="_blank"
        rel="noopener noreferrer"
        aria-label={ariaLabel}
      >
        {children}
      </a>
    );
  }
  return (
    <article className={`info-card-shell ${className}`.trim()}>
      {children}
      <a
        className="info-card-overlay-link"
        href={safe}
        target="_blank"
        rel="noopener noreferrer"
        aria-label={ariaLabel || '打开官网页面'}
      >
        <span className="sr-only">打开官网页面</span>
      </a>
    </article>
  );
}
