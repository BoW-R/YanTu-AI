/* 一键抓取更新面板：启动/取消抓取任务、轮询展示阶段步骤与进度、候选四类核验状态与原因、
   管理员手动新增候选链接；不渲染任何图片，不使用 localStorage。 */
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { formatLocalDateTime } from '../../utils/time';
import { adminFetch, adminPost } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import SafeLink from '../../components/SafeLink';

interface CrawlStepItem {
  sequence?: number;
  phase?: string;
  step_key?: string;
  label?: string;
  status?: string;
  detail?: string | null;
}

interface CrawlProgress {
  task_id?: string;
  status: string;
  progress_percent: number;
  current_phase?: string | null;
  counts?: Record<string, number>;
  steps?: CrawlStepItem[];
  updated_at?: string | null;
}

interface CrawlCandidateItem {
  id: string;
  task_id?: string | null;
  source_type: string;
  source_name: string;
  source_url?: string | null;
  candidate_url?: string | null;
  title: string;
  school?: string | null;
  college?: string | null;
  applicable_year?: number | null;
  policy_type?: string;
  status: string;
  verification?: Record<string, { passed?: boolean; reason?: string }>;
  failure_reason?: string | null;
  curated_link_id?: string | null;
  entry_id?: string | null;
  is_public?: boolean;
  extracted_by?: string;
}

interface CrawlGapItem {
  code?: string;
  message?: string;
  target?: string | null;
  action?: string | null;
}

interface CrawlCoverage {
  verified_policy_links?: number;
  transfer_policy_links?: number;
  college_policy_links?: number;
  covered_schools?: string[];
  missing_schools?: string[];
  covered_colleges?: string[];
  missing_colleges?: string[];
  last_verified_at?: string | null;
}

const STEP_STATUS_LABELS: Record<string, string> = {
  pending: '等待中',
  running: '运行中',
  success: '成功',
  failed: '失败',
  skipped: '已跳过',
  cancelled: '已取消',
  verifying: '核验中',
  verified: '已通过',
  rejected: '已拒绝',
  published: '已公开',
  discarded: '已忽略',
};

const PHASE_LABELS: Record<string, string> = {
  prepare: '准备',
  source_baoyanwang: '保研信息网抓取',
  source_suda: '苏大各学院官网抓取',
  extract: '大模型识别归纳',
  verify: '四类核验',
  publish: '发布到公开库',
};

const VERIFY_LABELS: { key: string; label: string }[] = [
  { key: 'url_safety', label: 'URL 安全' },
  { key: 'official_domain', label: '官方域名' },
  { key: 'accessibility', label: '可访问性' },
  { key: 'content_match', label: '内容匹配' },
];

const TERMINAL_STATUSES = new Set(['success', 'failed', 'cancelled']);

function statusLabel(status: string): string {
  return STEP_STATUS_LABELS[status] || status;
}

export interface AdminCrawlPanelProps {
  /** 是否同时触发保研信息网名录拉取；信息更新页的独立名录拉取标签会传 false 避免重复。 */
  pullAdmissions?: boolean;
  /** 嵌入信息更新页时使用更聚焦的标题与说明。 */
  embedded?: boolean;
}

