/* 运营控制台运行配置页：按分组展示全部运行配置；非敏感项可编辑，密钥类只显示是否已配置且只写不回显。 */
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { adminFetch, adminPut } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import { formatLocalDateTime } from '../../utils/time';
import type {
  RuntimeConfigItem,
  RuntimeConfigUpdateResult,
  RuntimeConfigView,
} from '../../api/runtimeConfigTypes';

type DraftValue = string | boolean;

const SOURCE_LABELS: Record<string, string> = {
  db: '控制台配置',
  env: '环境变量',
  default: '默认值',
  unset: '未配置',
};

function itemToDraft(item: RuntimeConfigItem): DraftValue {
  if (item.type === 'bool') return Boolean(item.value);
  if (item.key === 'llm_provider') {
    const raw = String(item.value ?? 'disabled').trim().toLowerCase().replace(/-/g, '_');
    return ['openai_compatible', 'openai', 'deepseek', 'compatible'].includes(raw)
      ? 'openai_compatible'
      : 'disabled';
  }
  if (item.value === null || item.value === undefined) return '';
  return String(item.value);
}

function buildDrafts(view: RuntimeConfigView): Record<string, DraftValue> {
  const drafts: Record<string, DraftValue> = {};
  for (const group of view.groups) {
    for (const item of group.items) {
      if (item.secret) continue;
      if (!item.writeable && item.key !== 'admin_username') continue;
      drafts[item.key] = itemToDraft(item);
    }
  }
  return drafts;
}

function sourceLabel(item: RuntimeConfigItem): string {
  if (item.secret) return item.configured ? '已配置' : '未配置';
  return SOURCE_LABELS[item.source] || item.source;
}

const GROUP_HELP: Record<string, string> = {
  llm: '更换大模型或 API Key 时，请同时核对模型提供方、API 地址、API Key 和模型名称。一般保存后立即生效；带“需重启”标记的配置需要重启后端。',
  security: '认证与安全配置会影响现有登录状态；保存后请按页面提示重新登录或重启后端。',
};

const FIELD_HELP: Record<string, string> = {
  llm_provider: '选择“OpenAI 兼容接口”后，后端会调用 API 地址下的 /chat/completions。',
  llm_api_base: '填写到 /v1 为止，不要包含 /chat/completions；更换服务商时这里也要同步修改。',
  llm_api_key: '粘贴新的 API Key 后点击“保存配置”。留空表示保留当前 Key；保存成功后输入框会自动清空。',
  llm_model: '填写服务商提供的模型 ID；更换服务商时请同时核对 API 地址和模型名称。',
};

function isItemChanged(
  item: RuntimeConfigItem,
  drafts: Record<string, DraftValue>,
  secretInputs: Record<string, string>,
): boolean {
  if (item.secret) return Boolean(secretInputs[item.key]);
  if (!item.writeable && item.key !== 'admin_username') return false;
  const original = itemToDraft(item);
  const draft = drafts[item.key];
  if (item.key === 'admin_username') {
    return String(draft ?? '').trim() !== String(item.value ?? '');
  }
  return draft !== original;
}

