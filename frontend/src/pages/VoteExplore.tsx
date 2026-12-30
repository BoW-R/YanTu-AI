/* 保研定位页：在本平台页内提供站点账号 Hash 登录、一键注册、账号状态同步与定位投稿列表、排序、投票、点赞和本地分页。
   所有站点请求仅走同源 /api/vote-explore/*；手动登录 Hash 仅经由卡片输入框提交一次并立即清空，不写入存储、URL 或日志；
   一键注册产生的 Hash 由后端加密绑定到当前账号，本页从 /account 读取并长期展示。
   目标站点未启用、不可达或会话过期时给出中文提示，不编造任何站点数据。 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  createVoteSubmission,
  fetchMyVoteSubmissions,
  fetchVoteAccount,
  fetchVoteExplore,
  fetchVoteExploreMeta,
  fetchVoteSession,
  loginVoteSession,
  loginVoteSessionWithSavedHash,
  logoutVoteSession,
  registerVoteAccount,
  submitVote,
  toggleVoteLike,
} from '../api/voteExplore';
import { ApiError } from '../api/client';
import type {
  VoteAccountStatus,
  VoteExploreMeta,
  VoteMySubmission,
  VoteRegisterResult,
  VoteSessionStatus,
  VoteSubmission,
  VoteSubmissionCreatePayload,
  VoteSubmissionCreateResponse,
} from '../api/voteExploreTypes';
import Pagination from '../components/Pagination';
import SafeLink from '../components/SafeLink';
import VoteMySubmissions from '../components/VoteMySubmissions';
import VoteSiteAccountCard from '../components/VoteSiteAccountCard';
import VoteSubmissionCard from '../components/VoteSubmissionCard';
import VoteSubmissionForm from '../components/VoteSubmissionForm';
import { safeHttpUrl } from '../utils/url';

const PAGE_SIZE = 20;
const SESSION_ERROR_CODES = new Set(['vote_session_required', 'vote_session_expired', 'vote_hash_invalid']);
const DEFAULT_NOTICE = '在本平台登录或注册站点账号后查看定位投稿列表、投票、点赞与评论互动。';

/** 判断元数据是否仍为旧版网页转接配置（仅显式 transfer_only=true 且存在目标地址时成立）。 */
function isTransferMode(meta: VoteExploreMeta): boolean {
  return meta.transfer_only === true && Boolean(meta.transfer?.target_url);
}

function isVoteAccountStatus(data: unknown): data is VoteAccountStatus {
  if (!data || typeof data !== 'object') return false;
  const record = data as Record<string, unknown>;
  return typeof record.enabled === 'boolean' && typeof record.authenticated === 'boolean';
}

function unauthenticatedAccount(
  meta: VoteExploreMeta | null,
  session?: VoteSessionStatus | null,
): VoteAccountStatus {
  return {
    enabled: meta?.enabled !== false,
    student_username: '',
    authenticated: Boolean(session?.authenticated),
    expires_at: session?.expires_at ?? null,
    source: null,
    created_at: null,
    last_sync_at: null,
    last_list_total: null,
    saved_hash: null,
    saved_hash_status: 'none',
    saved_hash_source: null,
    saved_hash_source_label: null,
    saved_hash_saved_at: null,
    saved_hash_notice: null,
  };
}

