/* 运营控制台「用户分析」页：周期概览、按 UTC 自然日活跃趋势折线图、活跃学生排行与学院维度表格。
   仅调用管理员接口 /api/admin/user-analysis，全部为真实数据，无图片与外部资源；所有模块共享统计范围。 */
import { useEffect, useRef, useState } from 'react';
import { adminFetch } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { UserAnalysisResponse } from '../../api/userAnalysisTypes';
import AdminTrendChart from '../../components/AdminTrendChart';
import { formatLocalClock, formatLocalDateTime } from '../../utils/time';

type PresetPeriod = 'day' | 'week' | 'month';
type PeriodMode = PresetPeriod | 'custom';
type SortDirection = 'desc' | 'asc';

interface AppliedQuery {
  period: PeriodMode;
  startDate: string;
  endDate: string;
  college: string;
  sort: SortDirection;
}

const PRESET_LABELS: Record<PresetPeriod, string> = { day: '日', week: '周', month: '月' };

const numberFormatter = new Intl.NumberFormat('zh-CN');

function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—';
  return numberFormatter.format(Number(value));
}

function formatDecimal(value: number | null | undefined, digits: number): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—';
  return Number(value).toFixed(digits);
}

function formatPercent(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—';
  return `${(Number(value) * 100).toFixed(1)}%`;
}

function formatClock(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalClock(value);
}

function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalDateTime(value, { seconds: false });
}

