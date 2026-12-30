/* 保研定位站点账号接入卡片：
   - 页内分支（默认）：以“Hash 凭证 → 状态摘要 → 操作”的信息层级展示，账号详情默认折叠；
     不使用 window.open、外链或 iframe；手动登录 Hash 仅存在于输入框内存 state，提交后立即清空。
   - 一键注册产生的 Hash 加密绑定到学生账号，由 /account 返回并在此长期展示（不写浏览器存储）。
   - 转接分支（兼容历史 HelpPublish）：只提供接入状态摘要、本地状态刷新/退出与滚动定位动作，
     不代登录、不采集 Hash、不内嵌外链或 iframe。 */
import { useEffect, useState, type FormEvent } from 'react';
import { formatLocalDateTime } from '../utils/time';
import type { VoteAccountStatus } from '../api/voteExploreTypes';

interface VoteSiteAccountCardProps {
  account: VoteAccountStatus | null;
  loading: boolean;
  busy: boolean;
  error?: string;
  message?: string;
  onLogin: (hash: string) => Promise<void>;
  /** 使用当前账号已保存 Hash 直接登录站点账号（未传入时保持旧的手动输入展开行为）。 */
  onLoginSaved?: () => Promise<void>;
  /** 是否正在使用已保存 Hash 自动登录（用于展示进行中文案与禁用重复操作）。 */
  savedLoginPending?: boolean;
  onRegister: () => Promise<void>;
  onLogout: () => Promise<void>;
  onRefresh: () => Promise<void>;
  /** 是否处于客户端内网页转接模式（缺省 false，保持既有分支不变）。 */
  transferMode?: boolean;
  /** 转接模式下点击主操作按钮时触发（由父页面滚动定位到页内转接区域）。 */
  onOpenTransfer?: () => void;
}

/** 将 ISO 时间按固定格式展示，避免依赖本地化环境导致测试不稳定。 */
function formatTime(value: string | null | undefined): string {
  if (!value) return '未知';
  return formatLocalDateTime(value, { seconds: false });
}

/** 站点会话来源中文标签。 */
function sourceLabel(source: VoteAccountStatus['source']): string {
  if (source === 'login') return '已有 Hash 登录';
  if (source === 'register') return '新用户注册领取';
  return '未知';
}

/** 保存来源中文标签。 */
function savedHashSourceLabel(source: VoteAccountStatus['saved_hash_source']): string {
  if (source === 'register') return '一键注册';
  if (source === 'admin_set') return '管理员设置';
  if (source === 'owner_set') return '本人绑定';
  if (source === 'login_bind') return '登录绑定';
  return '未知';
}

/** 站点账号 Hash 长期展示区块：仅展示已保存到当前账号的 Hash，不写入任何浏览器存储。 */
function SavedHashBlock({ account }: { account: VoteAccountStatus }) {
  const [copyHint, setCopyHint] = useState('');
  const status = account.saved_hash_status || (account.saved_hash ? 'saved' : 'none');
  const savedHash = account.saved_hash || '';
  const missingNotice = account.saved_hash_notice
    || '未从站点注册响应获取到可保存的 Hash，请联系管理员或使用已有 Hash 登录后绑定';

  if (status === 'saved' && savedHash) {
    return (
      <section className="vote-saved-hash vote-account-primary" aria-label="站点账号 Hash">
        <div className="vote-saved-hash-head">
          <h3>站点账号 Hash（已保存到当前账号）</h3>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={async () => {
              setCopyHint('');
              try {
                if (!navigator.clipboard?.writeText) throw new Error('clipboard_unavailable');
                await navigator.clipboard.writeText(savedHash);
                setCopyHint('已复制站点账号 Hash');
              } catch {
                setCopyHint('复制失败，请手动选择上方 Hash 文本复制。');
              }
            }}
          >
            复制 Hash
          </button>
        </div>
        <code className="saved-hash-value">{savedHash}</code>
        <dl className="vote-account-meta-row vote-account-grid">
          <div>
            <dt>保存来源</dt>
            <dd>{account.saved_hash_source_label || savedHashSourceLabel(account.saved_hash_source)}</dd>
          </div>
          <div>
            <dt>保存时间</dt>
            <dd>{formatTime(account.saved_hash_saved_at)}</dd>
          </div>
        </dl>
        {copyHint && <div className="alert alert-info" role="status">{copyHint}</div>}
      </section>
    );
  }
  if (status === 'missing' || account.saved_hash_notice) {
    return (
      <section className="vote-saved-hash" aria-label="站点账号 Hash">
        <h3>站点账号 Hash</h3>
        <div className="alert alert-warning">{missingNotice}</div>
      </section>
    );
  }
  return null;
}

