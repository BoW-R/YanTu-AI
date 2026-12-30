/* 运营控制台反馈管理页：汇总全部学生反馈，支持状态/关键词筛选、分页与更新处理进度及管理员备注。 */
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { formatLocalDateTime } from '../../utils/time';
import { adminFetch, adminPatch } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { AdminFeedbackItem, AdminFeedbackListResponse, FeedbackStatus } from '../../api/feedbackTypes';
import Pagination from '../../components/Pagination';

const STATUS_OPTIONS: { value: string; label: string }[] = [
  { value: '', label: '全部状态' },
  { value: 'pending', label: '待处理' },
  { value: 'in_progress', label: '处理中' },
  { value: 'resolved', label: '已解决' },
  { value: 'closed', label: '已关闭（未解决）' },
];

function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalDateTime(value);
}

function statusClass(status: string): string {
  if (status === 'resolved') return 'pill-badge pill-ok';
  if (status === 'pending' || status === 'in_progress') return 'pill-badge pill-warn';
  return 'pill-badge';
}

/** 反馈管理组件：筛选列表 + 行内处理表单 + 分页。 */
export default function AdminFeedback() {
  const [items, setItems] = useState<AdminFeedbackItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [statusFilter, setStatusFilter] = useState('');
  const [q, setQ] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [editing, setEditing] = useState<AdminFeedbackItem | null>(null);
  const [editStatus, setEditStatus] = useState<FeedbackStatus>('pending');
  const [editNote, setEditNote] = useState('');
  const [saving, setSaving] = useState(false);
  const pageSize = 20;

  const load = useCallback(
    async (nextPage = 1, nextStatus = statusFilter, nextQ = q) => {
      setLoading(true);
      setError('');
      const params = new URLSearchParams();
      params.set('page', String(nextPage));
      params.set('page_size', String(pageSize));
      if (nextStatus) params.set('status', nextStatus);
      if (nextQ.trim()) params.set('q', nextQ.trim());
      try {
        const res = await adminFetch<AdminFeedbackListResponse>(`/admin/feedback?${params.toString()}`);
        setItems(res.items || []);
        setTotal(res.total || 0);
        setPage(nextPage);
      } catch (err) {
        setError(err instanceof ApiError ? err.message : '反馈列表加载失败');
      } finally {
        setLoading(false);
      }
    },
    [statusFilter, q],
  );

  useEffect(() => {
    document.title = '反馈管理 · 运营控制台';
    load(1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const resetFilters = () => {
    setStatusFilter('');
    setQ('');
    load(1, '', '');
  };

  const openHandle = (item: AdminFeedbackItem) => {
    setEditing(item);
    setEditStatus(item.status as FeedbackStatus);
    setEditNote(item.admin_note || '');
    setError('');
    setMessage('');
  };

  const saveHandle = async (event: FormEvent) => {
    event.preventDefault();
    if (!editing) return;
    if (editNote.trim().length > 2000) {
      setError('管理员处理备注不能超过 2000 字');
      return;
    }
    setSaving(true);
    setError('');
    setMessage('');
    try {
      await adminPatch(`/admin/feedback/${editing.id}`, {
        status: editStatus,
        admin_note: editNote.trim() ? editNote.trim() : null,
      });
      setMessage('反馈处理进度已更新');
      setEditing(null);
      await load(page);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '保存处理进度失败');
    } finally {
      setSaving(false);
    }
  };

  const hasFilter = Boolean(statusFilter || q.trim());

  return (
    <div className="page admin-feedback-page">
      <div className="page-head">
        <div>
          <h1>反馈管理</h1>
          <p className="muted">汇总全部学生反馈，处理状态与备注会展示给学生本人。</p>
        </div>
      </div>

      {(error || message) && (
        <div className="banner-stack">
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          {message && <div className="alert alert-success" role="status">{message}</div>}
        </div>
      )}

      <div className="card filters admin-filters-card">
        <label className="field">
          <span>处理状态</span>
          <select
            aria-label="反馈状态筛选"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            {STATUS_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>关键词</span>
          <input
            aria-label="反馈关键词筛选"
            value={q}
            maxLength={64}
            placeholder="反馈内容 / 用户名 / 学号 / 姓名"
            onChange={(e) => setQ(e.target.value)}
          />
        </label>
        <button className="btn btn-primary" type="button" onClick={() => load(1)} disabled={loading}>
          查询
        </button>
        <button className="btn btn-ghost" type="button" onClick={resetFilters} disabled={loading}>
          重置
        </button>
      </div>

      {editing && (
        <form className="card form-stack" onSubmit={saveHandle} aria-label="反馈处理表单">
          <h2>处理反馈</h2>
          <p className="muted small">
            提交学生：{editing.username || '—'}
            {editing.student_no ? ` · 学号 ${editing.student_no}` : ''}
            {editing.full_name ? ` · ${editing.full_name}` : ''}
          </p>
          <p className="feedback-content">{editing.content}</p>
          <div className="form-grid">
            <label className="field">
              <span>处理状态</span>
              <select
                aria-label="处理状态"
                value={editStatus}
                onChange={(e) => setEditStatus(e.target.value as FeedbackStatus)}
              >
                {STATUS_OPTIONS.filter((option) => option.value).map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>管理员处理备注</span>
              <textarea
                aria-label="管理员处理备注"
                rows={3}
                maxLength={2000}
                value={editNote}
                placeholder="填写给学生的处理说明（可选，最多 2000 字）"
                onChange={(e) => setEditNote(e.target.value)}
              />
            </label>
          </div>
          <div className="inline-actions">
            <button className="btn btn-primary" type="submit" disabled={saving}>
              {saving ? '保存中…' : '保存处理进度'}
            </button>
            <button className="btn btn-ghost" type="button" onClick={() => setEditing(null)} disabled={saving}>
              取消
            </button>
          </div>
        </form>
      )}

      {loading && <div className="page-loading">正在加载反馈列表…</div>}
      {!loading && items.length === 0 && (
        <div className="card muted">{hasFilter ? '暂无符合条件的反馈' : '暂无反馈'}</div>
      )}

      {!loading && items.length > 0 && (
        <section className="card admin-table-card">
          <div className="section-head">
            <h2>反馈列表</h2>
            <span className="muted small">共 {total} 条</span>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>提交学生</th>
                  <th>反馈内容</th>
                  <th>当前状态</th>
                  <th>管理员备注</th>
                  <th>提交时间</th>
                  <th>最近处理</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.id}>
                    <td>
                      {item.username || '—'}
                      <div className="muted small">
                        {[item.student_no, item.full_name].filter(Boolean).join(' · ') || '—'}
                      </div>
                    </td>
                    <td className="small">
                      <div className="feedback-content">{item.content}</div>
                      {item.images && item.images.length > 0 && (
                        <div className="feedback-image-list">
                          {item.images.map((image, idx) => (
                            image.data_url ? (
                              <a key={image.id || idx} href={image.data_url} target="_blank" rel="noreferrer" className="feedback-image-link">
                                <img src={image.data_url} alt={image.original_name || `反馈图片 ${idx + 1}`} />
                              </a>
                            ) : null
                          ))}
                        </div>
                      )}
                    </td>
                    <td>
                      <div className="feedback-badges">
                        <span className={statusClass(item.status)}>{item.status_label}</span>
                        <span className={`pill-badge ${item.is_resolved ? 'pill-ok' : ''}`}>
                          {item.is_resolved ? '已解决' : '未解决'}
                        </span>
                      </div>
                    </td>
                    <td className="small">{item.admin_note || '—'}</td>
                    <td className="small">{formatTime(item.created_at)}</td>
                    <td className="small">
                      {item.handled_at ? formatTime(item.handled_at) : '—'}
                      {item.handled_by_username && (
                        <div className="muted">处理人：{item.handled_by_username}</div>
                      )}
                      {item.resolved_at && <div className="muted">解决于：{formatTime(item.resolved_at)}</div>}
                    </td>
                    <td>
                      <button className="btn btn-secondary btn-sm" type="button" onClick={() => openHandle(item)}>
                        处理
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pagination page={page} pageSize={pageSize} total={total} onChange={(next) => load(next)} />
        </section>
      )}
    </div>
  );
}
