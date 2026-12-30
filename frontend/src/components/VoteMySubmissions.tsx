/* 我的投稿与反馈：展示本人投稿映射状态，并按站点投稿编号回读的投票/点赞/评论数；
   反馈不可用时只显示中文原因，不显示伪造的 0 指标；完整评论在既有详情页查看。 */
import { Link } from 'react-router-dom';
import { formatLocalDateTime } from '../utils/time';
import type { VoteMySubmission, VoteSubmissionStatus } from '../api/voteExploreTypes';

interface VoteMySubmissionsProps {
  items: VoteMySubmission[];
  loading: boolean;
  refreshing: boolean;
  error?: string;
  feedbackNotice?: string | null;
  onRefresh: () => void;
}

const STATUS_LABELS: Record<VoteSubmissionStatus, string> = {
  submitting: '提交中',
  forwarded: '已转发',
  failed: '转发失败',
  unknown: '结果待确认',
};

function formatTime(value: string | null | undefined): string {
  if (!value) return '未知';
  return formatLocalDateTime(value, { seconds: false });
}

function submissionSummary(item: VoteMySubmission): string {
  const payload = item.payload || {};
  const title = typeof payload.title === 'string' ? payload.title.trim() : '';
  const schoolName = typeof payload.schoolName === 'string' ? payload.schoolName.trim() : '';
  if (title && schoolName) return `${title} · ${schoolName}`;
  if (title) return title;
  if (schoolName) return `${schoolName} · 定位投稿`;
  return '我的定位投稿';
}

/** 我的投稿与反馈列表：展示状态、站点编号、反馈与刷新入口。 */
export default function VoteMySubmissions({
  items,
  loading,
  refreshing,
  error,
  feedbackNotice,
  onRefresh,
}: VoteMySubmissionsProps) {
  return (
    <section className="card vote-my-submissions" aria-labelledby="vote-my-submissions-heading">
      <div className="vote-account-head">
        <div>
          <h2 id="vote-my-submissions-heading">我的投稿与反馈</h2>
          <p className="muted small">
            展示本人在本平台提交的投稿记录；投票分布、点赞数与评论数由服务端按站点投稿编号从目标站点回读。
          </p>
        </div>
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          onClick={onRefresh}
          disabled={loading || refreshing}
        >
          {refreshing ? '刷新中…' : '刷新反馈'}
        </button>
      </div>

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}
      {feedbackNotice && (
        <div className="alert alert-warning" role="note">
          {feedbackNotice}
        </div>
      )}

      {loading && items.length === 0 ? (
        <div className="page-loading">正在加载我的投稿…</div>
      ) : items.length === 0 ? (
        <div className="empty-state">暂无我的投稿记录。</div>
      ) : (
        <div className="vote-cards">
          {items.map((item) => {
            const feedback = item.feedback;
            const available = feedback?.available === true;
            const statusLabel = STATUS_LABELS[item.status] || item.status;
            const needsRetryHint = item.status === 'failed' || item.status === 'unknown';
            return (
              <article className="card vote-card vote-my-card" key={item.id}>
                <div className="vote-card-head">
                  <div className="vote-card-title-wrap">
                    <div className="vote-card-tags">
                      <span className="pill-badge">{statusLabel}</span>
                      {item.site_submission_id !== null && item.site_submission_id !== undefined && (
                        <span className="pill-badge pill-ok">站点投稿 #{item.site_submission_id}</span>
                      )}
                      {item.retryable && <span className="pill-badge pill-warn">可重新填写提交</span>}
                    </div>
                    <h3>{submissionSummary(item)}</h3>
                    <p className="muted small">
                      本地记录 {item.id} · 提交时间 {formatTime(item.created_at)}
                      {item.forwarded_at ? ` · 转发时间 ${formatTime(item.forwarded_at)}` : ''}
                    </p>
                  </div>
                  {item.status === 'forwarded' &&
                    item.site_submission_id !== null &&
                    item.site_submission_id !== undefined &&
                    available && (
                      <div className="vote-card-head-actions">
                        <Link
                          className="btn btn-ghost btn-sm"
                          to={`/vote-explore/${item.site_submission_id}`}
                        >
                          查看详情与评论
                        </Link>
                      </div>
                    )}
                </div>

                {item.error_message && (
                  <div className="alert alert-warning" role="note">
                    {item.error_message}
                  </div>
                )}

                {feedback && feedback.available ? (
                  <dl className="vote-field-grid vote-feedback-grid">
                    <div className="vote-field">
                      <dt>OQ</dt>
                      <dd>{feedback.votes?.OQ ?? 0}</dd>
                    </div>
                    <div className="vote-field">
                      <dt>刚好</dt>
                      <dd>{feedback.votes?.刚好 ?? 0}</dd>
                    </div>
                    <div className="vote-field">
                      <dt>不行</dt>
                      <dd>{feedback.votes?.不行 ?? 0}</dd>
                    </div>
                    <div className="vote-field">
                      <dt>总票数</dt>
                      <dd>{feedback.votes?.total ?? 0}</dd>
                    </div>
                    <div className="vote-field">
                      <dt>点赞数</dt>
                      <dd>{feedback.likeCount}</dd>
                    </div>
                    <div className="vote-field">
                      <dt>评论数</dt>
                      <dd>{feedback.commentCount}</dd>
                    </div>
                    <div className="vote-field">
                      <dt>我的投票</dt>
                      <dd>{feedback.myVote || '未投票'}</dd>
                    </div>
                    <div className="vote-field">
                      <dt>我的点赞</dt>
                      <dd>{feedback.isLiked ? '已点赞' : '未点赞'}</dd>
                    </div>
                    <div className="vote-field vote-field-wide">
                      <dt>反馈回读时间</dt>
                      <dd>{formatTime(feedback.fetched_at)}</dd>
                    </div>
                  </dl>
                ) : (
                  <p className="muted small vote-feedback-unavailable">
                    {feedback && !feedback.available
                      ? feedback.notice
                      : '暂无可回读的站点反馈，请稍后刷新或核对站点投稿列表。'}
                  </p>
                )}

                {needsRetryHint && (
                  <p className="muted small">
                    请核对站点投稿列表后重新填写提交。
                  </p>
                )}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
