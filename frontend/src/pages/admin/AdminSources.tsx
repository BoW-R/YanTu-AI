/* 控制台数据源配置页：管理保研网与手工数据源（飞书知识库/多维表格/云文档已完全下线，不再展示或配置）。
   特点：
   - 凭证状态只显示“已配置/未配置”与所需环境变量名，绝不显示或回显任何凭证值；
   - config 仅接受非敏感 JSON（后端会拒绝含 password/token/cookie/api_key 等敏感键并返回明确错误）；
   - 支持“立即同步”并展示同步记录结果（状态、摘要、错误码、可重试性与人工处理提示），失败时保留旧数据。 */
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { adminDelete, adminFetch, adminPatch, adminPost } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { AdminSourceItem, Paginated } from '../../api/adminTypes';
import ConfirmDialog from '../../components/ConfirmDialog';
import StatusBadge from '../../components/StatusBadge';
import { AdminDistributionBars, AdminHealthBar } from '../../components/AdminCharts';
import { formatLocalDateTime } from '../../utils/time';

const SOURCE_TYPES = [
  { value: 'baoyanwang', label: '保研网' },
  { value: 'manual', label: '手工数据源' },
];
const SOURCE_TYPE_LABELS: Record<string, string> = {
  baoyanwang: '保研网',
  daoshipingjia: '导师评价网',
  manual: '手工数据源',
};
const HIDDEN_SOURCE_TYPES = new Set(['feishu_bitable', 'feishu_doc']);
const CREDIBILITY_OPTIONS = ['pending_verification', 'official_verified', 'historical_reference', 'ai_suggestion', 'missing_info'];

interface SourceForm {
  name: string;
  source_type: string;
  url: string;
  configText: string;
  enabled: boolean;
  display_status: string;
  sync_enabled: boolean;
  interval_minutes: string;
  applicable_year: string;
  default_credibility: string;
}

const EMPTY_FORM: SourceForm = {
  name: '',
  source_type: 'baoyanwang',
  url: '',
  configText: '{}',
  enabled: true,
  display_status: 'visible',
  sync_enabled: false,
  interval_minutes: '360',
  applicable_year: '',
  default_credibility: 'pending_verification',
};

