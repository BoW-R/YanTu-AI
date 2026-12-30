/* 控制台导师评价管理页：列表筛选、新增、编辑、软下架、导入与导入记录。
   评价来源与访问说明，不保存任何访问密码；导入文件不会覆盖管理员手工维护的链接。 */
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { adminDelete, adminFetch, adminPatch, adminPost, adminUpload } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { CuratedLinkItem, GenericImportResult, ImportRecordItem, Paginated } from '../../api/adminTypes';
import ConfirmDialog from '../../components/ConfirmDialog';
import Pagination from '../../components/Pagination';
import StatusBadge from '../../components/StatusBadge';
import SafeLink from '../../components/SafeLink';
import { formatLocalDateTime } from '../../utils/time';

const ACCESS_OPTIONS = [
  { value: 'public', label: '公开可访问' },
  { value: 'login_required', label: '需登录后访问' },
  { value: 'invalid', label: '链接已失效/无法访问' },
  { value: 'unverified', label: '尚未逐一核验' },
];
const CREDIBILITY_OPTIONS = ['official_verified', 'historical_reference', 'pending_verification', 'ai_suggestion', 'missing_info'];
const MAX_IMPORT_FILE_SIZE = 10 * 1024 * 1024;

interface LinkForm {
  title: string;
  url: string;
  source_name: string;
  source_note: string;
  applicable_year: string;
  updated_date: string;
  credibility: string;
  note: string;
  tags: string;
  access_status: string;
  display_status: string;
  school: string;
  college: string;
  teacher: string;
  direction: string;
  degree: string;
  entry_kind: string;
  homepage_url: string;
  public_contact: string;
  teacherTitle: string;
  reputation: string;
  com: string;
  extraFieldsText: string;
}

const EMPTY_FORM: LinkForm = {
  title: '',
  url: '',
  source_name: '',
  source_note: '',
  applicable_year: '2026',
  updated_date: '2026-12-17',
  credibility: 'pending_verification',
  note: '',
  tags: '',
  access_status: 'public',
  display_status: 'visible',
  school: '',
  college: '',
  teacher: '',
  direction: '',
  degree: '',
  entry_kind: 'teacher_review',
  homepage_url: '',
  public_contact: '',
  teacherTitle: '',
  reputation: '',
  com: '',
  extraFieldsText: '{}',
};

