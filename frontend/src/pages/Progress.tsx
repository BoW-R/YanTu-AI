/* 我的保研进度页：展示六个固定进度项的完成比例、阶段指引、可勾选操作清单，
   支持逐项编辑状态与说明、上传/下载/删除私有材料（如简历、成绩单、推荐信）；
   材料仅所属登录用户可访问，上传不会自动把进度标记为已完成。 */
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiFetch, apiFetchBlob, ApiError, patchJson, putJson } from '../api/client';
import ConfirmDialog from '../components/ConfirmDialog';
import type { ProgressItem, ProgressMaterialItem, ProgressMaterialSlot, ProgressPayload } from '../api/types';
import { formatLocalDate, formatLocalDateTime } from '../utils/time';

const STATUS_OPTIONS = [
  { value: 'not_started', label: '未开始' },
  { value: 'in_progress', label: '进行中' },
  { value: 'pending_completion', label: '待完善' },
  { value: 'completed', label: '已完成' },
];

const MIME_BY_EXT: Record<string, string> = {
  pdf: 'application/pdf',
  doc: 'application/msword',
  docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
};

/** 将字节数格式化为易读大小。 */
function formatSize(bytes: number): string {
  if (!Number.isFinite(bytes)) return '—';
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${bytes} B`;
}

/** 依据扩展名推断 MIME，用于与文件内容魔数做一致性校验。 */
function guessMime(filename: string): string {
  const ext = (filename.split('.').pop() || '').toLowerCase();
  return MIME_BY_EXT[ext] || 'application/octet-stream';
}

/** 归一预览 MIME：兼容历史别名与空值，必要时按文件名扩展名兜底，保证 iframe/图片分支正确。 */
function normalizePreviewMime(mimeType: string, filename: string): string {
  const mime = (mimeType || '').split(';')[0].trim().toLowerCase();
  if (mime === 'application/x-pdf' || mime === 'application/acrobat') return 'application/pdf';
  if (mime === 'image/jpg' || mime === 'image/pjpeg') return 'image/jpeg';
  if (mime && mime !== 'application/octet-stream') return mime;
  return guessMime(filename);
}

/** 单个材料槽位：显示允许格式与已有材料，支持选择文件上传、备注、下载与删除。 */
function MaterialSlotPanel({
  progressKey,
  slot,
  materials,
  onChanged,
  onError,
  onMessage,
}: {
  progressKey: string;
  slot: ProgressMaterialSlot;
  materials: ProgressMaterialItem[];
  onChanged: () => void;
  onError: (message: string) => void;
  onMessage: (message: string) => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<{ url?: string; text?: string; filename: string; mime: string } | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ProgressMaterialItem | null>(null);
  const slotMaterials = materials.filter((item) => item.slot === slot.key);
  const accept = slot.accepted_extensions.map((ext) => `.${ext === 'jpeg' ? 'jpg' : ext},.${ext}`).join(',');

  const upload = async () => {
    if (!file) {
      onError(`请先选择要上传的「${slot.label}」文件`);
      return;
    }
    setBusy(true);
    onError('');
    onMessage('');
    try {
      const formData = new FormData();
      formData.append('slot', slot.key);
      formData.append('file', file, file.name);
      formData.append('note', note.trim());
      // 显式传递与扩展名一致的 MIME，后端同时校验扩展名、MIME 与文件魔数
      const typed = new File([file], file.name, { type: guessMime(file.name) });
      formData.set('file', typed, typed.name);
      await apiFetch(`/progress/${progressKey}/materials`, { method: 'POST', body: formData });
      setFile(null);
      setNote('');
      onMessage(`已上传「${slot.label}」材料`);
      onChanged();
    } catch (err) {
      onError(err instanceof ApiError ? err.message : '材料上传失败');
    } finally {
      setBusy(false);
    }
  };

  const download = async (material: ProgressMaterialItem) => {
    onError('');
    try {
      const { blob, filename } = await apiFetchBlob(`/progress/materials/${material.id}/download`);
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = filename || material.original_filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      onError(err instanceof ApiError ? err.message : '材料下载失败');
    }
  };

  const closePreview = () => {
    if (preview?.url) URL.revokeObjectURL(preview.url);
    setPreview(null);
  };

  useEffect(() => () => {
    if (preview?.url) URL.revokeObjectURL(preview.url);
  }, [preview]);

  const previewDocument = async (material: ProgressMaterialItem) => {
    onError('');
    try {
      const { blob, filename } = await apiFetchBlob(`/progress/materials/${material.id}/preview`);
      const displayName = filename || material.original_filename;
      const mime = normalizePreviewMime(blob.type || material.mime_type || '', displayName);
      if (mime.startsWith('application/pdf') || mime.startsWith('image/')) {
        if (preview?.url) URL.revokeObjectURL(preview.url);
        setPreview({ url: URL.createObjectURL(blob), filename: displayName, mime });
      } else {
        setPreview({ text: await blob.text(), filename: displayName, mime: mime || 'text/plain' });
      }
    } catch (err) {
      onError(err instanceof ApiError ? err.message : '简历预览失败');
    }
  };

  const remove = async (material: ProgressMaterialItem) => {
    setBusy(true);
    onError('');
    try {
      await apiFetch(`/progress/materials/${material.id}`, { method: 'DELETE' });
      setDeleteTarget(null);
      onMessage(`已删除材料「${material.original_filename}」`);
      onChanged();
    } catch (err) {
      onError(err instanceof ApiError ? err.message : '材料删除失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="progress-material-slot">
      <div className="progress-slot-head">
        <strong>{slot.label}</strong>
        <span className="muted small">
          支持 {slot.accepted_extensions.map((ext) => ext.toUpperCase()).join(' / ')}，单个不超过 {formatSize(slot.max_size_bytes)}
        </span>
      </div>
      {slotMaterials.length > 0 && (
        <ul className="progress-material-list">
          {slotMaterials.map((material) => (
            <li key={material.id}>
              <div className="progress-material-info">
                <span>{material.original_filename}</span>
                <span className="muted small">
                  {formatSize(material.size_bytes)}
                  {material.created_at ? ` · ${formatLocalDateTime(material.created_at, { seconds: false })}` : ''}
                </span>
              </div>
              <div className="inline-actions">
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => void previewDocument(material)}>
                  预览
                </button>
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => void download(material)}>
                  下载
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => {
                    onError('');
                    setDeleteTarget(material);
                  }}
                  disabled={busy}
                >
                  删除
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      <div className="progress-upload-row progress-upload-row-compact">
        <label className="resume-file-picker">
          <input
            className="sr-only"
            type="file"
            accept={accept}
            aria-label={`上传${slot.label}文件`}
            onChange={(event) => setFile(event.target.files?.[0] || null)}
          />
          <span>{file ? file.name : '选择简历文件'}</span>
        </label>
        <input
          className="progress-note-input"
          value={note}
          onChange={(event) => setNote(event.target.value)}
          placeholder="备注（可选）"
          aria-label={`${slot.label}备注`}
        />
        <button type="button" className="btn btn-primary btn-sm" onClick={() => void upload()} disabled={busy}>
          {busy ? '处理中…' : '上传'}
        </button>
      </div>
      {preview && (
        <div className="material-preview-overlay" role="dialog" aria-modal="true" aria-label="个人简历预览">
          <div className="material-preview-modal">
            <div className="material-preview-head">
              <strong>{preview.filename}</strong>
              <button type="button" className="btn btn-ghost btn-sm" onClick={closePreview}>关闭预览</button>
            </div>
            {preview.url ? (
              preview.mime.startsWith('image/') ? (
                <img className="material-preview-image" src={preview.url} alt="个人简历预览" />
              ) : (
                <>
                  <iframe className="material-preview-frame" title="个人简历预览" src={preview.url} />
                  <p className="muted small material-preview-hint">如浏览器不支持内嵌预览，请下载查看。</p>
                </>
              )
            ) : (
              <pre className="material-preview-text">{preview.text || '暂无可预览文本，请下载文件查看。'}</pre>
            )}
          </div>
        </div>
      )}
      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="删除材料"
        message={deleteTarget
          ? `确认删除材料「${deleteTarget.original_filename}」？删除后无法恢复。`
          : ''}
        confirmText="确认删除"
        busy={busy}
        onConfirm={() => {
          if (deleteTarget) void remove(deleteTarget);
        }}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  );
}

/** 保研进度页面组件：六项固定进度项 + 清单 + 材料上传。 */
export default function Progress() {
  const [data, setData] = useState<ProgressPayload | null>(null);
  const [drafts, setDrafts] = useState<Record<string, { status: string; summary: string }>>({});
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [savingKey, setSavingKey] = useState<string | null>(null);

  const load = () => {
    apiFetch<ProgressPayload>('/progress')
      .then((result) => {
        setData(result);
        const next: Record<string, { status: string; summary: string }> = {};
        for (const item of result.items) {
          next[item.key] = { status: item.status, summary: item.summary || '' };
        }
        setDrafts(next);
      })
      .catch((err) => setError(err instanceof ApiError ? err.message : '加载进度失败'));
  };

  useEffect(() => {
    document.title = '我的保研进度 · 研途智策';
    load();
  }, []);

  const updateDraft = (key: string, field: 'status' | 'summary', value: string) => {
    setDrafts((prev) => ({ ...prev, [key]: { ...(prev[key] || { status: 'not_started', summary: '' }), [field]: value } }));
  };

  const replaceItem = (updated: ProgressItem) => {
    setData((prev) =>
      prev
        ? {
            ...prev,
            items: prev.items.map((item) => (item.key === updated.key ? updated : item)),
            completed: prev.items.filter((item) => (item.key === updated.key ? updated.status : item.status) === 'completed').length,
          }
        : prev,
    );
  };

  const toggleChecklist = async (item: ProgressItem, itemKey: string, checked: boolean) => {
    setError('');
    setMessage('');
    try {
      const updated = await putJson<ProgressItem>(`/progress/${item.key}/checklist`, {
        checked: { [itemKey]: checked },
      });
      replaceItem(updated);
      setMessage(`已更新「${item.title}」的清单勾选`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '清单保存失败');
    }
  };

  const save = async (item: ProgressItem) => {
    setError('');
    setMessage('');
    setSavingKey(item.key);
    try {
      const draft = drafts[item.key];
      // 手动更新优先级高于自动联动：后端不会用自动规则覆盖已手动设置的更高状态
      await patchJson(`/progress/${item.key}`, { status: draft?.status, summary: draft?.summary });
      setMessage(`已保存「${item.title}」的进度`);
      load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '保存失败');
    } finally {
      setSavingKey(null);
    }
  };

  if (!data) {
    return error ? <div className="alert alert-error">{error}</div> : <div className="page-loading">正在加载进度…</div>;
  }

  const percent = data.total ? Math.round((data.completed / data.total) * 100) : 0;

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>我的保研进度</h1>
          <p className="muted">持续追踪保研准备的六个关键环节，按清单准备并上传个人简历；简历会作为智能对话、院校定位与套磁辅导的材料。</p>
        </div>
        <Link to="/chat?mode=planning&prompt=%E8%AF%B7%E7%BB%93%E5%90%88%E6%88%91%E7%9A%84%E5%B9%B4%E7%BA%A7%E4%B8%8E%E6%A1%A3%E6%A1%88%E5%88%B6%E5%AE%9A%E4%BF%9D%E7%A0%94%E5%87%86%E5%A4%87%E8%A7%84%E5%88%92" className="btn btn-secondary btn-sm">
          生成长期准备规划
        </Link>
      </div>

      <div className="card progress-hero">
        <div className="progress-bar">
          <div className="progress-fill" style={{ width: `${percent}%` }} />
        </div>
        <div className="progress-hero-row">
          <strong>{data.completed} / {data.total} 项已完成</strong>
          <span className="muted">{percent}%</span>
        </div>
      </div>

      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {message && <div className="alert alert-success" role="status">{message}</div>}

      <div className="progress-grid">
        {data.items.map((item) => {
          const draft = drafts[item.key] || { status: item.status, summary: item.summary };
          return (
            <div className="card progress-card" key={item.key}>
              <div className="progress-card-head">
                <h3>{item.title}</h3>
                <span className={`status-pill status-${item.status}`}>{item.status_label}</span>
              </div>
              {item.guidance && <p className="muted small progress-guidance">{item.guidance}</p>}

              {item.checklist && item.checklist.length > 0 && (
                <fieldset className="progress-checklist">
                  <legend>准备清单</legend>
                  {item.checklist.map((entry) => (
                    <label key={entry.key} className="progress-checklist-item">
                      <input
                        type="checkbox"
                        checked={entry.checked}
                        onChange={(event) => void toggleChecklist(item, entry.key, event.target.checked)}
                      />
                      <span>{entry.label}</span>
                    </label>
                  ))}
                </fieldset>
              )}

              <label className="field">
                <span>状态</span>
                <select value={draft.status} onChange={(e) => updateDraft(item.key, 'status', e.target.value)}>
                  {STATUS_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>进度说明与下一步计划</span>
                <textarea
                  rows={3}
                  value={draft.summary}
                  placeholder="例如：已整理科研经历，下一步准备个人陈述"
                  onChange={(e) => updateDraft(item.key, 'summary', e.target.value)}
                />
              </label>

              {item.material_slots && item.material_slots.length > 0 && (
                <div className="progress-materials">
                  <h4>个人简历上传（同步至智能分析）</h4>
                  {item.material_slots.map((slot) => (
                    <MaterialSlotPanel
                      key={`${item.key}-${slot.key}`}
                      progressKey={item.key}
                      slot={slot}
                      materials={item.materials || []}
                      onChanged={load}
                      onError={setError}
                      onMessage={setMessage}
                    />
                  ))}
                </div>
              )}

              <div className="progress-card-foot">
                <small className="muted">
                  {item.updated_at ? `更新于 ${formatLocalDate(item.updated_at)}` : '尚未更新'}
                </small>
                <button className="btn btn-primary btn-sm" onClick={() => save(item)} disabled={savingKey === item.key}>
                  {savingKey === item.key ? '保存中…' : '保存进度'}
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
