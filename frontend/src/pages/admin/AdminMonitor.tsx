/* 运营监控页：展示用户数量与活跃、使用/内容/运营指标、7/30 日趋势、服务分布与用户安全字段明细。 */
import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react';
import { adminFetch } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { MonitorSummary, MonitorTrends, MonitorUserItem, MonitorUserPage } from '../../api/monitorTypes';
import Pagination from '../../components/Pagination';
import StudentResetDialog from '../../components/StudentResetDialog';
import AdminVoteHashPanel from '../../components/AdminVoteHashPanel';
import { AdminDistributionBars } from '../../components/AdminCharts';
import { serviceLabel } from '../../utils/serviceLabels';
import { formatLocalDateTime } from '../../utils/time';

type AdminTone = 'blue' | 'orange' | 'green' | 'neutral';

function displayTime(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalDateTime(value);
}

/** 运营监控组件：加载监控概览、趋势与用户列表，支持刷新、趋势窗口切换与用户搜索分页。 */
export default function AdminMonitor() {
  const [summary, setSummary] = useState<MonitorSummary | null>(null);
  const [trends, setTrends] = useState<MonitorTrends | null>(null);
  const [trendDays, setTrendDays] = useState<7 | 30>(7);
  const [users, setUsers] = useState<MonitorUserPage | null>(null);
  const [page, setPage] = useState(1);
  const [searchInput, setSearchInput] = useState('');
  const [appliedQuery, setAppliedQuery] = useState('');
  const [loading, setLoading] = useState(true);
  const [usersLoading, setUsersLoading] = useState(false);
  const [error, setError] = useState('');
  const [usersError, setUsersError] = useState('');
  const [detailUser, setDetailUser] = useState<MonitorUserItem | null>(null);
  const [resetUser, setResetUser] = useState<MonitorUserItem | null>(null);

  const loadSummary = useCallback(async () => {
    const data = await adminFetch<MonitorSummary>('/admin/monitor/summary');
    setSummary(data);
  }, []);

  const loadTrends = useCallback(async (days: 7 | 30) => {
    const data = await adminFetch<MonitorTrends>(`/admin/monitor/trends?days=${days}`);
    setTrends(data);
  }, []);

  const loadUsers = useCallback(async (nextPage: number, query: string) => {
    setUsersLoading(true);
    setUsersError('');
    try {
      const params = new URLSearchParams({ page: String(nextPage), page_size: '20' });
      if (query.trim()) params.set('q', query.trim());
      const data = await adminFetch<MonitorUserPage>(`/admin/monitor/users?${params.toString()}`);
      setUsers(data);
    } catch (err) {
      setUsersError(err instanceof ApiError ? err.message : '用户列表加载失败');
    } finally {
      setUsersLoading(false);
    }
  }, []);

  const refreshAll = useCallback(
    async (days: 7 | 30, nextPage: number, query: string) => {
      setError('');
      try {
        await Promise.all([loadSummary(), loadTrends(days), loadUsers(nextPage, query)]);
      } catch (err) {
        setError(err instanceof ApiError ? err.message : '监控数据加载失败');
      }
    },
    [loadSummary, loadTrends, loadUsers],
  );

  useEffect(() => {
    document.title = '运营监控 · 研途智策';
    setLoading(true);
    refreshAll(7, 1, '').finally(() => setLoading(false));
  }, [refreshAll]);

  const changeDays = async (days: 7 | 30) => {
    setTrendDays(days);
    try {
      await loadTrends(days);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '趋势数据加载失败');
    }
  };

  const handleSearch = (event: FormEvent) => {
    event.preventDefault();
    const next = searchInput.trim();
    setAppliedQuery(next);
    setPage(1);
    void loadUsers(1, next);
  };

  const handlePage = (nextPage: number) => {
    setPage(nextPage);
    void loadUsers(nextPage, appliedQuery);
  };

  const handleRefresh = async () => {
    setLoading(true);
    await refreshAll(trendDays, page, appliedQuery);
    setLoading(false);
  };

  const serviceRows = useMemo(() => {
    return Object.entries(summary?.usage.service_runs_by_service || {})
      .map(([service, count]) => ({ key: service, label: serviceLabel(service), count: Number(count || 0) }))
      .sort((a, b) => b.count - a.count);
  }, [summary]);

  const serviceTotal = useMemo(
    () => serviceRows.reduce((sum, item) => sum + item.count, 0),
    [serviceRows],
  );

  const serviceTones: AdminTone[] = ['blue', 'green', 'orange', 'neutral'];

  const trendMax = useMemo(() => {
    const values = (trends?.items || []).flatMap((item) => [
      item.new_users,
      item.active_users,
      item.messages,
      item.service_runs,
    ]);
    return Math.max(1, ...values);
  }, [trends]);

  if (loading && !summary) return <div className="page-loading">正在加载运营监控数据…</div>;
  if (error && !summary) return <div className="alert alert-error">{error}</div>;
  if (!summary) return null;

  const u = summary.users;
  const userCards: { label: string; value: number; sub: string; tone: AdminTone }[] = [
    { label: '用户总数', value: u.total, sub: `今日新增 ${u.new_today}`, tone: 'blue' },
    { label: '近 7 日新增', value: u.new_7d, sub: `近 30 日 ${u.new_30d}`, tone: 'orange' },
    { label: '已建立档案', value: u.with_profile, sub: `有会话 ${u.with_conversation} · 用过功能 ${u.with_service_run}`, tone: 'green' },
    { label: '7 日活跃用户', value: u.active_7d, sub: `30 日活跃 ${u.active_30d}`, tone: 'blue' },
  ];
  const operationCards: { label: string; value: number; sub: string; tone: AdminTone }[] = [
    {
      label: '功能调用总量',
      value: summary.usage.service_runs_total,
      sub: `会话 ${summary.usage.conversations_total} · 消息 ${summary.usage.messages_total}`,
      tone: 'blue',
    },
    {
      label: '知识内容',
      value: summary.content.entries_total,
      sub: `展示中 ${summary.content.entries_visible} · 精选链接 ${summary.content.curated_links_total}`,
      tone: 'green',
    },
    {
      label: '数据源与同步',
      value: summary.content.sources_total,
      sub: `启用 ${summary.content.sources_enabled} · 异常 ${summary.content.sources_failed} · 任务 ${summary.operations.sync_tasks_total}`,
      tone: summary.content.sources_failed > 0 ? 'orange' : 'green',
    },
    {
      label: '同步记录',
      value: summary.operations.sync_records_total,
      sub: `近 7 日 ${summary.operations.sync_records_last_7d} · 失败 ${summary.operations.sync_records_failed}`,
      tone: summary.operations.sync_records_failed > 0 ? 'orange' : 'green',
    },
    {
      label: '发布记录',
      value: summary.operations.publish_records_total,
      sub: `待人工 ${summary.operations.publish_records_pending_manual} · 已记录回执 ${summary.operations.publish_records_recorded_manual}`,
      tone: 'orange',
    },
    {
      label: '审计与管理员',
      value: summary.operations.audit_logs_total,
      sub: `管理员 ${summary.operations.admin_users_total} · 启用 ${summary.operations.admin_users_active}`,
      tone: 'neutral',
    },
  ];

  return (
    <div className="page admin-monitor-page">
      <div className="page-head">
        <div>
          <h1>运营监控</h1>
          <p className="muted">查看用户数量、活跃情况、业务使用与内容运营指标；统计按 UTC 自然日计算。</p>
        </div>
        <div className="page-head-actions">
          <span className="muted small">生成时间：{displayTime(summary.generated_at)}</span>
          <button className="btn btn-ghost btn-sm" type="button" onClick={handleRefresh} disabled={loading}>
            {loading ? '刷新中…' : '刷新'}
          </button>
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      <section aria-labelledby="monitor-user-heading">
        <div className="section-head">
          <div>
            <h2 id="monitor-user-heading">用户指标</h2>
            <p className="muted small">{summary.definitions.active_user}</p>
          </div>
          <span className="pill-badge">密钥类配置已配置 {summary.config_flags.runtime_config_secret_configured_count} 项</span>
        </div>
        <div className="stat-grid admin-kpi-grid admin-kpi-grid-4">
          {userCards.map((card) => (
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

      <section aria-labelledby="monitor-operation-heading">
        <div className="section-head">
          <h2 id="monitor-operation-heading">运营指标</h2>
          <span className="muted small">
            模型服务：{summary.config_flags.llm_configured ? '已配置' : '本地降级'} · 定位总览接入：
            {summary.config_flags.vote_explore_enabled ? '已启用' : '未启用'}
          </span>
        </div>
        <div className="stat-grid admin-kpi-grid">
          {operationCards.map((card) => (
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

      <section className="card trend-section admin-chart-card" aria-labelledby="monitor-trend-heading">
        <div className="section-head">
          <div>
            <h2 id="monitor-trend-heading">活跃趋势</h2>
            <p className="muted small">每日新增用户、活跃用户、消息与功能调用量</p>
          </div>
          <div className="segmented" role="group" aria-label="趋势时间窗口">
            <button
              type="button"
              className={`btn btn-sm ${trendDays === 7 ? 'btn-primary' : 'btn-ghost'}`}
              onClick={() => changeDays(7)}
              aria-pressed={trendDays === 7}
            >
              近 7 天
            </button>
            <button
              type="button"
              className={`btn btn-sm ${trendDays === 30 ? 'btn-primary' : 'btn-ghost'}`}
              onClick={() => changeDays(30)}
              aria-pressed={trendDays === 30}
            >
              近 30 天
            </button>
          </div>
        </div>
        {!trends || trends.items.length === 0 ? (
          <p className="muted">暂无趋势数据。</p>
        ) : (
          <>
            <div className="trend-legend" aria-hidden="true">
              <span><i className="trend-dot trend-dot-new" />新增用户</span>
              <span><i className="trend-dot trend-dot-active" />活跃用户</span>
              <span><i className="trend-dot trend-dot-msg" />消息</span>
              <span><i className="trend-dot trend-dot-run" />功能调用</span>
            </div>
            <div className="trend-chart" aria-hidden="true">
              {trends.items.map((item) => (
                <div
                  className="trend-row"
                  key={item.date}
                  title={`${item.date} 新增用户 ${item.new_users} · 活跃用户 ${item.active_users} · 消息 ${item.messages} · 功能调用 ${item.service_runs}`}
                >
                  <span className="trend-date">{item.date.slice(5)}</span>
                  <div className="trend-bars">
                    {[
                      { value: item.new_users, cls: 'trend-dot-new' },
                      { value: item.active_users, cls: 'trend-dot-active' },
                      { value: item.messages, cls: 'trend-dot-msg' },
                      { value: item.service_runs, cls: 'trend-dot-run' },
                    ].map((bar, index) => (
                      <span
                        key={index}
                        className={`trend-bar ${bar.cls}`}
                        style={{ height: `${Math.max(4, Math.round((bar.value / trendMax) * 100))}%` }}
                      />
                    ))}
                  </div>
                  <span className="muted small trend-values">
                    新增 {item.new_users} · 活跃 {item.active_users} · 消息 {item.messages} · 功能 {item.service_runs}
                  </span>
                </div>
              ))}
            </div>
            <details className="trend-details">
              <summary>查看趋势数据表</summary>
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>日期</th>
                      <th>新增用户</th>
                      <th>活跃用户</th>
                      <th>消息</th>
                      <th>功能调用</th>
                    </tr>
                  </thead>
                  <tbody>
                    {trends.items.map((item) => (
                      <tr key={item.date}>
                        <td>{item.date}</td>
                        <td>{item.new_users}</td>
                        <td>{item.active_users}</td>
                        <td>{item.messages}</td>
                        <td>{item.service_runs}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          </>
        )}
      </section>

      <section className="card admin-chart-card" aria-labelledby="monitor-service-heading">
        <div className="section-head">
          <div>
            <h2 id="monitor-service-heading">各功能调用次数</h2>
            <p className="muted small">统计用户使用各项保研功能的次数，按调用次数从高到低排列，总计 {serviceTotal} 次。</p>
          </div>
        </div>
        {serviceRows.length === 0 ? (
          <p className="muted">暂无功能调用数据。</p>
        ) : (
          <>
            <AdminDistributionBars
              data={serviceRows.map((row, index) => ({
                key: row.key,
                label: row.label,
                value: row.count,
                color: serviceTones[index % serviceTones.length],
              }))}
            />
            <details className="trend-details">
              <summary>查看功能调用明细</summary>
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>功能模块</th>
                      <th>调用次数</th>
                    </tr>
                  </thead>
                  <tbody>
                    {serviceRows.map((row) => (
                      <tr key={row.key}>
                        <td>{row.label}</td>
                        <td>{row.count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          </>
        )}
      </section>

      <section className="card admin-table-card" aria-labelledby="monitor-users-heading">
        <div className="section-head">
          <div>
            <h2 id="monitor-users-heading">用户列表</h2>
            <p className="muted small">仅展示安全统计字段；不返回登录密码哈希、档案正文或聊天内容；站点 Hash 仅显示是否已保存。</p>
          </div>
          <form className="search-form" onSubmit={handleSearch}>
            <input
              type="search"
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
              placeholder="按用户名、学号或姓名搜索"
              aria-label="按用户名、学号或姓名搜索"
              maxLength={64}
            />
            <button className="btn btn-ghost btn-sm" type="submit">
              搜索
            </button>
          </form>
        </div>
        {usersError && <div className="alert alert-error">{usersError}</div>}
        {usersLoading ? (
          <div className="page-loading">正在加载用户列表…</div>
        ) : !users || users.items.length === 0 ? (
          <p className="muted">暂无用户数据。</p>
        ) : (
          <>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>用户名</th>
                    <th>学号</th>
                    <th>姓名</th>
                    <th>学院</th>
                    <th>专业</th>
                    <th>注册时间</th>
                    <th>已建档</th>
                    <th>会话数</th>
                    <th>消息数</th>
                    <th>功能调用数</th>
                    <th>最近活跃</th>
                    <th>站点 Hash</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {users.items.map((item) => (
                    <tr key={item.id}>
                      <td>{item.username}</td>
                      <td>{item.student_no || '—'}</td>
                      <td>{item.full_name || '—'}</td>
                      <td>{item.college || '—'}</td>
                      <td>{item.major || '—'}</td>
                      <td>{displayTime(item.created_at)}</td>
                      <td>{item.has_profile ? '是' : '否'}</td>
                      <td>{item.conversation_count}</td>
                      <td>{item.message_count}</td>
                      <td>{item.service_run_count}</td>
                      <td>{displayTime(item.last_active_at)}</td>
                      <td>{item.vote_hash_status === 'saved' ? '已保存' : '未保存'}</td>
                      <td>
                        <div className="inline-actions">
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            onClick={() => setDetailUser(item)}
                          >
                            账户详情
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() => setResetUser(item)}
                          >
                            重置密码
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination page={users.page} pageSize={users.page_size} total={users.total} onChange={handlePage} />
          </>
        )}
      </section>

      {detailUser && (
        <div
          className="account-modal-backdrop"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setDetailUser(null);
          }}
        >
          <div className="account-modal card" role="dialog" aria-modal="true" aria-labelledby="student-detail-title">
            <div className="account-modal-head">
              <h2 id="student-detail-title">学生账户详情</h2>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setDetailUser(null)}>
                关闭
              </button>
            </div>
            <dl className="account-info-list">
              <div>
                <dt>用户名</dt>
                <dd>{detailUser.username}</dd>
              </div>
              <div>
                <dt>学号</dt>
                <dd>{detailUser.student_no || '—'}</dd>
              </div>
              <div>
                <dt>姓名</dt>
                <dd>{detailUser.full_name || '—'}</dd>
              </div>
              <div>
                <dt>学院</dt>
                <dd>{detailUser.college || '—'}</dd>
              </div>
              <div>
                <dt>专业</dt>
                <dd>{detailUser.major || '—'}</dd>
              </div>
              <div>
                <dt>用户 ID</dt>
                <dd>{detailUser.id}</dd>
              </div>
              <div>
                <dt>注册时间</dt>
                <dd>{displayTime(detailUser.created_at)}</dd>
              </div>
              <div>
                <dt>最近活跃</dt>
                <dd>{displayTime(detailUser.last_active_at)}</dd>
              </div>
              <div>
                <dt>是否已建档</dt>
                <dd>{detailUser.has_profile ? '是' : '否'}</dd>
              </div>
              <div>
                <dt>会话 / 消息 / 功能调用</dt>
                <dd>
                  {detailUser.conversation_count} / {detailUser.message_count} / {detailUser.service_run_count}
                </dd>
              </div>
            </dl>
            <AdminVoteHashPanel
              key={detailUser.id}
              userId={detailUser.id}
              initialStatus={detailUser.vote_hash_status || 'none'}
              initialSavedAt={detailUser.vote_hash_saved_at || null}
              initialMasked={detailUser.vote_hash_masked || null}
              onChanged={() => void loadUsers(page, appliedQuery)}
            />
            <p className="muted small">
              系统仍只保存不可逆登录密码哈希；保研定位站点 Hash 为用户账号绑定凭证，加密保存并仅向本人与管理员展示。
            </p>
          </div>
        </div>
      )}

      <StudentResetDialog
        open={Boolean(resetUser)}
        user={resetUser}
        onClose={() => setResetUser(null)}
      />
    </div>
  );
}
