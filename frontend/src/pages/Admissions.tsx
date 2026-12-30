/* 夏令营与预推免查询页：直接展示保研信息网当前公开名录与原文链接，保持站点顺序，
   支持关键词/类型/院校/学院/方向关键词/年份/截止时间检索与分页；空字段展示“见原文”而不再逐条标注“暂未收录”。 */
import { useEffect, useState } from 'react';
import { apiFetch, ApiError } from '../api/client';
import ExternalCardLink from '../components/ExternalCardLink';
import { formatLocalDateTime } from '../utils/time';
import Pagination from '../components/Pagination';

/** 招生通知类型代码到中文标签映射（camp/pre_recommend/general）。 */
const TYPE_LABELS: Record<string, string> = {
  camp: '夏令营',
  pre_recommend: '预推免',
  general: '推免/招生通知',
};

const PAGE_SIZE = 20;

/** 多值字段渲染：每个值作为独立可换行 token，值间以顿号分隔。 */
function MultiValue({ values }: { values?: string[] | null }) {
  const list = (values || []).filter(Boolean);
  if (!list.length) return <span className="muted">以原文为准</span>;
  return (
    <>
      {list.map((value, idx) => (
        <span className="value-token" key={`${value}-${idx}`}>
          {idx > 0 && <span className="value-sep">、</span>}
          {value}
        </span>
      ))}
    </>
  );
}

/** 时间区间渲染：起止日期各自保持完整 token，窄宽度下整体换行。 */
function DateRange({ start, end }: { start: string; end: string }) {
  return (
    <span className="date-range">
      <span className="date-token">{start}</span>
      <span className="range-sep">至</span>
      <span className="date-token">{end}</span>
    </span>
  );
}