/** 内嵌站点账号接入卡片：展示接入状态、提供登录/注册/刷新/退出操作。 */
export default function VoteSiteAccountCard({
  account,
  loading,
  busy,
  error,
  message,
  onLogin,
  onLoginSaved,
  savedLoginPending = false,
  onRegister,
  onLogout,
  onRefresh,
  transferMode = false,
  onOpenTransfer,
}: VoteSiteAccountCardProps) {
  const [panel, setPanel] = useState<'none' | 'login'>('none');
  const [hashInput, setHashInput] = useState('');
  const [localError, setLocalError] = useState('');

  const authenticated = Boolean(account?.authenticated);
  const enabled = account?.enabled !== false;
  const displayError = localError || error || '';
  const savedHashLoginAvailable = Boolean(
    !transferMode && onLoginSaved && account?.saved_hash_status === 'saved',
  );

  useEffect(() => {
    if (authenticated || account?.enabled === false) {
      setPanel('none');
      setHashInput('');
      setLocalError('');
    }
  }, [authenticated, account?.enabled]);

  const handleLoginSubmit = async (event: FormEvent) => {
    event.preventDefault();
    const candidate = hashInput.trim();
    if (!candidate) {
      setLocalError('请输入站点 Hash');
      return;
    }
    setLocalError('');
    try {
      await onLogin(candidate);
      setHashInput('');
      setPanel('none');
    } catch {
      // 父组件负责展示后端中文错误；安全优先立即清空输入
      setHashInput('');
    }
  };

  const handleRegisterConfirm = async () => {
    setLocalError('');
    try {
      await onRegister();
      setPanel('none');
    } catch {
      // 父组件负责展示后端中文错误
    }
  };

  const sessionGrid = account ? (
    <dl className="vote-account-grid">
      <div>
        <dt>接入来源</dt>
        <dd>{sourceLabel(account.source)}</dd>
      </div>
      <div>
        <dt>会话有效期至</dt>
        <dd>{formatTime(account.expires_at)}</dd>
      </div>
      <div>
        <dt>最近同步时间</dt>
        <dd>{formatTime(account.last_sync_at)}</dd>
      </div>
      <div>
        <dt>最近拉取条数</dt>
        <dd>{typeof account.last_list_total === 'number' ? `${account.last_list_total} 条` : '暂无'}</dd>
      </div>
    </dl>
  ) : null;

  return (
    <section
      className={`card vote-account-card${authenticated ? ' vote-account-card-authenticated' : ''}`}
      aria-labelledby="vote-account-heading"
    >
      <div className="vote-account-head">
        <div>
          <h2 id="vote-account-heading">站点账号接入（保研定位）</h2>
          <p className="muted small">
            {transferMode
              ? '站点登录与注册在客户端内转接的目标站点网页内完成。'
              : '在本平台页内直接登录站点账号或一键注册，无需跳转外部页面。'}
          </p>
        </div>
        {authenticated && <span className="pill-badge vote-account-badge">站点账号已接入</span>}
      </div>

      {loading && <p className="muted">正在检查站点账号状态…</p>}

      {!loading && account === null && (
        <div className="alert alert-warning">
          {transferMode
            ? '站点账号状态暂不可用；仍可从下方转接入口在客户端内打开目标站点登录/注册页。'
            : '站点账号接入暂不可用，请稍后重试。'}
        </div>
      )}

      {transferMode ? (
        <>
          {!loading && account && (
            <>
              <div className="vote-account-student">
                <span className="kv-label">当前学生账号</span>
                <strong>{account.student_username || '未获取'}</strong>
              </div>
              <SavedHashBlock account={account} />
              {!enabled ? (
                <div className="alert alert-warning">
                  站点账号接入当前未启用，请稍后重试。
                </div>
              ) : authenticated ? (
                <>
                  {sessionGrid}
                  <div className="inline-actions">
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => void onRefresh()} disabled={busy}>
                      {busy ? '处理中…' : '刷新同步状态'}
                    </button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => void onLogout()} disabled={busy}>
                      退出站点账号
                    </button>
                  </div>
                </>
              ) : (
                <p className="muted small">
                  登录与注册请在上方完成。
                </p>
              )}
            </>
          )}
          <div className="inline-actions vote-account-actions">
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => onOpenTransfer?.()}
              disabled={busy}
            >
              在客户端内打开站点登录/注册页
            </button>
          </div>
          <p className="muted small">目标站点登录/注册页在页面下方客户端内转接区域打开，无需手动跳转外部链接。</p>
        </>
      ) : (
        !loading &&
        account && (
          <>
            <SavedHashBlock account={account} />

            {!enabled ? (
              <div className="alert alert-warning">站点账号接入当前未启用，请稍后重试。</div>
            ) : authenticated ? (
              <>
                <div className="vote-account-summary-row">
                  <div className="vote-account-student vote-account-student-compact">
                    <span className="kv-label">当前学生账号</span>
                    <strong>{account.student_username || '未获取'}</strong>
                  </div>
                  <div className="inline-actions vote-account-actions">
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => void onRefresh()} disabled={busy}>
                      {busy ? '处理中…' : '刷新同步状态'}
                    </button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => void onLogout()} disabled={busy}>
                      退出站点账号
                    </button>
                  </div>
                </div>
                {sessionGrid && (
                  <details className="vote-account-details">
                    <summary>账号与会话状态</summary>
                    {sessionGrid}
                  </details>
                )}
              </>
            ) : (
              <>
                <p className="muted small">
                  {savedHashLoginAvailable
                    ? '当前账号已保存站点 Hash，可直接登录站点账号，无需重新填写；也可使用其他 Hash 或一键注册。'
                    : '已有 Hash 用户可直接登录；也可使用“一键注册”创建新账号。'}
                </p>
                {savedLoginPending && (
                  <p className="muted small" role="status">正在使用已保存 Hash 登录站点账号…</p>
                )}
                <div className="inline-actions vote-account-actions">
                  {savedHashLoginAvailable ? (
                    <>
                      <button
                        type="button"
                        className="btn btn-primary"
                        onClick={() => void onLoginSaved?.()}
                        disabled={busy}
                      >
                        {busy && savedLoginPending ? '登录中…' : displayError ? '重新登录站点账号' : '登录站点账号'}
                      </button>
                      <button
                        type="button"
                        className="btn btn-secondary"
                        onClick={() => {
                          setLocalError('');
                          setPanel(panel === 'login' ? 'none' : 'login');
                        }}
                        aria-expanded={panel === 'login'}
                        disabled={busy}
                      >
                        使用其他 Hash 登录
                      </button>
                      <button
                        type="button"
                        className="btn btn-secondary"
                        onClick={() => void handleRegisterConfirm()}
                        disabled={busy}
                      >
                        {busy && !savedLoginPending ? '注册中…' : '一键注册'}
                      </button>
                    </>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="btn btn-primary"
                        onClick={() => {
                          setLocalError('');
                          setPanel(panel === 'login' ? 'none' : 'login');
                        }}
                        aria-expanded={panel === 'login'}
                        disabled={busy}
                      >
                        登录站点账号
                      </button>
                      <button
                        type="button"
                        className="btn btn-secondary"
                        onClick={() => void handleRegisterConfirm()}
                        disabled={busy}
                      >
                        {busy ? '注册中…' : '一键注册'}
                      </button>
                    </>
                  )}
                </div>

                {panel === 'login' && (
                  <form className="vote-account-form form-stack" onSubmit={handleLoginSubmit}>
                    <label className="field">
                      <span>站点 Hash（手动登录不自动保存；一键注册的 Hash 会保存到账号）</span>
                      <input
                        type="password"
                        aria-label="站点 Hash"
                        autoComplete="off"
                        spellCheck={false}
                        value={hashInput}
                        onChange={(event) => setHashInput(event.target.value)}
                        placeholder="粘贴你的站点 Hash"
                      />
                    </label>
                    <div className="inline-actions">
                      <button className="btn btn-primary" type="submit" disabled={busy}>
                        {busy ? '登录中…' : '登录并接入站点账号'}
                      </button>
                      <button
                        className="btn btn-ghost"
                        type="button"
                        onClick={() => {
                          setPanel('none');
                          setHashInput('');
                          setLocalError('');
                        }}
                        disabled={busy}
                      >
                        取消登录
                      </button>
                    </div>
                  </form>
                )}
              </>
            )}
          </>
        )
      )}

      {message && !displayError && <div className="alert alert-success">{message}</div>}
      {displayError && <div className="alert alert-error" role="alert">{displayError}</div>}
    </section>
  );
}
