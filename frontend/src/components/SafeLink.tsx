/* 安全外链组件：仅对通过 safeHttpUrl 校验的 http/https 链接渲染 <a>，非法链接降级为纯文本，避免 javascript:/data: 风险。 */
import type { ReactNode } from 'react';
import { safeHttpUrl } from '../utils/url';

interface Props {
  href: string | null | undefined;
  children: ReactNode;
  className?: string;
}

/** 安全外链：合法 http(s) URL 新窗口打开并带 noopener noreferrer；非法或空值仅渲染子节点文本。 */
export default function SafeLink({ href, children, className }: Props) {
  const safe = safeHttpUrl(href);
  if (!safe) {
    return className ? <span className={className}>{children}</span> : <>{children}</>;
  }
  return (
    <a href={safe} className={className} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}
