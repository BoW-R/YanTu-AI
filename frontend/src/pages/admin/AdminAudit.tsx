/* 控制台审计日志页：按动作、操作者与日期范围查询关键操作日志（登录、配置变更、同步、发布、删除等），
   展示对象与脱敏后的 detail；不展示密码、令牌或完整个人联系方式。 */
import { useCallback, useEffect, useState } from 'react';
import { adminFetch } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { AuditLogItem, Paginated } from '../../api/adminTypes';
import Pagination from '../../components/Pagination';
import { formatLocalDateTime } from '../../utils/time';

/** 常见审计动作选项，便于快速筛选。 */
const ACTION_OPTIONS = [
  { value: '', label: '全部动作' },
  { value: 'admin.login', label: '管理员登录' },
  { value: 'admin.login_failed', label: '管理员登录失败' },
  { value: 'admin.change_password', label: '管理员改密' },
  { value: 'knowledge_entry.create', label: '新建知识条目' },
  { value: 'knowledge_entry.update', label: '编辑知识条目' },
  { value: 'knowledge_entry.delete', label: '下架知识条目' },
  { value: 'curated_link.create', label: '新建精选链接' },
  { value: 'curated_link.update', label: '编辑精选链接' },
  { value: 'curated_link.delete', label: '下架精选链接' },
  { value: 'source.create', label: '新建数据源' },
  { value: 'source.update', label: '编辑数据源' },
  { value: 'source.delete', label: '停用数据源' },
  { value: 'source.sync', label: '触发数据源同步' },
  { value: 'sync_record.retry', label: '重试同步' },
  { value: 'publish.preview', label: '定位求助预览' },
  { value: 'publish.confirm', label: '定位求助确认' },
  { value: 'publish.receipt', label: '定位求助回执' },
  { value: 'publish.admin_update', label: '管理员更新发布记录' },
  { value: 'feedback.create', label: '学生提交反馈' },
  { value: 'feedback.update', label: '更新反馈处理进度' },
  { value: 'about.update', label: '更新关于页文案' },
  { value: 'about.asset_upload', label: '上传关于页图片' },
  { value: 'about.asset_delete', label: '移除关于页图片' },
];

/** 审计日志查询组件：筛选 + 分页 + 脱敏详情展示。 */
export default function AdminAudit() {
  const [items, setItems] = useState<AuditLogItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [action, setAction] = useState('');
  const [actor, setActor] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const pageSize = 20;

  const load = useCallback(async (nextPage = 1) => {
    setLoading(true);
    setError('');
    const params = new URLSearchParams();
    params.set('page', String(nextPage));
    params.set('page_size', String(pageSize));
    if (action) params.set('action', action);
    if (actor.trim()) params.set('actor', actor.trim());
    if (dateFrom) params.set('date_from', dateFrom);
    if (dateTo) params.set('date_to', dateTo);
    try {
      const res = await adminFetch<Paginated<AuditLogItem>>(`/admin/audit-logs?${params.toString()}`);
      setItems(res.items || []);
      setTotal(res.total || 0);
      setPage(nextPage);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '审计日志加载失败');
    } finally {
      setLoading(false);
    }
  }, [action, actor, dateFrom, dateTo]);

  useEffect(() => {
    document.title = '审计日志 · 运营控制台';
    load(1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div className="page admin-audit-page">
      <div className="page-head">
        <div>
          <h1>审计日志</h1>
          <p className="muted">记录管理员登录、配置变更、同步、发布与删除等关键操作；详情已脱敏，不包含密码、令牌或联系方式明文。</p>
        </div>
      </div>

      {error && (
        <div className="banner-stack">
          <div className="alert alert-error" role="alert">{error}</div>
        </div>
      )}

      <div className="card filters admin-filters-card">
        <label className="field">
          <span>动作</span>
          <select value={action} onChange={(e) => setAction(e.target.value)} aria-label="审计动作筛选">
            {ACTION_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>操作者用户名</span>
          <input value={actor} onChange={(e) => setActor(e.target.value)} aria-label="操作者筛选" />
        </label>
        <label className="field">
          <span>开始日期</span>
          <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} aria-label="开始日期" />
        </label>
        <label className="field">
          <span>结束日期</span>
          <input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} aria-label="结束日期" />
        </label>
        <button className="btn btn-primary" onClick={() => load(1)} disabled={loading}>
          查询
        </button>
      </div>

      {loading && <div className="page-loading">正在加载审计日志…</div>}
      {!loading && items.length === 0 && <div className="card muted">暂无审计日志。</div>}

      {items.length > 0 && (
        <section className="card admin-table-card">
          <div className="section-head">
            <h2>日志列表</h2>
            <span className="muted small">共 {total} 条</span>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>操作者</th>
                  <th>动作</th>
                  <th>对象</th>
                  <th>脱敏详情</th>
                </tr>
              </thead>
              <tbody>
                {items.map((log) => (
                  <tr key={log.id}>
                    <td className="small">{log.created_at ? formatLocalDateTime(log.created_at) : '—'}</td>
                    <td>
                      {log.actor_username || log.actor_type}
                      <div className="muted small">{log.actor_type}</div>
                    </td>
                    <td>
                      <code>{log.action}</code>
                    </td>
                    <td className="small">
                      {log.target_type || '—'}
                      {log.target_id && <div className="muted">{log.target_id}</div>}
                    </td>
                    <td className="small">
                      <code>{JSON.stringify(log.detail || {})}</code>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {total > 0 && <Pagination page={page} pageSize={pageSize} total={total} onChange={(next) => load(next)} />}
        </section>
      )}
    </div>
  );
}
