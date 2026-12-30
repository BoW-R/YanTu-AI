/* 保研定位投稿详情页：默认在平台页内展示归一化投稿详情、投票/点赞、评论列表与六项枚举评论表单；
   仅当旧版元数据显式标记转接时显示只读兼容提示，不猜测详情页地址。 */
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ApiError } from '../api/client';
import {
  fetchVoteExploreMeta,
  fetchVoteSubmission,
  postVoteComment,
  submitVote,
  toggleVoteLike,
} from '../api/voteExplore';
import type { VoteComment, VoteExploreMeta, VoteSubmission } from '../api/voteExploreTypes';
import SafeLink from '../components/SafeLink';
import VoteSubmissionCard from '../components/VoteSubmissionCard';
import { safeHttpUrl } from '../utils/url';

/** 判断元数据是否仍为旧版网页转接配置（仅显式 transfer_only=true 且存在目标地址时成立）。 */
function isTransferMode(meta: VoteExploreMeta): boolean {
  return meta.transfer_only === true && Boolean(meta.transfer?.target_url);
}

const COMMENT_FIELDS: { key: string; label: string }[] = [
  { key: 'stance', label: '立场' },
  { key: 'school', label: '学校层次' },
  { key: 'advisor', label: '导师' },
  { key: 'direction', label: '方向' },
  { key: 'preparation', label: '准备' },
  { key: 'degree', label: '学位' },
];
const SESSION_ERROR_CODES = new Set(['vote_session_required', 'vote_session_expired', 'vote_hash_invalid']);

