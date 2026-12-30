/* vote /explore 投稿卡片：以纯文本与内联样式安全渲染归一化字段，支持投票、点赞与进入详情评论。 */
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError } from '../api/client';
import type { VoteOtherInfoSectionKey, VoteSubmission } from '../api/voteExploreTypes';
import TargetSchoolInfo from './TargetSchoolInfo';

const OTHER_INFO_SECTION_LABELS: { key: VoteOtherInfoSectionKey; label: string }[] = [
  { key: 'school', label: '学校' },
  { key: 'rank', label: '排名' },
  { key: 'awards', label: '获奖' },
  { key: 'research', label: '科研' },
  { key: 'intention', label: '意向' },
];

interface VoteSubmissionCardProps {
  item: VoteSubmission;
  voteOptions: string[];
  onVote: (id: number, vote: string) => Promise<void>;
  onLike: (id: number) => Promise<void>;
  showDetailLink?: boolean;
}

function valueOrDash(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  return String(value);
}

/** 投稿卡片组件：字段使用标签列与值列网格，长文本自然换行不出现孤字错位。 */
export default function VoteSubmissionCard({
  item,
  voteOptions,
  onVote,
  onLike,
  showDetailLink = true,
}: VoteSubmissionCardProps) {
  const [pending, setPending] = useState('');
  const [actionError, setActionError] = useState('');
  const legacyOtherEntries = Object.entries(item.otherInfo || {});
  const sectionOtherInfoGroups = OTHER_INFO_SECTION_LABELS.map(({ key, label }) => {
    const rawEntries = item.sectionOtherInfo?.[key];
    const entries = Array.isArray(rawEntries) ? rawEntries : [];
    return { key, label, entries };
  }).filter((group) => group.entries.length > 0);
  const hasSectionOtherInfo = sectionOtherInfoGroups.length > 0;
  const hasLegacyOtherInfo = legacyOtherEntries.length > 0;

  const runAction = async (key: string, action: () => Promise<void>) => {
    setPending(key);
    setActionError('');
    try {
      await action();
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : '操作失败，请稍后重试');
    } finally {
      setPending('');
    }
  };

  return (
    <article className="card vote-card" aria-labelledby={`vote-title-${item.id}`}>
      <div className="vote-card-head">
        <div className="vote-card-title-wrap">
          <div className="vote-card-tags">
            {item.schoolTier && <span className="pill-badge pill-ok">{item.schoolTier}</span>}
            <span className="pill-badge">投稿 #{item.id}</span>
          </div>
          <h3 id={`vote-title-${item.id}`}>
            {item.title || `${valueOrDash(item.schoolName)} · 定位投稿`}
          </h3>
          <p className="muted small">
            {valueOrDash(item.createdAt)}
            {item.editedAt ? ` · 编辑于 ${item.editedAt}` : ''}
          </p>
        </div>
        {showDetailLink && (
          <div className="vote-card-head-actions">
            <Link className="btn btn-ghost btn-sm" to={`/vote-explore/${item.id}`}>
              查看详情
            </Link>
          </div>
        )}
      </div>

      {item.description && <p className="vote-description">{item.description}</p>}

      <dl className="vote-field-grid">
        <div className="vote-field">
          <dt>学校层次</dt>
          <dd>{valueOrDash(item.schoolTier)}</dd>
        </div>
        <div className="vote-field">
          <dt>学校名称</dt>
          <dd>{valueOrDash(item.schoolName)}</dd>
        </div>
        <div className="vote-field">
          <dt>英语成绩</dt>
          <dd>
            {item.englishType || item.englishScore
              ? `${item.englishType || '英语'} ${item.englishScore || ''}`.trim()
              : '—'}
          </dd>
        </div>
        <div className="vote-field">
          <dt>专业排名</dt>
          <dd>
            {item.rank || item.totalStudents
              ? `${item.rank || '—'} / ${item.totalStudents || '—'}`
              : '—'}
          </dd>
        </div>
      </dl>

      <TargetSchoolInfo
        targetSchool={item.targetSchool}
        targetSchools={item.targetSchools}
        status={item.targetSchoolStatus}
      />

      <div className="vote-sections">
        <section className="vote-section">
          <h4>奖项与荣誉</h4>
          {item.awards.length === 0 ? (
            <p className="muted small">暂无</p>
          ) : (
            <ul className="vote-list">
              {item.awards.map((award, index) => (
                <li key={index}>
                  {[award.category, award.name, award.scope, award.rank].filter(Boolean).join(' · ') || '—'}
                </li>
              ))}
            </ul>
          )}
        </section>
        <section className="vote-section">
          <h4>科研经历</h4>
          {item.research.length === 0 ? (
            <p className="muted small">暂无</p>
          ) : (
            <ul className="vote-list">
              {item.research.map((researchItem, index) => (
                <li key={index}>
                  <div>
                    {[
                      researchItem.conferenceName,
                      researchItem.conferenceTier,
                      researchItem.result,
                      researchItem.authorPosition,
                      researchItem.direction,
                    ]
                      .filter(Boolean)
                      .join(' · ') || '—'}
                  </div>
                  {researchItem.title && <div className="small">论文/项目：{researchItem.title}</div>}
                  {researchItem.description && (
                    <div className="muted small vote-multiline">{researchItem.description}</div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
        {(hasSectionOtherInfo || hasLegacyOtherInfo) && (
          <section className="vote-section">
            <h4>其他信息</h4>
            {hasSectionOtherInfo && (
              <div className="vote-other-info-groups">
                {sectionOtherInfoGroups.map(({ key, label, entries }) => (
                  <div className="vote-other-info-group" key={key}>
                    <h5>{label}</h5>
                    <dl className="vote-field-grid">
                      {entries.map((entry, index) => (
                        <div className="vote-field" key={`${key}-${index}`}>
                          <dt>{entry.label || '补充说明'}</dt>
                          <dd className="vote-multiline">{entry.content || '—'}</dd>
                        </div>
                      ))}
                    </dl>
                  </div>
                ))}
              </div>
            )}
            {hasLegacyOtherInfo && (
              <dl className="vote-field-grid">
                {legacyOtherEntries.map(([key, value]) => (
                  <div className="vote-field" key={key}>
                    <dt>{key}</dt>
                    <dd className="vote-multiline">{value || '—'}</dd>
                  </div>
                ))}
              </dl>
            )}
          </section>
        )}
      </div>

      <div className="vote-actions">
        <div className="vote-vote-buttons" role="group" aria-label={`投稿 ${item.id} 投票`}>
          {voteOptions.map((option) => {
            const count = item.votes?.[option] ?? 0;
            const selected = item.myVote === option;
            return (
              <button
                key={option}
                type="button"
                className={`btn btn-sm vote-choice ${selected ? 'vote-choice-active' : 'btn-ghost'}`}
                aria-pressed={selected}
                disabled={pending !== ''}
                onClick={() => void runAction(`vote-${option}`, () => onVote(item.id, option))}
              >
                {option} · {count}
              </button>
            );
          })}
          <span className="muted small vote-total">共 {item.votes?.total ?? 0} 票</span>
        </div>
        <div className="vote-interact-buttons">
          <button
            type="button"
            className={`btn btn-sm ${item.isLiked ? 'vote-choice vote-choice-active' : 'btn-ghost'}`}
            aria-pressed={item.isLiked}
            disabled={pending !== ''}
            onClick={() => void runAction('like', () => onLike(item.id))}
          >
            {item.isLiked ? '已点赞' : '点赞'} · {item.likeCount}
          </button>
          {showDetailLink ? (
            <Link className="btn btn-ghost btn-sm" to={`/vote-explore/${item.id}`}>
              评论 · {item.commentCount}
            </Link>
          ) : (
            <span className="muted small">评论 · {item.commentCount}</span>
          )}
        </div>
      </div>
      {actionError && <p className="alert alert-error vote-action-error">{actionError}</p>}
    </article>
  );
}
