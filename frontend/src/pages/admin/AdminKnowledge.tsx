/* 控制台知识条目管理页：支持筛选查询、新增、编辑、软下架与表格文件导入（历史表格文件/知识条目），
   并提供导师表导入入口与导入记录；知识条目通过 CSV 信息文件导入/导出维护。
   安全约定：联系方式输入框使用密码型输入且留空表示不修改；页面只显示“已录入/未录入/掩码”，永不回显明文。 */
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { adminDelete, adminFetch, adminPatch, adminPost, adminUpload } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { GenericImportResult, ImportRecordItem, KnowledgeEntryItem, KnowledgeImportResult, Paginated } from '../../api/adminTypes';
import ConfirmDialog from '../../components/ConfirmDialog';
import Pagination from '../../components/Pagination';
import StatusBadge from '../../components/StatusBadge';
import { formatLocalDateTime } from '../../utils/time';

const CREDIBILITY_OPTIONS = [
  { value: 'official_verified', label: '官方已核验' },
  { value: 'historical_reference', label: '历史数据，仅供参考' },
  { value: 'pending_verification', label: '待核验' },
  { value: 'ai_suggestion', label: 'AI分析建议' },
  { value: 'missing_info', label: '信息暂缺' },
];

const MAX_IMPORT_FILE_SIZE = 10 * 1024 * 1024;

const DISPLAY_OPTIONS = [
  { value: 'visible', label: '展示中' },
  { value: 'hidden', label: '已隐藏' },
  { value: 'offline', label: '已下架' },
];

interface EntryForm {
  title: string;
  summary: string;
  content: string;
  entry_type: string;
  school: string;
  college: string;
  teacher: string;
  research_directions: string;
  assessment_result: string;
  notes: string;
  reputation: string;
  discovery_channel: string;
  source_url: string;
  source_name: string;
  source_updated_at: string;
  applicable_year: string;
  credibility: string;
  display_status: string;
  contact_info: string;
}

const EMPTY_FORM: EntryForm = {
  title: '',
  summary: '',
  content: '',
  entry_type: 'manual',
  school: '',
  college: '',
  teacher: '',
  research_directions: '',
  assessment_result: '',
  notes: '',
  reputation: '',
  discovery_channel: '',
  source_url: '',
  source_name: '人工录入',
  source_updated_at: '',
  applicable_year: '',
  credibility: 'pending_verification',
  display_status: 'visible',
  contact_info: '',
};