/** 夏令营与预推免查询页面组件：首屏直接加载已发布名录并支持筛选与分页。 */
export default function Admissions() {
  const [type, setType] = useState('');
  const [schoolTier, setSchoolTier] = useState('');
  const [school, setSchool] = useState('');
  const [college, setCollege] = useState('');
  const [major, setMajor] = useState('');
  const [year, setYear] = useState('');
  const [keyword, setKeyword] = useState('');
  const [deadlineAfter, setDeadlineAfter] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<any | null>(null);
  const [page, setPage] = useState(1);

  const search = async (nextPage = 1, overrides: Record<string, string> = {}) => {
    setLoading(true);
    setError('');
    try {
      const params = new URLSearchParams();
      const effectiveType = overrides.type ?? type;
      const effectiveTier = overrides.school_tier ?? schoolTier;
      const effectiveSchool = overrides.school ?? school;
      const effectiveCollege = overrides.college ?? college;
      const effectiveMajor = overrides.major ?? major;
      const effectiveYear = overrides.year ?? year;
      const effectiveKeyword = overrides.keyword ?? keyword;
      const effectiveDeadline = overrides.deadline_after ?? deadlineAfter;
      if (effectiveKeyword.trim()) params.set('q', effectiveKeyword.trim());
      if (effectiveType) params.set('type', effectiveType);
      if (effectiveTier) params.set('school_tier', effectiveTier);
      if (effectiveSchool.trim()) params.set('school', effectiveSchool.trim());
      if (effectiveCollege) params.set('college', effectiveCollege);
      if (effectiveMajor.trim()) params.set('major', effectiveMajor.trim());
      if (effectiveYear.trim()) params.set('year', effectiveYear.trim());
      if (effectiveDeadline) params.set('deadline_after', effectiveDeadline);
      params.set('page', String(nextPage));
      params.set('page_size', String(PAGE_SIZE));
      const res = await apiFetch<any>(`/admissions/notices?${params.toString()}`);
      setResult(res);
      setPage(nextPage);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '查询失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    document.title = '夏令营与预推免查询 · 研途智策';
    void search(1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const total = result?.total ?? result?.items?.length ?? 0;

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>夏令营与预推免信息查询</h1>
        </div>
      </div>

      <div className="card form-section">
        <div className="form-grid">
          <label className="field">
            <span>通知类型</span>
            <select value={type} onChange={(e) => setType(e.target.value)}>
              <option value="">全部类型</option>
              <option value="camp">夏令营 / 冬令营 / 科学营</option>
              <option value="pre_recommend">预推免</option>
              <option value="general">推免/招生通知</option>
            </select>
          </label>
          <label className="field">
            <span>院校层次</span>
            <select value={schoolTier} onChange={(e) => setSchoolTier(e.target.value)}>
              <option value="">全部院校</option>
              <option value="985">只看 985 院校</option>
              <option value="211">只看 211 院校</option>
              <option value="cas">只看中科院研究所</option>
            </select>
          </label>
          <label className="field">
            <span>院校</span>
            <input value={school} onChange={(e) => setSchool(e.target.value)} placeholder="例如：南京大学" />
          </label>
          <label className="field">
            <span>学院</span>
            <select value={college} onChange={(e) => setCollege(e.target.value)}>
              <option value="">全部学院</option>
              <option value="人工智能">人工智能学院</option>
              <option value="计算机">计算机学院</option>
              <option value="软件">软件学院</option>
              <option value="自动化">自动化学院</option>
              <option value="电子">电子信息学院</option>
            </select>
          </label>
          <label className="field">
            <span>专业 / 方向关键词</span>
            <input value={major} onChange={(e) => setMajor(e.target.value)} placeholder="例如：计算机" />
          </label>
          <label className="field">
            <span>适用年份</span>
            <input type="number" value={year} onChange={(e) => setYear(e.target.value)} placeholder="留空表示不限" />
          </label>
          <label className="field">
            <span>关键词</span>
            <input value={keyword} onChange={(e) => setKeyword(e.target.value)} placeholder="例如：人工智能" />
          </label>
          <label className="field">
            <span>报名截止不早于</span>
            <input type="date" value={deadlineAfter} onChange={(e) => setDeadlineAfter(e.target.value)} />
          </label>
        </div>
        <button className="btn btn-primary" onClick={() => void search(1)} disabled={loading}>
          {loading ? '查询中…' : '查询通知'}
        </button>
      </div>

      {error && (
        <div className="banner-stack">
          <div className="alert alert-error" role="alert">{error}</div>
        </div>
      )}

      {result?.meta?.notice && (
        <div className="alert alert-warning" role="status">{result.meta.notice}</div>
      )}

      {result && (
        <>
          <div className="section-head">
            <h2>查询结果（{total} 条）</h2>
            {result.meta?.last_status === 'success' && result.meta?.last_pull_at && (
              <span className="muted small">最近拉取：{formatLocalDateTime(result.meta.last_pull_at)}</span>
            )}
          </div>
          <div className="knowledge-list">
            {(result.items || []).map((item: any) => {
              const cardHref = item.official_url || item.source?.url;
              return (
                <ExternalCardLink
                  key={item.id}
                  href={cardHref}
                  className="card knowledge-card"
                  ariaLabel={`打开官网：${item.title}`}
                >
                  <div className="knowledge-head">
                    <h3>{item.title}</h3>
                  </div>
                  <div className="knowledge-meta knowledge-meta-primary">
                    <span>{item.school || '学校未标注'}{item.college ? ` · ${item.college}` : ''}</span>
                    <span>适用年份：{item.applicable_year ?? '未标注'}</span>
                    <span>发布时间：{item.published_at || '未注明'}</span>
                  </div>
                  {item.summary && <p className="small detail-block">{item.summary}</p>}
                  {Array.isArray(item.tags) && item.tags.filter((tag: string) => tag && tag !== '保研信息网' && tag !== '保研信息').length > 0 && (
                    <div className="flag-row">
                      {item.tags.filter((tag: string) => tag && tag !== '保研信息网' && tag !== '保研信息').slice(0, 5).map((tag: string) => (
                        <span className="chip" key={tag}>{tag}</span>
                      ))}
                    </div>
                  )}
                  <dl className="detail-grid">
                    <div className="detail-item">
                      <dt>招生专业</dt>
                      <dd><MultiValue values={item.majors} /></dd>
                    </div>
                    <div className="detail-item">
                      <dt>研究方向</dt>
                      <dd><MultiValue values={item.research_directions} /></dd>
                    </div>
                    <div className="detail-item">
                      <dt>报名时间</dt>
                      <dd>
                        <DateRange start={item.registration_start || '见原文'} end={item.registration_end || '见原文'} />
                      </dd>
                    </div>
                    <div className="detail-item">
                      <dt>活动时间</dt>
                      <dd>
                        <DateRange start={item.event_start || '见原文'} end={item.event_end || '见原文'} />
                      </dd>
                    </div>
                  </dl>
                  {item.requirements_text && (
                    <p className="small detail-block"><strong>申请条件：</strong>{item.requirements_text}</p>
                  )}
                  {item.materials?.length > 0 && (
                    <p className="small detail-block"><strong>申请材料：</strong>{item.materials.join('；')}</p>
                  )}
                </ExternalCardLink>
              );
            })}
            {(!result.items || result.items.length === 0) && (
              <p className="muted card">暂无符合条件的通知，可调整筛选条件后重试。</p>
            )}
          </div>
          {total > PAGE_SIZE && (
            <Pagination page={page} pageSize={PAGE_SIZE} total={total} onChange={(next) => void search(next)} />
          )}
        </>
      )}
    </div>
  );
}
