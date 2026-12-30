/* 运营控制台：保研信息网名录一键拉取面板（不提供凭证输入，凭证来自运行配置；失败保留旧数据）。
   variant="panel" 时作为“信息更新”页保研信息网折叠板块内容渲染，不再重复大标题。 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { formatLocalDateTime } from '../../utils/time';
import { adminFetch, adminPost } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { AdmissionsPullMeta, AdmissionsPullRun } from '../../api/adminTypes';

function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalDateTime(value);
}

export interface AdminAdmissionsPullPanelProps {
  variant?: 'card' | 'panel';
  onUpdated?: () => void;
}

/** 保研信息网名录一键拉取面板：展示配置状态、最近拉取与轮询结果。 */
export default function AdminAdmissionsPullPanel({ variant = 'card', onUpdated }: AdminAdmissionsPullPanelProps) {
  const [meta, setMeta] = useState<AdmissionsPullMeta | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [run, setRun] = useState<AdmissionsPullRun | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const loadMeta = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const data = await adminFetch<AdmissionsPullMeta>('/admin/admissions/pull-meta');
      setMeta(data);
      if (data.last_run) setRun(data.last_run as unknown as AdmissionsPullRun);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '保研信息网拉取状态加载失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadMeta();
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, [loadMeta]);

  const pollRun = useCallback((runId: string) => {
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(async () => {
      try {
        const res = await adminFetch<{ run: AdmissionsPullRun }>(`/admin/admissions/pull-runs/${runId}`);
        setRun(res.run);
        if (res.run.status === 'running') {
          pollRun(runId);
          return;
        }
        setBusy(false);
        if (res.run.status === 'success') {
          setMessage(`保研信息网名录拉取成功：${res.run.summary}`);
        } else {
          setError(`保研信息网名录拉取失败：${res.run.error_message || '未知原因'}${res.run.manual_action_hint ? `（${res.run.manual_action_hint}）` : ''}，旧数据已保留`);
        }
        await loadMeta();
        onUpdated?.();
      } catch (err) {
        setBusy(false);
        setError(err instanceof ApiError ? err.message : '拉取状态查询失败');
      }
    }, 1000);
  }, [loadMeta, onUpdated]);

  const triggerPull = async () => {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const res = await adminPost<{ run_id: string; status: string }>('/admin/admissions/pull', {});
      setRun({
        id: res.run_id,
        status: res.status || 'running',
        started_at: new Date().toISOString(),
        finished_at: null,
        items_fetched: 0,
        items_created: 0,
        items_updated: 0,
        items_unchanged: 0,
        items_skipped: 0,
        error_code: null,
        error_message: null,
        retryable: false,
        manual_action_hint: null,
        summary: '拉取进行中',
      });
      setMessage('已开始拉取保研信息网名录，正在等待结果…');
      pollRun(res.run_id);
    } catch (err) {
      setBusy(false);
      setError(err instanceof ApiError ? err.message : '一键拉取触发失败');
    }
  };

  const actionRow = (
    <div className="sync-source-action-row">
      <button type="button" className="btn btn-primary" onClick={() => void triggerPull()} disabled={busy || loading}>
        {busy ? '拉取中…' : '一键拉取更新'}
      </button>
      <span className="muted small" aria-live="polite">
        {busy ? '正在从保研信息网拉取名录…' : meta?.last_run ? `最近拉取：${formatTime(meta.last_run.started_at)} · ${meta.last_run.status === 'success' ? '成功' : meta.last_run.status === 'failed' ? '失败' : '进行中'}` : '尚未拉取'}
      </span>
    </div>
  );

  const body = (
    <>
      {variant === 'panel' ? actionRow : null}
      {loading && <p className="muted small">正在检查保研网账号配置状态…</p>}
      {!loading && meta && (
        <div className="knowledge-meta">
          <span>账号配置：{meta.credentials_configured ? '已配置' : '未配置'}</span>
          <span>最近拉取：{formatTime(meta.last_run?.started_at)}</span>
          <span>最近状态：{meta.last_run?.status || '尚未拉取'}</span>
          <span>已保存名录：本地 {meta.counts?.local ?? 0} 条 / 历史缓存 {meta.counts?.knowledge_entry ?? 0} 条 / 保研网 {meta.counts?.baoyanwang ?? 0} 条</span>
        </div>
      )}
      {!loading && meta && !meta.credentials_configured && (
        <div className="alert alert-warning">请先在运行配置中设置保研网账号密码或 Cookie，本面板不提供凭证输入。</div>
      )}
      {meta?.notice && <div className="alert alert-warning">{meta.notice}</div>}
      {run && (
        <div className="alert alert-info">
          <div>状态：{run.status === 'success' ? '成功' : run.status === 'failed' ? '失败' : '进行中'}</div>
          <div>拉取 {run.items_fetched} 条 · 新增 {run.items_created} · 更新 {run.items_updated} · 未变化 {run.items_unchanged} · 跳过 {run.items_skipped}</div>
          {run.summary && <div>{run.summary}</div>}
          {run.error_message && <div>失败原因：{run.error_message}</div>}
          {run.manual_action_hint && <div>处理建议：{run.manual_action_hint}</div>}
        </div>
      )}
      {message && !error && <div className="alert alert-success" role="status">{message}</div>}
      {error && <div className="alert alert-error" role="alert">{error}</div>}
    </>
  );

  if (variant === 'panel') {
    return (
      <section className="sync-source-panel-body" aria-label="保研信息网名录更新内容">
        <p className="muted small sync-source-method">
          方法：使用运行配置中已保存的保研网账号密码或 Cookie 拉取夏令营/预推免名录及链接；登录失败、验证码、权限变化或页面结构异常时自动保留旧数据，不绕过登录与验证码。
        </p>
        {body}
      </section>
    );
  }

  return (
    <section className="card admin-admissions-pull-panel" aria-labelledby="admin-admissions-pull-heading">
      <div className="section-head">
        <div>
          <h2 id="admin-admissions-pull-heading">保研信息网名录一键拉取</h2>
          <p className="muted small">使用运行配置中已保存的保研网账号密码拉取已发布名录与链接；登录失败、验证码或页面结构变化时保留旧数据。</p>
        </div>
        <button type="button" className="btn btn-primary" onClick={() => void triggerPull()} disabled={busy || loading}>
          {busy ? '拉取中…' : '一键拉取更新'}
        </button>
      </div>
      {body}
    </section>
  );
}