/** 一键抓取更新面板。 */
export default function AdminCrawlPanel({ pullAdmissions = true, embedded = false }: AdminCrawlPanelProps = {}) {
  const [sources, setSources] = useState<any | null>(null);
  const [targetInput, setTargetInput] = useState('');
  const [includeBaoyanwang, setIncludeBaoyanwang] = useState(true);
  const [includeSuda, setIncludeSuda] = useState(true);
  const [maxCandidates, setMaxCandidates] = useState('30');
  const [starting, setStarting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [activeTaskId, setActiveTaskId] = useState('');
  const [progress, setProgress] = useState<CrawlProgress | null>(null);
  const [steps, setSteps] = useState<CrawlStepItem[]>([]);
  const [taskDetail, setTaskDetail] = useState<any | null>(null);
  const [candidates, setCandidates] = useState<CrawlCandidateItem[]>([]);
  const [candidatesTotal, setCandidatesTotal] = useState(0);
  const [candidatesLoading, setCandidatesLoading] = useState(false);
  const timerRef = useRef<number | null>(null);

  const [manual, setManual] = useState({
    title: '',
    url: '',
    sourceName: '',
    school: '',
    college: '',
    year: '',
    policyType: 'transfer_policy',
    note: '',
  });
  const [manualBusy, setManualBusy] = useState(false);
  const [manualError, setManualError] = useState('');
  const [manualMessage, setManualMessage] = useState('');
  const [manualRejected, setManualRejected] = useState(false);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const loadSources = useCallback(async () => {
    try {
      const res = await adminFetch<any>('/admin/crawl/sources');
      setSources(res || {});
      const defaults = Array.isArray(res?.default_target_schools) ? res.default_target_schools : [];
      if (defaults.length > 0) {
        setTargetInput((prev) => prev || defaults.join('，'));
      }
    } catch {
      setSources({});
    }
  }, []);

  const loadCandidates = useCallback(async () => {
    setCandidatesLoading(true);
    try {
      const res = await adminFetch<any>('/admin/crawl/candidates?page=1&page_size=20');
      const items = Array.isArray(res?.items) ? res.items : [];
      setCandidates(items);
      setCandidatesTotal(Number(res?.total || items.length || 0));
    } catch {
      setCandidates([]);
      setCandidatesTotal(0);
    } finally {
      setCandidatesLoading(false);
    }
  }, []);

  const pollOnce = useCallback(
    async (taskId: string) => {
      try {
        const res = await adminFetch<CrawlProgress>(`/admin/crawl/tasks/${taskId}/progress`);
        setProgress(res);
        if (Array.isArray(res?.steps)) setSteps(res.steps);
        if (TERMINAL_STATUSES.has(String(res?.status || ''))) {
          clearTimer();
          try {
            const detail = await adminFetch<any>(`/admin/crawl/tasks/${taskId}`);
            setTaskDetail(detail);
            if (Array.isArray(detail?.steps)) setSteps(detail.steps);
            if (Array.isArray(detail?.candidates)) setCandidates(detail.candidates);
          } catch {
            // 详情加载失败不阻塞终态展示，稍后刷新候选列表
          }
          await loadCandidates();
        }
      } catch (err) {
        clearTimer();
        setError(err instanceof ApiError ? err.message : '抓取进度读取失败');
      }
    },
    [clearTimer, loadCandidates],
  );

  const startPolling = useCallback(
    (taskId: string) => {
      clearTimer();
      void pollOnce(taskId);
      timerRef.current = window.setInterval(() => {
        void pollOnce(taskId);
      }, 1500);
    },
    [clearTimer, pollOnce],
  );

  useEffect(() => {
    void loadSources();
    void loadCandidates();
    adminFetch<any>('/admin/crawl/tasks?page=1&page_size=5')
      .then((res) => {
        const items = Array.isArray(res?.items) ? res.items : [];
        const latest = items[0];
        if (latest && ['pending', 'running'].includes(String(latest.status || ''))) {
          setActiveTaskId(latest.id);
          setProgress({
            task_id: latest.id,
            status: latest.status,
            progress_percent: Number(latest.progress_percent || 0),
            current_phase: latest.current_phase,
            counts: latest.counts || {},
            steps: [],
          });
          startPolling(latest.id);
        }
      })
      .catch(() => {
        // 忽略初始任务列表加载失败
      });
    return () => clearTimer();
  }, [loadSources, loadCandidates, startPolling, clearTimer]);

  useEffect(() => {
    if (typeof window !== 'undefined' && window.location.hash === '#admin-crawl-panel') {
      const el = document.getElementById('admin-crawl-panel');
      if (el && typeof el.scrollIntoView === 'function') {
        try {
          el.scrollIntoView({ behavior: 'smooth', block: 'start' });
        } catch {
          // 测试环境忽略滚动异常
        }
      }
    }
  }, []);

  const handleStart = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setMessage('');
    const schools = targetInput
      .split(/[,，\s]+/)
      .map((item) => item.trim())
      .filter(Boolean);
    if (schools.length === 0) {
      setError('请填写至少一个目标院校名称');
      return;
    }
    if (!includeBaoyanwang && !includeSuda) {
      setError('至少需要选择一个抓取来源');
      return;
    }
    setStarting(true);
    try {
      // 一次“一键更新”同时覆盖：保研信息网名录（夏令营/预推免页）+ 目标院校官网抓取（政策/知识库）
      let admissionsNote = '';
      if (pullAdmissions && includeBaoyanwang) {
        try {
          const pullRes = await adminPost<any>('/admin/admissions/pull', {});
          if (pullRes?.run_id) admissionsNote = ' 已同时触发保研信息网名录拉取（夏令营/预推免），可在对应页面查看新增结果。';
        } catch (pullErr) {
          admissionsNote = pullErr instanceof ApiError
            ? ` 保研信息网名录未拉取：${pullErr.message}。`
            : ' 保研信息网名录未拉取，请检查运行配置中的保研网凭证。';
        }
      }
      const res = await adminPost<any>('/admin/crawl/tasks', {
        target_schools: schools,
        include_baoyanwang: includeBaoyanwang,
        include_suda_colleges: includeSuda,
        max_candidates: Number(maxCandidates) || 30,
      });
      const taskId = String(res?.task_id || '');
      setActiveTaskId(taskId);
      setTaskDetail(null);
      setSteps([]);
      setProgress({
        task_id: taskId,
        status: res?.status || 'pending',
        progress_percent: 0,
        current_phase: 'prepare',
        counts: {},
        steps: [],
      });
      setMessage(`抓取任务已启动，正在后台执行；可查看下方阶段与进度。${admissionsNote}`);
      if (taskId) startPolling(taskId);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '启动抓取任务失败，请稍后重试');
    } finally {
      setStarting(false);
    }
  };

  const handleCancel = async () => {
    if (!activeTaskId) return;
    setCancelling(true);
    setError('');
    try {
      const res = await adminPost<any>(`/admin/crawl/tasks/${activeTaskId}/cancel`, {});
      setMessage(res?.status === 'cancelling' ? '已请求取消抓取任务，等待当前步骤结束…' : '抓取任务已取消，历史已公开数据保持不变。');
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '取消抓取任务失败');
    } finally {
      setCancelling(false);
    }
  };

  const handleManualSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setManualError('');
    setManualMessage('');
    setManualRejected(false);
    if (!manual.title.trim() || !manual.url.trim() || !manual.sourceName.trim()) {
      setManualError('请填写标题、链接 URL 与来源名称');
      return;
    }
    const yearNumber = manual.year.trim() ? Number(manual.year.trim()) : null;
    if (yearNumber !== null && (!Number.isInteger(yearNumber) || yearNumber < 2000 || yearNumber > 2100)) {
      setManualError('适用年份需为 2000-2100 的整数');
      return;
    }
    setManualBusy(true);
    try {
      const res = await adminPost<any>('/admin/crawl/candidates', {
        title: manual.title.trim(),
        url: manual.url.trim(),
        source_name: manual.sourceName.trim(),
        school: manual.school.trim() || null,
        college: manual.college.trim() || null,
        applicable_year: yearNumber,
        policy_type: manual.policyType,
        note: manual.note.trim() || null,
      });
      const item = res?.item;
      const itemStatus = String(item?.status || '');
      const blocked = ['rejected', 'discarded'].includes(itemStatus);
      setManualRejected(blocked);
      if (item) {
        const reason = item.failure_reason ? `，原因：${item.failure_reason}` : '';
        setManualMessage(
          blocked
            ? `候选已提交但未公开：未通过四类核验或不可自动恢复（当前状态：${statusLabel(itemStatus)}${reason}）。旧公开数据保持不变。`
            : `候选已提交并完成核验，当前状态：${statusLabel(itemStatus)}${reason}`,
        );
      } else {
        setManualMessage('候选已提交，请查看下方候选列表核验结果。');
      }
      setManual({ ...manual, title: '', url: '', note: '' });
      await loadCandidates();
    } catch (err) {
      setManualError(err instanceof ApiError ? err.message : '提交手动新增链接失败');
    } finally {
      setManualBusy(false);
    }
  };

  const status = progress?.status || '';
  const isRunning = Boolean(activeTaskId) && !TERMINAL_STATUSES.has(status);
  const percent = Math.max(0, Math.min(100, Number(progress?.progress_percent || 0)));
  const counts = progress?.counts || {};
  const finalStatus = TERMINAL_STATUSES.has(status) ? status : '';
  const taskSummary = taskDetail?.task?.summary || taskDetail?.task?.error_message || '';
  const taskError = taskDetail?.task?.error_message || '';
  const gaps: CrawlGapItem[] = Array.isArray(sources?.gaps) ? sources.gaps : [];
  const coverage: CrawlCoverage | null =
    sources?.coverage && typeof sources.coverage === 'object' ? (sources.coverage as CrawlCoverage) : null;

  return (
    <section className="card admin-crawl-panel" aria-labelledby="admin-crawl-heading">
      <div className="section-head">
        <div>
          <h2 id="admin-crawl-heading">{embedded ? '官网政策链接抓取与候选核验' : '一键抓取更新（保研信息网 + 苏大各学院官网 + 手动新增）'}</h2>
          <p className="muted small">
            {embedded ? '从目标院校官网与保研信息网公开栏目抓取政策通知并核验；' : '使用已接入的大模型 API 识别归纳；'}候选链接须通过 URL 安全、官方域名、可访问性与内容匹配核验后才对学生公开，
            未核验项不公开、不编造链接；抓取失败或取消保留旧数据；不绕过目标站点登录与验证码。
          </p>
        </div>
      </div>

      {sources?.baoyanwang?.notice && (
        <div className="alert alert-info">{sources.baoyanwang.notice}</div>
      )}
      {sources?.gap_notice && <p className="muted small">{sources.gap_notice}</p>}
      <section className="admin-crawl-gaps" aria-label="来源缺口与核验覆盖">
        <strong>来源缺口与核验覆盖</strong>
        {coverage && (
          <p className="muted small">
            已通过四类核验并公开的政策链接 {Number(coverage.verified_policy_links ?? 0)} 条（院校推免政策{' '}
            {Number(coverage.transfer_policy_links ?? 0)} 条、学院保研政策 {Number(coverage.college_policy_links ?? 0)} 条）
            {coverage.last_verified_at ? ` · 最近核验：${formatLocalDateTime(coverage.last_verified_at, { seconds: false })}` : ''}
          </p>
        )}
        {gaps.length === 0 ? (
          <p className="muted small">当前无未覆盖来源。</p>
        ) : (
          <ul className="admin-crawl-gap-list">
            {gaps.map((gap, index) => (
              <li key={gap.code || index} className="admin-crawl-gap-item">
                <span>{gap.message || '存在未覆盖来源'}</span>
                {gap.target && <span className="muted small"> 目标：{gap.target}</span>}
                {gap.action && <span className="muted small"> 处理建议：{gap.action}</span>}
              </li>
            ))}
          </ul>
        )}
      </section>
      {Array.isArray(sources?.suda_colleges) && sources.suda_colleges.length > 0 && (
        <p className="muted small">
          已配置学院官网入口：{sources.suda_colleges.map((site: any) => site.name).join('、')}
        </p>
      )}

      <form className="form-stack admin-crawl-start-form" onSubmit={handleStart} aria-label="一键抓取更新表单">
        <div className="form-grid">
          <label className="field">
            <span>目标院校（逗号分隔）*</span>
            <input
              value={targetInput}
              onChange={(event) => setTargetInput(event.target.value)}
              placeholder="例如：南京大学，东南大学"
            />
          </label>
          <label className="field">
            <span>最大候选数（1-100）</span>
            <input
              type="number"
              min={1}
              max={100}
              value={maxCandidates}
              onChange={(event) => setMaxCandidates(event.target.value)}
            />
          </label>
        </div>
        <div className="inline-actions admin-crawl-source-toggles">
          <label className="inline-check">
            <input
              type="checkbox"
              checked={includeBaoyanwang}
              onChange={(event) => setIncludeBaoyanwang(event.target.checked)}
            />
            保研信息网
          </label>
          <label className="inline-check">
            <input
              type="checkbox"
              checked={includeSuda}
              onChange={(event) => setIncludeSuda(event.target.checked)}
            />
            苏大各学院官网
          </label>
        </div>
        {error && (
          <div className="alert alert-error" role="alert">
            {error}
          </div>
        )}
        {message && (
          <div className="alert alert-success" role="status">
            {message}
          </div>
        )}
        <div className="inline-actions">
          <button type="submit" className="btn btn-primary" disabled={starting || isRunning}>
            {starting ? '正在启动…' : '一键抓取更新'}
          </button>
          {isRunning && (
            <button type="button" className="btn btn-ghost" onClick={() => void handleCancel()} disabled={cancelling}>
              {cancelling ? '正在取消…' : '取消抓取'}
            </button>
          )}
        </div>
      </form>

      {(activeTaskId || progress) && (
        <div className="admin-crawl-progress-area">
          <div className="admin-crawl-progress-head">
            <strong>抓取进度</strong>
            <span className="muted small">
              {percent}% · 当前阶段：{PHASE_LABELS[String(progress?.current_phase || '')] || progress?.current_phase || '—'} ·
              状态：{statusLabel(status || 'pending')}
            </span>
          </div>
          <div
            className="admin-crawl-progress"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent}
            aria-label="抓取进度"
          >
            <span style={{ width: `${percent}%` }} />
          </div>

          <div className="admin-crawl-counts">
            {[
              ['pending', '待核验'],
              ['verifying', '核验中'],
              ['verified', '已通过'],
              ['rejected', '已拒绝'],
              ['published', '已公开'],
              ['discarded', '已忽略'],
            ].map(([key, label]) => (
              <span key={key} className="admin-crawl-count-chip">
                {label} {Number(counts[key] ?? 0)}
              </span>
            ))}
          </div>

          {steps.length > 0 && (
            <ol className="admin-crawl-steps">
              {steps.map((step) => (
                <li key={step.step_key || String(step.sequence)} className={`admin-crawl-step step-${step.status || 'pending'}`}>
                  <span className="admin-crawl-step-seq">{step.sequence ?? '-'}</span>
                  <span className="admin-crawl-step-label">{step.label || step.step_key}</span>
                  <span className={`admin-crawl-step-status status-${step.status || 'pending'}`}>
                    {statusLabel(String(step.status || 'pending'))}
                  </span>
                  {step.detail && <span className="admin-crawl-step-detail muted small">{step.detail}</span>}
                </li>
              ))}
            </ol>
          )}

          {finalStatus === 'failed' && (
            <div className="alert alert-error" role="alert">
              本次抓取失败，历史已公开数据保持不变；可查看原因后重试。{taskError ? `原因：${taskError}` : ''}
            </div>
          )}
          {finalStatus === 'cancelled' && (
            <div className="alert alert-warning" role="alert">
              本次抓取已取消，历史已公开数据保持不变；未核验通过或未发布的候选不会公开。
            </div>
          )}
          {finalStatus === 'success' && taskSummary && (
            <div className="alert alert-success" role="status">
              {taskSummary}
            </div>
          )}
        </div>
      )}

      <div className="admin-crawl-candidates">
        <div className="section-head">
          <h3>候选链接与核验结果</h3>
          <span className="muted small">共 {candidatesTotal} 条 · 仅四类核验全部通过的候选才会公开</span>
        </div>
        {candidatesLoading && <div className="page-loading">正在加载候选列表…</div>}
        {!candidatesLoading && candidates.length === 0 && <p className="muted">暂无候选链接。</p>}
        {candidates.length > 0 && (
          <div className="table-wrap">
            <table className="data-table admin-crawl-table">
              <thead>
                <tr>
                  <th>标题</th>
                  <th>来源</th>
                  <th>链接</th>
                  <th>院校 / 学院 / 年份</th>
                  <th>四类核验</th>
                  <th>状态</th>
                  <th>原因</th>
                </tr>
              </thead>
              <tbody>
                {candidates.map((candidate) => {
                  const verification = candidate.verification || {};
                  return (
                    <tr key={candidate.id}>
                      <td>
                        <strong>{candidate.title}</strong>
                        <div className="muted small">归纳方式：{candidate.extracted_by === 'llm' ? '大模型' : '规则'}</div>
                      </td>
                      <td>
                        {candidate.source_name}
                        <div className="muted small">{candidate.source_type}</div>
                      </td>
                      <td className="admin-crawl-url">
                        <SafeLink href={candidate.candidate_url}>{candidate.candidate_url || '—'}</SafeLink>
                      </td>
                      <td>
                        {[candidate.school, candidate.college, candidate.applicable_year].filter(Boolean).join(' / ') || '—'}
                      </td>
                      <td>
                        <div className="admin-crawl-verify-list">
                          {VERIFY_LABELS.map((item) => {
                            const result = verification[item.key];
                            const passed = Boolean(result?.passed);
                            return (
                              <span
                                key={item.key}
                                className={`admin-crawl-verify-badge ${passed ? 'verify-pass' : 'verify-fail'}`}
                                title={result?.reason || ''}
                              >
                                {item.label}
                                {passed ? ' ✓' : ' ✗'}
                              </span>
                            );
                          })}
                        </div>
                      </td>
                      <td>
                        <span className={`admin-crawl-status status-${candidate.status}`}>
                          {statusLabel(candidate.status)}
                        </span>
                        {candidate.is_public && <span className="muted small"> 已公开</span>}
                      </td>
                      <td>{candidate.failure_reason || '—'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <form className="form-stack admin-crawl-manual-form" onSubmit={handleManualSubmit} aria-label="手动新增信息链接表单">
        <h3>手动新增信息链接</h3>
        <p className="muted small">
          提交后需通过 URL 安全、可访问性、官方域名与内容匹配核验，未通过不会公开；仅允许官方白名单域名（保研信息网或苏州大学官方域名）。
        </p>
        <div className="form-grid">
          <label className="field">
            <span>标题 *</span>
            <input value={manual.title} onChange={(event) => setManual({ ...manual, title: event.target.value })} />
          </label>
          <label className="field">
            <span>链接 URL *</span>
            <input
              value={manual.url}
              onChange={(event) => setManual({ ...manual, url: event.target.value })}
              placeholder="https://..."
            />
          </label>
          <label className="field">
            <span>来源名称 *</span>
            <input
              value={manual.sourceName}
              onChange={(event) => setManual({ ...manual, sourceName: event.target.value })}
              placeholder="例如：苏州大学计算机科学与技术学院官网"
            />
          </label>
          <label className="field">
            <span>院校</span>
            <input value={manual.school} onChange={(event) => setManual({ ...manual, school: event.target.value })} />
          </label>
          <label className="field">
            <span>学院</span>
            <input value={manual.college} onChange={(event) => setManual({ ...manual, college: event.target.value })} />
          </label>
          <label className="field">
            <span>适用年份</span>
            <input
              type="number"
              min={2000}
              max={2100}
              value={manual.year}
              onChange={(event) => setManual({ ...manual, year: event.target.value })}
            />
          </label>
          <label className="field">
            <span>政策类型</span>
            <select
              value={manual.policyType}
              onChange={(event) => setManual({ ...manual, policyType: event.target.value })}
            >
              <option value="transfer_policy">院校接收推免政策</option>
              <option value="college_policy">学院保研政策</option>
              <option value="other">其他政策信息</option>
            </select>
          </label>
          <label className="field">
            <span>备注</span>
            <input value={manual.note} onChange={(event) => setManual({ ...manual, note: event.target.value })} />
          </label>
        </div>
        {manualError && (
          <div className="alert alert-error" role="alert">
            {manualError}
          </div>
        )}
        {manualMessage && (
          <div className={`alert ${manualRejected ? 'alert-error' : 'alert-success'}`} role={manualRejected ? 'alert' : 'status'}>
            {manualMessage}
          </div>
        )}
        <div className="inline-actions">
          <button type="submit" className="btn btn-primary btn-sm" disabled={manualBusy}>
            {manualBusy ? '正在提交并核验…' : '提交手动新增'}
          </button>
        </div>
      </form>
    </section>
  );
}
