/* 运营控制台概览页：8 张指标卡按语义分两组（每组桌面 4 列单行）+ 12 列显式栅格运营概览
   + 数据源同步状态表与最近失败同步；指标唯一主展示，全部来自真实接口，无图片元素。 */
import { useEffect, useState, type ReactNode } from 'react';
import { adminFetch } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import StatusBadge from '../../components/StatusBadge';
import { AdminDistributionBars, AdminHealthBar } from '../../components/AdminCharts';
import { serviceLabel } from '../../utils/serviceLabels';
import { formatLocalDateTime } from '../../utils/time';

type AdminTone = 'blue' | 'orange' | 'green' | 'neutral';

const CRAWL_STATUS_LABELS: Record<string, string> = {
  pending: '等待中',
  running: '运行中',
  success: '成功',
  failed: '失败',
  cancelled: '已取消',
};

const LOCAL_FALLBACK_NOTICE =
  '未配置模型服务商余额查询地址或查询失败，已回退为平台本地累计用量；本地累计仅代表本平台统计，不代表服务商账户总余额。';

function formatTime(value: string | null | undefined): string {
  if (!value) return '从未同步';
  return formatLocalDateTime(value, { seconds: false });
}

function formatRecordTime(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalDateTime(value, { seconds: false });
}

function bucketText(bucket: any): { calls: number; totalTokens: number } {
  return {
    calls: Number(bucket?.calls ?? 0),
    totalTokens: Number(bucket?.total_tokens ?? 0),
  };
}

/** 提示列摘要（纯展示派生，不修改接口字段）：默认单行摘要，完整文案在 title 与 <details> 中。 */
function compactSourceHint(source: any): { summary: string; full: string } {
  const status = String(source?.last_sync_status || '');
  const notice = typeof source?.notice === 'string' ? source.notice.trim() : '';
  const errorMessage =
    typeof source?.last_error_message === 'string' ? source.last_error_message.trim() : '';
  if (status === 'failed') {
    const summary = source?.last_success_at ? '同步失败，展示缓存' : '同步失败，暂无缓存';
    return { summary, full: notice || errorMessage || '未知原因' };
  }
  if (status === 'never' && source?.source_type !== 'manual') {
    return { summary: '尚未同步，需手动触发', full: notice };
  }
  if (notice) {
    const summary = notice.length > 24 ? `${notice.slice(0, 24)}…` : notice;
    return { summary, full: notice };
  }
  if (errorMessage) return { summary: errorMessage, full: errorMessage };
  return { summary: '—', full: '' };
}

function sourceShortId(id: unknown): string {
  const text = String(id ?? '');
  if (!text) return '';
  return text.length > 4 ? text.slice(-4) : text;
}

