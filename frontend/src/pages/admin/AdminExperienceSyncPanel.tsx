/* 运营控制台：经验分享原文链接同步面板。
   规则模式读取保研信息网公开“经验分享”文章，提取正文中指向非保研信息网的外链并展示同步进度/缺口；
   不提交账号密码，不调用大模型。 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { formatLocalDateTime } from '../../utils/time';
import { adminFetch, adminPost } from '../../api/adminClient';
import { ApiError } from '../../api/client';

interface ExperienceStats {
  articles_total?: number;
  articles_scanned?: number;
  articles_with_external_links?: number;
  articles_without_external_links?: number;
  detail_failed?: number;
  links_seen?: number;
  links_published?: number;
  links_skipped_promotional?: number;
  links_skipped_internal?: number;
  links_skipped_invalid?: number;
  gaps_total?: number;
  gaps_by_reason?: Record<string, number>;
}

interface ExperienceGap {
  article_id?: string;
  title?: string;
  reason?: string;
  error_code?: string;
  error_message?: string;
}

interface ExperienceRun {
  id?: string;
  run_id?: string;
  status: string;
  progress_percent?: number;
  current_stage?: string | null;
  articles_total?: number;
  articles_scanned?: number;
  articles_with_links?: number;
  links_published?: number;
  links_skipped?: number;
  gaps_count?: number;
  summary?: string | null;
  error_code?: string | null;
  error_message?: string | null;
  stats?: ExperienceStats;
  gaps?: ExperienceGap[];
  gaps_total?: number;
  started_at?: string | null;
  finished_at?: string | null;
  updated_at?: string | null;
}

interface ExperienceMeta {
  enabled?: boolean;
  updated_at?: string | null;
  collected_at?: string | null;
  records?: number;
  stats?: ExperienceStats;
  gaps_total?: number;
  gap_summary?: Record<string, number>;
  sample_gaps?: ExperienceGap[];
  last_run?: ExperienceRun | null;
  method_note?: string;
  ai_required?: boolean;
}

const STAGES: Array<{ key: string; label: string; detail: string }> = [
  { key: 'list', label: '读取公开列表', detail: '获取保研信息网“经验分享”公开文章清单' },
  { key: 'detail', label: '读取文章详情', detail: '逐篇读取公开文章正文，使用前端公开协议解析详情' },
  { key: 'parse', label: '提取外部链接', detail: '提取正文真实外链，过滤站内链接、图片和推广内容' },
  { key: 'write', label: '写入经验链接', detail: '按 URL 去重并原子写入 experience_links.json' },
];

const STAGE_ORDER: Record<string, number> = { prepare: 0, list: 0, detail: 1, parse: 2, write: 3, finished: 4 };
const STATUS_LABELS: Record<string, string> = {
  pending: '等待开始',
  running: '进行中',
  success: '成功',
  failed: '失败',
  cancelled: '已取消',
};
const GAP_LABELS: Record<string, string> = {
  no_external_link: '正文未发现外部链接',
  only_promotional_links: '仅有推广/资料类链接',
  detail_fetch_failed: '文章详情读取失败',
  article_id_missing: '文章编号缺失',
};

function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalDateTime(value);
}

function statusLabel(status?: string | null): string {
  return STATUS_LABELS[String(status || '')] || String(status || '—');
}

function stepStatusFor(key: string, run: ExperienceRun | null): 'pending' | 'running' | 'success' | 'failed' | 'skipped' {
  if (!run) return 'pending';
  if (run.status === 'success' || run.status === 'finished') return 'success';
  if (run.status === 'failed' || run.status === 'cancelled') return 'skipped';
  if (run.status === 'pending') return key === 'list' ? 'running' : 'pending';
  const current = STAGE_ORDER[String(run.current_stage || 'list')] ?? 0;
  const index = STAGES.findIndex((stage) => stage.key === key);
  if (index < current) return 'success';
  if (index === current) return 'running';
  return 'pending';
}

function stepStatusLabel(status: string): string {
  if (status === 'success') return '已完成';
  if (status === 'running') return '进行中';
  if (status === 'failed') return '已中断';
  if (status === 'skipped') return '已跳过';
  return '待执行';
}

export default function AdminExperienceSyncPanel() {
  const [meta, setMeta] = useState<ExperienceMeta | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [run, setRun] = useState<ExperienceRun | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const loadMeta = useCallback(async () => {
    try {
      const data = await adminFetch<ExperienceMeta>('/admin/crawl/experience-links/status');
      setMeta(data || {});
      if (data?.last_run && ['pending', 'running'].includes(String(data.last_run.status))) {
        setRun(data.last_run);
        setBusy(true);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '经验分享同步状态加载失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadMeta();
    return () => clearTimer();
  }, [loadMeta, clearTimer]);

  // 有活动任务时轮询任务进度；终态后刷新概览并停止轮询
  useEffect(() => {
    if (!run || !['pending', 'running'].includes(String(run.status))) return;
    const runId = String(run.id || run.run_id || '');
    if (!runId) return;
    clearTimer();
    timerRef.current = setTimeout(async () => {
      try {
        const res = await adminFetch<{ run: ExperienceRun }>(`/admin/crawl/experience-links/runs/${runId}`);
        const next = res?.run;
        if (!next) {
          setBusy(false);
          setError('经验分享同步进度读取失败');
          return;
        }
        setRun(next);
        if (next.status === 'success') {
          setBusy(false);
          setMessage(next.summary || '经验分享外链同步成功');
          await loadMeta();
        } else if (next.status === 'failed' || next.status === 'cancelled') {
          setBusy(false);
          setError(`经验分享外链同步失败：${next.error_message || next.summary || '请稍后重试'}，旧数据已保留`);
          await loadMeta();
        }
      } catch (err) {
        setBusy(false);
        setError(err instanceof ApiError ? err.message : '经验分享同步进度读取失败');
      }
    }, 1000);
    return () => clearTimer();
  }, [run, clearTimer, loadMeta]);

  const triggerSync = async () => {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const res = await adminPost<{ run_id: string; status?: string; progress_percent?: number; current_stage?: string }>(
        '/admin/crawl/experience-links/sync',
        {},
      );
      setRun({
        id: res.run_id,
        run_id: res.run_id,
        status: res.status || 'pending',
        progress_percent: res.progress_percent ?? 0,
        current_stage: res.current_stage || 'prepare',
        articles_total: 0,
        articles_scanned: 0,
        links_published: 0,
        gaps_count: 0,
      });
      setMessage('已开始同步保研信息网经验分享外链，正在后台读取公开文章，请查看下方进度。');
    } catch (err) {
      setBusy(false);
      setError(err instanceof ApiError ? err.message : '触发经验分享外链同步失败');
    }
  };

  const stats = run?.stats || meta?.stats || {};
  const percent = Math.max(0, Math.min(100, Number(run?.progress_percent ?? meta?.last_run?.progress_percent ?? (meta?.records ? 100 : 0))));
  const currentStage = run?.current_stage || meta?.last_run?.current_stage || '';
  const gapSummary = meta?.gap_summary || stats.gaps_by_reason || {};
  const activeRun = run && ['pending', 'running'].includes(String(run.status)) ? run : null;
  const shownRun = activeRun || run || meta?.last_run || null;

  return (
    <section className="card admin-experience-sync-panel" aria-labelledby="admin-experience-sync-heading">
      <div className="section-head">
        <div>
          <h2 id="admin-experience-sync-heading">经验分享原文链接同步</h2>
          <p className="muted small">
            规则模式（无需大模型、无需账号登录）：从保研信息网公开“经验分享”文章中提取正文里的非保研信息网外链，按 URL 去重后展示到知识库中心；没有外链的文章只记录缺口，不编造链接。
          </p>
        </div>
        <button type="button" className="btn btn-primary" onClick={() => void triggerSync()} disabled={busy || loading}>
          {busy ? '同步中…' : '一键同步经验分享链接'}
        </button>
      </div>

      {loading && <p className="muted small">正在读取经验分享同步状态…</p>}
      {!loading && (
        <div className="knowledge-meta">
          <span>已同步外链：{meta?.records ?? stats.links_published ?? 0} 条</span>
          <span>已扫描文章：{stats.articles_scanned ?? 0} 篇</span>
          <span>有外链文章：{stats.articles_with_external_links ?? 0} 篇</span>
          <span>缺口：{stats.gaps_total ?? meta?.gaps_total ?? 0} 项</span>
          <span>最近同步：{formatTime(meta?.updated_at)}</span>
        </div>
      )}
      {!loading && meta && (
        <p className="muted small">
          {meta.method_note || '规则提取保研信息网公开文章中的外部链接；无外链文章不展示，也不编造来源。'}
        </p>
      )}

      {shownRun && (
        <div className="admin-crawl-progress-area" aria-label="经验分享同步运行过程">
          <div className="admin-crawl-progress-head">
            <strong>任务状态：{statusLabel(shownRun.status)} · {percent}%</strong>
            <span className="muted small">{shownRun.summary || (shownRun.status === 'running' ? '正在抓取保研信息网公开文章…' : '')}</span>
          </div>
          <div className="admin-crawl-progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
            <span style={{ width: `${percent}%` }} />
          </div>
          <div className="admin-crawl-counts">
            <span className="admin-crawl-count-chip">文章 {shownRun.articles_scanned ?? shownRun.stats?.articles_scanned ?? 0}/{shownRun.articles_total ?? shownRun.stats?.articles_total ?? 0}</span>
            <span className="admin-crawl-count-chip">有外链文章 {shownRun.articles_with_links ?? shownRun.stats?.articles_with_external_links ?? 0}</span>
            <span className="admin-crawl-count-chip">发布外链 {shownRun.links_published ?? shownRun.stats?.links_published ?? 0}</span>
            <span className="admin-crawl-count-chip">缺口 {shownRun.gaps_count ?? shownRun.gaps_total ?? 0}</span>
          </div>
          <div className="admin-crawl-steps">
            {STAGES.map((stage, index) => {
              const stepStatus = stepStatusFor(stage.key, shownRun);
              return (
                <div className={`admin-crawl-step step-${stepStatus}`} key={stage.key}>
                  <span className="admin-crawl-step-seq">{index + 1}</span>
                  <span className="admin-crawl-step-label">{stage.label}</span>
                  <span className={`admin-crawl-step-status status-${stepStatus}`}>{stepStatusLabel(stepStatus)}</span>
                  <span className="admin-crawl-step-detail muted small">{stage.detail}</span>
                </div>
              );
            })}
            <div className="admin-crawl-step">
              <span className="admin-crawl-step-seq">AI</span>
              <span className="admin-crawl-step-label">大模型辅助</span>
              <span className="admin-crawl-step-status status-skipped">不启用（规则模式）</span>
              <span className="admin-crawl-step-detail muted small">本流程仅用规则解析链接并生成摘要，不调用任何大模型 API，也不需要 API Key。</span>
            </div>
          </div>
          {shownRun.error_message && <div className="alert alert-error">失败原因：{shownRun.error_message}（旧数据已保留）</div>}
        </div>
      )}

      {message && !error && <div className="alert alert-success" role="status">{message}</div>}
      {error && <div className="alert alert-error" role="alert">{error}</div>}

      {Object.keys(gapSummary).length > 0 && (
        <div className="admin-experience-gaps" aria-label="经验分享缺口原因">
          <strong>缺口原因：</strong>
          <div className="admin-crawl-counts">
            {Object.entries(gapSummary).map(([reason, count]) => (
              <span className="admin-crawl-count-chip" key={reason}>{GAP_LABELS[reason] || reason} × {count}</span>
            ))}
          </div>
          <p className="muted small">缺口代表对应文章没有可直接跳转的非保研信息网链接，或详情读取失败；不会用保研信息网分类页/详情页充当原文链接。</p>
        </div>
      )}
      {currentStage && activeRun && (
        <p className="muted small">当前阶段：{STAGES.find((stage) => stage.key === currentStage)?.label || currentStage}</p>
      )}
    </section>
  );
}