/** 保研定位组件：页内账号接入、投稿列表、排序、投票、点赞与本地分页。 */
export default function VoteExplore() {
  const [meta, setMeta] = useState<VoteExploreMeta | null>(null);
  const [checking, setChecking] = useState(true);
  const [metaError, setMetaError] = useState('');
  const [reloadToken, setReloadToken] = useState(0);
  const [account, setAccount] = useState<VoteAccountStatus | null>(null);
  const [accountLoading, setAccountLoading] = useState(true);
  const [accountBusy, setAccountBusy] = useState(false);
  const [savedLoginPending, setSavedLoginPending] = useState(false);
  const [accountError, setAccountError] = useState('');
  const [accountMessage, setAccountMessage] = useState('');
  const [items, setItems] = useState<VoteSubmission[]>([]);
  const [total, setTotal] = useState(0);
  const [sort, setSort] = useState('time');
  const [page, setPage] = useState(1);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState('');
  const [listReloadToken, setListReloadToken] = useState(0);
  const [mySubmissions, setMySubmissions] = useState<VoteMySubmission[]>([]);
  const [myLoading, setMyLoading] = useState(false);
  const [myRefreshing, setMyRefreshing] = useState(false);
  const [myError, setMyError] = useState('');
  const [myNotice, setMyNotice] = useState<string | null>(null);
  const [myReloadToken, setMyReloadToken] = useState(0);
  const [submissionNotice, setSubmissionNotice] = useState('');
  const autoLoginKeyRef = useRef<string | null>(null);
  const autoLoginInFlightRef = useRef(false);
  const suppressAutoLoginRef = useRef(false);

  useEffect(() => {
    document.title = '保研定位 · 研途智策';
  }, []);

  useEffect(() => {
    let cancelled = false;
    setChecking(true);
    setMetaError('');
    setMeta(null);
    setAccount(null);
    setAccountLoading(true);
    setItems([]);
    setTotal(0);
    setListError('');
    setAccountError('');
    setAccountMessage('');
    setMySubmissions([]);
    setMyError('');
    setMyNotice(null);
    setSubmissionNotice('');
    (async () => {
      try {
        const metaData = await fetchVoteExploreMeta();
        if (cancelled) return;
        setMeta(metaData);
        if (!metaData.enabled || isTransferMode(metaData)) {
          setAccountLoading(false);
        }
      } catch (err) {
        if (!cancelled) setMetaError(err instanceof ApiError ? err.message : '保研定位加载失败');
      } finally {
        if (!cancelled) setChecking(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [reloadToken]);

  /** 读取站点账号状态；响应不完整或读取失败时回退用会话状态判定是否已接入。 */
  const resolveAccount = useCallback(async (): Promise<VoteAccountStatus> => {
    let raw: unknown = null;
    try {
      raw = await fetchVoteAccount();
    } catch {
      const session = await fetchVoteSession();
      return unauthenticatedAccount(null, session);
    }
    if (isVoteAccountStatus(raw)) return raw;
    const session = await fetchVoteSession();
    const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
    return {
      ...unauthenticatedAccount(null, session),
      enabled: typeof record.enabled === 'boolean' ? record.enabled : true,
      student_username: typeof record.student_username === 'string' ? record.student_username : '',
    };
  }, []);

  const loadAccount = useCallback(async () => {
    setAccountLoading(true);
    try {
      const data = await resolveAccount();
      setAccount(data);
      setAccountError('');
    } catch (err) {
      setAccount(null);
      setAccountError(err instanceof ApiError ? err.message : '站点账号状态加载失败');
    } finally {
      setAccountLoading(false);
    }
  }, [resolveAccount]);

  useEffect(() => {
    if (checking || !meta) return;
    if (!meta.enabled || isTransferMode(meta)) {
      setAccountLoading(false);
      return;
    }
    void loadAccount();
  }, [checking, meta, loadAccount]);

  const markSessionLost = useCallback((message: string) => {
    setAccount((prev) =>
      prev
        ? {
            ...prev,
            authenticated: false,
            expires_at: null,
            source: null,
            created_at: null,
            last_sync_at: null,
            last_list_total: null,
          }
        : prev,
    );
    setItems([]);
    setTotal(0);
    setPage(1);
    setListError('');
    setAccountError(message);
  }, []);

  const loadList = useCallback(
    async (nextSort: string) => {
      setListLoading(true);
      setListError('');
      try {
        const data = await fetchVoteExplore(nextSort);
        setItems(data.items || []);
        setTotal(data.total ?? data.items?.length ?? 0);
        setPage(1);
      } catch (err) {
        if (err instanceof ApiError && SESSION_ERROR_CODES.has(err.code || '')) {
          markSessionLost(err.message);
        } else {
          setListError(err instanceof ApiError ? err.message : '保研定位数据加载失败');
        }
      } finally {
        setListLoading(false);
      }
    },
    [markSessionLost],
  );

  /** 读取本人投稿记录与回读反馈；兼容旧 mock 返回空对象，按空列表处理。 */
  const loadMySubmissions = useCallback(async (refresh = false) => {
    if (refresh) {
      setMyRefreshing(true);
    } else {
      setMyLoading(true);
    }
    setMyError('');
    try {
      const data = await fetchMyVoteSubmissions(refresh);
      const record = (data && typeof data === 'object' ? data : {}) as Record<string, unknown>;
      const rawItems = Array.isArray(record.items) ? record.items : [];
      setMySubmissions(rawItems as VoteMySubmission[]);
      setMyNotice(typeof record.feedback_notice === 'string' ? record.feedback_notice : null);
    } catch (err) {
      setMyError(err instanceof ApiError ? err.message : '我的投稿记录加载失败，请稍后重试');
    } finally {
      if (refresh) {
        setMyRefreshing(false);
      } else {
        setMyLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (checking || !meta) return;
    if (!meta.enabled || isTransferMode(meta)) return;
    void loadMySubmissions(false);
  }, [checking, meta, myReloadToken, loadMySubmissions]);

  const authenticated = Boolean(account?.authenticated);
  const metaEnabled = Boolean(meta?.enabled);
  const transferMode = meta ? isTransferMode(meta) : false;

  useEffect(() => {
    if (!metaEnabled || transferMode || !authenticated) return;
    void loadList(sort);
  }, [metaEnabled, transferMode, authenticated, sort, listReloadToken, loadList]);

  const handleLogin = async (hash: string) => {
    setAccountBusy(true);
    setAccountError('');
    setAccountMessage('');
    try {
      const session = await loginVoteSession(hash);
      let next: VoteAccountStatus;
      try {
        next = await resolveAccount();
      } catch {
        next = { ...unauthenticatedAccount(meta, session), source: 'login' };
      }
      if (!next.authenticated && session.authenticated) {
        next = { ...next, authenticated: true, expires_at: session.expires_at ?? next.expires_at };
      }
      setAccount(next);
      setPage(1);
      setListReloadToken((value) => value + 1);
      setMyReloadToken((value) => value + 1);
      setAccountMessage('已完成站点账号登录并同步状态');
    } catch (err) {
      setAccountError(err instanceof ApiError ? err.message : '站点账号登录失败，请稍后重试');
      throw err;
    } finally {
      setAccountBusy(false);
    }
  };

  /** 使用当前账号已保存的 Hash 直接建立站点会话（自动或手动触发），请求与响应均不含 Hash。 */
  const handleSavedLogin = useCallback(async (automatic = false): Promise<void> => {
    if (autoLoginInFlightRef.current) return;
    autoLoginInFlightRef.current = true;
    setSavedLoginPending(true);
    setAccountBusy(true);
    setAccountError('');
    setAccountMessage('');
    try {
      const session = await loginVoteSessionWithSavedHash();
      let next: VoteAccountStatus;
      try {
        next = await resolveAccount();
      } catch {
        next = { ...unauthenticatedAccount(meta, session), source: 'login' };
      }
      if (!next.authenticated && session.authenticated) {
        next = {
          ...next,
          authenticated: true,
          expires_at: session.expires_at ?? next.expires_at,
          source: next.source || 'login',
        };
      }
      setAccount(next);
      setPage(1);
      setListReloadToken((value) => value + 1);
      setMyReloadToken((value) => value + 1);
      setAccountMessage('已使用当前账号保存的 Hash 登录站点账号');
    } catch (err) {
      setAccountError(
        err instanceof ApiError
          ? err.message
          : automatic
            ? '已保存的 Hash 自动登录失败，请重新登录或使用其他 Hash'
            : '已保存的 Hash 登录失败，请稍后重试',
      );
    } finally {
      autoLoginInFlightRef.current = false;
      setSavedLoginPending(false);
      setAccountBusy(false);
    }
  }, [meta, resolveAccount]);

  // 账号已保存 Hash 且当前未登录时自动登录一次；失败不循环重试，主动退出后本页不立即回登。
  useEffect(() => {
    if (checking || !metaEnabled || transferMode || accountLoading) return;
    if (!account || account.authenticated) return;
    if (account.saved_hash_status !== 'saved') return;
    if (suppressAutoLoginRef.current) return;
    const attemptKey = `${account.saved_hash_saved_at || ''}:${account.saved_hash_source || ''}`;
    if (autoLoginKeyRef.current === attemptKey) return;
    autoLoginKeyRef.current = attemptKey;
    void handleSavedLogin(true);
  }, [checking, metaEnabled, transferMode, accountLoading, account, handleSavedLogin]);

  const handleRegister = async () => {
    setAccountBusy(true);
    setAccountError('');
    setAccountMessage('');
    try {
      const result: VoteRegisterResult = await registerVoteAccount();
      let next: VoteAccountStatus;
      try {
        next = await resolveAccount();
      } catch {
        next = { ...unauthenticatedAccount(meta), source: 'register' };
      }
      if (!next.authenticated && result.authenticated) {
        next = {
          ...next,
          authenticated: true,
          expires_at: result.expires_at ?? next.expires_at,
          source: result.source || 'register',
        };
      }
      setAccount(next);
      setPage(1);
      setListReloadToken((value) => value + 1);
      setMyReloadToken((value) => value + 1);
      setAccountMessage('已完成新用户注册并接入站点账号');
    } catch (err) {
      setAccountError(err instanceof ApiError ? err.message : '站点账号注册失败，请稍后重试');
      throw err;
    } finally {
      setAccountBusy(false);
    }
  };

  const handleLogout = async () => {
    // 主动退出站点会话后保留账号绑定 Hash，但本页面不立即自动回登（刷新页面后可再次自动登录）
    suppressAutoLoginRef.current = true;
    setAccountBusy(true);
    setAccountError('');
    setAccountMessage('');
    try {
      await logoutVoteSession();
      setAccountMessage('已退出站点账号');
    } catch (err) {
      setAccountError(err instanceof ApiError ? err.message : '退出站点账号失败');
    } finally {
      try {
        const next = await resolveAccount();
        setAccount({
          ...next,
          authenticated: false,
          expires_at: null,
          source: null,
          created_at: null,
          last_sync_at: null,
          last_list_total: null,
        });
      } catch {
        setAccount((prev) =>
          prev
            ? {
                ...prev,
                authenticated: false,
                expires_at: null,
                source: null,
                created_at: null,
                last_sync_at: null,
                last_list_total: null,
              }
            : prev,
        );
      }
      setItems([]);
      setTotal(0);
      setPage(1);
      setListError('');
      setMyReloadToken((value) => value + 1);
      setAccountBusy(false);
    }
  };

  const handleRefresh = async () => {
    setAccountBusy(true);
    setAccountError('');
    setAccountMessage('');
    try {
      const next = await resolveAccount();
      setAccount(next);
      if (next.authenticated) {
        setListReloadToken((value) => value + 1);
      }
      setMyReloadToken((value) => value + 1);
      setAccountMessage('已刷新站点账号状态');
    } catch (err) {
      setAccountError(err instanceof ApiError ? err.message : '刷新站点账号状态失败');
    } finally {
      setAccountBusy(false);
    }
  };

  const handleSessionError = (err: unknown): boolean => {
    if (err instanceof ApiError && SESSION_ERROR_CODES.has(err.code || '')) {
      markSessionLost(err.message);
      return true;
    }
    return false;
  };

  const handleVote = async (id: number, vote: string) => {
    try {
      const result = await submitVote(id, vote);
      setItems((prev) =>
        prev.map((item) =>
          item.id === id ? { ...item, votes: result.distribution, myVote: result.myVote } : item,
        ),
      );
    } catch (err) {
      if (!handleSessionError(err)) throw err;
    }
  };

  const handleLike = async (id: number) => {
    try {
      const result = await toggleVoteLike(id);
      setItems((prev) =>
        prev.map((item) =>
          item.id === id ? { ...item, isLiked: result.isLiked, likeCount: result.likeCount } : item,
        ),
      );
    } catch (err) {
      if (!handleSessionError(err)) throw err;
    }
  };

  const handleCreateSubmission = async (
    payload: VoteSubmissionCreatePayload,
  ): Promise<VoteSubmissionCreateResponse> => {
    setSubmissionNotice('');
    try {
      const result = await createVoteSubmission(payload);
      const siteId = result.record?.site_submission_id;
      setSubmissionNotice(
        result.notice ||
          (siteId ? `投稿已转发至站点，投稿编号 #${siteId}` : '投稿已转发至站点'),
      );
      setListReloadToken((value) => value + 1);
      void loadMySubmissions(true);
      return result;
    } catch (err) {
      if (err instanceof ApiError && SESSION_ERROR_CODES.has(err.code || '')) {
        markSessionLost(err.message);
        void loadMySubmissions(false);
      }
      throw err;
    }
  };

  const pageItems = useMemo(
    () => items.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE),
    [items, page],
  );

  if (checking) return <div className="page-loading">正在加载保研定位…</div>;

  if (metaError && !meta) {
    return (
      <div className="page vote-explore-page">
        <div className="page-head">
          <div>
            <h1>保研定位</h1>
            <p className="muted">{DEFAULT_NOTICE}</p>
          </div>
        </div>
        <div className="alert alert-error" role="alert">{metaError}</div>
        <div className="inline-actions">
          <button type="button" className="btn btn-primary btn-sm" onClick={() => setReloadToken((v) => v + 1)}>
            重新加载
          </button>
        </div>
      </div>
    );
  }
  if (!meta) return null;

  if (!meta.enabled) {
    return (
      <div className="page vote-explore-page">
        <div className="page-head">
          <div>
            <h1>保研定位</h1>
            <p className="muted">{DEFAULT_NOTICE}</p>
          </div>
        </div>
        <div className="alert alert-warning" role="alert">
          保研定位当前暂未开放，请稍后重试。
        </div>
        <div className="inline-actions">
          <button type="button" className="btn btn-primary btn-sm" onClick={() => setReloadToken((v) => v + 1)}>
            重新加载
          </button>
        </div>
      </div>
    );
  }

  if (isTransferMode(meta)) {
    const targetUrl = safeHttpUrl(meta.transfer?.target_url || meta.explore_url || '');
    return (
      <div className="page vote-explore-page">
        <div className="page-head">
          <div>
            <h1>保研定位</h1>
            <p className="muted">{meta.notice || DEFAULT_NOTICE}</p>
          </div>
        </div>
        <div className="alert alert-info" role="note">
          当前配置已更新，请重新加载页面；也可在新标签打开目标站点查看。
        </div>
        <div className="inline-actions">
          <button type="button" className="btn btn-primary btn-sm" onClick={() => setReloadToken((v) => v + 1)}>
            重新加载
          </button>
          {targetUrl && (
            <SafeLink className="btn btn-secondary btn-sm" href={targetUrl}>
              在新标签打开目标站点
            </SafeLink>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="page vote-explore-page">
      <div className="page-head">
        <div>
          <h1>保研定位</h1>
          <p className="muted">{meta.notice || DEFAULT_NOTICE}</p>
        </div>
        {authenticated && (
          <div className="page-head-actions">
            {safeHttpUrl(meta.explore_url) && (
              <SafeLink className="btn btn-ghost btn-sm" href={meta.explore_url}>
                在新标签打开目标站点
              </SafeLink>
            )}
          </div>
        )}
      </div>

      <div className="vote-explore-layout">
        <aside className="vote-explore-sidebar" aria-label="站点账号区">
          <VoteSiteAccountCard
            account={account}
            loading={accountLoading}
            busy={accountBusy}
            error={accountError}
            message={accountMessage}
            onLogin={handleLogin}
            onLoginSaved={() => handleSavedLogin(false)}
            savedLoginPending={savedLoginPending}
            onRegister={handleRegister}
            onLogout={handleLogout}
            onRefresh={handleRefresh}
          />
        </aside>

        <div className="vote-explore-content">
          {authenticated && (
            <>
              {listError && <div className="alert alert-error" role="alert">{listError}</div>}
              <section className="card vote-toolbar" aria-label="保研定位工具栏">
                <div className="vote-toolbar-row">
                  <strong>排序方式</strong>
                  <div className="vote-sort-tabs" role="group" aria-label="排序方式">
                    {meta.sort_options.map((option) => (
                      <button
                        key={option.value}
                        type="button"
                        className={`btn btn-sm ${sort === option.value ? 'btn-primary' : 'btn-ghost'}`}
                        aria-pressed={sort === option.value}
                        onClick={() => {
                          setPage(1);
                          setListError('');
                          setSort(option.value);
                        }}
                      >
                        {option.label}
                      </button>
                    ))}
                  </div>
                </div>
                <span className="muted small">共 {total} 条投稿 · 每页 {PAGE_SIZE} 条</span>
              </section>

              {listLoading ? (
                <div className="page-loading">正在拉取并整理保研定位数据…</div>
              ) : items.length === 0 ? (
                <div className="card empty-state">暂无投稿数据。</div>
              ) : (
                <>
                  <div className="vote-cards">
                    {pageItems.map((item) => (
                      <VoteSubmissionCard
                        key={item.id}
                        item={item}
                        voteOptions={meta.vote_options}
                        onVote={handleVote}
                        onLike={handleLike}
                      />
                    ))}
                  </div>
                  <Pagination page={page} pageSize={PAGE_SIZE} total={items.length} onChange={setPage} />
                </>
              )}
            </>
          )}

          {meta.submit &&
            (meta.submit.available ? (
              <>
                {submissionNotice && (
                  <div className="alert alert-success" role="status">
                    {submissionNotice}
                  </div>
                )}
                <VoteSubmissionForm
                  meta={meta}
                  authenticated={authenticated}
                  onSubmit={handleCreateSubmission}
                />
              </>
            ) : (
              <section className="card vote-submit-card" aria-labelledby="vote-submit-unavailable-heading">
                <div className="vote-account-head">
                  <div>
                    <h2 id="vote-submit-unavailable-heading">提交保研定位投稿</h2>
                    <p className="muted small">
                      {meta.submit.notice || '投稿功能暂不可用，请稍后重试。'}
                    </p>
                  </div>
                </div>
              </section>
            ))}

          {metaEnabled && !transferMode && (
            <details className="vote-content-details">
              <summary>我的投稿与反馈</summary>
              <VoteMySubmissions
                items={mySubmissions}
                loading={myLoading}
                refreshing={myRefreshing}
                error={myError}
                feedbackNotice={myNotice}
                onRefresh={() => void loadMySubmissions(true)}
              />
            </details>
          )}
        </div>
      </div>
    </div>
  );
}
