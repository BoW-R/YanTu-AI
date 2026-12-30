/* 运营控制台经验分析管理页：经验链接查看/新建/编辑/软下架 + 保留经验同步入口与同步状态面板。 */
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { adminDelete, adminFetch, adminPatch, adminPost } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { AdminExperienceLinkItem, Paginated } from '../../api/adminTypes';
import ConfirmDialog from '../../components/ConfirmDialog';
import Pagination from '../../components/Pagination';
import SafeLink from '../../components/SafeLink';
import StatusBadge from '../../components/StatusBadge';
import { formatLocalDateTime } from '../../utils/time';
import AdminExperienceSyncPanel from './AdminExperienceSyncPanel';

interface ExperienceForm {
  title: string;
  url: string;
  summary: string;
  source_name: string;
  source_url: string;
  source_note: string;
  confidence_note: string;
  updated_date: string;
  tags: string;
  display_status: string;
}

const EMPTY_FORM: ExperienceForm = {
  title: '',
  url: '',
  summary: '',
  source_name: '',
  source_url: '',
  source_note: '',
  confidence_note: '',
  updated_date: '',
  tags: '',
  display_status: 'visible',
};

const STATUS_LABELS: Record<string, string> = {
  visible: '展示中',
  hidden: '已隐藏',
  offline: '已下架',
};

