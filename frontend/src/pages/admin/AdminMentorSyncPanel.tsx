/* 导师公开信息同步面板：展示学校优先级队列与进度、抓取任务控制、失败/缺口清单、
   候选/草稿审核发布（批量确认/忽略/编辑）、CSV 导出与重新导入。
   所有请求通过运营管理端接口 /api/admin/mentor-sync；不渲染图片，不保存任何凭证。 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { adminFetch, adminPatch, adminPost, adminUpload } from '../../api/adminClient';
import { ApiError } from '../../api/client';

interface SyncMeta {
  targets?: { school_count?: number; college_count?: number; tiers?: TierItem[]; included_scope_note?: string; updated_at?: string };
  counts?: Record<string, number>;
  total_targets?: number;
  fetched_mentor_count?: number;
  published_mentor_count?: number;
  candidate_count?: number;
  published_candidate_count?: number;
  llm_configured?: boolean;
  llm_provider?: string | null;
  llm_model?: string | null;
  playwright_available?: boolean;
  runtime?: Record<string, any>;
  last_job?: JobItem | null;
}

interface TierItem {
  code: string;
  name: string;
  priority?: number;
}

interface TargetItem {
  target_key: string;
  tier?: string;
  tier_priority?: number;
  priority?: number;
  school: string;
  college: string;
  seed_url?: string;
  kind?: string;
  last_status?: string;
  candidate_count?: number;
  gap_count?: number;
  fetched_mentor_count?: number;
}

interface JobItem {
  id: string;
  job_id?: string;
  status: string;
  requested_mode?: string;
  effective_mode?: string;
  llm_degraded_reason?: string | null;
  progress_percent?: number;
  current_stage?: string | null;
  current_stage_detail?: string | null;
  counts?: Record<string, number>;
  scope?: Record<string, any>;
  error_message?: string | null;
  retry_of_job_id?: string | null;
}

interface ProgressData {
  job_id: string;
  status: string;
  requested_mode?: string;
  effective_mode?: string;
  llm_degraded_reason?: string | null;
  progress_percent?: number;
  current_stage?: string | null;
  current_stage_detail?: string | null;
  counts?: Record<string, number>;
  schools?: string[];
  fetched_mentor_count?: number;
  candidates?: Record<string, number>;
  gaps_count?: number;
  colleges?: Array<{ school?: string; college?: string; status?: string; stage?: string; candidate_count?: number }>;
  ai_intervention?: {
    requested?: boolean;
    enabled?: boolean;
    degraded_reason?: string | null;
    provider?: string | null;
    model?: string | null;
    summary_count?: number;
    rule_summary_count?: number;
    manual_summary_count?: number;
    note?: string;
  };
  error_message?: string | null;
}

interface GapItem {
  id: string;
  job_id?: string;
  school?: string;
  college?: string;
  stage?: string;
  target_url?: string;
  outcome?: string;
  reason_code?: string;
  reason_message?: string;
  retryable?: boolean;
}

interface CandidateItem {
  id: string;
  job_id?: string | null;
  name: string;
  school: string;
  college?: string | null;
  title?: string | null;
  profile_source?: string | null;
  homepage_status?: string;
  summary?: string | null;
  summary_source?: string | null;
  llm_model?: string | null;
  source_name?: string;
  source_url?: string | null;
  status: string;
  validation?: { errors?: any[]; warnings?: any[]; status?: string };
}

const STATUS_LABELS: Record<string, string> = {
  pending: '待抓取',
  running: '进行中',
  paused: '已暂停',
  success: '成功',
  failed: '失败',
  gap: '缺口',
  cancelled: '已取消',
};

const CANDIDATE_STATUS_LABELS: Record<string, string> = {
  pending_review: '待审核',
  blocked: '校验阻断',
  conflict: '人工记录冲突',
  published: '已发布',
  ignored: '已忽略',
};

const OUTCOME_LABELS: Record<string, string> = {
  skipped: '跳过',
  missing: '缺失',
  failed: '失败',
};

const TERMINAL = new Set(['success', 'failed', 'cancelled', 'paused']);

const SUMMARY_SOURCE_LABELS: Record<string, string> = {
  rule: '规则解析',
  llm: 'AI 辅助摘要',
  llm_summary: 'AI 辅助摘要',
  llm_assisted: 'AI 辅助摘要',
  manual: '人工编辑',
  operator: '人工编辑',
};

const PIPELINE_STEPS: Array<{ key: string; label: string; detail: string }> = [
  { key: 'prepare', label: '准备任务', detail: '加载学校优先级队列与官方入口配置' },
  { key: 'college_entry', label: '访问学院官网', detail: '定位师资队伍或教师名录入口' },
  { key: 'faculty_list', label: '解析师资列表', detail: '识别教师姓名与官方个人主页链接' },
  { key: 'profile', label: '读取导师主页', detail: '提取公开职称、研究方向、邮箱与简介' },
  { key: 'validation', label: '规则校验与摘要', detail: '校验官方域名、姓名与摘要长度，生成候选草稿' },
  { key: 'review', label: '等待人工审核', detail: '人工确认后才写入 mentors.csv / mentors.json' },
];

const STAGE_ORDER: Record<string, number> = {
  target_check: 1,
  college_entry: 1,
  faculty_list: 2,
  profile: 3,
  validation: 4,
};

function statusLabel(status: string): string {
  return STATUS_LABELS[status] || status;
}

function summarySourceLabel(source?: string | null): string {
  return SUMMARY_SOURCE_LABELS[String(source || 'rule').toLowerCase()] || '规则解析';
}

function currentRunningUnit(progress: ProgressData | null): string {
  if (!progress) return '';
  const running = (progress.colleges || []).find((item) => item.status === 'running');
  if (running) return [running.school, running.college].filter(Boolean).join(' / ');
  return progress.current_stage && progress.current_stage !== 'finished' ? progress.current_stage : '';
}

function stageStatusFor(key: string, progress: ProgressData | null): 'pending' | 'running' | 'success' | 'failed' | 'paused' {
  if (!progress) return 'pending';
  const status = progress.status;
  if (status === 'pending') return key === 'prepare' ? 'running' : 'pending';
  if (status === 'paused') return 'paused';
  if (status === 'cancelled') return 'failed';
  if (status === 'failed') return key === 'review' ? 'pending' : 'failed';
  if (status === 'success') return key === 'review' ? 'running' : 'success';
  // 运行中：按当前学院单元的 stage 推断所处步骤
  const units = progress.colleges || [];
  const activeUnit = units.find((unit) => unit.status === 'running') || units.find((unit) => unit.status === 'pending');
  const unitStage = activeUnit?.stage || '';
  let activeIndex = STAGE_ORDER[unitStage] ?? 0;
  // 所有学院均已完成但任务仍处于收尾状态时，进入 AI/规则校验后的审核等待
  const counts = progress.counts || {};
  if (!activeUnit && Number(counts.success || 0) + Number(counts.failed || 0) + Number(counts.gap || 0) >= Number(counts.total || 0) && Number(counts.total || 0) > 0) {
    activeIndex = 4;
  }
  const index = PIPELINE_STEPS.findIndex((step) => step.key === key);
  if (key === 'review') return 'pending';
  if (index < activeIndex) return 'success';
  if (index === activeIndex) return 'running';
  return 'pending';
}

function stepStatusLabel(status: string): string {
  if (status === 'success') return '已完成';
  if (status === 'running') return '进行中';
  if (status === 'failed') return '已中断';
  if (status === 'paused') return '已暂停';
  return '待执行';
}

/** 导师公开信息同步面板。 */
export default function AdminMentorSyncPanel() {
  const [meta, setMeta] = useState<SyncMeta>({});
  const [targets, setTargets] = useState<TargetItem[]>([]);
  const [gaps, setGaps] = useState<GapItem[]>([]);
  const [gapReasonCounts, setGapReasonCounts] = useState<Record<string, number>>({});
  const [gapsTotal, setGapsTotal] = useState(0);
  const [candidates, setCandidates] = useState<CandidateItem[]>([]);
  const [candidatesTotal, setCandidatesTotal] = useState(0);
  const [candidateStatusFilter, setCandidateStatusFilter] = useState('pending_review');
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [tier, setTier] = useState('');
  const [school, setSchool] = useState('');
  const [college, setCollege] = useState('');
  const [mode, setMode] = useState<'rule' | 'llm_summary'>('rule');
  const [activeJobId, setActiveJobId] = useState('');
  const [progress, setProgress] = useState<ProgressData | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [editingId, setEditingId] = useState('');
  const [editForm, setEditForm] = useState({ name: '', title: '', profile_source: '', summary: '' });
  const [importMode, setImportMode] = useState('upsert_new');
  const [importFile, setImportFile] = useState<File | null>(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const timerRef = useRef<number | null>(null);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const loadTargets = useCallback(async () => {
    try {
      const res = await adminFetch<any>('/admin/mentor-sync/targets');
      setTargets(Array.isArray(res?.items) ? res.items : []);
    } catch {
      setTargets([]);
    }
  }, []);

  const loadMeta = useCallback(async () => {
    try {
      const res = await adminFetch<SyncMeta>('/admin/mentor-sync/meta');
      setMeta(res || {});
    } catch {
      setMeta({});
    }
  }, []);

  const loadJobs = useCallback(async () => {
    try {
      const res = await adminFetch<any>('/admin/mentor-sync/jobs?page=1&page_size=10');
      setJobs(Array.isArray(res?.items) ? res.items : []);
    } catch {
      setJobs([]);
    }
  }, []);

  const loadGaps = useCallback(async () => {
    try {
      const res = await adminFetch<any>('/admin/mentor-sync/gaps?page=1&page_size=30');
      setGaps(Array.isArray(res?.items) ? res.items : []);
      setGapsTotal(Number(res?.total || 0));
      setGapReasonCounts(res?.reason_counts && typeof res.reason_counts === 'object' ? res.reason_counts : {});
    } catch {
      setGaps([]);
      setGapsTotal(0);
      setGapReasonCounts({});
    }
  }, []);

  const loadCandidates = useCallback(async (status = candidateStatusFilter) => {
    const params = new URLSearchParams({ page: '1', page_size: '50' });
    if (status) params.set('status', status);
    try {
      const res = await adminFetch<any>(`/admin/mentor-sync/candidates?${params.toString()}`);
      setCandidates(Array.isArray(res?.items) ? res.items : []);
      setCandidatesTotal(Number(res?.total || 0));
    } catch {
      setCandidates([]);
      setCandidatesTotal(0);
    }
  }, [candidateStatusFilter]);

  const refreshAll = useCallback(async () => {
    await Promise.allSettled([loadMeta(), loadTargets(), loadJobs(), loadGaps(), loadCandidates()]);
  }, [loadMeta, loadTargets, loadJobs, loadGaps, loadCandidates]);

  useEffect(() => {
    void refreshAll();
    return () => clearTimer();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (activeJobId || !meta.last_job) return;
    const last = meta.last_job;
    setActiveJobId(String(last.id || ''));
    setProgress({
      job_id: String(last.id || ''),
      status: String(last.status || 'pending'),
      effective_mode: last.effective_mode,
      requested_mode: last.requested_mode,
      llm_degraded_reason: last.llm_degraded_reason,
      progress_percent: Number(last.progress_percent || 0),
      current_stage: last.current_stage,
      current_stage_detail: last.current_stage_detail,
      counts: last.counts || {},
      fetched_mentor_count: Number(last.counts?.fetched_mentor_count || 0),
    });
  }, [meta.last_job, activeJobId]);

  const pollOnce = useCallback(
    async (jobId: string) => {
      try {
        const res = await adminFetch<ProgressData>(`/admin/mentor-sync/jobs/${jobId}/progress`);
        setProgress(res);
        if (TERMINAL.has(String(res?.status || ''))) {
          clearTimer();
          if (res.status === 'success') {
            const doneText = `抓取完成：已生成候选 ${res.candidates?.total ?? res.fetched_mentor_count ?? 0} 条，请到下方候选/草稿列表人工确认后发布。`;
            setMessage((prev) => (prev ? `${prev}；${doneText}` : doneText));
          } else if (res.status === 'failed') {
            setError('抓取任务失败，请查看下方失败与缺口原因；已生成的候选和缺口均已保留。');
          }
          await refreshAll();
        }
      } catch (err) {
        clearTimer();
        setError(err instanceof ApiError ? err.message : '导师同步进度读取失败');
      }
    },
    [clearTimer, refreshAll],
  );

  const startPolling = useCallback(
    (jobId: string) => {
      clearTimer();
      void pollOnce(jobId);
      timerRef.current = window.setInterval(() => {
        void pollOnce(jobId);
      }, 2000);
    },
    [clearTimer, pollOnce],
  );

  const buildScope = () => {
    if (school && college) return { type: 'college', school, college };
    if (school) return { type: 'school', school };
    if (tier) return { type: 'tier', tier };
    return { type: 'all' };
  };

  const startJob = async () => {
    setBusy('start');
    setError('');
    setMessage('');
    try {
      const res = await adminPost<any>('/admin/mentor-sync/jobs', { scope: buildScope(), mode });
      const jobId = String(res?.job_id || '');
      if (!jobId) throw new ApiError('创建导师同步任务失败', 500, 'job_create_failed');
      setActiveJobId(jobId);
      setProgress({ job_id: jobId, status: 'pending', progress_percent: 0, counts: {}, effective_mode: res?.effective_mode, llm_degraded_reason: res?.llm_degraded_reason });
      if (res?.llm_degraded_reason) {
        setMessage(`大模型凭证未配置，已自动降级为规则模式（${res.llm_degraded_reason}）`);
      } else {
        setMessage('已创建导师同步任务，正在后台抓取');
      }
      startPolling(jobId);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '创建导师同步任务失败');
    } finally {
      setBusy('');
    }
  };

  const jobAction = async (jobId: string, action: 'pause' | 'resume' | 'cancel' | 'retry', payload?: any) => {
    setBusy(action);
    setError('');
    setMessage('');
    try {
      const res = await adminPost<any>(`/admin/mentor-sync/jobs/${jobId}/${action}`, payload || {});
      if (action === 'retry') {
        const newId = String(res?.job_id || '');
        if (newId) {
          setActiveJobId(newId);
          setProgress({ job_id: newId, status: 'pending', progress_percent: 0, counts: {}, effective_mode: res?.effective_mode, llm_degraded_reason: res?.llm_degraded_reason });
          startPolling(newId);
          setMessage('已创建重试任务，仅重跑失败单元');
        }
      } else if (action === 'resume') {
        setActiveJobId(jobId);
        startPolling(jobId);
        setMessage('已继续暂停任务');
      } else {
        setMessage(action === 'pause' ? '已请求暂停，将在当前请求完成后保存断点' : '已取消任务，已生成候选与缺口保留');
        await refreshAll();
        if (action === 'cancel') clearTimer();
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '任务操作失败');
    } finally {
      setBusy('');
    }
  };

  const rerunSchool = async () => {
    if (!school) {
      setError('请先选择要重跑的学校');
      return;
    }
    setBusy('rerun');
    setError('');
    setMessage('');
    try {
      const res = await adminPost<any>(`/admin/mentor-sync/schools/${encodeURIComponent(school)}/rerun`, { mode });
      const jobId = String(res?.job_id || '');
      if (jobId) {
        setActiveJobId(jobId);
        setProgress({ job_id: jobId, status: 'pending', progress_percent: 0, counts: {}, effective_mode: res?.effective_mode, llm_degraded_reason: res?.llm_degraded_reason });
        startPolling(jobId);
        setMessage(`已启动单校重跑：${school}`);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '单校重跑失败');
    } finally {
      setBusy('');
    }
  };

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]));
  };

  const batchConfirm = async () => {
    if (!selectedIds.length) {
      setError('请先勾选要确认的候选');
      return;
    }
    setBusy('confirm');
    setError('');
    setMessage('');
    try {
      const res = await adminPost<any>('/admin/mentor-sync/candidates/batch-confirm', { ids: selectedIds, merge_mode: 'strict' });
      const skipped = Array.isArray(res?.skipped) ? res.skipped : [];
      setMessage(`已发布 ${res?.published || 0} 条；跳过 ${skipped.length} 条${skipped.length ? `（${skipped.map((s: any) => s.reason_message || s.reason_code).join('；')}）` : ''}`);
      setSelectedIds([]);
      await refreshAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '批量确认失败');
    } finally {
      setBusy('');
    }
  };

  const batchIgnore = async () => {
    if (!selectedIds.length) {
      setError('请先勾选要忽略的候选');
      return;
    }
    setBusy('ignore');
    setError('');
    setMessage('');
    try {
      const res = await adminPost<any>('/admin/mentor-sync/candidates/batch-ignore', { ids: selectedIds });
      setMessage(`已忽略 ${res?.ignored || 0} 条候选`);
      setSelectedIds([]);
      await refreshAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '批量忽略失败');
    } finally {
      setBusy('');
    }
  };

  const confirmOne = async (id: string) => {
    setBusy(`confirm-${id}`);
    setError('');
    setMessage('');
    try {
      await adminPost<any>(`/admin/mentor-sync/candidates/${id}/confirm`, { merge_mode: 'strict' });
      setMessage('已确认发布到 mentors.csv/json');
      await refreshAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '确认发布失败');
    } finally {
      setBusy('');
    }
  };

  const startEdit = (item: CandidateItem) => {
    setEditingId(item.id);
    setEditForm({
      name: item.name || '',
      title: item.title || '',
      profile_source: item.profile_source || '',
      summary: item.summary || '',
    });
  };

  const saveEdit = async () => {
    if (!editingId) return;
    setBusy('edit');
    setError('');
    setMessage('');
    try {
      await adminPatch<any>(`/admin/mentor-sync/candidates/${editingId}`, editForm);
      setMessage('候选已保存并重新执行规则校验');
      setEditingId('');
      await refreshAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '候选编辑失败');
    } finally {
      setBusy('');
    }
  };

  const exportCsv = async () => {
    setBusy('export');
    setError('');
    setMessage('');
    try {
      const res = await adminFetch<{ filename?: string; content?: string; count?: number }>('/admin/mentor-sync/dataset/export');
      const content = res?.content || '';
      try {
        const blob = new Blob([content], { type: 'text/csv;charset=utf-8' });
        if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
          const href = URL.createObjectURL(blob);
          const anchor = document.createElement('a');
          anchor.href = href;
          anchor.download = res?.filename || 'mentors.csv';
          anchor.click();
          URL.revokeObjectURL(href);
        }
      } catch {
        // 下载触发失败时仍展示导出结果提示
      }
      setMessage(`已导出导师数据集 ${res?.count ?? 0} 条，可离线编辑后重新导入`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '导出 CSV 失败');
    } finally {
      setBusy('');
    }
  };

  const importCsv = async () => {
    if (!importFile) {
      setError('请选择要重新导入的 CSV 文件');
      return;
    }
    setBusy('import');
    setError('');
    setMessage('');
    try {
      const formData = new FormData();
      formData.append('file', importFile);
      formData.append('mode', importMode);
      const res = await adminUpload<any>('/admin/mentor-sync/dataset/import', formData);
      setMessage(
        `重新导入完成：新增 ${res?.added || 0}、更新 ${res?.updated || 0}、跳过 ${res?.skipped || 0}、冲突 ${res?.conflicts || 0}、错误 ${(res?.errors || []).length}`,
      );
      await refreshAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '重新导入失败');
    } finally {
      setBusy('');
    }
  };

  const tiers: TierItem[] = Array.isArray(meta.targets?.tiers) ? meta.targets!.tiers! : [];
  const schoolOptions = Array.from(new Set(targets.map((item) => item.school))).filter(Boolean);
  const collegeOptions = Array.from(
    new Set(targets.filter((item) => !school || item.school === school).map((item) => item.college)),
  ).filter(Boolean);
  const counts = progress?.counts || meta.counts || {};
  const fetchedCount = progress?.fetched_mentor_count ?? meta.fetched_mentor_count ?? 0;
  const llmConfigured = Boolean(meta.llm_configured);
  const aiInfo = progress?.ai_intervention;
  const aiEnabled = Boolean(aiInfo?.enabled || progress?.effective_mode === 'llm_summary');
  const aiRequested = Boolean(aiInfo?.requested || progress?.requested_mode === 'llm_summary');
  const aiDegraded = aiInfo?.degraded_reason || progress?.llm_degraded_reason;
  const aiStepStatus = aiEnabled
    ? (progress?.status === 'failed' ? 'failed' : progress?.status === 'success' ? 'success' : 'running')
    : (progress?.status === 'pending' ? 'pending' : 'skipped');
  const aiStepLabel = aiEnabled
    ? `AI 已介入：摘要 ${aiInfo?.summary_count ?? 0} 条 / 规则摘要 ${aiInfo?.rule_summary_count ?? 0} 条`
    : !llmConfigured
      ? 'AI 未介入：凭证未配置，自动使用规则模式'
      : aiRequested || aiDegraded
        ? 'AI 未介入：凭证未配置或已降级'
        : 'AI 未介入：当前规则模式';
  const progressPercent = Math.max(0, Math.min(100, Number(progress?.progress_percent ?? 0)));
  const runningUnit = currentRunningUnit(progress);

  return (
    <section className="card admin-mentor-sync-panel" id="admin-mentor-sync" aria-label="导师公开信息同步">
      <div className="section-head">
        <div>
          <h2>导师公开信息同步</h2>
          <p className="muted small">
            按清北、华五、C9 补充、其他 985、211 优先级从官方学院师资列表与导师个人主页抓取公开信息；仅访问 official_domains.json 白名单域名、遵守 robots.txt 与 ≥1 秒单站限速。
            抓取结果先进入候选/草稿，需人工确认后才写入 mentors.csv/json；人工维护记录不会被覆盖。
          </p>
        </div>
      </div>

      <div className="card admin-mentor-sync-guide" aria-label="一键抓取方法说明">
        <h3>一键抓取怎么工作</h3>
        <div className="admin-crawl-steps">
          <div className="admin-crawl-step">
            <span className="admin-crawl-step-seq">1</span>
            <span className="admin-crawl-step-label">一键启动</span>
            <span className="admin-crawl-step-detail">不选学校/学院时，按 清北 → 华五 → C9 → 其他985 → 211 的优先级自动遍历官方学院入口；也可只抓某所学校或学院，支持暂停、继续、取消与失败重试。</span>
          </div>
          <div className="admin-crawl-step">
            <span className="admin-crawl-step-seq">2</span>
            <span className="admin-crawl-step-label">规则抓取</span>
            <span className="admin-crawl-step-detail">只访问官方域名白名单页面，遵守 robots.txt 与每站 ≥1 秒限速；后台自动读取学院官网、师资列表和导师个人主页，提取姓名、职称、研究方向、公开邮箱和摘要。无需 AI，登录/验证码/JS 页或无法核实的页面会如实记为缺口。</span>
          </div>
          <div className="admin-crawl-step">
            <span className="admin-crawl-step-seq">AI</span>
            <span className="admin-crawl-step-label">按需 AI 辅助</span>
            <span className="admin-crawl-step-detail">只有在勾选“大模型辅助摘要”且运营配置了模型凭证时，规则解析困难或长文摘要才会调用 AI；AI 输出必须通过固定 JSON、姓名、官方域名、100~200 字和原文逐字引文校验。未配置凭证会自动降级为规则模式，下方进度会明确显示 AI 是否实际介入及生成数量。</span>
          </div>
          <div className="admin-crawl-step">
            <span className="admin-crawl-step-seq">3</span>
            <span className="admin-crawl-step-label">人工确认</span>
            <span className="admin-crawl-step-detail">抓取完成只生成候选草稿，不会自动覆盖导师库；运营在候选列表确认后才写入 mentors.csv/json，人工维护字段不会被覆盖。</span>
          </div>
        </div>
      </div>

      <div className="card admin-mentor-sync-ai-status" aria-label="AI 介入状态">
        <div className="section-head">
          <h3>AI 介入状态</h3>
          <span className={`admin-crawl-step-status status-${aiStepStatus}`}>{aiStepLabel}</span>
        </div>
        <p className="muted small">
          {aiInfo?.note || (llmConfigured
            ? '大模型凭证已配置。只有勾选“大模型辅助摘要”后，AI 才会在需要时参与摘要压缩；所有输出都必须携带原文引文并通过规则校验。'
            : '未配置大模型凭证。抓取仍会正常执行，列表解析、字段提取和摘要全部由规则完成；勾选大模型辅助也会自动降级并在此标明。')}
        </p>
      </div>

      {(error || message) && (
        <div className="banner-stack">
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          {message && <div className="alert alert-success" role="status">{message}</div>}
        </div>
      )}

      <div className="card" aria-label="抓取队列进度">
        <h3>队列进度</h3>
        <div className="flag-row">
          {(['pending', 'running', 'paused', 'success', 'failed', 'gap'] as const).map((key) => (
            <span className="chip" key={key}>{statusLabel(key)} {Number(counts?.[key] || 0)}</span>
          ))}
          <span className="chip">已抓取导师 {fetchedCount}</span>
          <span className="chip">已发布同步导师 {meta.published_mentor_count ?? 0}</span>
        </div>
        <p className="muted small">
          目标学校 {meta.targets?.school_count ?? 0} 所 / 学院 {meta.targets?.college_count ?? targets.length ?? 0} 个；共 {meta.total_targets ?? targets.length} 个抓取单元。
          {meta.targets?.included_scope_note ? ` 口径：${meta.targets.included_scope_note}` : ''}
        </p>
      </div>

      <div className="card" aria-label="同步任务控制">
        <h3>抓取任务</h3>
        <div className="form-grid">
          <label className="field">
            <span>层级</span>
            <select value={tier} onChange={(e) => { setTier(e.target.value); setSchool(''); setCollege(''); }}>
              <option value="">全部层级</option>
              {tiers.map((item) => (
                <option key={item.code} value={item.code}>{item.name}</option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>学校</span>
            <select value={school} onChange={(e) => { setSchool(e.target.value); setCollege(''); }}>
              <option value="">全部学校</option>
              {schoolOptions.map((name) => (
                <option key={name} value={name}>{name}</option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>学院/系所</span>
            <select value={college} onChange={(e) => setCollege(e.target.value)} disabled={!school}>
              <option value="">全部学院</option>
              {collegeOptions.map((name) => (
                <option key={name} value={name}>{name}</option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>抓取模式</span>
            <span className="small">
              <input
                type="checkbox"
                aria-label="大模型辅助摘要"
                checked={mode === 'llm_summary'}
                onChange={(e) => setMode(e.target.checked ? 'llm_summary' : 'rule')}
              />{' '}
              大模型辅助摘要（{llmConfigured ? '凭证已配置' : '凭证未配置，自动降级为规则模式'}）
            </span>
          </label>
        </div>
        <p className="muted small">
          <strong>规则模式（默认，无需 AI）</strong>：列表解析、姓名/邮箱/职称/研究方向/摘要都由规则完成。
          <strong>大模型辅助摘要</strong>：勾选后，仅对规则摘要不足的主页按需调用，结果经固定 JSON、原文引文、姓名与官方域名校验后才进入候选；未配置凭证会自动降级并在进度中标明。
          当前大模型凭证：{llmConfigured ? `已配置（${meta.llm_provider || 'openai_compatible'} / ${meta.llm_model || '已设置模型'}）` : '未配置'}；
          Playwright：{meta.playwright_available ? '可用' : '不可用（JS 页面将记为缺口）'}。
        </p>
        <div className="inline-actions">
          <button
            className="btn btn-primary"
            type="button"
            aria-label="一键抓取导师信息"
            onClick={() => void startJob()}
            disabled={busy === 'start' || ['pending', 'running', 'paused'].includes(String(progress?.status || ''))}
          >
            {busy === 'start' ? '正在启动…' : '一键抓取导师信息'}
          </button>
          <button className="btn btn-secondary" type="button" onClick={() => void rerunSchool()} disabled={!school || busy === 'rerun'}>
            单校重跑
          </button>
          {activeJobId && progress && (
            <>
              {progress.status === 'running' && (
                <button className="btn btn-ghost" type="button" onClick={() => void jobAction(progress.job_id, 'pause')} disabled={busy === 'pause'}>暂停</button>
              )}
              {progress.status === 'paused' && (
                <button className="btn btn-primary btn-sm" type="button" onClick={() => void jobAction(progress.job_id, 'resume')} disabled={busy === 'resume'}>继续</button>
              )}
              {['pending', 'running', 'paused'].includes(progress.status) && (
                <button className="btn btn-ghost" type="button" onClick={() => void jobAction(progress.job_id, 'cancel')} disabled={busy === 'cancel'}>取消</button>
              )}
              {progress.status === 'failed' && (
                <button className="btn btn-secondary btn-sm" type="button" onClick={() => void jobAction(progress.job_id, 'retry', { include_gaps: false })} disabled={busy === 'retry'}>重试失败任务</button>
              )}
            </>
          )}
        </div>
        {activeJobId && progress && (
          <div className="admin-crawl-progress-area" aria-label="当前任务进度">
            <div className="admin-crawl-progress-head">
              <div>
                <strong>当前任务</strong> <code>{progress.job_id}</code>
                <span className="muted small"> · {statusLabel(progress.status)} · {progress.effective_mode === 'llm_summary' ? '规则 + AI 辅助' : '规则模式'}</span>
              </div>
              <span className="chip">{progressPercent}%</span>
            </div>
            <div className="admin-crawl-progress" aria-label="任务完成百分比">
              <span style={{ width: `${progressPercent}%` }} />
            </div>
            <div className="admin-crawl-counts">
              <span className="admin-crawl-count-chip">学院单元 {progress.counts?.total ?? 0}</span>
              <span className="admin-crawl-count-chip">已完成 {progress.counts?.success ?? 0}</span>
              <span className="admin-crawl-count-chip">待处理 {progress.counts?.pending ?? 0}</span>
              <span className="admin-crawl-count-chip">进行中 {progress.counts?.running ?? 0}</span>
              <span className="admin-crawl-count-chip">缺口 {progress.counts?.gap ?? progress.gaps_count ?? 0}</span>
              <span className="admin-crawl-count-chip">候选 {progress.candidates?.total ?? 0}</span>
              <span className="admin-crawl-count-chip">已发布候选 {progress.candidates?.published ?? 0}</span>
            </div>
            <div className="small" aria-label="当前运行步骤">
              <strong>正在执行：</strong>
              {progress.current_stage_detail || (progress.current_stage === 'finished' ? '抓取完成，候选已生成' : progress.current_stage ? `正在处理 ${progress.current_stage}` : '等待后台开始')}
              {runningUnit ? ` · 当前学院：${runningUnit}` : ''}
              {progress.error_message ? ` · ${progress.error_message}` : ''}
            </div>
            <div className="admin-crawl-steps" aria-label="抓取运行过程">
              {PIPELINE_STEPS.map((step, index) => {
                const stepStatus = stageStatusFor(step.key, progress);
                return (
                  <div className="admin-crawl-step" key={step.key}>
                    <span className="admin-crawl-step-seq">{index + 1}</span>
                    <span className="admin-crawl-step-label">{step.label}</span>
                    <span className={`admin-crawl-step-status status-${stepStatus}`}>{stepStatusLabel(stepStatus)}</span>
                    <span className="admin-crawl-step-detail">{step.detail}</span>
                  </div>
                );
              })}
              <div className="admin-crawl-step">
                <span className="admin-crawl-step-seq">AI</span>
                <span className="admin-crawl-step-label">AI 辅助摘要</span>
                <span className={`admin-crawl-step-status status-${aiStepStatus}`}>{aiStepLabel}</span>
                <span className="admin-crawl-step-detail">
                  {aiInfo?.note || (llmConfigured ? '大模型凭证已配置，需勾选“大模型辅助摘要”才会在需要时启用。' : '大模型凭证未配置，AI 辅助会自动跳过，规则模式不受影响。')}
                </span>
              </div>
            </div>
          </div>
        )}
      </div>

      <div className="card" aria-label="任务列表">
        <h3>最近任务</h3>
        {jobs.length === 0 ? <p className="muted small">暂无导师同步任务。</p> : (
          <div className="admin-table-card">
            <table>
              <thead>
                <tr><th>任务</th><th>状态</th><th>模式</th><th>进度</th><th>操作</th></tr>
              </thead>
              <tbody>
                {jobs.map((job) => (
                  <tr key={job.id}>
                    <td><code>{job.id.slice(0, 8)}</code></td>
                    <td>{statusLabel(job.status)}</td>
                    <td>{job.effective_mode || job.requested_mode || 'rule'}{job.llm_degraded_reason ? `（降级：${job.llm_degraded_reason}）` : ''}</td>
                    <td>{job.progress_percent ?? 0}%</td>
                    <td className="inline-actions">
                      {job.status === 'running' && <button className="btn btn-ghost btn-sm" type="button" onClick={() => void jobAction(job.id, 'pause')}>暂停</button>}
                      {job.status === 'paused' && <button className="btn btn-secondary btn-sm" type="button" onClick={() => void jobAction(job.id, 'resume')}>继续</button>}
                      {['pending', 'running', 'paused'].includes(job.status) && <button className="btn btn-ghost btn-sm" type="button" onClick={() => void jobAction(job.id, 'cancel')}>取消</button>}
                      {job.status === 'failed' && <button className="btn btn-secondary btn-sm" type="button" onClick={() => void jobAction(job.id, 'retry', { include_gaps: false })}>重试</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card" aria-label="学校优先级队列">
        <h3>学校优先级队列</h3>
        {targets.length === 0 ? <p className="muted small">目标目录为空或尚未加载。</p> : (
          <div className="admin-table-card">
            <table>
              <thead>
                <tr><th>优先级</th><th>层级</th><th>学校</th><th>学院/系所</th><th>状态</th><th>候选</th><th>缺口</th><th>操作</th></tr>
              </thead>
              <tbody>
                {targets.slice(0, 100).map((item) => (
                  <tr key={item.target_key}>
                    <td>{item.priority ?? '-'}</td>
                    <td>{item.tier || '-'}</td>
                    <td>{item.school}</td>
                    <td>{item.college}</td>
                    <td>{statusLabel(item.last_status || 'pending')}</td>
                    <td>{item.candidate_count ?? 0}</td>
                    <td>{item.gap_count ?? 0}</td>
                    <td>
                      <button
                        className="btn btn-ghost btn-sm"
                        type="button"
                        onClick={() => { setSchool(item.school); setCollege(item.college); }}
                      >
                        选择
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card" aria-label="失败与缺口清单">
        <h3>失败与缺口清单（{gapsTotal}）</h3>
        {Object.keys(gapReasonCounts).length > 0 && (
          <div className="flag-row">
            {Object.entries(gapReasonCounts).map(([code, count]) => (
              <span className="chip" key={code}>{code} × {count}</span>
            ))}
          </div>
        )}
        {gaps.length === 0 ? <p className="muted small">当前无失败或缺口记录。</p> : (
          <div className="admin-table-card">
            <table>
              <thead>
                <tr><th>学校</th><th>学院</th><th>阶段</th><th>结果</th><th>原因码</th><th>中文原因</th><th>可重试</th></tr>
              </thead>
              <tbody>
                {gaps.slice(0, 30).map((gap) => (
                  <tr key={gap.id}>
                    <td>{gap.school}</td>
                    <td>{gap.college}</td>
                    <td>{gap.stage}</td>
                    <td>{OUTCOME_LABELS[gap.outcome || ''] || gap.outcome}</td>
                    <td><code>{gap.reason_code}</code></td>
                    <td>{gap.reason_message}</td>
                    <td>{gap.retryable ? '是' : '否'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card" aria-label="候选与草稿列表">
        <div className="section-head">
          <h3>候选/草稿列表（{candidatesTotal}）</h3>
          <div className="inline-actions">
            <select
              aria-label="候选状态筛选"
              value={candidateStatusFilter}
              onChange={(e) => { setCandidateStatusFilter(e.target.value); void loadCandidates(e.target.value); }}
            >
              <option value="">全部状态</option>
              <option value="pending_review">待审核</option>
              <option value="blocked">校验阻断</option>
              <option value="conflict">人工记录冲突</option>
              <option value="published">已发布</option>
              <option value="ignored">已忽略</option>
            </select>
            <button className="btn btn-primary btn-sm" type="button" onClick={() => void batchConfirm()} disabled={busy === 'confirm'}>批量确认</button>
            <button className="btn btn-ghost btn-sm" type="button" onClick={() => void batchIgnore()} disabled={busy === 'ignore'}>批量忽略</button>
          </div>
        </div>
        {candidates.length === 0 ? <p className="muted small">当前筛选项下暂无候选导师。</p> : (
          <div className="admin-table-card">
            <table>
              <thead>
                <tr><th>选择</th><th>姓名</th><th>学校</th><th>学院</th><th>主页链接</th><th>摘要</th><th>来源</th><th>状态</th><th>操作</th></tr>
              </thead>
              <tbody>
                {candidates.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`选择候选 ${item.name}`}
                        checked={selectedIds.includes(item.id)}
                        onChange={() => toggleSelect(item.id)}
                      />
                    </td>
                    <td>{item.name}</td>
                    <td>{item.school}</td>
                    <td>{item.college || '-'}</td>
                    <td>{item.profile_source || '缺失'}</td>
                    <td className="small">
                      <div>{item.summary || '暂无摘要'}</div>
                      <span className="muted small">
                        摘要来源：{summarySourceLabel(item.summary_source)}{item.llm_model ? ` · ${item.llm_model}` : ''}
                      </span>
                    </td>
                    <td className="small">{item.source_name}{item.source_url ? ` · ${item.source_url}` : ''}</td>
                    <td>{CANDIDATE_STATUS_LABELS[item.status] || item.status}{item.validation?.errors?.length ? `（${item.validation.errors.length} 项阻断）` : ''}</td>
                    <td className="inline-actions">
                      {item.status !== 'published' && item.status !== 'ignored' && (
                        <>
                          <button className="btn btn-secondary btn-sm" type="button" onClick={() => void confirmOne(item.id)} disabled={busy === `confirm-${item.id}`}>确认</button>
                          <button className="btn btn-ghost btn-sm" type="button" onClick={() => startEdit(item)}>编辑</button>
                        </>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {editingId && (
          <div className="card" aria-label="编辑候选">
            <h4>编辑候选</h4>
            <div className="form-grid">
              <label className="field"><span>姓名</span><input value={editForm.name} onChange={(e) => setEditForm({ ...editForm, name: e.target.value })} /></label>
              <label className="field"><span>职称/人才帽子</span><input value={editForm.title} onChange={(e) => setEditForm({ ...editForm, title: e.target.value })} /></label>
              <label className="field"><span>官方主页链接</span><input value={editForm.profile_source} onChange={(e) => setEditForm({ ...editForm, profile_source: e.target.value })} /></label>
              <label className="field"><span>简单摘要（100~200 字）</span><textarea value={editForm.summary} onChange={(e) => setEditForm({ ...editForm, summary: e.target.value })} rows={3} /></label>
            </div>
            <div className="inline-actions">
              <button className="btn btn-primary btn-sm" type="button" onClick={() => void saveEdit()} disabled={busy === 'edit'}>保存并重新校验</button>
              <button className="btn btn-ghost btn-sm" type="button" onClick={() => setEditingId('')}>取消</button>
            </div>
          </div>
        )}
      </div>

      <div className="card" aria-label="导出与重新导入">
        <h3>导出 CSV / 重新导入</h3>
        <div className="inline-actions">
          <button className="btn btn-secondary" type="button" onClick={() => void exportCsv()} disabled={busy === 'export'}>
            {busy === 'export' ? '正在导出…' : '导出 CSV'}
          </button>
        </div>
        <div className="form-grid">
          <label className="field">
            <span>选择 CSV 文件（支持 23 列新表头与旧 22 列兼容）</span>
            <input type="file" accept=".csv" onChange={(e) => setImportFile(e.target.files?.[0] || null)} />
          </label>
          <label className="field">
            <span>导入模式</span>
            <select value={importMode} onChange={(e) => setImportMode(e.target.value)}>
              <option value="upsert_new">upsert_new（新增/更新同步记录，人工记录冲突跳过）</option>
              <option value="fill_missing">fill_missing（仅补充空字段）</option>
              <option value="skip_existing">skip_existing（跳过已存在）</option>
            </select>
          </label>
        </div>
        <div className="inline-actions">
          <button className="btn btn-primary" type="button" onClick={() => void importCsv()} disabled={busy === 'import'}>
            {busy === 'import' ? '正在导入…' : '重新导入'}
          </button>
        </div>
      </div>
    </section>
  );
}