/** 知识条目管理组件：列表 + 表单编辑 + 软下架确认。 */
export default function AdminKnowledge() {
  const [items, setItems] = useState<KnowledgeEntryItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [q, setQ] = useState('');
  const [status, setStatus] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<KnowledgeEntryItem | null>(null);
  const [form, setForm] = useState<EntryForm>(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<KnowledgeEntryItem | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importSourceName, setImportSourceName] = useState('知识条目导入');
  const [importSourceUrl, setImportSourceUrl] = useState('');
  const [importYear, setImportYear] = useState('');
  const [importCredibility, setImportCredibility] = useState('pending_verification');
  const [importMode, setImportMode] = useState('upsert');
  const [importBusy, setImportBusy] = useState(false);
  const [importResult, setImportResult] = useState<KnowledgeImportResult | null>(null);
  const [mentorImportOpen, setMentorImportOpen] = useState(false);
  const [mentorFile, setMentorFile] = useState<File | null>(null);
  const [mentorSourceName, setMentorSourceName] = useState('导师表导入');
  const [mentorSourceUrl, setMentorSourceUrl] = useState('');
  const [mentorYear, setMentorYear] = useState('');
  const [mentorCredibility, setMentorCredibility] = useState('pending_verification');
  const [mentorMode, setMentorMode] = useState('upsert');
  const [mentorBusy, setMentorBusy] = useState(false);
  const [mentorResult, setMentorResult] = useState<GenericImportResult | null>(null);
  const [mentorRecords, setMentorRecords] = useState<ImportRecordItem[]>([]);
  const pageSize = 15;

  const load = useCallback(async (nextPage = 1) => {
    setLoading(true);
    setError('');
    const params = new URLSearchParams();
    params.set('page', String(nextPage));
    params.set('page_size', String(pageSize));
    if (q.trim()) params.set('q', q.trim());
    if (status) params.set('status', status);
    try {
      const res = await adminFetch<Paginated<KnowledgeEntryItem>>(`/admin/knowledge-entries?${params.toString()}`);
      setItems(res.items || []);
      setTotal(res.total || 0);
      setPage(nextPage);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '条目加载失败');
    } finally {
      setLoading(false);
    }
  }, [q, status]);

  const loadMentorRecords = useCallback(async () => {
    try {
      const res = await adminFetch<{ items: ImportRecordItem[] }>('/admin/import-records?kind=mentor&limit=10');
      setMentorRecords(res.items || []);
    } catch {
      setMentorRecords([]);
    }
  }, []);

  useEffect(() => {
    document.title = '知识条目管理 · 运营控制台';
    void load(1);
    void loadMentorRecords();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormOpen(true);
    setError('');
    setMessage('');
  };

  const openEdit = (entry: KnowledgeEntryItem) => {
    setEditing(entry);
    setForm({
      title: entry.title,
      summary: entry.summary || '',
      content: entry.content || '',
      entry_type: entry.entry_type,
      school: entry.school || '',
      college: entry.college || '',
      teacher: entry.teacher || '',
      research_directions: (entry.research_directions || []).join('，'),
      assessment_result: entry.assessment_result || '',
      notes: entry.notes || '',
      reputation: entry.reputation || '',
      discovery_channel: entry.discovery_channel || '',
      source_url: entry.source_url || '',
      source_name: entry.source_name || '',
      source_updated_at: entry.source_updated_at || '',
      applicable_year: entry.applicable_year ? String(entry.applicable_year) : '',
      credibility: entry.credibility,
      display_status: entry.display_status,
      contact_info: '',
    });
    setFormOpen(true);
    setError('');
    setMessage('');
  };

  const splitList = (value: string) => value.split(/[,，、;；]/).map((s) => s.trim()).filter(Boolean);

  const submitForm = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setMessage('');
    setBusy(true);
    try {
      const payload: Record<string, any> = {
        title: form.title.trim(),
        summary: form.summary.trim() || null,
        content: form.content.trim() || null,
        entry_type: form.entry_type,
        school: form.school.trim() || null,
        college: form.college.trim() || null,
        teacher: form.teacher.trim() || null,
        research_directions: splitList(form.research_directions),
        assessment_result: form.assessment_result.trim() || null,
        notes: form.notes.trim() || null,
        reputation: form.reputation.trim() || null,
        discovery_channel: form.discovery_channel.trim() || null,
        source_url: form.source_url.trim() || null,
        source_name: form.source_name.trim() || null,
        source_updated_at: form.source_updated_at.trim() || null,
        applicable_year: form.applicable_year.trim() ? Number(form.applicable_year) : null,
        credibility: form.credibility,
        display_status: form.display_status,
      };
      // 留空表示不修改；新增时留空即不录入联系方式
      if (form.contact_info.trim()) payload.contact_info = form.contact_info.trim();
      if (editing) {
        await adminPatch(`/admin/knowledge-entries/${editing.id}`, payload);
        setMessage('知识条目已更新');
      } else {
        await adminPost('/admin/knowledge-entries', payload);
        setMessage('知识条目已创建');
      }
      setFormOpen(false);
      setForm(EMPTY_FORM);
      await load(editing ? page : 1);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '保存失败');
    } finally {
      setBusy(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    setBusy(true);
    setError('');
    try {
      await adminDelete(`/admin/knowledge-entries/${deleteTarget.id}`);
      setMessage('条目已软下架（保留历史，公开页不再展示）');
      setDeleteTarget(null);
      await load(page);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '下架失败');
    } finally {
      setBusy(false);
    }
  };

  const submitImport = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setMessage('');
    if (!importFile) {
      setError('请选择要导入的 CSV 或 XLSX 文件');
      return;
    }
    if (importFile.size > MAX_IMPORT_FILE_SIZE) {
      setError('上传文件不能超过 10MB');
      return;
    }
    setImportBusy(true);
    setImportResult(null);
    try {
      const formData = new FormData();
      formData.append('file', importFile);
      formData.append('source_name', importSourceName.trim() || '知识条目导入');
      if (importSourceUrl.trim()) formData.append('source_url', importSourceUrl.trim());
      if (importYear.trim()) formData.append('applicable_year', importYear.trim());
      formData.append('default_credibility', importCredibility);
      formData.append('mode', importMode);
      const result = await adminUpload<KnowledgeImportResult>('/admin/knowledge-entries/import', formData);
      setImportResult(result);
      setMessage(`导入完成：新增 ${result.created} 条，更新 ${result.updated} 条，跳过 ${result.skipped} 条，失败 ${result.failed} 条`);
      setImportOpen(false);
      setImportFile(null);
      await load(1);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '文件导入失败');
    } finally {
      setImportBusy(false);
    }
  };

  const submitMentorImport = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setMessage('');
    if (!mentorFile) {
      setError('请选择要导入的导师表 CSV 或 XLSX 文件');
      return;
    }
    if (mentorFile.size > MAX_IMPORT_FILE_SIZE) {
      setError('上传文件不能超过 10MB');
      return;
    }
    setMentorBusy(true);
    setMentorResult(null);
    try {
      const formData = new FormData();
      formData.append('file', mentorFile);
      formData.append('source_name', mentorSourceName.trim() || '导师表导入');
      formData.append('source_url', mentorSourceUrl.trim());
      formData.append('applicable_year', mentorYear.trim());
      formData.append('default_credibility', mentorCredibility);
      formData.append('mode', mentorMode);
      const res = await adminUpload<GenericImportResult>('/admin/mentors/import', formData);
      setMentorResult(res);
      setMessage(`导师表导入完成：新增 ${res.created}、更新 ${res.updated}、跳过 ${res.skipped}、失败 ${res.failed}（既有导师条目保留）`);
      await loadMentorRecords();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '导师表导入失败');
    } finally {
      setMentorBusy(false);
    }
  };

  const offlineMentorBatch = async (batchId?: string) => {
    if (!batchId) return;
    setBusy(true);
    try {
      const res = await adminPost<{ offline_count: number }>(`/admin/mentors/import-batches/${batchId}/offline`, {});
      setMessage(`已按批次下架 ${res.offline_count} 条导入导师记录`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '批次下架失败');
    } finally {
      setBusy(false);
    }
  };

  const exportFile = async () => {
    setError('');
    setMessage('');
    try {
      const res = await adminFetch<{ filename: string; content: string; count: number }>('/admin/knowledge-entries/export');
      const blob = new Blob([res.content], { type: 'text/csv;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = res.filename || 'knowledge_entries.csv';
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
      setMessage(`已导出 ${res.count} 条知识条目信息文件，可修改后重新导入`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '导出失败');
    }
  };

  return (
    <div className="page admin-knowledge-page">
      <div className="page-head">
        <div>
          <h1>知识条目管理</h1>
          <p className="muted">管理知识条目信息文件与人工录入条目：可导出当前条目为 CSV，修改后重新导入；知识库中心展示通知标题、摘要内容与更新日期。</p>
        </div>
        <div className="page-head-actions">
          <a className="btn btn-secondary" href="/admin/sync#admin-mentor-sync">导师公开信息同步</a>
          <a className="btn btn-secondary" href="/admin/sync#admin-experience-sync-panel">经验分享链接同步</a>
          <button className="btn btn-ghost" type="button" onClick={() => void exportFile()}>
            导出 CSV
          </button>
          <button className="btn btn-secondary" onClick={() => { setMentorImportOpen((v) => !v); setMentorResult(null); setError(''); setMessage(''); }}>
            {mentorImportOpen ? '收起导师表导入' : '导入导师表'}
          </button>
          <button className="btn btn-secondary" onClick={() => { setImportOpen(true); setImportResult(null); setError(''); setMessage(''); }}>
            导入表格文件
          </button>
          <button className="btn btn-primary" onClick={openCreate}>
            新建条目
          </button>
        </div>
      </div>

      {(error || message) && (
        <div className="banner-stack">
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          {message && <div className="alert alert-success" role="status">{message}</div>}
        </div>
      )}

      {mentorImportOpen && (
        <form className="card form-stack" onSubmit={submitMentorImport} aria-label="导师表导入表单">
          <h2>导入导师表（CSV / XLSX，与既有导师合并、不删除既有条目）</h2>
          <p className="muted small">
            上传导师公开信息表 mentors.csv/xlsx；必填列为姓名、学校。导入后信息进入「寻找目标导师」召回链路。
          </p>
          <div className="form-grid">
            <label className="field">
              <span>导师表文件（CSV/XLSX，≤10MB）*</span>
              <input type="file" accept=".csv,.xlsx" onChange={(e) => setMentorFile(e.target.files?.[0] || null)} />
            </label>
            <label className="field">
              <span>导入来源名称</span>
              <input value={mentorSourceName} onChange={(e) => setMentorSourceName(e.target.value)} maxLength={128} />
            </label>
            <label className="field">
              <span>来源链接（可选）</span>
              <input value={mentorSourceUrl} onChange={(e) => setMentorSourceUrl(e.target.value)} placeholder="https://..." />
            </label>
            <label className="field">
              <span>默认适用年份（可选）</span>
              <input value={mentorYear} onChange={(e) => setMentorYear(e.target.value)} placeholder="例如 2026" />
            </label>
            <label className="field">
              <span>默认可信度</span>
              <select value={mentorCredibility} onChange={(e) => setMentorCredibility(e.target.value)}>
                {CREDIBILITY_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>{o.label}</option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>重复处理模式</span>
              <select value={mentorMode} onChange={(e) => setMentorMode(e.target.value)}>
                <option value="upsert">upsert（更新同一导入记录）</option>
                <option value="skip">skip（跳过已存在）</option>
              </select>
            </label>
          </div>
          {mentorResult && (
            <div className="alert alert-info">
              新增 {mentorResult.created}、更新 {mentorResult.updated}、跳过 {mentorResult.skipped}、失败 {mentorResult.failed}；批次：{mentorResult.batch_id}
              {mentorResult.errors?.length > 0 && (
                <ul className="small-list">
                  {mentorResult.errors.slice(0, 5).map((err, idx) => (
                    <li key={idx}>第 {err.row} 行：{err.reason}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          <div className="inline-actions">
            <button className="btn btn-primary" type="submit" disabled={mentorBusy}>
              {mentorBusy ? '正在导入…' : '开始导入导师表'}
            </button>
            <button className="btn btn-ghost" type="button" onClick={() => setMentorImportOpen(false)} disabled={mentorBusy}>
              关闭
            </button>
          </div>
        </form>
      )}

      {mentorRecords.length > 0 && (
        <section className="card">
          <h2>最近导师表导入记录</h2>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>文件</th>
                  <th>结果</th>
                  <th>批次</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {mentorRecords.map((record) => (
                  <tr key={record.id}>
                    <td>{record.created_at ? formatLocalDateTime(record.created_at) : '—'}</td>
                    <td>{String(record.detail?.filename || '—')}</td>
                    <td>
                      新增 {String(record.detail?.counts?.created ?? 0)} / 更新 {String(record.detail?.counts?.updated ?? 0)} / 跳过 {String(record.detail?.counts?.skipped ?? 0)} / 失败 {String(record.detail?.counts?.failed ?? 0)}
                    </td>
                    <td>{String(record.detail?.batch_id || '—')}</td>
                    <td>
                      {record.detail?.batch_id && (
                        <button className="btn btn-ghost btn-sm" disabled={busy} onClick={() => void offlineMentorBatch(String(record.detail.batch_id))}>
                          按批次下架
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {importOpen && (
        <form className="card form-stack" onSubmit={submitImport} aria-label="表格文件导入表单">
          <h2>导入表格文件（CSV / XLSX）</h2>
          <p className="muted">
            可先点击“导出 CSV”下载当前知识条目，修改后再上传；可识别“标题、摘要、正文、记录ID、来源名称、来源链接、适用年份、来源更新时间”等中文列名。单文件不超过 10MB，单次最多 5000 行。
          </p>
          <div className="form-grid">
            <label className="field">
              <span>表格文件（CSV/XLSX，≤10MB）*</span>
              <input
                type="file"
                accept=".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                onChange={(e) => setImportFile(e.target.files?.[0] || null)}
                required
              />
            </label>
            <label className="field">
              <span>导入来源名称</span>
              <input value={importSourceName} onChange={(e) => setImportSourceName(e.target.value)} maxLength={128} />
            </label>
            <label className="field">
              <span>原始来源链接（可选）</span>
              <input value={importSourceUrl} onChange={(e) => setImportSourceUrl(e.target.value)} placeholder="https://..." />
            </label>
            <label className="field">
              <span>默认可信度</span>
              <select value={importCredibility} onChange={(e) => setImportCredibility(e.target.value)}>
                {CREDIBILITY_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>{o.label}</option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>统一适用年份（可选）</span>
              <input value={importYear} onChange={(e) => setImportYear(e.target.value)} placeholder="例如 2026" />
            </label>
            <label className="field">
              <span>重复数据处理</span>
              <select value={importMode} onChange={(e) => setImportMode(e.target.value)}>
                <option value="upsert">更新已有条目（推荐）</option>
                <option value="skip">跳过已存在条目</option>
              </select>
            </label>
          </div>
          <div className="inline-actions">
            <button className="btn btn-primary" type="submit" disabled={importBusy}>
              {importBusy ? '正在解析并导入…' : '开始导入'}
            </button>
            <button className="btn btn-ghost" type="button" onClick={() => setImportOpen(false)} disabled={importBusy}>
              取消
            </button>
          </div>
        </form>
      )}

      {importResult && (
        <div className="card">
          <h2>最近一次导入结果</h2>
          <p>
            文件「{importResult.filename}」：共 {importResult.total_rows} 行，新增 {importResult.created} 条，更新 {importResult.updated} 条，
            跳过 {importResult.skipped} 条，失败 {importResult.failed} 条。
          </p>
          {importResult.errors.length > 0 && (
            <div className="alert alert-error">
              部分行未导入：{importResult.errors.slice(0, 10).map((item) => `第${item.row}行 ${item.message}`).join('；')}
            </div>
          )}
        </div>
      )}

      {formOpen && (
        <form className="card form-stack admin-form-card" onSubmit={submitForm} aria-label="知识条目表单">
          <h2>{editing ? `编辑条目：${editing.title}` : '新建手工条目'}</h2>
          <div className="form-grid">
            <label className="field">
              <span>标题 *</span>
              <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} required maxLength={250} />
            </label>
            <label className="field">
              <span>来源更新时间</span>
              <input value={form.source_updated_at} onChange={(e) => setForm({ ...form, source_updated_at: e.target.value })} placeholder="例如 2026-12-19" />
            </label>
            <label className="field">
              <span>条目类型</span>
              <select value={form.entry_type} onChange={(e) => setForm({ ...form, entry_type: e.target.value })}>
                <option value="manual">人工录入条目</option>
                <option value="baoyanwang_update">保研网同步更新</option>
              </select>
            </label>
            <label className="field">
              <span>学校</span>
              <input value={form.school} onChange={(e) => setForm({ ...form, school: e.target.value })} />
            </label>
            <label className="field">
              <span>学院</span>
              <input value={form.college} onChange={(e) => setForm({ ...form, college: e.target.value })} />
            </label>
            <label className="field">
              <span>老师</span>
              <input value={form.teacher} onChange={(e) => setForm({ ...form, teacher: e.target.value })} />
            </label>
            <label className="field">
              <span>研究方向（逗号分隔）</span>
              <input value={form.research_directions} onChange={(e) => setForm({ ...form, research_directions: e.target.value })} />
            </label>
            <label className="field">
              <span>考核结果</span>
              <input value={form.assessment_result} onChange={(e) => setForm({ ...form, assessment_result: e.target.value })} />
            </label>
            <label className="field">
              <span>了解途径</span>
              <input value={form.discovery_channel} onChange={(e) => setForm({ ...form, discovery_channel: e.target.value })} />
            </label>
            <label className="field">
              <span>来源名称</span>
              <input value={form.source_name} onChange={(e) => setForm({ ...form, source_name: e.target.value })} />
            </label>
            <label className="field">
              <span>来源链接（http/https）</span>
              <input value={form.source_url} onChange={(e) => setForm({ ...form, source_url: e.target.value })} />
            </label>
            <label className="field">
              <span>适用年份</span>
              <input value={form.applicable_year} onChange={(e) => setForm({ ...form, applicable_year: e.target.value })} placeholder="例如 2026" />
            </label>
            <label className="field">
              <span>可信度</span>
              <select value={form.credibility} onChange={(e) => setForm({ ...form, credibility: e.target.value })}>
                {CREDIBILITY_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>展示状态</span>
              <select value={form.display_status} onChange={(e) => setForm({ ...form, display_status: e.target.value })}>
                {DISPLAY_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>联系方式（密码型输入，留空表示不修改；不会回显）</span>
              <input
                type="password"
                value={form.contact_info}
                onChange={(e) => setForm({ ...form, contact_info: e.target.value })}
                placeholder={editing ? '留空表示保持原值不变' : '可选，仅内部留存，公开页不展示'}
                autoComplete="new-password"
              />
            </label>
          </div>
          <label className="field">
            <span>摘要内容（知识库中心主要展示）</span>
            <textarea rows={3} value={form.summary} onChange={(e) => setForm({ ...form, summary: e.target.value })} placeholder="链接中的通知摘要内容" />
          </label>
          <label className="field">
            <span>通知正文（可选，用于导入/导出完整内容）</span>
            <textarea rows={4} value={form.content} onChange={(e) => setForm({ ...form, content: e.target.value })} />
          </label>
          <label className="field">
            <span>备注</span>
            <textarea rows={2} value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} />
          </label>
          <label className="field">
            <span>风评</span>
            <textarea rows={2} value={form.reputation} onChange={(e) => setForm({ ...form, reputation: e.target.value })} />
          </label>
          <div className="inline-actions">
            <button className="btn btn-primary" type="submit" disabled={busy}>
              {busy ? '保存中…' : editing ? '保存修改' : '创建条目'}
            </button>
            <button className="btn btn-ghost" type="button" onClick={() => setFormOpen(false)} disabled={busy}>
              取消
            </button>
          </div>
        </form>
      )}

      <div className="card filters admin-filters-card">
        <label className="field">
          <span>关键词</span>
          <input value={q} onChange={(e) => setQ(e.target.value)} aria-label="条目关键词" />
        </label>
        <label className="field">
          <span>展示状态</span>
          <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="展示状态筛选">
            <option value="">全部状态</option>
            {DISPLAY_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </label>
        <button className="btn btn-primary" onClick={() => load(1)} disabled={loading}>
          查询
        </button>
      </div>

      {loading && <div className="page-loading">正在加载条目…</div>}
      {!loading && items.length === 0 && <div className="card muted">暂无知识条目。</div>}

      {items.length > 0 && (
        <section className="card admin-table-card">
          <div className="section-head">
            <h2>条目列表</h2>
            <span className="muted small">共 {total} 条</span>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>标题</th>
                  <th>类型</th>
                  <th>学校/学院/老师</th>
                  <th>适用年份</th>
                  <th>可信度</th>
                  <th>展示状态</th>
                  <th>联系方式</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {items.map((entry) => (
                  <tr key={entry.id}>
                    <td>
                      <strong>{entry.title}</strong>
                      <div className="muted small">同步/更新时间：{entry.fetched_at ? formatLocalDateTime(entry.fetched_at, { seconds: false }) : '—'}</div>
                    </td>
                    <td>{entry.entry_type_label || entry.entry_type}</td>
                    <td>
                      {[entry.school, entry.college, entry.teacher].filter(Boolean).join(' / ') || '信息暂缺'}
                    </td>
                    <td>{entry.applicable_year ?? '待核验'}</td>
                    <td>{entry.credibility_label || entry.credibility}</td>
                    <td>
                      <StatusBadge status={entry.display_status} label={entry.display_status_label} />
                    </td>
                    <td>
                      {entry.contact_present ? (entry.contact_masked ? `已掩码：${entry.contact_masked}` : '已录入（不公开明文）') : '未录入'}
                    </td>
                    <td>
                      <div className="inline-actions">
                        <button className="btn btn-ghost btn-sm" onClick={() => openEdit(entry)}>
                          编辑
                        </button>
                        <button className="btn btn-ghost btn-sm" onClick={() => setDeleteTarget(entry)}>
                          下架
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {total > 0 && <Pagination page={page} pageSize={pageSize} total={total} onChange={(next) => load(next)} />}
        </section>
      )}

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="确认下架知识条目"
        message={`将下架「${deleteTarget?.title || ''}」：公开页面不再展示，但条目历史仍保留在控制台。`}
        confirmText="确认下架"
        onConfirm={confirmDelete}
        onCancel={() => setDeleteTarget(null)}
        busy={busy}
      />
    </div>
  );
}
