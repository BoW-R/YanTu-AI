/* 账户区共享组件：学生端与运营控制台统一使用“首字母头像 + 用户名 + 退出登录”，
   用户名区域可点击打开账户弹窗（查看账户信息与修改密码），同时保留既有 DOM 钩子与退出登录行为；
   学号、姓名、学院、专业等详细账户信息仅在账户弹窗内展示，不在侧栏账户区显示。 */
interface AccountFooterProps {
  username?: string | null;
  onLogout: () => void;
  role?: string;
  accountMeta?: { label: string; value: string }[];
  onOpenAccount?: () => void;
}

/** 侧栏底部账户区：渲染用户名首字母头像、用户名与退出登录按钮。 */
export default function AccountFooter({
  username,
  onLogout,
  role,
  accountMeta,
  onOpenAccount,
}: AccountFooterProps) {
  const name = (username || '').trim();
  const initial = name ? name.slice(0, 1).toUpperCase() : '?';
  const metaTitle = accountMeta?.length
    ? accountMeta.map((item) => `${item.label}：${item.value}`).join('\n')
    : role
      ? `账号类型：${role}`
      : undefined;
  return (
    <div className="sidebar-footer account-footer">
      {name &&
        (onOpenAccount ? (
          <button
            type="button"
            className="user-chip account-trigger"
            aria-haspopup="dialog"
            aria-label="查看账户信息"
            title={metaTitle}
            onClick={onOpenAccount}
          >
            <span className="avatar" aria-hidden="true">
              {initial}
            </span>
            <span className="username" title={name}>
              {name}
            </span>
          </button>
        ) : (
          <div className="user-chip" title={metaTitle}>
            <span className="avatar" aria-hidden="true">
              {initial}
            </span>
            <span className="username" title={name}>
              {name}
            </span>
          </div>
        ))}
      <button type="button" className="btn btn-ghost btn-sm" onClick={onLogout}>
        退出登录
      </button>
    </div>
  );
}
