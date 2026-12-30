/* 运营控制台定位投稿记录页：
   - 只展示一套客户端保研定位投稿记录（不再重复展示空的“发布记录”列表）；
   - 列表展示客户端用户、投稿内容、站点投稿编号与转发状态，点击可查看完整投稿信息与站点反馈（投票/点赞/评论）；
   - 统一展示客户端学生在保研定位网站注册/登录后绑定的账号与 Hash，并可设置/替换/清除 Hash。 */
import { useCallback, useEffect, useState } from 'react';
import { formatLocalDateTime } from '../../utils/time';
import { adminFetch } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { Paginated } from '../../api/adminTypes';
import AdminVoteHashPanel from '../../components/AdminVoteHashPanel';
import StatusBadge from '../../components/StatusBadge';

interface VoteSubmissionAdminItem {
  id: string;
  user_id: string | null;
  username: string | null;
  status: string;
  site_submission_id: number | null;
  site_base_url: string;
  adapter: string;
  payload: Record<string, any>;
  created_at: string | null;
  updated_at: string | null;
  forwarded_at: string | null;
  error_message: string | null;
  feedback?: {
    available?: boolean;
    notice?: string;
    votes?: Record<string, number>;
    likeCount?: number;
    commentCount?: number;
    isLiked?: boolean;
    myVote?: string | null;
    fetched_at?: string | null;
  };
  comments?: { id: number; content: string; createdAt?: string }[];
  comment_total?: number;
}

interface VoteAccountAdminItem {
  user_id: string;
  username: string;
  student_no: string | null;
  full_name: string | null;
  college: string | null;
  major: string | null;
  vote_hash_status: string;
  vote_hash_saved_at: string | null;
  vote_hash_masked: string | null;
  vote_hash_source: string | null;
  vote_hash_source_label: string | null;
}

function shortTime(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalDateTime(value);
}