/** 用户分析页面组件：加载 /admin/user-analysis，支持周期/日期/学院筛选与排行排序切换。 */
export default function AdminUserAnalysis() {
  const [data, setData] = useState<UserAnalysisResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [preset, setPreset] = useState<PeriodMode>('week');
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [collegeFilter, setCollegeFilter] = useState('');
  const [sort, setSort] = useState<SortDirection>('desc');
  const [applied, setApplied] = useState<AppliedQuery>({
    period: 'week',
    startDate: '',
    endDate: '',
    college: '',
    sort: 'desc',
  });
  const [showAllColleges, setShowAllColleges] = useState(false);
  const requestSeq = useRef(0);

  useEffect(() => {
    document.title = '用户分析 · 研途智策';
  }, []);

  useEffect(() => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setError('');
    const params = new URLSearchParams();
    if (applied.period === 'custom') {
      params.set('start_date', applied.startDate);
      params.set('end_date', applied.endDate);
    } else {
      params.set('period', applied.period);
    }
    if (applied.college.trim()) params.set('college', applied.college.trim());
    params.set('sort', applied.sort);
    params.set('limit', '10');
    adminFetch<UserAnalysisResponse>(`/admin/user-analysis?${params.toString()}`)
      .then((res) => {
        if (seq !== requestSeq.current) return;
        setData(res);
        setShowAllColleges(false);
        if (applied.period !== 'custom') {
          setStartDate(res.range.start_date);
          setEndDate(res.range.end_date);
        }
      })
      .catch((err) => {
        if (seq !== requestSeq.current) return;
        setError(err instanceof ApiError ? err.message : '用户分析数据加载失败，请稍后重试');
      })
      .finally(() => {
        if (seq === requestSeq.current) setLoading(false);
      });
  }, [applied]);

  const applyPreset = (next: PresetPeriod) => {
    setPreset(next);
    setStartDate('');
    setEndDate('');
    setApplied((prev) => ({ period: next, startDate: '', endDate: '', college: prev.college, sort: prev.sort }));
  };

  const applyCustomDates = () => {
    if (!startDate.trim() || !endDate.trim()) {
      setError('请同时选择开始日期和结束日期');
      return;
    }
    setError('');
    setPreset('custom');
    setApplied((prev) => ({
      period: 'custom',
      startDate: startDate.trim(),
      endDate: endDate.trim(),
      college: prev.college,
      sort: prev.sort,
    }));
  };

  const handleCollegeChange = (value: string) => {
    setCollegeFilter(value);
    setApplied((prev) => ({ ...prev, college: value }));
  };

  const handleSortChange = (next: SortDirection) => {
    if (next === sort) return;
    setSort(next);
    setApplied((prev) => ({ ...prev, sort: next }));
  };

  const handleReset = () => {
    setPreset('week');
    setStartDate('');
    setEndDate('');
    setCollegeFilter('');
    setSort('desc');
    setApplied({ period: 'week', startDate: '', endDate: '', college: '', sort: 'desc' });
  };

  const handleRefresh = () => {
    setApplied((prev) => ({ ...prev }));
  };

  if (loading && !data) {
    return <div className="page-loading">正在加载用户分析数据…</div>;
  }
  if (!data) {
    return (
      <div className="page admin-user-analysis-page">
        <div className="page-head">
          <div>
            <h1>用户分析</h1>
            <p className="muted">谁在活跃、学院覆盖如何；统计按 UTC 自然日计算。</p>
          </div>
        </div>
        <div className="alert alert-error" role="alert">
          {error || '用户分析数据加载失败'}
          <button type="button" className="btn btn-ghost btn-sm" onClick={handleRefresh}>
            重试
          </button>
        </div>
      </div>
    );
  }

  const periodCards: { label: string; value: string; sub: string; tone: 'blue' | 'green' | 'orange' | 'neutral' }[] = [
    {
      label: '活跃人数',
      value: formatCount(data.period.active_users),
      sub: '窗口内去重，有消息/服务/进度/档案有效交互',
      tone: 'blue',
    },
    {
      label: '周期活跃行为数',
      value: formatCount(data.period.active_behaviors),
      sub: '消息 + 服务调用 + 有效进度/档案更新',
      tone: 'green',
    },
    {
      label: '人均活跃行为',
      value: formatDecimal(data.period.behaviors_per_student, 2),
      sub: '活跃行为 ÷ 当前学生账号数',
      tone: 'orange',
    },
    {
      label: '平均日活跃人数',
      value: formatDecimal(data.period.avg_daily_active_users, 1),
      sub: '按天分别去重后的日均，含零活跃日',
      tone: 'blue',
    },
    {
      label: '当前学生账号数',
      value: formatCount(data.period.students_total),
      sub: `已补齐 ${formatCount(data.period.completed_students)} · 未补齐 ${formatCount(data.period.incomplete_students)}`,
      tone: 'neutral',
    },
  ];

  const rankingItems = data.ranking.items;
  const collegeItems = data.colleges.items;
  const visibleColleges = showAllColleges ? collegeItems : collegeItems.slice(0, 10);
  const availableColleges = data.filters.available_colleges;

  return (
    <div className="page admin-user-analysis-page">
      <div className="page-head">
        <div>
          <h1>用户分析</h1>
          <p className="muted">谁在活跃、学院覆盖如何；统计按 UTC 自然日计算，所有模块共享统计范围。</p>
        </div>
        <div className="page-head-actions">
          <span className="muted small">数据截至 {formatClock(data.generated_at)}</span>
          <button className="btn btn-ghost btn-sm" type="button" onClick={handleRefresh} disabled={loading}>
            {loading ? '刷新中…' : '刷新'}
          </button>
        </div>
      </div>

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
          <button type="button" className="btn btn-ghost btn-sm" onClick={handleRefresh}>
            重试
          </button>
        </div>
      )}

      <section className="card user-analysis-status-card" aria-label="数据状态与统计范围">
        <div className="user-analysis-status-line">
          <span className="pill-badge pill-ok">已同步</span>
          <span>
            活跃 <strong className="user-analysis-status-active">{formatCount(data.period.active_users)}</strong>{' '}
            <span className="user-analysis-note">人（窗口内去重）</span> · 数据截至 {formatClock(data.generated_at)}
          </span>
        </div>
        <div className="user-analysis-filter-row">
          <div className="segmented" role="group" aria-label="统计周期">
            {(Object.keys(PRESET_LABELS) as PresetPeriod[]).map((key) => (
              <button
                key={key}
                type="button"
                className={`btn btn-sm ${preset === key ? 'btn-primary' : 'btn-ghost'}`}
                aria-pressed={preset === key}
                onClick={() => applyPreset(key)}
              >
                {PRESET_LABELS[key]}
              </button>
            ))}
          </div>
          <label className="field inline-field user-analysis-date-field">
            <span>开始日期</span>
            <input
              type="date"
              aria-label="开始日期"
              value={startDate}
              onChange={(event) => setStartDate(event.target.value)}
            />
          </label>
          <label className="field inline-field user-analysis-date-field">
            <span>结束日期</span>
            <input
              type="date"
              aria-label="结束日期"
              value={endDate}
              onChange={(event) => setEndDate(event.target.value)}
            />
          </label>
          <button type="button" className="btn btn-secondary btn-sm" onClick={applyCustomDates}>
            应用日期
          </button>
          <label className="field inline-field user-analysis-college-field">
            <span>学院</span>
            <select
              aria-label="学院筛选"
              value={collegeFilter}
              onChange={(event) => handleCollegeChange(event.target.value)}
            >
              <option value="">全部学院</option>
              {availableColleges.map((college) => (
                <option key={college} value={college}>
                  {college}
                </option>
              ))}
            </select>
          </label>
          <button type="button" className="btn btn-ghost btn-sm" onClick={handleReset}>
            重置
          </button>
        </div>
        <div className="user-analysis-scope-line">
          <span className="muted small">
            当前范围：{data.range.start_date} 至 {data.range.end_date}（共 {formatCount(data.range.days)} 天 ·{' '}
            {data.range.timezone}）
          </span>
          <span className="pill-badge">所有模块共享统计范围</span>
        </div>
      </section>

      <section aria-labelledby="user-analysis-period-heading">
        <div className="section-head">
          <div>
            <h2 id="user-analysis-period-heading">周期概览</h2>
            <p className="muted small">所有指标共享上方统计范围；比率分母为 0 时显示「—」。</p>
          </div>
        </div>
        <div className="stat-grid admin-kpi-grid user-analysis-kpi-grid">
          {periodCards.map((card) => (
            <div key={card.label} className={`card stat-card admin-kpi-card admin-tone-${card.tone}`}>
              <span className="admin-kpi-label">
                <i className={`admin-kpi-dot admin-tone-bg-${card.tone}`} aria-hidden="true" />
                {card.label}
              </span>
              <strong>{card.value}</strong>
              <span className="muted small">{card.sub}</span>
            </div>
          ))}
        </div>
      </section>

      <section className="card trend-section admin-chart-card" aria-labelledby="user-analysis-trend-heading">
        <div className="section-head">
          <div>
            <h2 id="user-analysis-trend-heading">活跃趋势</h2>
            <p className="muted small">
              窗口内活跃 {formatCount(data.period.active_users)} 人（窗口内去重）· 日均{' '}
              {formatDecimal(data.period.avg_daily_active_users, 1)} 人（按天分别去重）
            </p>
          </div>
        </div>
        {data.trend.items.length === 0 ? (
          <p className="muted">暂无活跃趋势数据。</p>
        ) : (
          <AdminTrendChart items={data.trend.items} />
        )}
        <details className="trend-details">
          <summary>口径说明</summary>
          <ul className="small-list user-analysis-definition-list">
            <li>
              窗口内活跃人数：{data.definitions.active_user}
              。窗口内同一学生只计 1 人。
            </li>
            <li>
              按天活跃趋势：{data.definitions.daily_active_user}
              。同一学生跨天活跃会在多天分别计入，因此各天之和大于或等于窗口内去重人数，两者不能直接相加或比较。
            </li>
            <li>平均日活跃人数：{data.definitions.average_daily_active}</li>
            <li>活跃行为数：{data.definitions.active_behavior}</li>
            <li>学院活跃占比：{data.definitions.active_rate}</li>
            <li>未补齐学籍归类：{data.definitions.unknown_college}。补齐后历史行为按当前最新学院归属。</li>
          </ul>
        </details>
      </section>

      <section className="card admin-table-card" aria-labelledby="user-analysis-ranking-heading">
        <div className="section-head">
          <div>
            <h2 id="user-analysis-ranking-heading">活跃学生排行</h2>
            <p className="muted small">
              按活跃行为数排序，仅列出统计窗口内的活跃学生（最多 {formatCount(data.ranking.limit)} 名）。
            </p>
          </div>
          <div className="segmented" role="group" aria-label="排行排序">
            <button
              type="button"
              className={`btn btn-sm ${sort === 'desc' ? 'btn-primary' : 'btn-ghost'}`}
              aria-pressed={sort === 'desc'}
              onClick={() => handleSortChange('desc')}
            >
              最多
            </button>
            <button
              type="button"
              className={`btn btn-sm ${sort === 'asc' ? 'btn-primary' : 'btn-ghost'}`}
              aria-pressed={sort === 'asc'}
              onClick={() => handleSortChange('asc')}
            >
              最少
            </button>
          </div>
        </div>
        {rankingItems.length === 0 ? (
          <p className="muted">暂无活跃学生数据。</p>
        ) : (
          <ol className="admin-ranking-list">
            {rankingItems.map((item) => {
              const name = item.full_name || item.username;
              const collegeText = item.college && item.major ? `${item.college} · ${item.major}` : '学院/专业未补齐';
              return (
                <li key={item.user_id} className="admin-ranking-item">
                  <span className="admin-ranking-rank">{item.rank}</span>
                  <div className="admin-ranking-main">
                    <strong>{name}</strong>
                    <span className="muted small">
                      {collegeText} · {item.student_no ? `学号 ${item.student_no}` : '学号未补齐'}
                    </span>
                  </div>
                  <span className="admin-ranking-value">{formatCount(item.active_behaviors)} 次</span>
                </li>
              );
            })}
          </ol>
        )}
      </section>

      <section className="card admin-table-card" aria-labelledby="user-analysis-colleges-heading">
        <div className="section-head">
          <div>
            <h2 id="user-analysis-colleges-heading">学院活跃度</h2>
            <p className="muted small">
              共 {formatCount(data.colleges.total)} 个学院（含未补齐学籍）· 学生人数为当前学籍信息 · 分母为 0 显示「—」·
              未补齐账号单列
            </p>
          </div>
        </div>
        {collegeItems.length === 0 ? (
          <p className="muted">暂无学院数据。</p>
        ) : (
          <>
            <div className="table-wrap">
              <table className="data-table admin-user-analysis-table">
                <thead>
                  <tr>
                    <th>学院</th>
                    <th>学院学生人数</th>
                    <th>活跃人数</th>
                    <th>活跃占比</th>
                    <th>活跃行为数</th>
                    <th>人均活跃行为</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleColleges.map((row) => (
                    <tr key={row.college ?? 'unknown'} className={row.is_unknown ? 'admin-unknown-college-row' : undefined}>
                      <td>
                        <span>{row.display_name}</span>
                        {row.is_unknown && <span className="pill-badge admin-unknown-badge">未补齐</span>}
                      </td>
                      <td>{formatCount(row.student_count)}</td>
                      <td>{formatCount(row.active_users)}</td>
                      <td>{formatPercent(row.active_rate)}</td>
                      <td>{formatCount(row.active_behaviors)}</td>
                      <td>{formatDecimal(row.avg_behaviors, 2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {collegeItems.length > 10 && (
              <button
                type="button"
                className="btn btn-ghost btn-sm user-analysis-expand"
                onClick={() => setShowAllColleges((prev) => !prev)}
              >
                {showAllColleges ? '收起学院列表' : `展开全部（共 ${formatCount(data.colleges.total)} 个学院）`}
              </button>
            )}
            <p className="muted small user-analysis-table-note">
              学院归属按查询时最新学籍四字段确定；缺少学号/学院/专业/姓名任一字段的账号统一归入「未补齐学籍」，不计入具体学院。
              按具体学院筛选时不展示未补齐分组。
            </p>
          </>
        )}
      </section>

      <footer className="admin-user-analysis-footer muted small">
        数据截至 {formatDateTime(data.generated_at)} · 研途智策运营端 · 用户分析
      </footer>
    </div>
  );
}