/** 经验分析管理组件：经验链接管理列表与表单 + 嵌入式同步面板。 */
export default function AdminExperienceAnalysis() {
  const [items, setItems] = useState<AdminExperienceLinkItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [q, setQ] = useState('');
  const [status, setStatus] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<AdminExperienceLinkItem | null>(null);
  const [form, setForm] = useState<ExperienceForm>(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<AdminExperienceLinkItem | null>(null);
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
      const res = await adminFetch<Paginated<AdminExperienceLinkItem>>(`/admin/experience-links?${params.toString()}`);
      setItems(res.items || []);
      setTotal(res.total || 0);
      setPage(nextPage);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '经验分析加载失败');
    } finally {
      setLoading(false);
    }
  }, [q, status]);

  useEffect(() => {
    document.title = '经验分析管理 · 运营控制台';
    void load(1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormOpen(true);
    setError('');
    setMessage('');
  };

  const openEdit = (item: AdminExperienceLinkItem) => {
    setEditing(item);
    setForm({
      title: item.title || '',
      url: item.url || '',
      summary: item.summary || '',
      source_name: item.source_name || '',
      source_url: item.source_url || '',
      source_note: item.source_note || '',
      confidence_note: item.confidence_note || '',
      updated_date: item.updated_date || '',
      tags: (item.tags || []).join('，'),
      display_status: item.display_status || 'visible',
    });
    setFormOpen(true);
    setError('');
    setMessage('');
  };

  const submitForm = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setMessage('');
    if (!form.title.trim()) {
      setError('请填写标题');
      return;
    }
    if (!form.url.trim()) {
      setError('请填写链接 URL');
      return;
    }
    setBusy(true);
    try {
      const payload = {
        title: form.title.trim(),
        url: form.url.trim(),
        summary: form.summary.trim() || null,
        source_name: form.source_name.trim() || null,
        source_url: form.source_url.trim() || null,
        source_note: form.source_note.trim() || null,
        confidence_note: form.confidence_note.trim() || null,
        updated_date: form.updated_date.trim() || null,
        tags: form.tags.split(/[,，、;；]/).map((s) => s.trim()).filter(Boolean),
        display_status: form.display_status,
      };
      if (editing) {
        await adminPatch(`/admin/experience-links/${editing.id}`, payload);
        setMessage('经验链接已更新');
      } else {
        await adminPost('/admin/experience-links', payload);
        setMessage('经验链接已创建');
      }
      setFormOpen(false);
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
    try {
      await adminDelete(`/admin/experience-links/${deleteTarget.id}`);
      setMessage('经验链接已软下架');
      setDeleteTarget(null);
      await load(page);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '下架失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="page admin-links-page">
      <div className="page-head">
        <div>
          <h1>经验分析管理</h1>
          <p className="muted">维护知识库中心经验分享外链，支持查看、新建、编辑与软下架；保留保研信息网经验分享同步入口与同步状态。</p>
        </div>
        <div className="page-head-actions">
          <button className="btn btn-primary" onClick={openCreate}>
            新建经验链接
          </button>
        </div>
      </div>

      <AdminExperienceSyncPanel />

      {(error || message) && (
        <div className="banner-stack">
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          {message && <div className="alert alert-success" role="status">{message}</div>}
        </div>
      )}

      {formOpen && (
        <form className="card form-stack admin-form-card" onSubmit={submitForm} aria-label="经验链接表单">
          <h2>{editing ? `编辑经验链接：${editing.title}` : '新建经验链接'}</h2>
          {editing && (
            <div className="review-source-info" aria-label="经验链接来源信息">
              <span>来源：<strong>{editing.source_name || '—'}</strong></span>
              {editing.updated_by && <span>维护者：<code>{editing.updated_by}</code></span>}
              {editing.updated_at && <span>更新时间：{formatLocalDateTime(editing.updated_at)}</span>}
            </div>
          )}
          <div className="form-grid">
            <label className="field">
              <span>标题 *</span>
              <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} required maxLength={250} />
            </label>
            <label className="field">
              <span>URL *（仅 http/https 外部链接）</span>
              <input value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} required maxLength={1000} placeholder="https://..." />
            </label>
            <label className="field">
              <span>来源名称</span>
              <input value={form.source_name} onChange={(e) => setForm({ ...form, source_name: e.target.value })} maxLength={200} />
            </label>
            <label className="field">
              <span>发现来源链接（可选）</span>
              <input value={form.source_url} onChange={(e) => setForm({ ...form, source_url: e.target.value })} maxLength={1000} />
            </label>
            <label className="field">
              <span>更新日期（YYYY-MM-DD）</span>
              <input value={form.updated_date} onChange={(e) => setForm({ ...form, updated_date: e.target.value })} placeholder="2026-12-17" maxLength={32} />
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
          </div>
          <label className="field">
            <span>摘要</span>
            <textarea rows={2} value={form.summary} onChange={(e) => setForm({ ...form, summary: e.target.value })} maxLength={4000} />
          </label>
          <label className="field">
            <span>来源说明</span>
            <textarea rows={2} value={form.source_note} onChange={(e) => setForm({ ...form, source_note: e.target.value })} maxLength={1000} />
          </label>
          <label className="field">
            <span>可信度说明</span>
            <textarea rows={2} value={form.confidence_note} onChange={(e) => setForm({ ...form, confidence_note: e.target.value })} maxLength={1000} />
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
          <input value={q} onChange={(e) => setQ(e.target.value)} aria-label="经验链接关键词" />
        </label>
        <label className="field">
          <span>展示状态</span>
          <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="经验链接状态筛选">
            <option value="">全部</option>
            <option value="visible">展示中</option>
            <option value="hidden">已隐藏</option>
            <option value="offline">已下架</option>
          </select>
        </label>
        <button className="btn btn-primary" onClick={() => void load(1)} disabled={loading}>
          查询
        </button>
      </div>

      {loading && <div className="page-loading">正在加载经验分析…</div>}
      {!loading && items.length === 0 && <div className="card muted">暂无经验链接。</div>}

      {items.length > 0 && (
        <section className="card admin-table-card">
          <div className="section-head">
            <h2>经验链接列表</h2>
            <span className="muted small">共 {total} 条</span>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>标题 / 摘要</th>
                  <th>链接</th>
                  <th>来源</th>
                  <th>更新日期 / 标签</th>
                  <th>展示状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <strong>{item.title}</strong>
                      {item.summary && <div className="muted small">{item.summary}</div>}
                      {item.manual_override && <div className="muted small">已人工维护</div>}
                    </td>
                    <td>
                      {item.url && /^https?:\/\//i.test(item.url) ? (
                        <SafeLink href={item.url}>{item.url}</SafeLink>
                      ) : (
                        item.url || '—'
                      )}
                    </td>
                    <td>{item.source_name || item.source_host || '—'}</td>
                    <td>
                      <div>{item.updated_date || '—'}</div>
                      {(item.tags || []).length > 0 && (
                        <div className="muted small">{(item.tags || []).slice(0, 4).join('、')}</div>
                      )}
                    </td>
                    <td>
                      <StatusBadge
                        status={item.display_status}
                        label={item.display_status_label || STATUS_LABELS[item.display_status] || item.display_status}
                      />
                    </td>
                    <td>
                      <div className="inline-actions">
                        <button className="btn btn-ghost btn-sm" onClick={() => openEdit(item)}>
                          查看 / 编辑
                        </button>
                        <button className="btn btn-ghost btn-sm" onClick={() => setDeleteTarget(item)}>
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
        title="确认下架经验链接"
        message={`将下架「${deleteTarget?.title || ''}」：公开页面不再展示该经验链接，后续同步也不会重新发布。`}
        confirmText="确认下架"
        onConfirm={confirmDelete}
        onCancel={() => setDeleteTarget(null)}
        busy={busy}
      />
    </div>
  );
}