/** 导师评价管理组件：表格展示 + 表单编辑 + 下架确认 + 批量导入。 */
export default function AdminLinks() {
  const [items, setItems] = useState<CuratedLinkItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [q, setQ] = useState('');
  const [status, setStatus] = useState('');
  const [origin, setOrigin] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [sourceSummary, setSourceSummary] = useState({ student: 0, other: 0 });
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<CuratedLinkItem | null>(null);
  const [form, setForm] = useState<LinkForm>(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<CuratedLinkItem | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importSourceName, setImportSourceName] = useState('导师评价导入');
  const [importSourceUrl, setImportSourceUrl] = useState('');
  const [importYear, setImportYear] = useState('');
  const [importCredibility, setImportCredibility] = useState('pending_verification');
  const [importMode, setImportMode] = useState('upsert');
  const [importBusy, setImportBusy] = useState(false);
  const [importResult, setImportResult] = useState<GenericImportResult | null>(null);
  const [records, setRecords] = useState<ImportRecordItem[]>([]);
  const pageSize = 15;

  const load = useCallback(async (nextPage = 1) => {
    setLoading(true);
    setError('');
    const params = new URLSearchParams();
    params.set('page', String(nextPage));
    params.set('page_size', String(pageSize));
    params.set('entry_kind', 'teacher_review');
    if (q.trim()) params.set('q', q.trim());
    if (status) params.set('status', status);
    if (origin) params.set('origin', origin);
    try {
      const res = await adminFetch<Paginated<CuratedLinkItem>>(`/admin/curated-links?${params.toString()}`);
      setItems(res.items || []);
      setTotal(res.total || 0);
      setPage(nextPage);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '评价加载失败');
    } finally {
      setLoading(false);
    }
  }, [q, status, origin]);

  const loadSourceSummary = useCallback(async () => {
    try {
      const [studentRes, otherRes] = await Promise.all([
        adminFetch<Paginated<CuratedLinkItem>>('/admin/curated-links?entry_kind=teacher_review&origin=student&page=1&page_size=1'),
        adminFetch<Paginated<CuratedLinkItem>>('/admin/curated-links?entry_kind=teacher_review&origin=admin&page=1&page_size=1'),
      ]);
      setSourceSummary({ student: studentRes.total || 0, other: otherRes.total || 0 });
    } catch {
      setSourceSummary({ student: 0, other: 0 });
    }
  }, []);

  const loadRecords = useCallback(async () => {
    try {
      const res = await adminFetch<{ items: ImportRecordItem[] }>('/admin/import-records?kind=private_review&limit=10');
      setRecords(res.items || []);
    } catch {
      setRecords([]);
    }
  }, []);

  useEffect(() => {
    document.title = '导师评价管理 · 运营控制台';
    void load(1);
    void loadRecords();
    void loadSourceSummary();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormOpen(true);
    setError('');
    setMessage('');
  };

  const openEdit = (link: CuratedLinkItem) => {
    setEditing(link);
    setForm({
      title: link.title,
      url: link.url,
      source_name: link.source_name,
      source_note: link.source_note || '',
      applicable_year: link.applicable_year ? String(link.applicable_year) : '',
      updated_date: link.updated_date || '',
      credibility: link.credibility,
      note: link.note || '',
      tags: (link.tags || []).join('，'),
      access_status: link.access_status,
      display_status: link.display_status,
      school: link.school || '',
      college: link.college || '',
      teacher: link.teacher || '',
      direction: link.direction || '',
      degree: link.degree || '',
      entry_kind: link.entry_kind || 'link',
      homepage_url: link.homepage_url || '',
      public_contact: link.public_contact || '',
      teacherTitle: link.teacher_title || (link.review_payload || {}).title || '',
      reputation: (link.review_payload || {})['风评'] || '',
      com: (link.review_payload || {})['强弱com'] || '',
      extraFieldsText: JSON.stringify(link.extra_fields || {}, null, 2),
    });
    setFormOpen(true);
    setError('');
    setMessage('');
  };

  const submitForm = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setMessage('');
    let extraFields: Record<string, any>;
    try {
      extraFields = form.extraFieldsText.trim() ? JSON.parse(form.extraFieldsText) : {};
    } catch {
      setError('其他字段需为合法 JSON 对象');
      return;
    }
    const reviewPayload: Record<string, any> = {};
    if (form.entry_kind === 'teacher_review') {
      const teacherTitle = form.teacherTitle.trim();
      // 若 Title 同时含职称与人才帽子但未用顿号分隔（如“教授 博导”），保存时规范为“教授、博导、杰青”
      const normalizedTitle = teacherTitle
        .split(/[\s,，、;；]+/)
        .map((part) => part.trim())
        .filter(Boolean)
        .join('、');
      if (normalizedTitle) reviewPayload.title = normalizedTitle.split('、').join('，');
      if (form.reputation.trim()) reviewPayload['风评'] = form.reputation.trim();
    } else if (form.entry_kind === 'department_com') {
      if (form.com.trim()) reviewPayload['强弱com'] = form.com.trim();
    }
    setBusy(true);
    try {
      const payload = {
        title: form.title.trim(),
        url: form.url.trim(),
        source_name: form.source_name.trim(),
        source_note: form.source_note.trim(),
        applicable_year: form.applicable_year.trim() ? Number(form.applicable_year) : null,
        updated_date: form.updated_date.trim() || null,
        credibility: form.credibility,
        note: form.note.trim(),
        tags: form.tags.split(/[,，、;；]/).map((s) => s.trim()).filter(Boolean),
        access_status: form.access_status,
        display_status: form.display_status,
        school: form.school.trim() || null,
        college: form.college.trim() || null,
        teacher: form.teacher.trim() || null,
        direction: form.direction.trim() || null,
        degree: form.degree.trim() || null,
        entry_kind: form.entry_kind,
        homepage_url: form.homepage_url.trim() || null,
        public_contact: form.public_contact.trim() || null,
        teacher_title: form.teacherTitle.trim() || null,
        review_payload: reviewPayload,
        extra_fields: extraFields,
      };
      if (editing) {
        await adminPatch(`/admin/curated-links/${editing.id}`, payload);
        setMessage('评价已更新');
      } else {
        await adminPost('/admin/curated-links', payload);
        setMessage('评价已创建');
      }
      setFormOpen(false);
      await Promise.all([load(editing ? page : 1), loadSourceSummary()]);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '保存失败');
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
      formData.append('source_name', importSourceName.trim() || '导师评价导入');
      formData.append('source_url', importSourceUrl.trim());
      formData.append('applicable_year', importYear.trim());
      formData.append('default_credibility', importCredibility);
      formData.append('mode', importMode);
      const res = await adminUpload<GenericImportResult>('/admin/curated-links/import', formData);
      setImportResult(res);
      setMessage(`评价导入完成：新增 ${res.created}、更新 ${res.updated}、跳过 ${res.skipped}、失败 ${res.failed}`);
      await Promise.all([load(1), loadRecords(), loadSourceSummary()]);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '导入失败');
    } finally {
      setImportBusy(false);
    }
  };

  const offlineBatch = async (batchId?: string) => {
    if (!batchId) return;
    setBusy(true);
    try {
      const res = await adminPost<{ offline_count: number }>(`/admin/curated-links/import-batches/${batchId}/offline`, {});
      setMessage(`已按批次下架 ${res.offline_count} 条评价`);
      await Promise.all([load(page), loadSourceSummary()]);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '批次下架失败');
    } finally {
      setBusy(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    setBusy(true);
    try {
      await adminDelete(`/admin/curated-links/${deleteTarget.id}`);
      setMessage('评价已软下架');
      setDeleteTarget(null);
      await Promise.all([load(page), loadSourceSummary()]);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '下架失败');
    } finally {
      setBusy(false);
    }
  };

  const previewReview = async (link: CuratedLinkItem) => {
    setLoading(true);
    setError('');
    try {
      const res = await adminFetch<{ item: CuratedLinkItem }>(`/admin/curated-links/${link.id}`);
      openEdit(res.item);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '评价详情加载失败');
    } finally {
      setLoading(false);
    }
  };

  const exportFile = async () => {
    setError('');
    setMessage('');
    try {
      const res = await adminFetch<{ filename: string; content: string; count: number }>('/admin/reviews/export?entry_kind=teacher_review');
      const blob = new Blob([res.content], { type: 'text/csv;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = res.filename || 'teacher_reviews.csv';
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
      setMessage(`已导出 ${res.count} 条评价信息文件，可修改后重新导入`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '导出失败');
    }
  };

  return (
    <div className="page admin-links-page">
      <div className="page-head">
        <div>
          <h1>导师评价管理</h1>
          <p className="muted">维护内置、学生提交及运营新增的导师评价与院校节奏评价；支持导出 CSV 信息文件、修改后重新导入、新增、编辑与下架。</p>
        </div>
        <div className="page-head-actions">
          <button className="btn btn-ghost" type="button" onClick={() => void exportFile()}>
            导出 CSV
          </button>
          <button className="btn btn-secondary" onClick={() => setImportOpen((value) => !value)}>
            {importOpen ? '收起导入' : '导入评价'}
          </button>
          <button className="btn btn-primary" onClick={openCreate}>
            新建评价
          </button>
        </div>
      </div>

      <div className="review-source-summary" aria-label="导师评价来源统计">
        <div className="review-source-stat review-source-stat-student">
          <span className="review-source-stat-label">学生提交评价</span>
          <strong>{sourceSummary.student}</strong>
          <span className="muted small">来源可追溯至提交用户</span>
        </div>
        <div className="review-source-stat">
          <span className="review-source-stat-label">其他来源评价</span>
          <strong>{sourceSummary.other}</strong>
          <span className="muted small">内置数据、批量导入、抓取入库与管理员维护</span>
        </div>
      </div>

      {(error || message) && (
        <div className="banner-stack">
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          {message && <div className="alert alert-success" role="status">{message}</div>}
        </div>
      )}

      {importOpen && (
        <form className="card form-stack admin-form-card" onSubmit={submitImport} aria-label="评价导入表单">
          <h2>导入评价（CSV / XLSX）</h2>
          <p className="muted small">可先点“导出 CSV”下载当前评价文件，修改后再导入；支持评价类型、标题、学校、学院、导师、title（人才帽子等）、研究方向、联系方式、风评、强弱com 等列，导师评价可不填链接。</p>
          <div className="form-grid">
            <label className="field">
              <span>导入文件 *</span>
              <input type="file" accept=".csv,.xlsx" onChange={(e) => setImportFile(e.target.files?.[0] || null)} />
            </label>
            <label className="field">
              <span>来源名称</span>
              <input value={importSourceName} onChange={(e) => setImportSourceName(e.target.value)} />
            </label>
            <label className="field">
              <span>来源链接（可选）</span>
              <input value={importSourceUrl} onChange={(e) => setImportSourceUrl(e.target.value)} />
            </label>
            <label className="field">
              <span>默认适用年份（可选）</span>
              <input value={importYear} onChange={(e) => setImportYear(e.target.value)} placeholder="例如 2026" />
            </label>
            <label className="field">
              <span>默认可信度</span>
              <select value={importCredibility} onChange={(e) => setImportCredibility(e.target.value)}>
                {CREDIBILITY_OPTIONS.map((o) => (
                  <option key={o} value={o}>{o}</option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>重复处理模式</span>
              <select value={importMode} onChange={(e) => setImportMode(e.target.value)}>
                <option value="upsert">upsert（更新导入行）</option>
                <option value="skip">skip（跳过已存在）</option>
              </select>
            </label>
          </div>
          {importResult && (
            <div className="alert alert-info">
              新增 {importResult.created}、更新 {importResult.updated}、跳过 {importResult.skipped}、失败 {importResult.failed}；批次：{importResult.batch_id}
              {importResult.errors?.length > 0 && (
                <ul className="small-list">
                  {importResult.errors.slice(0, 5).map((err, idx) => (
                    <li key={idx}>第 {err.row} 行：{err.reason}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          <div className="inline-actions">
            <button className="btn btn-primary" type="submit" disabled={importBusy}>
              {importBusy ? '导入中…' : '开始导入'}
            </button>
            <button className="btn btn-ghost" type="button" onClick={() => setImportOpen(false)} disabled={importBusy}>
              关闭
            </button>
          </div>
        </form>
      )}

      {formOpen && (
        <form className="card form-stack admin-form-card" onSubmit={submitForm} aria-label="评价表单">
          <h2>{editing ? `编辑评价：${editing.title}` : '新建评价'}</h2>
          {editing && (
            <div className="review-source-info" aria-label="评价来源信息">
              <span>来源：<strong>{editing.source_origin_label || editing.source_name || '未知'}</strong></span>
              {editing.submitted_by_username && <span>提交用户：<strong>{editing.submitted_by_username}</strong></span>}
              {editing.created_by && <span>创建标记：<code>{editing.created_by}</code></span>}
              {editing.created_at && <span>提交时间：{formatLocalDateTime(editing.created_at)}</span>}
              {editing.match_status && <span>匹配状态：{editing.match_status}</span>}
            </div>
          )}
          <div className="form-grid">
            <label className="field">
              <span>评价类型</span>
              <select value={form.entry_kind} onChange={(e) => setForm({ ...form, entry_kind: e.target.value })} aria-label="评价类型">
                <option value="teacher_review">导师评价</option>
                <option value="department_com">院校节奏评价</option>
                <option value="link">链接条目</option>
              </select>
            </label>
            <label className="field">
              <span>标题 *</span>
              <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} required maxLength={250} />
            </label>
            <label className="field">
              <span>URL（仅 http/https；评价类型可留空）</span>
              <input value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} />
            </label>
            <label className="field">
              <span>公开主页链接（可选）</span>
              <input value={form.homepage_url} onChange={(e) => setForm({ ...form, homepage_url: e.target.value })} placeholder="https://..." />
            </label>
            <label className="field">
              <span>联系方式（公开邮箱等，完整展示）</span>
              <input value={form.public_contact} onChange={(e) => setForm({ ...form, public_contact: e.target.value })} />
            </label>
            <label className="field">
              <span>来源名称 *</span>
              <input value={form.source_name} onChange={(e) => setForm({ ...form, source_name: e.target.value })} required />
            </label>
            <label className="field">
              <span>来源说明</span>
              <input value={form.source_note} onChange={(e) => setForm({ ...form, source_note: e.target.value })} />
            </label>
            <label className="field">
              <span>适用年份（与更新日期至少填一项）</span>
              <input value={form.applicable_year} onChange={(e) => setForm({ ...form, applicable_year: e.target.value })} placeholder="例如 2026" />
            </label>
            <label className="field">
              <span>更新日期（YYYY-MM-DD）</span>
              <input value={form.updated_date} onChange={(e) => setForm({ ...form, updated_date: e.target.value })} placeholder="2026-12-17" />
            </label>
            <label className="field">
              <span>可信度</span>
              <select value={form.credibility} onChange={(e) => setForm({ ...form, credibility: e.target.value })}>
                {CREDIBILITY_OPTIONS.map((o) => (
                  <option key={o} value={o}>{o}</option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>访问状态</span>
              <select value={form.access_status} onChange={(e) => setForm({ ...form, access_status: e.target.value })}>
                {ACCESS_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>{o.label}</option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>展示状态</span>
              <select value={form.display_status} onChange={(e) => setForm({ ...form, display_status: e.target.value })}>
                <option value="visible">展示中</option>
                <option value="hidden">已隐藏</option>
                <option value="offline">已下架</option>
              </select>
            </label>
            <label className="field">
              <span>标签（逗号分隔）</span>
              <input value={form.tags} onChange={(e) => setForm({ ...form, tags: e.target.value })} />
            </label>
            <label className="field">
              <span>学校</span>
              <input value={form.school} onChange={(e) => setForm({ ...form, school: e.target.value })} />
            </label>
            <label className="field">
              <span>学院/单位</span>
              <input value={form.college} onChange={(e) => setForm({ ...form, college: e.target.value })} />
            </label>
            <label className="field">
              <span>导师/对象</span>
              <input value={form.teacher} onChange={(e) => setForm({ ...form, teacher: e.target.value })} />
            </label>
            <label className="field">
              <span>方向/类别</span>
              <input value={form.direction} onChange={(e) => setForm({ ...form, direction: e.target.value })} />
            </label>
            <label className="field">
              <span>学位</span>
              <input value={form.degree} onChange={(e) => setForm({ ...form, degree: e.target.value })} />
            </label>
          </div>
          <label className="field">
            <span>备注</span>
            <textarea rows={2} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} />
          </label>
          {form.entry_kind === 'teacher_review' && (
            <>
              <label className="field">
                <span>职称 / 人才帽子</span>
                <input
                  value={form.teacherTitle}
                  onChange={(e) => setForm({ ...form, teacherTitle: e.target.value })}
                  placeholder="例如 教授、博导、院士"
                  maxLength={64}
                />
              </label>
              <label className="field">
                <span>评价内容</span>
                <textarea rows={6} value={form.reputation} onChange={(e) => setForm({ ...form, reputation: e.target.value })} maxLength={10000} placeholder="用户提交的原始导师评价" />
              </label>
            </>
          )}
          {form.entry_kind === 'department_com' && (
            <label className="field">
              <span>强弱 com</span>
              <input value={form.com} onChange={(e) => setForm({ ...form, com: e.target.value })} maxLength={200} />
            </label>
          )}
          <label className="field">
            <span>其他字段（JSON，可选）</span>
            <textarea rows={2} value={form.extraFieldsText} onChange={(e) => setForm({ ...form, extraFieldsText: e.target.value })} />
          </label>
          <div className="inline-actions">
            <button className="btn btn-primary" type="submit" disabled={busy}>
              {busy ? '保存中…' : editing ? '保存修改' : '创建'}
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
          <input value={q} onChange={(e) => setQ(e.target.value)} aria-label="链接关键词" />
        </label>
        <label className="field">
          <span>展示状态</span>
          <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="链接状态筛选">
            <option value="">全部</option>
            <option value="visible">展示中</option>
            <option value="hidden">已隐藏</option>
            <option value="offline">已下架</option>
          </select>
        </label>
        <label className="field">
          <span>来源</span>
          <select value={origin} onChange={(e) => setOrigin(e.target.value)} aria-label="评价来源筛选">
            <option value="">全部来源</option>
            <option value="student">学生提交</option>
            <option value="admin">非学生提交</option>
          </select>
        </label>
        <button className="btn btn-primary" onClick={() => load(1)} disabled={loading}>
          查询
        </button>
      </div>

      {loading && <div className="page-loading">正在加载评价…</div>}
      {!loading && items.length === 0 && <div className="card muted">暂无评价。</div>}

      {items.length > 0 && (
        <section className="card admin-table-card">
          <div className="section-head">
            <h2>链接列表</h2>
            <span className="muted small">共 {total} 条</span>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>标题 / 类型</th>
                  <th>来源 / 提交用户</th>
                  <th>学校 / 导师 / 方向</th>
                  <th>年份/日期</th>
                  <th>可信度</th>
                  <th>访问状态</th>
                  <th>展示状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {items.map((link) => (
                  <tr key={link.id}>
                    <td>
                      <strong>{link.title}</strong>
                      <div className="muted small">
                        {link.entry_kind_label || link.entry_kind || '链接'}
                        {link.builtin_key ? ' · 内置条目' : ''}
                        {link.manual_override ? ' · 已人工维护' : ''}
                        {link.source_origin === 'student' && (
                          <span className="review-origin-badge">
                            学生提交{link.submitted_by_username ? ` · ${link.submitted_by_username}` : ''}
                          </span>
                        )}
                      </div>
                      {link.url && /^https?:\/\//i.test(link.url) && (
                        <div className="muted small">
                          <SafeLink href={link.url}>{link.url}</SafeLink>
                        </div>
                      )}
                      {link.homepage_url && (
                        <div className="muted small">
                          公开主页：<SafeLink href={link.homepage_url}>{link.homepage_url}</SafeLink>
                        </div>
                      )}
                      {link.source_batch && <div className="muted small">导入批次：{link.source_batch}</div>}
                    </td>
                    <td>
                      <div>{link.source_origin_label || link.source_name || '—'}</div>
                      {link.submitted_by_username && (
                        <div className="muted small">提交用户：{link.submitted_by_username}</div>
                      )}
                      {link.created_by && (
                        <div className="muted small">创建标记：{link.created_by}</div>
                      )}
                      {!link.submitted_by_username && link.source_name && (
                        <div className="muted small">来源：{link.source_name}</div>
                      )}
                    </td>
                    <td>
                      {[link.school, link.teacher, link.direction].filter(Boolean).join(' / ') || '—'}
                    </td>
                    <td>
                      {link.applicable_year ?? '—'} / {link.updated_date || '—'}
                    </td>
                    <td>{link.credibility_label}</td>
                    <td>{link.access_status_label}</td>
                    <td>
                      <StatusBadge status={link.display_status} label={link.display_status_label} />
                    </td>
                    <td>
                      <div className="inline-actions">
                        <button className="btn btn-ghost btn-sm" onClick={() => void previewReview(link)}>
                          查看 / 编辑
                        </button>
                        <button className="btn btn-ghost btn-sm" onClick={() => setDeleteTarget(link)}>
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

      {records.length > 0 && (
        <section className="card">
          <h2>最近导入记录</h2>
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
                {records.map((record) => (
                  <tr key={record.id}>
                    <td>{record.created_at ? formatLocalDateTime(record.created_at) : '—'}</td>
                    <td>{String(record.detail?.filename || '—')}</td>
                    <td>
                      新增 {String(record.detail?.counts?.created ?? 0)} / 更新 {String(record.detail?.counts?.updated ?? 0)} / 跳过 {String(record.detail?.counts?.skipped ?? 0)} / 失败 {String(record.detail?.counts?.failed ?? 0)}
                    </td>
                    <td>{String(record.detail?.batch_id || '—')}</td>
                    <td>
                      {record.detail?.batch_id && (
                        <button className="btn btn-ghost btn-sm" disabled={busy} onClick={() => void offlineBatch(String(record.detail.batch_id))}>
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

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="确认下架评价"
        message={`将下架「${deleteTarget?.title || ''}」：公开页面不再展示该链接。`}
        confirmText="确认下架"
        onConfirm={confirmDelete}
        onCancel={() => setDeleteTarget(null)}
        busy={busy}
      />
    </div>
  );
}