function valueText(value: any): string {
  if (value === null || value === undefined || value === '') return '未填写';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function submissionSummary(item: VoteSubmissionAdminItem): string {
  const payload = item.payload || {};
  const school = payload.schoolName || payload.targetSchool?.name || payload.school || '';
  const tier = payload.schoolTier || payload.targetSchool?.tier || '';
  const rank = payload.rank;
  const total = payload.totalStudents;
  const pieces = [school, tier].filter(Boolean).join(' · ');
  if (pieces) return pieces;
  if (rank) return `排名 ${rank}${total ? ` / ${total}` : ''}`;
  return '保研定位投稿';
}

/** 定位投稿记录页：客户端投稿详情/反馈 + 站点账号 Hash 统一管理。 */
export default function AdminPublish() {
  const [submissions, setSubmissions] = useState<VoteSubmissionAdminItem[]>([]);
  const [submissionTotal, setSubmissionTotal] = useState(0);
  const [submissionQ, setSubmissionQ] = useState('');
  const [submissionLoading, setSubmissionLoading] = useState(true);
  const [submissionError, setSubmissionError] = useState('');
  const [selected, setSelected] = useState<VoteSubmissionAdminItem | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');

  const [accounts, setAccounts] = useState<VoteAccountAdminItem[]>([]);
  const [accountTotal, setAccountTotal] = useState(0);
  const [accountQ, setAccountQ] = useState('');
  const [accountLoading, setAccountLoading] = useState(true);
  const [accountError, setAccountError] = useState('');
  const [hashTarget, setHashTarget] = useState<VoteAccountAdminItem | null>(null);

  const loadSubmissions = useCallback(async () => {
    setSubmissionLoading(true);
    setSubmissionError('');
    try {
      const params = new URLSearchParams({ page: '1', page_size: '100' });
      if (submissionQ.trim()) params.set('q', submissionQ.trim());
      const res = await adminFetch<Paginated<VoteSubmissionAdminItem>>(`/admin/vote-submissions?${params.toString()}`);
      setSubmissions(res.items || []);
      setSubmissionTotal(res.total || 0);
    } catch (err) {
      setSubmissionError(err instanceof ApiError ? err.message : '客户端投稿记录加载失败');
    } finally {
      setSubmissionLoading(false);
    }
  }, [submissionQ]);

  const loadAccounts = useCallback(async () => {
    setAccountLoading(true);
    setAccountError('');
    try {
      const params = new URLSearchParams({ page: '1', page_size: '100' });
      if (accountQ.trim()) params.set('q', accountQ.trim());
      const res = await adminFetch<Paginated<VoteAccountAdminItem>>(`/admin/vote-accounts?${params.toString()}`);
      setAccounts(res.items || []);
      setAccountTotal(res.total || 0);
    } catch (err) {
      setAccountError(err instanceof ApiError ? err.message : '站点账号加载失败');
    } finally {
      setAccountLoading(false);
    }
  }, [accountQ]);

  useEffect(() => {
    document.title = '定位投稿记录 · 运营控制台';
    void loadSubmissions();
    void loadAccounts();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openSubmission = async (item: VoteSubmissionAdminItem) => {
    setSelected(item);
    setDetailError('');
    setDetailLoading(true);
    try {
      const res = await adminFetch<{ item: VoteSubmissionAdminItem }>(`/admin/vote-submissions/${item.id}`);
      setSelected(res.item);
    } catch (err) {
      setDetailError(err instanceof ApiError ? err.message : '投稿详情加载失败');
    } finally {
      setDetailLoading(false);
    }
  };

  return (
    <div className="page admin-publish-page">
      <div className="page-head">
        <div>
          <h1>定位投稿记录</h1>
          <p className="muted">查看客户端学生提交的保研定位投稿、站点举手反馈与站点账号 Hash；记录与客户端使用同一份数据。</p>
        </div>
        <div className="page-head-actions">
          <button type="button" className="btn btn-ghost" onClick={() => { void loadSubmissions(); void loadAccounts(); }}>
            刷新
          </button>
        </div>
      </div>

      {(submissionError || accountError) && (
        <div className="banner-stack">
          {submissionError && <div className="alert alert-error" role="alert">{submissionError}</div>}
          {accountError && <div className="alert alert-error" role="alert">{accountError}</div>}
        </div>
      )}

      <section className="card admin-table-card" aria-labelledby="vote-submissions-heading">
        <div className="section-head">
          <div>
            <h2 id="vote-submissions-heading">客户端保研定位投稿</h2>
            <p className="muted small">与客户端提交同库同步；点击“查看详情”查看完整投稿信息和投出去的站点反馈。</p>
          </div>
          <form className="search-form" onSubmit={(event) => { event.preventDefault(); void loadSubmissions(); }}>
            <input value={submissionQ} onChange={(e) => setSubmissionQ(e.target.value)} placeholder="按用户名、状态或内容搜索" aria-label="投稿记录搜索" maxLength={200} />
            <button className="btn btn-ghost btn-sm" type="submit">搜索</button>
          </form>
        </div>
        {submissionLoading ? (
          <div className="page-loading">正在加载客户端投稿…</div>
        ) : submissions.length === 0 ? (
          <p className="muted">客户端暂无保研定位投稿记录。</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>客户端用户</th>
                  <th>目标院校 / 投稿信息</th>
                  <th>站点投稿编号</th>
                  <th>状态</th>
                  <th>站点反馈</th>
                  <th>提交时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {submissions.map((item) => (
                  <tr key={item.id}>
                    <td>{item.username || item.user_id || '—'}</td>
                    <td className="small">
                      {submissionSummary(item)}
                      <div className="muted">排名：{valueText(item.payload?.rank)} / {valueText(item.payload?.totalStudents)}</div>
                    </td>
                    <td>{item.site_submission_id ?? '—'}</td>
                    <td><StatusBadge status={item.status} /></td>
                    <td className="small">
                      {item.feedback?.available
                        ? `投票 ${item.feedback.votes?.total ?? 0} · 点赞 ${item.feedback.likeCount ?? 0} · 评论 ${item.feedback.commentCount ?? 0}`
                        : item.feedback?.notice || '暂无反馈'}
                    </td>
                    <td className="small">{shortTime(item.created_at)}</td>
                    <td>
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => void openSubmission(item)}>
                        查看详情
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {submissionTotal > submissions.length && <p className="muted small">仅展示前 {submissions.length} / {submissionTotal} 条，请使用搜索缩小范围。</p>}
      </section>

      {selected && (
        <section className="card admin-table-card" aria-labelledby="vote-submission-detail-heading">
          <div className="section-head">
            <div>
              <h2 id="vote-submission-detail-heading">投稿详情</h2>
              <p className="muted small">客户端用户：{selected.username || selected.user_id || '—'} · 状态：{selected.status} · 站点投稿编号：{selected.site_submission_id ?? '—'}</p>
            </div>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSelected(null)}>关闭</button>
          </div>
          {detailLoading && <div className="page-loading">正在加载投稿详情与站点反馈…</div>}
          {detailError && <div className="alert alert-error">{detailError}</div>}
          {selected.feedback?.available ? (
            <div className="knowledge-meta">
              <span>OQ：{selected.feedback.votes?.OQ ?? 0}</span>
              <span>刚好：{selected.feedback.votes?.刚好 ?? 0}</span>
              <span>不行：{selected.feedback.votes?.不行 ?? 0}</span>
              <span>总票数：{selected.feedback.votes?.total ?? 0}</span>
              <span>点赞：{selected.feedback.likeCount ?? 0}</span>
              <span>评论：{selected.feedback.commentCount ?? 0}</span>
              <span>我的投票：{selected.feedback.myVote || '未投票'}</span>
              <span>回读时间：{shortTime(selected.feedback.fetched_at)}</span>
            </div>
          ) : (
            <p className="muted small submission-feedback-empty">
              {selected.feedback?.notice && !selected.feedback.notice.includes('站点 Hash') && !selected.feedback.notice.includes('完成登录')
                ? selected.feedback.notice
                : '暂无可回读的站点反馈'}
            </p>
          )}
          {(selected.comments || []).length > 0 && (
            <ul className="small-list">
              {(selected.comments || []).map((comment) => (
                <li key={comment.id}>{comment.content}{comment.createdAt ? `（${shortTime(comment.createdAt)}）` : ''}</li>
              ))}
            </ul>
          )}
          <details className="doc-content">
            <summary>查看投稿完整内容</summary>
            <pre className="doc-pre">{JSON.stringify(selected.payload || {}, null, 2)}</pre>
          </details>
        </section>
      )}


      <section className="card admin-table-card" aria-labelledby="vote-accounts-heading">
        <div className="section-head">
          <div>
            <h2 id="vote-accounts-heading">站点账号与 Hash</h2>
            <p className="muted small">统一查看客户端账号在保研定位网站注册/登录后绑定的 Hash 状态与保存时间。</p>
          </div>
          <form className="search-form" onSubmit={(event) => { event.preventDefault(); void loadAccounts(); }}>
            <input value={accountQ} onChange={(e) => setAccountQ(e.target.value)} placeholder="按用户名、学号或姓名搜索" aria-label="站点账号搜索" maxLength={64} />
            <button className="btn btn-ghost btn-sm" type="submit">搜索</button>
          </form>
        </div>
        {accountLoading ? (
          <div className="page-loading">正在加载站点账号…</div>
        ) : accounts.length === 0 ? (
          <p className="muted">暂无已绑定站点 Hash 的客户端账号。</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>客户端用户名</th>
                  <th>学号</th>
                  <th>姓名</th>
                  <th>学院 / 专业</th>
                  <th>站点 Hash</th>
                  <th>保存时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {accounts.map((item) => (
                  <tr key={item.user_id}>
                    <td>{item.username}</td>
                    <td>{item.student_no || '—'}</td>
                    <td>{item.full_name || '—'}</td>
                    <td className="small">{item.college || '—'} / {item.major || '—'}</td>
                    <td>{item.vote_hash_status === 'saved' ? `已保存${item.vote_hash_masked ? `（${item.vote_hash_masked}）` : ''}` : '未保存'}</td>
                    <td className="small">{shortTime(item.vote_hash_saved_at)}</td>
                    <td>
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setHashTarget(item)}>
                        管理 Hash
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {accountTotal > accounts.length && <p className="muted small">仅展示前 {accounts.length} / {accountTotal} 条，请使用搜索缩小范围。</p>}
      </section>

      {hashTarget && (
        <div
          className="account-modal-backdrop"
          onMouseDown={(event) => { if (event.target === event.currentTarget) setHashTarget(null); }}
        >
          <div className="account-modal card" role="dialog" aria-modal="true" aria-labelledby="vote-hash-dialog-title">
            <div className="account-modal-head">
              <h2 id="vote-hash-dialog-title">站点 Hash：{hashTarget.username}</h2>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setHashTarget(null)}>关闭</button>
            </div>
            <AdminVoteHashPanel
              key={hashTarget.user_id}
              userId={hashTarget.user_id}
              initialStatus={hashTarget.vote_hash_status === 'saved' ? 'saved' : 'none'}
              initialSavedAt={hashTarget.vote_hash_saved_at}
              initialMasked={hashTarget.vote_hash_masked}
              onChanged={() => { void loadAccounts(); }}
            />
          </div>
        </div>
      )}
    </div>
  );
}
