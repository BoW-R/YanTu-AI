/* 导师评价网数据源面板：展示权威脱敏快照覆盖、一键拉取/更新与后台运行过程。
   账号/Cookie 不进入浏览器、不落库；如需联网采集只使用服务器进程运行时环境凭证，失败自动回退发布快照。 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { adminFetch, adminPost } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { AdminSourceItem } from '../../api/adminTypes';
import { formatLocalDateTime } from '../../utils/time';

interface DatasetStats {
  planned_count?: number;
  item_count?: number;
  site_review_count?: number;
  teacher_review_count?: number;
  department_com_count?: number;
  schools_covered?: number;
  teachers_covered?: number;
  gaps_count?: number;
  collected_at?: string;
  updated_at?: string;
  partial?: boolean;
  dataset_version?: string;
}

interface SyncStep {
  key: string;
  label: string;
  status: string;
  detail?: string | null;
}

interface SyncJob {
  job_id: string;
  record_id?: string | null;
  status: string;
  progress_percent?: number;
  current_stage?: string;
  current_stage_label?: string;
  current_stage_detail?: string | null;
  steps?: SyncStep[];
  counts?: Record<string, number>;
  dataset?: DatasetStats;
  error_code?: string | null;
  error_message?: string | null;
  summary?: string;
  refresh_mode?: string | null;
  started_at?: string;
  finished_at?: string | null;
}

interface LatestResponse {
  job?: SyncJob | null;
  dataset?: DatasetStats;
  credential_status?: { configured?: boolean; hint?: string; env_keys?: string[] };
}

const TERMINAL = new Set(['success', 'failed', 'cancelled', 'skipped']);
const STEP_STATUS_LABELS: Record<string, string> = {
  pending: '等待中',
  running: '进行中',
  success: '已完成',
  skipped: '已跳过',
  failed: '失败',
  cancelled: '已取消',
};

function jobStatusLabel(status: string): string {
  if (status === 'success') return '更新成功';
  if (status === 'failed') return '更新失败';
  if (status === 'running') return '正在更新';
  if (status === 'skipped') return '已跳过';
  return status || '尚未更新';
}

/** 导师评价网数据源一键拉取/更新组件。 */
export default function AdminDaoshipingjiaSyncPanel({
  source,
  onUpdated,
}: {
  source: AdminSourceItem;
  onUpdated?: () => void;
}) {
  const initialDataset = (source.config?.dataset_stats || {}) as DatasetStats;
  const [dataset, setDataset] = useState<DatasetStats>(initialDataset);
  const [job, setJob] = useState<SyncJob | null>(null);
  const [credential, setCredential] = useState<{ configured?: boolean; hint?: string; env_keys?: string[] }>(
    source.credential_status || {},
  );
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const timerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const applyLatest = useCallback((res: LatestResponse) => {
    if (res.dataset && Object.keys(res.dataset).length > 0) setDataset(res.dataset);
    if (res.credential_status) setCredential(res.credential_status);
    if (res.job) setJob(res.job);
    return res.job || null;
  }, []);

  const pollOnce = useCallback(
    async (sourceId: string) => {
      try {
        const res = await adminFetch<LatestResponse>(`/admin/sources/${sourceId}/refresh/latest`);
        if (!mountedRef.current) return;
        const next = applyLatest(res || {});
        if (next && TERMINAL.has(String(next.status || ''))) {
          clearTimer();
          setBusy(false);
          onUpdated?.();
        }
      } catch (err) {
        if (!mountedRef.current) return;
        clearTimer();
        setBusy(false);
        setError(err instanceof ApiError ? err.message : '同步进度读取失败');
      }
    },
    [applyLatest, clearTimer, onUpdated],
  );

  const startPolling = useCallback(
    (sourceId: string) => {
      clearTimer();
      void pollOnce(sourceId);
      timerRef.current = window.setInterval(() => {
        void pollOnce(sourceId);
      }, 1500);
    },
    [clearTimer, pollOnce],
  );

  useEffect(() => {
    mountedRef.current = true;
    const load = async () => {
      setLoading(true);
      setError('');
      try {
        const res = await adminFetch<LatestResponse>(`/admin/sources/${source.id}/refresh/latest`);
        if (!mountedRef.current) return;
        const latest = applyLatest(res || {});
        if (latest && ['running', 'pending'].includes(String(latest.status || ''))) {
          setBusy(true);
          startPolling(source.id);
        }
      } catch (err) {
        if (mountedRef.current) setError(err instanceof ApiError ? err.message : '导师评价网数据状态读取失败');
      } finally {
        if (mountedRef.current) setLoading(false);
      }
    };
    void load();
    return () => {
      mountedRef.current = false;
      clearTimer();
    };
  }, [applyLatest, clearTimer, source.id, startPolling]);

  const handleStart = async () => {
    setBusy(true);
    setError('');
    try {
      const res = await adminPost<{ job: SyncJob }>(`/admin/sources/${source.id}/refresh`, {});
      if (res?.job) setJob(res.job);
      startPolling(source.id);
      onUpdated?.();
    } catch (err) {
      setBusy(false);
      setError(err instanceof ApiError ? err.message : '启动导师评价网更新失败');
    }
  };

  const running = Boolean(job && ['running', 'pending'].includes(String(job.status || '')));
  const percent = Math.max(0, Math.min(100, Number(job?.progress_percent || 0)));
  const steps = Array.isArray(job?.steps) ? job!.steps! : [];
  const riskNote = credential.configured
    ? '服务器已注入运行时采集凭证：点击后将优先尝试联网采集；采集权限、验证码或页面结构异常时自动保留旧快照并回退已发布脱敏快照，凭证仅存在进程内存，不写入控制台。'
    : '当前未配置运行时采集凭证：点击后直接读取服务器已发布的脱敏快照并幂等刷新知识库，不需要登录，不保存账号或 Cookie。';

  return (
    <section className="card daoshipingjia-panel" aria-label="导师评价网一键拉取更新">
      <div className="daoshipingjia-panel-head">
        <div>
          <h3>导师评价网 · 一键拉取 / 更新</h3>
          <p className="muted small">
            方法：读取已授权采集并脱敏的公开评价快照，校验后按内置键写入导师评价知识库；保留人工编辑、隐藏与下架记录，全程使用规则与结构化解析，不调用 AI，也不会写入敏感信息。
          </p>
        </div>
        <span className="status-pill status-success">规则模式 · 无需 AI</span>
      </div>

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}

      <div className="admin-crawl-counts" aria-label="导师评价网数据覆盖">
        <span className="admin-crawl-count-chip">站点评价 <strong>{Number(dataset.site_review_count || 0).toLocaleString()}</strong> 条</span>
        <span className="admin-crawl-count-chip">导师 <strong>{Number(dataset.teachers_covered || 0).toLocaleString()}</strong> 位</span>
        <span className="admin-crawl-count-chip">覆盖学校 <strong>{Number(dataset.schools_covered || 0)}</strong> 所</span>
        <span className="admin-crawl-count-chip">来源缺口 <strong>{Number(dataset.gaps_count || 0)}</strong> 条</span>
        <span className="admin-crawl-count-chip">快照日期 <strong>{dataset.collected_at || '未读取'}</strong></span>
      </div>

      <div className={credential.configured ? 'daoshipingjia-mode is-online' : 'daoshipingjia-mode'}>
        <div>
          <strong>当前更新方式：{credential.configured ? '联网采集 + 快照兜底' : '已发布脱敏快照'}</strong>
          <p className="muted small">{riskNote}</p>
        </div>
        {credential.env_keys && credential.env_keys.length > 0 && (
          <details>
            <summary>运行时凭证状态</summary>
            <p className="muted small">
              {credential.configured ? '已配置' : '未配置'}（只显示环境变量名，不显示值）：{credential.env_keys.join(' / ')}
            </p>
          </details>
        )}
      </div>

      <div className="inline-actions">
        <button
          className="btn btn-primary"
          type="button"
          onClick={() => void handleStart()}
          disabled={busy || running || loading || !source.enabled}
        >
          {running ? '正在更新…' : job?.status === 'failed' ? '重试一键更新' : '一键拉取 / 更新'}
        </button>
        <span className="muted small" aria-live="polite">
          {running
            ? job?.current_stage_detail || job?.current_stage_label || '任务已启动，正在刷新数据'
            : job
              ? `${jobStatusLabel(job.status)}${job.finished_at ? ` · ${formatLocalDateTime(job.finished_at)}` : ''}`
              : source.last_sync_status && source.last_sync_status !== 'never'
                ? `最近同步：${formatLocalDateTime(source.last_sync_at)}`
                : '尚未更新'}
        </span>
      </div>

      {job && (
        <div className="admin-crawl-progress-area" aria-label="导师评价网更新运行过程">
          <div className="admin-crawl-progress-head">
            <strong>{job.current_stage_label || jobStatusLabel(job.status)}</strong>
            <span className="muted small">{running ? `${percent}%` : jobStatusLabel(job.status)}</span>
          </div>
          <div className="admin-crawl-progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
            <span style={{ width: `${percent}%` }} />
          </div>
          {job.current_stage_detail && <p className="muted small">{job.current_stage_detail}</p>}
          {steps.length > 0 && (
            <ol className="admin-crawl-steps">
              {steps.map((step, index) => (
                <li key={step.key || index} className="admin-crawl-step">
                  <span className="admin-crawl-step-seq">{index + 1}</span>
                  <span className="admin-crawl-step-label">{step.label}</span>
                  <span className={`admin-crawl-step-status status-${step.status}`}>{STEP_STATUS_LABELS[step.status] || step.status}</span>
                  {step.detail && <span className="muted small">{step.detail}</span>}
                </li>
              ))}
            </ol>
          )}
          {job.error_message && <div className="alert alert-warning">失败原因：{job.error_message}</div>}
          {job.summary && job.status === 'success' && <p className="muted small">{job.summary}</p>}
        </div>
      )}
    </section>
  );
}