/** 运行配置页面组件：读取、编辑、清除与保存客户端运行配置。 */
export default function AdminRuntimeConfig() {
  const [view, setView] = useState<RuntimeConfigView | null>(null);
  const [drafts, setDrafts] = useState<Record<string, DraftValue>>({});
  const [secretInputs, setSecretInputs] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [clearingKey, setClearingKey] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [warnings, setWarnings] = useState<string[]>([]);
  const [lastSavedCount, setLastSavedCount] = useState(0);

  const applyView = useCallback((next: RuntimeConfigView) => {
    setView(next);
    setDrafts(buildDrafts(next));
    setSecretInputs({});
  }, []);

  const loadConfig = useCallback(async () => {
    setLoading(true);
    setError('');
    setNotice('');
    setWarnings([]);
    setLastSavedCount(0);
    try {
      const data = await adminFetch<RuntimeConfigView>('/admin/runtime-config');
      applyView(data);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '运行配置加载失败');
    } finally {
      setLoading(false);
    }
  }, [applyView]);

  useEffect(() => {
    document.title = '运行配置 · 研途智策';
    void loadConfig();
  }, [loadConfig]);

  const handleSave = async (event: FormEvent) => {
    event.preventDefault();
    if (!view) return;
    const values: Record<string, string | number | boolean> = {};
    const secrets: Record<string, string> = {};
    let admin: { username?: string; password?: string } | null = null;

    for (const group of view.groups) {
      for (const item of group.items) {
        if (item.key === 'admin_username') {
          const draft = String(drafts[item.key] ?? '').trim();
          const current = typeof item.value === 'string' ? item.value : '';
          if (draft !== current) {
            admin = { ...(admin || {}), username: draft };
          }
          continue;
        }
        if (item.key === 'admin_password') {
          const value = secretInputs[item.key] || '';
          if (value) admin = { ...(admin || {}), password: value };
          continue;
        }
        if (item.secret) {
          if (!item.writeable) continue;
          const value = secretInputs[item.key] || '';
          if (value) secrets[item.key] = value;
          continue;
        }
        if (!item.writeable) continue;
        const draft = drafts[item.key];
        const original = itemToDraft(item);
        if (draft === original) continue;
        if (item.type === 'bool') {
          values[item.key] = Boolean(draft);
        } else if (item.type === 'int' || item.type === 'float') {
          const numeric = Number(String(draft).trim());
          if (!String(draft).trim() || Number.isNaN(numeric)) {
            setError(`配置项「${item.label}」需要填写数字`);
            return;
          }
          values[item.key] = item.type === 'int' ? Math.trunc(numeric) : numeric;
        } else {
          values[item.key] = String(draft ?? '');
        }
      }
    }

    if (Object.keys(values).length === 0 && Object.keys(secrets).length === 0 && !admin) {
      setNotice('没有需要保存的修改。请先修改输入框内容，再点击“保存配置”。');
      setWarnings([]);
      setError('');
      setLastSavedCount(0);
      return;
    }
    setSaving(true);
    setError('');
    setNotice('');
    setWarnings([]);
    try {
      const payload: Record<string, unknown> = {};
      if (Object.keys(values).length) payload.values = values;
      if (Object.keys(secrets).length) payload.secrets = secrets;
      if (admin) payload.admin = admin;
      const result = await adminPut<RuntimeConfigUpdateResult>('/admin/runtime-config', payload);
      const labelByKey = new Map(
        view.groups.flatMap((group) => group.items).map((item) => [item.key, item.label] as const),
      );
      const changed = Array.from(
        new Set([...(result.updated_keys || []), ...(result.cleared_keys || [])]),
      );
      const changedLabels = changed.map((key) => labelByKey.get(key) || key);
      const resultWarnings = result.warnings || [];
      applyView(result.config);
      setNotice(
        changedLabels.length
          ? `配置已保存：${changedLabels.join('、')}。${resultWarnings.length ? '请查看上方提示，确认是否有需要重启或重新登录的项目。' : '新配置已写入服务器，并已刷新后端运行配置。'}`
          : '配置已保存。',
      );
      setWarnings(resultWarnings);
      setLastSavedCount(changedLabels.length);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '配置保存失败，请稍后重试');
    } finally {
      setSaving(false);
    }
  };

  const handleClear = async (item: RuntimeConfigItem) => {
    setClearingKey(item.key);
    setError('');
    setNotice('');
    setWarnings([]);
    try {
      const result = await adminPut<RuntimeConfigUpdateResult>('/admin/runtime-config', { clear: [item.key] });
      applyView(result.config);
      setNotice(`配置已保存：已清除「${item.label}」的控制台配置，回退到环境变量或默认值。`);
      const resultWarnings = result.warnings || [];
      setWarnings(resultWarnings);
      setLastSavedCount(1);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '清除配置失败，请稍后重试');
    } finally {
      setClearingKey('');
    }
  };

  const handleDraftChange = (key: string, value: DraftValue) => {
    setDrafts((prev) => ({ ...prev, [key]: value }));
    setNotice('');
    setError('');
    setLastSavedCount(0);
  };

  const handleSecretChange = (key: string, value: string) => {
    setSecretInputs((prev) => ({ ...prev, [key]: value }));
    setNotice('');
    setError('');
    setLastSavedCount(0);
  };

  if (loading && !view) return <div className="page-loading">正在加载运行配置…</div>;
  if (error && !view) return <div className="alert alert-error">{error}</div>;
  if (!view) return null;

  const allItems = view.groups.flatMap((group) => group.items);
  const secretItems = allItems.filter((item) => item.secret);
  const configuredSecretCount = secretItems.filter((item) => item.configured).length;
  const restartCount = allItems.filter((item) => item.restart_required).length;
  const writeableCount = allItems.filter((item) => item.writeable).length;
  const dirtyItems = allItems.filter((item) => isItemChanged(item, drafts, secretInputs));
  const dirtyCount = dirtyItems.length;
  const dirtyLabels = dirtyItems.map((item) => item.label);
  const hasFollowupWarning = warnings.length > 0;
  const saveState = saving
    ? 'saving'
    : error
      ? 'error'
      : dirtyCount > 0
        ? 'dirty'
        : lastSavedCount > 0
          ? 'saved'
          : 'clean';
  const saveTitle =
    saveState === 'saving'
      ? '正在保存配置…'
      : saveState === 'error'
        ? '保存或清除未完成，请检查错误提示'
        : saveState === 'dirty'
          ? `有 ${dirtyCount} 项修改尚未保存`
          : saveState === 'saved'
            ? `已保存 ${lastSavedCount} 项修改`
            : '当前没有未保存的修改';
  const saveDetail =
    saveState === 'saving'
      ? '正在写入服务器并刷新运行配置，请不要关闭页面。'
      : saveState === 'error'
        ? '修改内容仍保留在输入框中，修正后可以再次点击“保存配置”。'
        : saveState === 'dirty'
          ? `待保存：${dirtyLabels.join('、')}。点击右侧“保存配置”后才会生效。`
          : saveState === 'saved'
            ? hasFollowupWarning
              ? '配置已写入服务器；请查看上方提示，按要求重新登录或重启后端。'
              : '新配置已写入服务器并刷新后端运行配置，密钥输入框已自动清空。'
            : notice || '修改输入框后，点击右侧“保存配置”写入服务器。';

  return (
    <div className="page admin-config-page">
      <div className="page-head">
        <div>
          <h1>运行配置</h1>
          <p className="muted">
            在这里修改平台运行参数。点击“保存配置”后写入服务器数据库并刷新后端运行配置，读取优先级为“控制台配置 &gt; 环境变量 &gt; 默认值”。密钥类配置只写不回显。
          </p>
        </div>
        <div className="page-head-actions">
          <span className="muted small">服务端时间：{view.server_time ? formatLocalDateTime(view.server_time) : '—'}</span>
          <button className="btn btn-ghost btn-sm" type="button" onClick={() => void loadConfig()} disabled={loading || saving}>
            重新加载
          </button>
        </div>
      </div>

      {!view.encryption.ready && (
        <div className="alert alert-warning" role="status">
          服务端加密密钥当前不可用：非敏感配置仍可保存，但密钥类配置暂不可写入，请检查 CONFIG_ENCRYPTION_KEY 或稳定 JWT_SECRET。
        </div>
      )}
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {notice && <div className="alert alert-success" role="status" aria-live="polite">{notice}</div>}
      {warnings.map((warning) => (
        <div key={warning} className="alert alert-warning" role="status">
          {warning}
        </div>
      ))}

      <div className="stat-grid admin-kpi-grid admin-kpi-grid-4">
        <div className="card stat-card admin-kpi-card admin-tone-blue">
          <span className="admin-kpi-label">
            <i className="admin-kpi-dot admin-tone-bg-blue" aria-hidden="true" />
            配置分组
          </span>
          <strong>{view.groups.length}</strong>
          <span className="muted small">共 {allItems.length} 项运行配置</span>
        </div>
        <div className="card stat-card admin-kpi-card admin-tone-green">
          <span className="admin-kpi-label">
            <i className="admin-kpi-dot admin-tone-bg-green" aria-hidden="true" />
            密钥类配置
          </span>
          <strong>{configuredSecretCount}</strong>
          <span className="muted small">共 {secretItems.length} 项，仅显示是否已配置</span>
        </div>
        <div className="card stat-card admin-kpi-card admin-tone-orange">
          <span className="admin-kpi-label">
            <i className="admin-kpi-dot admin-tone-bg-orange" aria-hidden="true" />
            标记需重启
          </span>
          <strong>{restartCount}</strong>
          <span className="muted small">保存后按提示重启后端生效</span>
        </div>
        <div className="card stat-card admin-kpi-card admin-tone-neutral">
          <span className="admin-kpi-label">
            <i className="admin-kpi-dot admin-tone-bg-neutral" aria-hidden="true" />
            可写配置项
          </span>
          <strong>{writeableCount}</strong>
          <span className="muted small">只读 {Math.max(0, allItems.length - writeableCount)} 项</span>
        </div>
      </div>

      <form className="config-form" onSubmit={handleSave}>
        {view.groups.map((group) => (
          <section className="card config-group" key={group.id} aria-labelledby={`config-group-${group.id}`}>
            <div className="section-head">
              <h2 id={`config-group-${group.id}`}>{group.label}</h2>
              <span className="muted small">{group.items.length} 项</span>
            </div>
            {GROUP_HELP[group.id] && (
              <p className="config-group-help">{GROUP_HELP[group.id]}</p>
            )}
            <div className="config-grid">
              {group.items.map((item) => {
                const source = item.source;
                const canClear = item.writeable && source === 'db' && item.key !== 'admin_username' && item.key !== 'admin_password';
                const draft = drafts[item.key];
                const changed = isItemChanged(item, drafts, secretInputs);
                const helpText = FIELD_HELP[item.key] || item.hint;
                return (
                  <div className={`config-item ${item.secret ? 'config-item-secret' : ''} ${changed ? 'config-item-dirty' : ''}`} key={item.key}>
                    <div className="config-item-head">
                      <div className="config-label-wrap">
                        <span className="config-label">{item.label}</span>
                        <code className="config-key">{item.env_key}</code>
                      </div>
                      <div className="config-badges">
                        <span className={`pill-badge ${item.secret && item.configured ? 'pill-ok' : ''}`}>{sourceLabel(item)}</span>
                        {changed && <span className="pill-badge pill-warn">待保存</span>}
                        {item.restart_required && <span className="pill-badge pill-warn">需重启</span>}
                        {!item.writeable && <span className="pill-badge">只读</span>}
                      </div>
                    </div>

                    {item.secret ? (
                      item.writeable ? (
                        <>
                          <input
                            type="password"
                            className="config-input"
                            aria-label={item.label}
                            autoComplete="new-password"
                            spellCheck={false}
                            placeholder="输入新值覆盖（留空表示不修改）"
                            value={secretInputs[item.key] || ''}
                            onChange={(event) => handleSecretChange(item.key, event.target.value)}
                          />
                        </>
                      ) : (
                        <p className="muted small config-hint">{item.hint || '仅服务端使用；只读状态'}</p>
                      )
                    ) : item.writeable ? (
                      item.type === 'bool' ? (
                        <label className="config-checkbox">
                          <input
                            type="checkbox"
                            aria-label={item.label}
                            checked={Boolean(draft)}
                            onChange={(event) => handleDraftChange(item.key, event.target.checked)}
                          />
                          <span>{draft ? '已启用' : '未启用'}</span>
                        </label>
                      ) : item.key === 'llm_provider' ? (
                        <select
                          className="config-input"
                          aria-label={item.label}
                          value={String(draft ?? 'disabled') === 'openai_compatible' ? 'openai_compatible' : 'disabled'}
                          onChange={(event) => handleDraftChange(item.key, event.target.value)}
                        >
                          <option value="disabled">禁用（不调用外部模型）</option>
                          <option value="openai_compatible">OpenAI 兼容接口（DeepSeek 等）</option>
                        </select>
                      ) : (
                        <input
                          type={item.type === 'int' || item.type === 'float' ? 'number' : 'text'}
                          className="config-input"
                          aria-label={item.label}
                          step={item.type === 'float' ? 'any' : undefined}
                          value={String(draft ?? '')}
                          onChange={(event) => handleDraftChange(item.key, event.target.value)}
                        />
                      )
                    ) : (
                      <p className="config-readonly">{String(item.value ?? '—')}</p>
                    )}

                    {helpText && <p className="muted small config-hint">{helpText}</p>}

                    <div className="config-meta">
                      <span className="muted small">
                        {source === 'db' && item.updated_at
                          ? `最近修改：${item.updated_by || '管理员'} · ${formatLocalDateTime(item.updated_at)}`
                          : `来源：${SOURCE_LABELS[source] || source}`}
                      </span>
                      {canClear && (
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          onClick={() => void handleClear(item)}
                          disabled={clearingKey === item.key || saving}
                        >
                          {clearingKey === item.key ? '清除中…' : '清除'}
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </section>
        ))}

        <div className={`config-save-bar is-${saveState}`} aria-live="polite">
          <div className="config-save-state">
            <strong>{saveTitle}</strong>
            <span>{saveDetail}</span>
          </div>
          <button className="btn btn-primary" type="submit" disabled={saving || loading}>
            {saving ? '保存中…' : '保存配置'}
          </button>
        </div>
      </form>
    </div>
  );
}