/** 保研定位投稿详情组件：加载单个投稿与评论，可投票、点赞与发表评论。 */
export default function VoteExploreDetail() {
  const { id } = useParams();
  const submissionId = Number(id);
  const validId = Number.isInteger(submissionId) && submissionId > 0;
  const [meta, setMeta] = useState<VoteExploreMeta | null>(null);
  const [transferMode, setTransferMode] = useState(false);
  const [item, setItem] = useState<VoteSubmission | null>(null);
  const [comments, setComments] = useState<VoteComment[]>([]);
  const [commentTotal, setCommentTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [sessionExpired, setSessionExpired] = useState(false);
  const [form, setForm] = useState<Record<string, string>>({});
  const [submitting, setSubmitting] = useState(false);
  const [commentNotice, setCommentNotice] = useState('');
  const [commentError, setCommentError] = useState('');

  useEffect(() => {
    document.title = '投稿详情 · 保研定位 · 研途智策';
  }, []);

  const loadDetail = useCallback(async () => {
    if (!validId) {
      setError('投稿编号不合法');
      setLoading(false);
      return;
    }
    setLoading(true);
    setError('');
    setTransferMode(false);
    try {
      const metaData = await fetchVoteExploreMeta();
      setMeta(metaData);
      // 旧版转接配置下不请求投稿详情/评论代理接口，也不猜测目标站点的详情页面地址。
      if (isTransferMode(metaData)) {
        setTransferMode(true);
        setItem(null);
        setComments([]);
        setCommentTotal(0);
        return;
      }
      const detail = await fetchVoteSubmission(submissionId);
      setItem(detail.item);
      setComments(detail.comments || []);
      setCommentTotal(detail.comment_total ?? detail.comments?.length ?? 0);
    } catch (err) {
      if (err instanceof ApiError && SESSION_ERROR_CODES.has(err.code || '')) {
        setSessionExpired(true);
        setError(err.message);
      } else {
        setError(err instanceof ApiError ? err.message : '投稿详情加载失败');
      }
    } finally {
      setLoading(false);
    }
  }, [submissionId, validId]);

  useEffect(() => {
    void loadDetail();
  }, [loadDetail]);

  useEffect(() => {
    if (!meta) return;
    setForm((prev) => {
      const next = { ...prev };
      for (const field of COMMENT_FIELDS) {
        if (!next[field.key]) {
          next[field.key] = meta.comment_options[field.key]?.[0] || '';
        }
      }
      return next;
    });
  }, [meta]);

  const handleSessionError = (err: unknown): boolean => {
    if (err instanceof ApiError && SESSION_ERROR_CODES.has(err.code || '')) {
      setSessionExpired(true);
      setError(err.message);
      return true;
    }
    return false;
  };

  const handleVote = async (submissionIdValue: number, vote: string) => {
    try {
      const result = await submitVote(submissionIdValue, vote);
      setItem((prev) => (prev ? { ...prev, votes: result.distribution, myVote: result.myVote } : prev));
    } catch (err) {
      if (!handleSessionError(err)) throw err;
    }
  };

  const handleLike = async (submissionIdValue: number) => {
    try {
      const result = await toggleVoteLike(submissionIdValue);
      setItem((prev) =>
        prev ? { ...prev, isLiked: result.isLiked, likeCount: result.likeCount } : prev,
      );
    } catch (err) {
      if (!handleSessionError(err)) throw err;
    }
  };

  const handleCommentSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setSubmitting(true);
    setCommentError('');
    setCommentNotice('');
    try {
      const result = await postVoteComment(submissionId, form);
      setComments((prev) => [...prev, result.item]);
      setCommentTotal((prev) => prev + 1);
      setItem((prev) => (prev ? { ...prev, commentCount: (prev.commentCount || 0) + 1 } : prev));
      setCommentNotice('评论已发表。');
    } catch (err) {
      if (!handleSessionError(err)) {
        setCommentError(err instanceof ApiError ? err.message : '评论提交失败，请稍后重试');
      }
    } finally {
      setSubmitting(false);
    }
  };

  if (loading) return <div className="page-loading">正在加载投稿详情…</div>;

  if (transferMode) {
    const targetUrl = safeHttpUrl(meta?.transfer?.target_url || meta?.explore_url || '');
    return (
      <div className="page vote-detail-page">
        <div className="page-head">
          <div>
            <h1>投稿详情</h1>
            <p className="muted">
              当前配置已更新，请返回保研定位重新加载；也可在新标签打开目标站点。
            </p>
          </div>
          <div className="page-head-actions">
            <Link className="btn btn-ghost btn-sm" to="/vote-explore">
              返回保研定位
            </Link>
          </div>
        </div>
        <section className="card site-transfer-notice">
          <h2>请刷新保研定位配置后查看投稿详情</h2>
          <p className="muted">
            返回保研定位页点击“重新加载”后即可在此查看投稿详情、评论与互动。
          </p>
          <div className="inline-actions">
            <Link className="btn btn-primary" to="/vote-explore">
              返回保研定位
            </Link>
            {targetUrl && (
              <SafeLink className="btn btn-secondary" href={targetUrl}>
                在新标签打开目标站点
              </SafeLink>
            )}
          </div>
        </section>
      </div>
    );
  }

  if (sessionExpired) {
    return (
      <div className="page vote-detail-page">
        <div className="card empty-state">
          <h2>需要重新登录站点账号</h2>
          <p className="muted">{error || '站点会话已失效，请返回保研定位重新登录站点账号或一键注册。'}</p>
          <Link className="btn btn-primary" to="/vote-explore">
            返回保研定位
          </Link>
        </div>
      </div>
    );
  }

  if (error || !item) {
    return (
      <div className="page vote-detail-page">
        <div className="alert alert-error">{error || '未找到对应投稿'}</div>
        <div>
          <Link className="btn btn-ghost" to="/vote-explore">
            返回保研定位
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="page vote-detail-page">
      <div className="page-head">
        <div>
          <h1>投稿详情</h1>
          <p className="muted">投稿 #{item.id} · 评论与操作由本平台服务端代理目标站点完成。</p>
        </div>
        <div className="page-head-actions">
          <Link className="btn btn-ghost btn-sm" to="/vote-explore">
            返回保研定位
          </Link>
        </div>
      </div>

      <VoteSubmissionCard
        item={item}
        voteOptions={meta?.vote_options || ['OQ', '刚好', '不行']}
        onVote={handleVote}
        onLike={handleLike}
        showDetailLink={false}
      />

      <section className="card comment-section" aria-labelledby="vote-comments-heading">
        <div className="section-head">
          <h2 id="vote-comments-heading">评论（{commentTotal}）</h2>
        </div>
        {comments.length === 0 ? (
          <p className="muted">暂无评论。</p>
        ) : (
          <ul className="comment-list">
            {comments.map((comment) => (
              <li key={comment.id} className="comment-item">
                <div className="comment-meta muted small">#{comment.id} · {comment.createdAt || '时间未注明'}</div>
                <div className="comment-content vote-multiline">{comment.content}</div>
              </li>
            ))}
          </ul>
        )}

        {meta && (
          <form className="comment-form" onSubmit={handleCommentSubmit}>
            <h3>发表评论</h3>
            <div className="comment-form-grid">
              {COMMENT_FIELDS.map((field) => (
                <label className="field" key={field.key}>
                  <span>{field.label}</span>
                  <select
                    aria-label={field.label}
                    value={form[field.key] || ''}
                    onChange={(event) =>
                      setForm((prev) => ({ ...prev, [field.key]: event.target.value }))
                    }
                  >
                    {(meta.comment_options[field.key] || []).map((option) => (
                      <option key={option} value={option}>
                        {option}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
            {commentError && <div className="alert alert-error">{commentError}</div>}
            {commentNotice && <div className="alert alert-success">{commentNotice}</div>}
            <div className="comment-form-actions">
              <span className="muted small">评论内容由目标站点生成，本页按纯文本安全展示。</span>
              <button className="btn btn-primary" type="submit" disabled={submitting}>
                {submitting ? '提交中…' : '发表评论'}
              </button>
            </div>
          </form>
        )}
      </section>
    </div>
  );
}
