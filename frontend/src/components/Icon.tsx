/* 内联 SVG 图标：替代各界面中以 emoji 字符充当的图标，避免缺少 emoji 字体环境时出现缺字/占位方框；
   全部使用 currentColor 与 aria-hidden，不引入外部图片资源、图标库或 CDN。 */
import type { ReactNode } from 'react';

export type IconName =
  | 'home'
  | 'chat'
  | 'profile'
  | 'progress'
  | 'policy'
  | 'positioning'
  | 'admissions'
  | 'mentors'
  | 'email'
  | 'knowledge'
  | 'links'
  | 'departments'
  | 'experience'
  | 'help'
  | 'overview'
  | 'sources'
  | 'sync'
  | 'publish'
  | 'audit'
  | 'monitor'
  | 'userAnalysis'
  | 'settings'
  | 'explore'
  | 'account'
  | 'info'
  | 'feedback'
  | 'about'
  | 'target'
  | 'spark';

const ICON_PATHS: Record<IconName, ReactNode> = {
  home: (
    <>
      <path d="M3 10.5 12 3l9 7.5" />
      <path d="M5.5 9.5V20h13V9.5" />
      <path d="M9.5 20v-5.5h5V20" />
    </>
  ),
  chat: (
    <>
      <path d="M4 5.5h16v10.5H9l-4.5 3.5V16H4z" />
      <path d="M8.5 10.5h.01M12 10.5h.01M15.5 10.5h.01" />
    </>
  ),
  profile: (
    <>
      <circle cx="12" cy="8" r="3.4" />
      <path d="M5 20c.7-3.6 3.4-5.5 7-5.5s6.3 1.9 7 5.5" />
    </>
  ),
  progress: (
    <>
      <path d="M4 20h16" />
      <path d="M7 20v-6M12 20V5M17 20v-9" />
    </>
  ),
  policy: (
    <>
      <path d="M6 3.5h9l3 3V20H6z" />
      <path d="M15 3.5V7h3" />
      <path d="M9 11h6M9 14.5h6M9 18h4" />
    </>
  ),
  positioning: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="m15.5 8.5-2 5-5 2 2-5z" />
    </>
  ),
  admissions: (
    <>
      <rect x="4" y="5.5" width="16" height="14.5" rx="2" />
      <path d="M4 9.5h16M8 3.5v4M16 3.5v4" />
      <path d="M8.5 13.5h2M13.5 13.5h2M8.5 17h2" />
    </>
  ),
  mentors: (
    <>
      <path d="M9 3.5h6M10 3.5v6L5.5 18a2 2 0 0 0 1.7 2.5h9.6A2 2 0 0 0 18.5 18L14 9.5v-6" />
      <path d="M8 14.5h8" />
    </>
  ),
  email: (
    <>
      <rect x="3.5" y="5.5" width="17" height="13" rx="2" />
      <path d="m4.5 7 7.5 6 7.5-6" />
    </>
  ),
  knowledge: (
    <>
      <path d="M4 5.5c2.6-.8 5.3-.6 8 1 2.7-1.6 5.4-1.8 8-1V19c-2.6-.8-5.3-.6-8 1-2.7-1.6-5.4-1.8-8-1z" />
      <path d="M12 6.5V20" />
    </>
  ),
  links: (
    <>
      <path d="M10.5 13.5 13.5 10.5" />
      <path d="M8.5 15.5 7 17a3.5 3.5 0 0 1-5-5l2-2a3.5 3.5 0 0 1 5 0" transform="translate(3 1)" />
      <path d="M15.5 8.5 17 7a3.5 3.5 0 0 1 5 5l-2 2a3.5 3.5 0 0 1-5 0" transform="translate(-3 -1)" />
    </>
  ),
  departments: (
    <>
      <path d="M4 20.5h16" />
      <path d="M5.5 9.5 12 4l6.5 5.5" />
      <path d="M7 9.5V19M12 9.5V19M17 9.5V19" />
      <path d="M5 19h14" />
    </>
  ),
  experience: (
    <>
      <path d="M5 4.5h10l3.5 3.5v11.5H5z" />
      <path d="M15 4.5V8h3.5" />
      <path d="M8.5 12h7M8.5 15h7M8.5 18h4" />
    </>
  ),
  help: (
    <>
      <path d="M12 21s6.5-5.4 6.5-10.5a6.5 6.5 0 1 0-13 0C5.5 15.6 12 21 12 21z" />
      <circle cx="12" cy="10.3" r="2.3" />
    </>
  ),
  overview: (
    <>
      <rect x="4" y="4" width="6.5" height="6.5" rx="1.4" />
      <rect x="13.5" y="4" width="6.5" height="6.5" rx="1.4" />
      <rect x="4" y="13.5" width="6.5" height="6.5" rx="1.4" />
      <rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.4" />
    </>
  ),
  sources: (
    <>
      <path d="M4 7h10M18 7h2M4 12h4M12 12h8M4 17h12M20 17h0" />
      <circle cx="16" cy="7" r="2" />
      <circle cx="10" cy="12" r="2" />
      <circle cx="18" cy="17" r="2" />
    </>
  ),
  sync: (
    <>
      <path d="M20 11a8 8 0 0 0-14.5-4L4 9" />
      <path d="M4 5v4h4" />
      <path d="M4 13a8 8 0 0 0 14.5 4L20 15" />
      <path d="M20 19v-4h-4" />
    </>
  ),
  publish: (
    <>
      <path d="M21 3 10.5 13.5" />
      <path d="M21 3 14.5 21l-4-7.5L3 9.5z" />
    </>
  ),
  audit: (
    <>
      <path d="M6 4h12v16H6z" />
      <path d="M9 9h6M9 12.5h6M9 16h4" />
      <path d="M9 4V2.8h6V4" />
    </>
  ),
  monitor: (
    <>
      <path d="M4 20h16" />
      <path d="M6.5 20v-6.5M12 20V7M17.5 20v-10" />
      <path d="m5 9 5-4 4 2 5-4" />
    </>
  ),
  userAnalysis: (
    <>
      <circle cx="9" cy="7.5" r="2.8" />
      <path d="M3.5 19c.5-3 2.7-4.6 5.5-4.6s5 1.6 5.5 4.6" />
      <circle cx="17" cy="8.5" r="2.1" />
      <path d="M15.8 14.6c2.4-.4 4.3 1 4.7 3.6" />
      <path d="M4 21h16" />
    </>
  ),
  settings: (
    <>
      <circle cx="12" cy="12" r="3.1" />
      <path d="M19.4 13.5a7.8 7.8 0 0 0 0-3l1.7-1.3-1.8-3.1-2 .8a7.7 7.7 0 0 0-2.6-1.5L14.3 3h-3.6l-.4 2.4a7.7 7.7 0 0 0-2.6 1.5l-2-.8-1.8 3.1 1.7 1.3a7.8 7.8 0 0 0 0 3l-1.7 1.3 1.8 3.1 2-.8a7.7 7.7 0 0 0 2.6 1.5l.4 2.4h3.6l.4-2.4a7.7 7.7 0 0 0 2.6-1.5l2 .8 1.8-3.1z" />
    </>
  ),
  explore: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M15.8 8.2 13.4 13.4 8.2 15.8l2.4-5.2z" />
      <circle cx="12" cy="12" r="1" />
    </>
  ),
  account: (
    <>
      <circle cx="12" cy="8" r="3.4" />
      <path d="M5 20c.7-3.6 3.4-5.5 7-5.5s6.3 1.9 7 5.5" />
      <path d="M18.5 6.5h2.5v2.5" />
    </>
  ),
  info: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 11v5M12 8h.01" />
    </>
  ),
  feedback: (
    <>
      <path d="M4 5.5h16v11H9l-4 3.5v-3.5H4z" />
      <path d="M8 9.5h8M8 12.5h5" />
    </>
  ),
  about: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 11v5M12 8h.01" />
    </>
  ),
  target: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <circle cx="12" cy="12" r="4.5" />
      <circle cx="12" cy="12" r="1" />
    </>
  ),
  spark: (
    <>
      <path d="m12 3 1.9 5.4L19.5 10l-5.6 1.6L12 17l-1.9-5.4L4.5 10l5.6-1.6z" />
      <path d="m18.5 16 .8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8z" />
    </>
  ),
};

/** 渲染指定名称的内联 SVG 图标；默认对辅助技术隐藏，尺寸由父级 CSS 控制。 */
export default function Icon({ name, className }: { name: IconName; className?: string }) {
  return (
    <svg
      className={`ui-icon${className ? ` ${className}` : ''}`}
      viewBox="0 0 24 24"
      width="18"
      height="18"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {ICON_PATHS[name]}
    </svg>
  );
}

/** 首页快捷入口 key/mode 到图标名的映射：后端仍返回原 icon 字段，前端仅按语义映射为安全内联图标。 */
export function entryIconName(key?: string | null, mode?: string | null): IconName {
  const mapping: Record<string, IconName> = {
    profile_assess: 'profile',
    profile: 'profile',
    positioning: 'positioning',
    admissions: 'admissions',
    policy: 'policy',
    mentor: 'mentors',
    mentors: 'mentors',
    email: 'email',
  };
  return (key && mapping[key]) || (mode && mapping[mode]) || 'spark';
}