/** 控制台概览组件：加载 /admin/overview 并渲染核心指标、次级概览、模型用量与抓取摘要。 */
export default function AdminOverview() {
  const [data, setData] = useState<any | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [llmUsage, setLlmUsage] = useState<any | null>(null);
  const [llmRefreshing, setLlmRefreshing] = useState(false);
  const [llmError, setLlmError] = useState('');

  useEffect(() => {
    document.title = '控制台概览 · 研途智策';
    adminFetch('/admin/overview')
      .then((res) => {
        setData(res);
        if (res?.llm_usage) setLlmUsage(res.llm_usage);
      })
      .catch((err) => setError(err instanceof ApiError ? err.message : '概览加载失败'))
      .finally(() => setLoading(false));
  }, []);

  const refreshLlmBalance = async () => {
    setLlmRefreshing(true);
    setLlmError('');
    try {
      const res = await adminFetch('/admin/llm/usage?refresh=1');
      setLlmUsage(res);
    } catch (err) {
      setLlmError(err instanceof ApiError ? err.message : '模型用量刷新失败，请稍后重试');
    } finally {
      setLlmRefreshing(false);
    }
  };

  if (loading) return <div className="page-loading">正在加载控制台概览…</div>;
  if (error) return <div className="alert alert-error">{error}</div>;
  if (!data) return null;
  const counts = data.counts || {};
  const monitor = data.monitor || {};
  const monitorUsers = monitor.users || {};
  const monitorUsage = monitor.usage || {};
  const monitorOps = monitor.operations || {};
  const monitorFlags = monitor.config_flags || {};
  const crawl = data.crawl || {};
  const usage = llmUsage || data.llm_usage || {};
  const balance = usage.balance || {};
  const localUsage = usage.local_usage || {};
  const localTotal = bucketText(localUsage.total);
  const localToday = bucketText(localUsage.today);
  const balanceAvailable = Boolean(balance.available);
  const studentTotal = counts.students_total ?? monitorUsers.total ?? 0;
  const sourcesTotal = Number(counts.sources_total ?? 0);
  const sourcesEnabled = Number(counts.sources_enabled ?? 0);
  const sourcesFailed = Number(counts.sources_failed ?? 0);

  type KpiCard = { label: string; value: ReactNode; sub: string; tone: AdminTone };
  const assetCards: KpiCard[] = [
    { label: '知识条目', value: counts.entries_total, sub: `展示中 ${counts.entries_visible ?? 0}`, tone: 'blue' },
    { label: '精选链接', value: counts.curated_links_total, sub: `展示中 ${counts.curated_links_visible ?? 0}`, tone: 'green' },
    {
      label: '数据源',
      value: counts.sources_total,
      sub: '同步状态见下方',
      tone: (counts.sources_failed ?? 0) > 0 ? 'orange' : 'green',
    },
    { label: '同步任务', value: counts.sync_tasks_total, sub: `启用 ${counts.sync_tasks_enabled ?? 0}`, tone: 'green' },
  ];
  const governanceCards: KpiCard[] = [
    {
      label: '同步记录',
      value: counts.sync_records_total,
      sub: `失败 ${counts.sync_records_failed ?? 0}`,
      tone: (counts.sync_records_failed ?? 0) > 0 ? 'orange' : 'green',
    },
    {
      label: '发布记录',
      value: counts.publish_records_total,
      sub: `待人工处理 ${counts.publish_records_pending_manual ?? 0}`,
      tone: (counts.publish_records_pending_manual ?? 0) > 0 ? 'orange' : 'green',
    },
    {
      label: '学生用户',
      value: studentTotal,
      sub: '账号管理见运营监控',
      tone: 'blue',
    },
    { label: '审计日志', value: counts.audit_logs_total, sub: '已脱敏留存', tone: 'neutral' },
  ];

  const serviceRows = Object.entries(monitorUsage.service_runs_by_service || {})
    .map(([service, value]) => ({ key: service, label: serviceLabel(service), value: Number(value || 0) }))
    .sort((a, b) => b.value - a.value);
  const serviceTones: AdminTone[] = ['blue', 'green', 'orange', 'neutral'];
  const crawlCounts = crawl.candidate_counts || {};
  const latestCrawl = crawl.latest_task || null;
  const crawlTasksTotal = crawl.tasks_total ?? counts.crawl_tasks_total ?? 0;

  const sources: any[] = Array.isArray(data.sources) ? data.sources : [];
  const sourceKeyCounts = new Map<string, number>();
  for (const source of sources) {
    const key = `${source?.name ?? ''}|||${source?.source_type ?? ''}`;
    sourceKeyCounts.set(key, (sourceKeyCounts.get(key) || 0) + 1);
  }
  const isDuplicateSource = (source: any) => {
    const key = `${source?.name ?? ''}|||${source?.source_type ?? ''}`;
    return Boolean(source?.name) && (sourceKeyCounts.get(key) || 0) > 1;
  };

  const llmFullNotice = balance.notice || LOCAL_FALLBACK_NOTICE;
  const llmShortNotice = balanceAvailable
    ? '已读取服务商余额，剩余额度以上方数值为准。'
    : '暂未读取到服务商余额，当前以平台本地累计展示。';
  const balanceRemainingText = `${balance.remaining ?? '—'} ${balance.currency || ''}`.trim();

  const renderKpiCards = (cards: KpiCard[]) =>
    cards.map((card) => (
      <div key={card.label} className={`card stat-card admin-kpi-card admin-tone-${card.tone}`}>
        <span className="admin-kpi-label">
          <i className={`admin-kpi-dot admin-tone-bg-${card.tone}`} aria-hidden="true" />
          {card.label}
        </span>
        <strong>{card.value ?? 0}</strong>
        <span className="muted small admin-kpi-sub" title={card.sub}>
          {card.sub}
        </span>
      </div>
    ));

  return (
    <div className="page admin-overview-page">
      <div className="page-head">
        <div>
          <h1>运营控制台概览</h1>
          <p className="muted">管理知识库条目、精选链接、数据源与同步任务、定位求助发布记录；所有关键操作写入审计日志。</p>
        </div>
      </div>

      <div className="admin-kpi-groups">
        <section className="admin-kpi-group" aria-label="内容与数据资产">
          <h2 className="admin-kpi-group-title">内容与数据资产</h2>
          <div className="stat-grid admin-kpi-grid">{renderKpiCards(assetCards)}</div>
        </section>
        <section className="admin-kpi-group" aria-label="用户与运营治理">
          <h2 className="admin-kpi-group-title">用户与运营治理</h2>
          <div className="stat-grid admin-kpi-grid">{renderKpiCards(governanceCards)}</div>
        </section>
      </div>

      <div className="section-head"><h2>更多运营概览</h2></div>
      <section className="admin-overview-more" aria-label="更多运营概览">
        <article className="card admin-info-card admin-span-4">
          <h2>用户概览</h2>
          <div className="admin-mini-stats">
            <div className="admin-mini-stat">
              <span>今日新增</span>
              <strong>{monitorUsers.new_today ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>7 日新增</span>
              <strong>{monitorUsers.new_7d ?? counts.students_new_7d ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>30 日新增</span>
              <strong>{monitorUsers.new_30d ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>已建档案</span>
              <strong>{monitorUsers.with_profile ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>7 日活跃</span>
              <strong>{monitorUsers.active_7d ?? counts.active_users_7d ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>30 日活跃</span>
              <strong>{monitorUsers.active_30d ?? 0}</strong>
            </div>
          </div>
        </article>

        <article className="card admin-info-card admin-span-4">
          <h2>使用概览</h2>
          <div className="admin-mini-stats">
            <div className="admin-mini-stat">
              <span>会话总数</span>
              <strong>{monitorUsage.conversations_total ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>消息总数</span>
              <strong>{monitorUsage.messages_total ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>功能调用总数</span>
              <strong>{monitorUsage.service_runs_total ?? 0}</strong>
            </div>
          </div>
          {serviceRows.length > 0 ? (
            <>
              <p className="muted small admin-service-caption">各保研功能被用户实际调用的次数</p>
              <AdminDistributionBars
                data={serviceRows.map((row, index) => ({
                  key: row.key,
                  label: row.label,
                  value: row.value,
                  color: serviceTones[index % serviceTones.length],
                }))}
              />
            </>
          ) : (
            <p className="muted small">暂无功能调用数据。</p>
          )}
        </article>

        <article className="card admin-info-card admin-span-4 admin-config-card">
          <h2>管理与配置</h2>
          <div className="admin-mini-stats">
            <div className="admin-mini-stat">
              <span>管理员数</span>
              <strong>{monitorOps.admin_users_total ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>启用管理员</span>
              <strong>{monitorOps.admin_users_active ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>模型配置</span>
              <strong>{(usage.configured ?? monitorFlags.llm_configured) ? '已配置' : '未配置'}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>密钥已配置</span>
              <strong>{monitorFlags.runtime_config_secret_configured_count ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>定位总览接入</span>
              <strong>{monitorFlags.vote_explore_enabled ? '已启用' : '未启用'}</strong>
            </div>
          </div>
        </article>

        <article className="card admin-info-card admin-span-6 admin-llm-usage-card">
          <div className="section-head admin-panel-head">
            <h2>模型 API 剩余用量 / 本地累计用量</h2>
            <span className="pill-badge admin-panel-head-badge">
              {balanceAvailable ? '服务商余额口径' : '平台本地累计口径'}
            </span>
            <button
              type="button"
              className="btn btn-primary btn-sm admin-panel-action"
              onClick={() => void refreshLlmBalance()}
              disabled={llmRefreshing}
            >
              {llmRefreshing ? '正在刷新余额…' : '刷新余额'}
            </button>
          </div>
          {balanceAvailable ? (
            <>
              <div className="admin-llm-primary">
                <span>剩余额度</span>
                <strong>{balanceRemainingText}</strong>
              </div>
              <div className="admin-mini-stats">
                <div className="admin-mini-stat">
                  <span>总额度</span>
                  <strong>{balance.total ?? '—'}</strong>
                </div>
                <div className="admin-mini-stat">
                  <span>已用额度</span>
                  <strong>{balance.used ?? '—'}</strong>
                </div>
              </div>
              <p className="muted small">查询时间：{formatRecordTime(balance.queried_at)}</p>
            </>
          ) : (
            <>
              <div className="admin-mini-stats admin-llm-main-stats">
                <div className="admin-mini-stat">
                  <span>累计调用次数</span>
                  <strong>{localTotal.calls}</strong>
                </div>
                <div className="admin-mini-stat">
                  <span>累计 Token</span>
                  <strong>{localTotal.totalTokens}</strong>
                </div>
              </div>
              <p className="muted small">
                今日调用 / Token：{localToday.calls} / {localToday.totalTokens}
              </p>
            </>
          )}
          <p className="muted small admin-llm-notice-clamp" title={llmFullNotice}>
            {llmShortNotice}
          </p>
          <details className="admin-llm-details">
            <summary>口径说明</summary>
            <p>{llmFullNotice}</p>
          </details>
          {llmError && <div className="alert alert-error">{llmError}</div>}
        </article>

        <article className="card admin-info-card admin-span-6 admin-crawl-card">
          <div className="section-head admin-panel-head">
            <h2>一键抓取更新</h2>
            <span className="pill-badge">保研信息网 + 苏大各学院官网</span>
            <span className="muted small admin-panel-meta">抓取任务总数 {crawlTasksTotal}</span>
          </div>
          {latestCrawl ? (
            <>
              <p>
                最近任务：
                <StatusBadge
                  status={latestCrawl.status}
                  label={CRAWL_STATUS_LABELS[latestCrawl.status] || latestCrawl.status}
                />
                <span className="muted small"> 进度 {latestCrawl.progress_percent ?? 0}%</span>
              </p>
              <p className="muted small">{latestCrawl.summary || '暂无任务摘要'}</p>
              <p className="muted small">
                时间：{formatRecordTime(latestCrawl.started_at)} ～ {formatRecordTime(latestCrawl.finished_at)}
              </p>
            </>
          ) : (
            <p className="muted small">暂无抓取任务。可在“信息更新”页启动一键抓取更新。</p>
          )}
          <div className="admin-mini-stats">
            <div className="admin-mini-stat">
              <span>待核验</span>
              <strong>{crawlCounts.pending ?? counts.crawl_candidates_pending ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>已通过</span>
              <strong>{crawlCounts.verified ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>已拒绝</span>
              <strong>{crawlCounts.rejected ?? 0}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>已公开</span>
              <strong>{crawlCounts.published ?? 0}</strong>
            </div>
          </div>
          <div className="inline-actions admin-panel-footer">
            <a className="btn btn-secondary btn-sm" href="/admin/sync#admin-crawl-panel">
              前往信息更新
            </a>
          </div>
        </article>
      </section>

      <div className="admin-overview-grid">
        <section className="card admin-table-card admin-span-8">
          <div className="section-head admin-panel-head">
            <h2>数据源最近同步状态</h2>
            {sourcesTotal > 0 && <span className="muted small">共 {sourcesTotal} 个数据源</span>}
            <a className="btn btn-ghost btn-sm admin-panel-action" href="/admin/sources">
              管理数据源
            </a>
          </div>
          {sourcesTotal > 0 && (
            <AdminHealthBar
              segments={[
                { label: '已启用', value: sourcesEnabled, color: 'green' },
                { label: '同步异常', value: sourcesFailed, color: 'orange' },
                { label: '未启用', value: Math.max(0, sourcesTotal - sourcesEnabled), color: 'neutral' },
              ]}
            />
          )}
          {sources.length === 0 && <p className="muted">暂无数据源。</p>}
          <div className="table-wrap">
            <table className="data-table admin-sources-table">
              <colgroup>
                <col style={{ width: '26%' }} />
                <col style={{ width: '13%' }} />
                <col style={{ width: '12%' }} />
                <col style={{ width: '17%' }} />
                <col style={{ width: '32%' }} />
              </colgroup>
              <thead>
                <tr>
                  <th>名称</th>
                  <th>类型</th>
                  <th>最近状态</th>
                  <th>最近同步时间</th>
                  <th>提示</th>
                </tr>
              </thead>
              <tbody>
                {sources.map((source: any) => {
                  const hint = compactSourceHint(source);
                  const duplicate = isDuplicateSource(source);
                  const shortId = sourceShortId(source.id);
                  return (
                    <tr key={source.id ?? `${source.name}-${source.source_type}`}>
                      <td>
                        <div className="admin-source-name">
                          <span className="admin-source-name-text" title={String(source.name ?? '')}>
                            {source.name}
                          </span>
                          {duplicate && (
                            <span
                              className="pill-badge admin-source-dup"
                              title="存在同名同类型数据源，请到数据源配置页核对或停用多余项"
                            >
                              同名
                            </span>
                          )}
                        </div>
                        {duplicate && shortId && (
                          <span className="admin-source-id" title={String(source.id)}>
                            #{shortId}
                          </span>
                        )}
                      </td>
                      <td className="admin-sources-type">{source.source_type}</td>
                      <td>
                        <StatusBadge status={source.last_sync_status} />
                      </td>
                      <td
                        className="admin-sources-time"
                        title={source.last_sync_at ? undefined : '尚无同步记录'}
                      >
                        {formatRecordTime(source.last_sync_at)}
                      </td>
                      <td className="admin-sources-hint">
                        {hint.full && hint.full !== hint.summary ? (
                          <details className="admin-source-notice">
                            <summary title={hint.full}>{hint.summary}</summary>
                            <p>{hint.full}</p>
                          </details>
                        ) : (
                          <span title={hint.full || undefined}>{hint.summary}</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>

        <section className="card admin-records-card admin-span-4">
          <h2>最近失败同步</h2>
          {(data.recent_sync_failures || []).length === 0 && <p className="muted">暂无失败同步记录。</p>}
          {(data.recent_sync_failures || []).map((record: any) => (
            <div key={record.id} className="record-card admin-record-card">
              <div className="record-head">
                <strong>{record.error_code || '同步失败'}</strong>
                <StatusBadge status={record.status} />
              </div>
              <p>{record.summary}</p>
              <p className="muted small">时间：{formatRecordTime(record.started_at || record.created_at)}</p>
              {record.manual_action_hint && <p className="small">人工处理提示：{record.manual_action_hint}</p>}
            </div>
          ))}
        </section>
      </div>
    </div>
  );
}