/** 数据源管理组件：列表展示凭证状态、表单编辑与立即同步反馈。 */
export default function AdminSources() {
  const [items, setItems] = useState<AdminSourceItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<AdminSourceItem | null>(null);
  const [form, setForm] = useState<SourceForm>(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<AdminSourceItem | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const res = await adminFetch<Paginated<AdminSourceItem>>('/admin/sources?page_size=100');
      // 飞书同步已下线：不在运营控制台展示相关历史数据源配置
      setItems((res.items || []).filter((item) => !HIDDEN_SOURCE_TYPES.has(item.source_type)));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '数据源加载失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    document.title = '数据源配置 · 运营控制台';
    load();
  }, [load]);

  useEffect(() => {
    if (!editing) return;
    const timer = window.setTimeout(() => {
      const element = document.getElementById(`source-card-${editing.id}`);
      if (element && typeof element.scrollIntoView === 'function') {
        element.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    }, 30);
    return () => window.clearTimeout(timer);
  }, [editing]);

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormOpen(true);
    setError('');
    setMessage('');
  };

  const openEdit = (source: AdminSourceItem) => {
    setEditing(source);
    setForm({
      name: source.name,
      source_type: source.source_type,
      url: source.url,
      configText: JSON.stringify(source.config || {}, null, 2),
      enabled: source.enabled,
      display_status: source.display_status,
      sync_enabled: source.sync_enabled,
      interval_minutes: String(source.interval_minutes),
      applicable_year: source.applicable_year ? String(source.applicable_year) : '',
      default_credibility: source.default_credibility,
    });
    setFormOpen(false);
    setError('');
    setMessage('');
  };

  const cancelForm = () => {
    setEditing(null);
    setFormOpen(false);
    setForm(EMPTY_FORM);
    setError('');
  };

  const submitForm = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setMessage('');
    let config: Record<string, any>;
    try {
      config = form.configText.trim() ? JSON.parse(form.configText) : {};
    } catch {
      setError('config 必须是合法 JSON 对象（例如 {"table_ids": ["tblXXX"]}）');
      return;
    }
    setBusy(true);
    try {
      const payload = {
        name: form.name.trim(),
        source_type: form.source_type,
        url: form.url.trim(),
        config,
        enabled: form.enabled,
        display_status: form.display_status,
        sync_enabled: form.sync_enabled,
        interval_minutes: Number(form.interval_minutes) || 360,
        applicable_year: form.applicable_year.trim() ? Number(form.applicable_year) : null,
        default_credibility: form.default_credibility,
      };
      if (editing) {
        await adminPatch(`/admin/sources/${editing.id}`, payload);
        setMessage('数据源已更新');
      } else {
        await adminPost('/admin/sources', payload);
        setMessage('数据源已创建，并自动生成默认同步任务');
      }
      setFormOpen(false);
      setEditing(null);
      await load();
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
      await adminDelete(`/admin/sources/${deleteTarget.id}`);
      setMessage('数据源已停用并下架（条目历史保留）');
      if (editing?.id === deleteTarget.id) setEditing(null);
      setDeleteTarget(null);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '停用失败');
    } finally {
      setBusy(false);
    }
  };

  const totalSources = items.length;
  const enabledSources = items.filter((source) => source.enabled).length;
  const failedSources = items.filter((source) => source.last_sync_status === 'failed').length;
  const credentialConfigured = items.filter((source) => source.credential_status?.configured).length;
  const sourceTypeOptions =
    editing?.source_type === 'daoshipingjia'
      ? [{ value: 'daoshipingjia', label: '导师评价网（内置）' }, ...SOURCE_TYPES]
      : SOURCE_TYPES;

  const renderSourceForm = (isCreate: boolean) => (
    <form
      className={`card form-stack admin-form-card source-inline-form${isCreate ? ' source-create-form' : ''}`}
      onSubmit={submitForm}
      aria-label="数据源表单"
    >
      <div className="source-inline-form-head">
        <div>
          <h2>{isCreate ? '新建数据源' : `编辑数据源：${editing?.name || ''}`}</h2>
          <p className="muted small">
            {isCreate ? '新增一个手工或保研网数据源；拉取与更新操作请到“信息更新”页面执行。' : '修改当前数据源的名称、地址、启用状态或同步参数；更新操作请到“信息更新”页面执行。'}
          </p>
        </div>
        <button className="btn btn-ghost btn-sm" type="button" onClick={cancelForm} disabled={busy}>
          收起
        </button>
      </div>
      <div className="form-grid">
        <label className="field">
          <span>名称 *</span>
          <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required maxLength={128} />
        </label>
        <label className="field">
          <span>类型</span>
          <select value={form.source_type} onChange={(e) => setForm({ ...form, source_type: e.target.value })}>
            {sourceTypeOptions.map((t) => (
              <option key={t.value} value={t.value}>
                {t.label}
              </option>
            ))}
          </select>
        </label>
        <label className="field field-url">
          <span className="field-heading">
            <span className="field-label">URL</span>
            <span className="field-hint" id="source-url-hint">
              <span className="field-hint-seg">站点根地址（http/https）；</span>
              <span className="field-hint-seg">手工源可留空；保研网源需填写站点根地址</span>
            </span>
          </span>
          <input
            value={form.url}
            onChange={(e) => setForm({ ...form, url: e.target.value })}
            aria-label="URL"
            aria-describedby="source-url-hint"
          />
        </label>
        <label className="field">
          <span>同步间隔（分钟，最小 5）</span>
          <input type="number" min={5} value={form.interval_minutes} onChange={(e) => setForm({ ...form, interval_minutes: e.target.value })} />
        </label>
        <label className="field">
          <span>适用年份（可选）</span>
          <input value={form.applicable_year} onChange={(e) => setForm({ ...form, applicable_year: e.target.value })} />
        </label>
        <label className="field">
          <span>默认可信度</span>
          <select value={form.default_credibility} onChange={(e) => setForm({ ...form, default_credibility: e.target.value })}>
            {CREDIBILITY_OPTIONS.map((o) => (
              <option key={o} value={o}>
                {o}
              </option>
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
      </div>
      <label className="field">
        <span>非敏感 config（JSON；禁止写入 password/token/cookie/secret/api_key 等凭证键）</span>
        <textarea rows={3} value={form.configText} onChange={(e) => setForm({ ...form, configText: e.target.value })} />
      </label>
      <div className="inline-field">
        <label>
          <input type="checkbox" checked={form.enabled} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} /> 启用数据源
        </label>
        <label>
          <input type="checkbox" checked={form.sync_enabled} onChange={(e) => setForm({ ...form, sync_enabled: e.target.checked })} /> 启用定时同步
        </label>
      </div>
      <div className="inline-actions">
        <button className="btn btn-primary" type="submit" disabled={busy}>
          {busy ? '保存中…' : isCreate ? '创建数据源' : '保存修改'}
        </button>
        <button className="btn btn-ghost" type="button" onClick={cancelForm} disabled={busy}>
          取消
        </button>
      </div>
    </form>
  );

  return (
    <div className="page admin-sources-page">
      <div className="page-head">
        <div>
          <h1>数据源配置</h1>
          <p className="muted">
            统一管理保研网、导师评价网与手工数据源；凭证通过服务器环境变量或运行配置注入，控制台仅显示是否已配置及环境变量名称，绝不明文回显。
            导师评价网可在下方直接“一键拉取 / 更新”，任务过程与结果实时展示；知识条目与导师评价仍可在“知识条目”“导师评价”页面导出/导入 CSV 信息文件维护。
          </p>
        </div>
        <div className="page-head-actions">
          <a className="btn btn-secondary" href="/admin/sync">前往信息更新</a>
          <button className="btn btn-primary" onClick={openCreate}>
            新建数据源
          </button>
        </div>
      </div>

      {(error || message) && (
        <div className="banner-stack">
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          {message && <div className="alert alert-success" role="status">{message}</div>}
        </div>
      )}

      {!loading && items.length > 0 && (
        <section className="card admin-summary-card" aria-label="数据源概览">
          <div className="section-head">
            <div>
              <h2>数据源概览</h2>
              <p className="muted small">基于当前数据源列表统计；凭证仅显示是否已配置，不展示任何凭证值。</p>
            </div>
            <span className="muted small">共 {totalSources} 个数据源</span>
          </div>
          <div className="admin-mini-stats">
            <div className="admin-mini-stat">
              <span>数据源总数</span>
              <strong>{totalSources}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>已启用</span>
              <strong>{enabledSources}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>同步异常</span>
              <strong>{failedSources}</strong>
            </div>
            <div className="admin-mini-stat">
              <span>凭证已配置</span>
              <strong>{credentialConfigured}</strong>
            </div>
          </div>
          <AdminHealthBar
            segments={[
              { label: '已启用', value: enabledSources, color: 'green' },
              { label: '同步异常', value: failedSources, color: 'orange' },
              { label: '未启用', value: Math.max(0, totalSources - enabledSources), color: 'neutral' },
            ]}
          />
          <AdminDistributionBars
            data={[
              { label: '凭证已配置', value: credentialConfigured, color: 'blue' },
              { label: '凭证未配置', value: totalSources - credentialConfigured, color: 'neutral' },
            ]}
          />
        </section>
      )}

      {formOpen && renderSourceForm(true)}

      {loading && <div className="page-loading">正在加载数据源…</div>}
      {!loading && items.length === 0 && <div className="card muted">暂无数据源。</div>}

      <div className="source-grid">
        {items.map((source) => {
          const isEditing = editing?.id === source.id;
          return (
            <div key={source.id} className={`source-card-stack${isEditing ? ' is-editing' : ''}`}>
              <article className="card source-card" id={`source-card-${source.id}`} data-source-id={source.id} data-editing={isEditing ? 'true' : 'false'}>
                <div className="knowledge-head">
                  <h3>{source.name}</h3>
                  <div className="knowledge-tags">
                    <span className="type-tag">{SOURCE_TYPE_LABELS[source.source_type] || source.source_type}</span>
                    <StatusBadge status={source.last_sync_status} />
                    <StatusBadge status={source.display_status} />
                    {!source.enabled && <span className="status-badge">已停用</span>}
                  </div>
                </div>
                <div className="kv-row">
                  <span className="kv-label">URL</span>
                  <span className="url-text">{source.url || '—'}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">凭证状态</span>
                  <span>
                    {source.credential_status?.configured ? '已配置' : '未配置'}
                    {source.credential_status?.env_keys?.length > 0 && (
                      <span className="muted small">（所需环境变量：{source.credential_status.env_keys.join(' / ')}）</span>
                    )}
                    <div className="muted small">{source.credential_status?.hint}</div>
                  </span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">非敏感配置</span>
                  <span>
                    {source.source_type === 'daoshipingjia' ? (
                      <span className="source-dataset-summary">
                        站点评价 {Number(source.config?.dataset_stats?.site_review_count || 0).toLocaleString()} 条 ·
                        导师 {Number(source.config?.dataset_stats?.teachers_covered || 0).toLocaleString()} 位 ·
                        学校 {Number(source.config?.dataset_stats?.schools_covered || 0)} 所 ·
                        来源缺口 {Number(source.config?.dataset_stats?.gaps_count || 0)} 条
                      </span>
                    ) : (
                      <code>{JSON.stringify(source.config || {})}</code>
                    )}
                  </span>
                </div>
                <div className="knowledge-meta">
                  <span>最近同步：{source.last_sync_at ? formatLocalDateTime(source.last_sync_at) : '从未'}</span>
                  <span>最近成功：{source.last_success_at ? formatLocalDateTime(source.last_success_at) : '无'}</span>
                  <span>定时间隔：{source.interval_minutes} 分钟</span>
                </div>
                {source.last_error_message && (
                  <div className="alert alert-warning">
                    <strong>{source.last_error_code}</strong>：{source.last_error_message}
                    {source.last_error_retryable ? '（可重试）' : '（需人工处理后重试）'}
                  </div>
                )}
                <div className="inline-actions">
                  <button className="btn btn-ghost btn-sm" type="button" onClick={() => (isEditing ? cancelForm() : openEdit(source))}>
                    {isEditing ? '收起编辑' : '编辑'}
                  </button>
                  {(source.source_type === 'baoyanwang' || source.source_type === 'daoshipingjia') && (
                    <a
                      className="btn btn-ghost btn-sm"
                      href={`/admin/sync?source=${source.source_type}#${source.source_type === 'daoshipingjia' ? 'admin-update-daoshipingjia' : 'admin-update-baoyanwang'}`}
                    >
                      去信息更新
                    </a>
                  )}
                  <button className="btn btn-ghost btn-sm" type="button" onClick={() => setDeleteTarget(source)}>
                    停用并下架
                  </button>
                </div>
              </article>
              {isEditing && renderSourceForm(false)}
            </div>
          );
        })}
      </div>

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="确认停用并下架数据源"
        message={`将停用「${deleteTarget?.name || ''}」及其同步任务，并把该数据源当前可见条目标记为下架；条目历史保留。`}
        confirmText="确认停用"
        onConfirm={confirmDelete}
        onCancel={() => setDeleteTarget(null)}
        busy={busy}
      />
    </div>
  );
}
