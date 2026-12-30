/* 运营控制台院校评价管理页：固定 entry_kind=department_com，支持查看、新建、编辑、软下架与导出。
   复用既有 /api/admin/curated-links 管理接口，不保存访问密码，不引入图片资源。 */
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { adminDelete, adminFetch, adminPatch, adminPost } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { CuratedLinkItem, Paginated } from '../../api/adminTypes';
import ConfirmDialog from '../../components/ConfirmDialog';
import Pagination from '../../components/Pagination';
import StatusBadge from '../../components/StatusBadge';
import { formatLocalDateTime } from '../../utils/time';

const ACCESS_OPTIONS = [
  { value: 'public', label: '公开可访问' },
  { value: 'login_required', label: '需登录后访问' },
  { value: 'invalid', label: '链接已失效/无法访问' },
  { value: 'unverified', label: '尚未逐一核验' },
];
const CREDIBILITY_OPTIONS = ['official_verified', 'historical_reference', 'pending_verification', 'ai_suggestion', 'missing_info'];

interface DepartmentForm {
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
  com: string;
  extraFieldsText: string;
}

const EMPTY_FORM: DepartmentForm = {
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
  com: '',
  extraFieldsText: '{}',
};

/** 院校评价管理组件：固定评价类型为 department_com，表格展示 + 表单编辑 + 下架确认。 */
export default function AdminDepartmentReviews() {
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
  const [form, setForm] = useState<DepartmentForm>(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<CuratedLinkItem | null>(null);
  const pageSize = 15;

  const load = useCallback(async (nextPage = 1) => {
    setLoading(true);
    setError('');
    const params = new URLSearchParams();
    params.set('page', String(nextPage));
    params.set('page_size', String(pageSize));
    params.set('entry_kind', 'department_com');
    if (q.trim()) params.set('q', q.trim());
    if (status) params.set('status', status);
    if (origin) params.set('origin', origin);
    try {
      const res = await adminFetch<Paginated<CuratedLinkItem>>(`/admin/curated-links?${params.toString()}`);
      setItems(res.items || []);
      setTotal(res.total || 0);
      setPage(nextPage);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '院校评价加载失败');
    } finally {
      setLoading(false);
    }
  }, [q, status, origin]);

  const loadSourceSummary = useCallback(async () => {
    try {
      const [studentRes, otherRes] = await Promise.all([
        adminFetch<Paginated<CuratedLinkItem>>('/admin/curated-links?entry_kind=department_com&origin=student&page=1&page_size=1'),
        adminFetch<Paginated<CuratedLinkItem>>('/admin/curated-links?entry_kind=department_com&origin=admin&page=1&page_size=1'),
      ]);
      setSourceSummary({ student: studentRes.total || 0, other: otherRes.total || 0 });
    } catch {
      setSourceSummary({ student: 0, other: 0 });
    }
  }, []);

  useEffect(() => {
    document.title = '院校评价管理 · 运营控制台';
    void load(1);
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
    if (!form.school.trim() || !form.college.trim()) {
      setError('请填写学校与学院/单位');
      return;
    }
    const reviewPayload: Record<string, any> = {};
    if (form.com.trim()) reviewPayload['强弱com'] = form.com.trim();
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
        school: form.school.trim(),
        college: form.college.trim(),
        entry_kind: 'department_com',
        review_payload: reviewPayload,
        extra_fields: extraFields,
      };
      if (editing) {
        await adminPatch(`/admin/curated-links/${editing.id}`, payload);
        setMessage('院校评价已更新');
      } else {
        await adminPost('/admin/curated-links', payload);
        setMessage('院校评价已创建');
      }
      setFormOpen(false);
      await Promise.all([load(editing ? page : 1), loadSourceSummary()]);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '保存失败');
    } finally {
      setBusy(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    setBusy(true);
    try {
      await adminDelete(`/admin/curated-links/${deleteTarget.id}`);
      setMessage('院校评价已软下架');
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
      const res = await adminFetch<{ item?: CuratedLinkItem }>(`/admin/curated-links/${link.id}`);
      openEdit(res?.item || link);
    } catch {
      openEdit(link);
    } finally {
      setLoading(false);
    }
  };

  const exportFile = async () => {
    setError('');
    setMessage('');
    try {
      const res = await adminFetch<{ filename: string; content: string; count: number }>(
        '/admin/reviews/export?entry_kind=department_com',
      );
      const blob = new Blob([res.content], { type: 'text/csv;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = res.filename || 'department_reviews.csv';
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
      setMessage(`已导出 ${res.count} 条院校评价信息文件`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '导出失败');
    }
  };

  return (
    <div className="page admin-links-page">
      <div className="page-head">
        <div>
          <h1>院校评价管理</h1>
          <p className="muted">维护院校强弱 com 评价与备注信息；支持查看、新建、编辑、软下架与导出。</p>
        </div>
        <div className="page-head-actions">
          <button className="btn btn-ghost" type="button" onClick={() => void exportFile()}>
            导出 CSV
          </button>
          <button className="btn btn-primary" onClick={openCreate}>
            新建院校评价
          </button>
        </div>
      </div>

      <div className="review-source-summary" aria-label="院校评价来源统计">
        <div className="review-source-stat review-source-stat-student">
          <span className="review-source-stat-label">学生提交院校评价</span>
          <strong>{sourceSummary.student}</strong>
          <span className="muted small">来源可追溯至提交用户</span>
        </div>
        <div className="review-source-stat">
          <span className="review-source-stat-label">其他来源院校评价</span>
          <strong>{sourceSummary.other}</strong>
          <span className="muted small">内置数据、批量导入与管理员维护</span>
        </div>
      </div>

      {(error || message) && (
        <div className="banner-stack">
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          {message && <div className="alert alert-success" role="status">{message}</div>}
        </div>
      )}

      {formOpen && (
        <form className="card form-stack admin-form-card" onSubmit={submitForm} aria-label="院校评价表单">
          <h2>{editing ? `编辑院校评价：${editing.title}` : '新建院校评价'}</h2>
          {editing && (
            <div className="review-source-info" aria-label="院校评价来源信息">
              <span>来源：<strong>{editing.source_origin_label || editing.source_name || '未知'}</strong></span>
              {editing.created_by && <span>创建标记：<code>{editing.created_by}</code></span>}
              {editing.created_at && <span>更新时间：{formatLocalDateTime(editing.created_at)}</span>}
            </div>
          )}
          <div className="form-grid">
            <label className="field">
              <span>标题 *</span>
              <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} required maxLength={250} />
            </label>
            <label className="field">
              <span>URL（仅 http/https；可留空）</span>
              <input value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} />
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
              <span>学校 *</span>
              <input value={form.school} onChange={(e) => setForm({ ...form, school: e.target.value })} required />
            </label>
            <label className="field">
              <span>学院/单位 *</span>
              <input value={form.college} onChange={(e) => setForm({ ...form, college: e.target.value })} required />
            </label>
            <label className="field">
              <span>强弱 com</span>
              <input value={form.com} onChange={(e) => setForm({ ...form, com: e.target.value })} placeholder="例如 强com / 弱com" maxLength={200} />
            </label>
          </div>
          <label className="field">
            <span>备注</span>
            <textarea rows={2} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} />
          </label>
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
          <input value={q} onChange={(e) => setQ(e.target.value)} aria-label="院校评价关键词" />
        </label>
        <label className="field">
          <span>展示状态</span>
          <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="院校评价状态筛选">
            <option value="">全部</option>
            <option value="visible">展示中</option>
            <option value="hidden">已隐藏</option>
            <option value="offline">已下架</option>
          </select>
        </label>
        <label className="field">
          <span>来源</span>
          <select value={origin} onChange={(e) => setOrigin(e.target.value)} aria-label="院校评价来源筛选">
            <option value="">全部来源</option>
            <option value="student">学生提交</option>
            <option value="admin">非学生提交</option>
          </select>
        </label>
        <button className="btn btn-primary" onClick={() => void load(1)} disabled={loading}>
          查询
        </button>
      </div>

      {loading && <div className="page-loading">正在加载院校评价…</div>}
      {!loading && items.length === 0 && <div className="card muted">暂无院校评价。</div>}

      {items.length > 0 && (
        <section className="card admin-table-card">
          <div className="section-head">
            <h2>院校评价列表</h2>
            <span className="muted small">共 {total} 条</span>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>标题 / 来源</th>
                  <th>学校 / 学院</th>
                  <th>强弱 com</th>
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
                        {link.entry_kind_label || link.entry_kind || '院校评价'}
                        {link.builtin_key ? ' · 内置条目' : ''}
                        {link.manual_override ? ' · 已人工维护' : ''}
                      </div>
                      <div className="muted small">{link.source_origin_label || link.source_name || '—'}</div>
                    </td>
                    <td>{[link.school, link.college].filter(Boolean).join(' / ') || '—'}</td>
                    <td>{(link.review_payload || {})['强弱com'] || '—'}</td>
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
          {total > 0 && <Pagination page={page} pageSize={pageSize} total={total} onChange={(next) => void load(next)} />}
        </section>
      )}

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="确认下架院校评价"
        message={`将下架「${deleteTarget?.title || ''}」：公开页面不再展示该院校评价。`}
        confirmText="确认下架"
        onConfirm={confirmDelete}
        onCancel={() => setDeleteTarget(null)}
        busy={busy}
      />
    </div>
  );
}
