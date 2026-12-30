/* 运营控制台关于管理页：编辑打赏说明文案，上传/替换/移除收款码与社群群聊二维码。
   预览图片仅来自后端鉴权接口返回的 data URL，不加载外链资源。 */
import { useEffect, useState, type ChangeEvent, type FormEvent } from 'react';
import { formatLocalDateTime } from '../../utils/time';
import { adminDelete, adminFetch, adminPut, adminUpload } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { AdminAboutDeleteResponse, AdminAboutItem, AdminAboutResponse } from '../../api/aboutTypes';
import ConfirmDialog from '../../components/ConfirmDialog';

type AssetSlot = 'payment_qr' | 'community_qr';

const MAX_ABOUT_IMAGE_BYTES = 5 * 1024 * 1024;
const ALLOWED_MIME = ['image/png', 'image/jpeg', 'image/webp'];
const ALLOWED_EXTENSIONS = ['.png', '.jpg', '.jpeg', '.webp'];

const SLOT_CONFIG: Record<AssetSlot, { title: string; alt: string; inputLabel: string; placeholder: string }> = {
  payment_qr: {
    title: '收款码',
    alt: '收款码',
    inputLabel: '上传收款码',
    placeholder: '尚未上传',
  },
  community_qr: {
    title: '社群群聊二维码',
    alt: '社群群聊二维码',
    inputLabel: '上传社群群聊二维码',
    placeholder: '尚未上传',
  },
};

const SLOTS: AssetSlot[] = ['payment_qr', 'community_qr'];

function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalDateTime(value);
}

function formatSize(size: number | null): string {
  if (!size || size <= 0) return '—';
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(2)} MB`;
}

function validateImageFile(file: File): string | null {
  const lowerName = file.name.toLowerCase();
  const extOk = ALLOWED_EXTENSIONS.some((ext) => lowerName.endsWith(ext));
  const mimeOk = ALLOWED_MIME.includes(file.type);
  if (!mimeOk && !(file.type === '' && extOk)) {
    return '仅支持 PNG、JPEG、WebP 图片';
  }
  if (file.size <= 0) {
    return '请选择非空的图片文件';
  }
  if (file.size > MAX_ABOUT_IMAGE_BYTES) {
    return '图片文件不能超过 5MB';
  }
  return null;
}

/** 关于管理组件：文案编辑 + 两类二维码图片维护。 */
export default function AdminAbout() {
  const [item, setItem] = useState<AdminAboutItem | null>(null);
  const [donationText, setDonationText] = useState('');
  const [selectedFiles, setSelectedFiles] = useState<Record<AssetSlot, File | null>>({
    payment_qr: null,
    community_qr: null,
  });
  const [loading, setLoading] = useState(true);
  const [savingText, setSavingText] = useState(false);
  const [uploadingSlot, setUploadingSlot] = useState<AssetSlot | null>(null);
  const [removingSlot, setRemovingSlot] = useState<AssetSlot | null>(null);
  const [confirmSlot, setConfirmSlot] = useState<AssetSlot | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  const load = async () => {
    setLoading(true);
    setError('');
    try {
      const res = await adminFetch<AdminAboutResponse>('/admin/about');
      setItem(res.item);
      setDonationText(res.item.donation_text);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '关于页内容加载失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    document.title = '关于管理 · 运营控制台';
    load();
  }, []);

  const saveText = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setMessage('');
    const trimmed = donationText.trim();
    if (!trimmed) {
      setError('请填写打赏说明文案');
      return;
    }
    if (trimmed.length > 2000) {
      setError('打赏说明文案不能超过 2000 字');
      return;
    }
    setSavingText(true);
    try {
      const res = await adminPut<AdminAboutResponse>('/admin/about', { donation_text: trimmed });
      setItem(res.item);
      setDonationText(res.item.donation_text);
      setMessage('关于页文案已保存');
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '文案保存失败');
    } finally {
      setSavingText(false);
    }
  };

  const handleFileChange = (slot: AssetSlot, event: ChangeEvent<HTMLInputElement>) => {
    setError('');
    setMessage('');
    const file = event.target.files?.[0] || null;
    event.target.value = '';
    if (!file) {
      setSelectedFiles((prev) => ({ ...prev, [slot]: null }));
      return;
    }
    const validation = validateImageFile(file);
    if (validation) {
      setError(validation);
      setSelectedFiles((prev) => ({ ...prev, [slot]: null }));
      return;
    }
    setSelectedFiles((prev) => ({ ...prev, [slot]: file }));
  };

  const uploadAsset = async (slot: AssetSlot) => {
    const file = selectedFiles[slot];
    setError('');
    setMessage('');
    if (!file) {
      setError('请先选择图片文件');
      return;
    }
    setUploadingSlot(slot);
    try {
      const formData = new FormData();
      formData.append('file', file);
      const res = await adminUpload<AdminAboutResponse>(`/admin/about/assets/${slot}`, formData);
      setItem(res.item);
      setSelectedFiles((prev) => ({ ...prev, [slot]: null }));
      setMessage(`${SLOT_CONFIG[slot].title}已更新`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '图片上传失败');
    } finally {
      setUploadingSlot(null);
    }
  };

  const confirmRemove = async () => {
    if (!confirmSlot) return;
    const slot = confirmSlot;
    setError('');
    setMessage('');
    setRemovingSlot(slot);
    try {
      const res = await adminDelete<AdminAboutDeleteResponse>(`/admin/about/assets/${slot}`);
      setItem(res.item);
      setConfirmSlot(null);
      setMessage(`${SLOT_CONFIG[slot].title}已移除`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '图片移除失败');
    } finally {
      setRemovingSlot(null);
    }
  };

  return (
    <div className="page admin-about-page">
      <div className="page-head">
        <div>
          <h1>关于管理</h1>
          <p className="muted">维护关于页打赏说明与收款码、社群群聊二维码；更新后学生端刷新即可看到。</p>
        </div>
      </div>

      {(error || message) && (
        <div className="banner-stack">
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          {message && <div className="alert alert-success" role="status">{message}</div>}
        </div>
      )}

      {loading && !item && <div className="page-loading">正在加载关于页配置…</div>}

      {item && (
        <>
          <form className="card form-stack" onSubmit={saveText} aria-label="打赏说明编辑表单">
            <h2>打赏说明文案</h2>
            <label className="field">
              <span>打赏说明</span>
              <textarea
                aria-label="打赏说明文案"
                rows={5}
                maxLength={2000}
                value={donationText}
                placeholder="说明打赏款项的用途"
                onChange={(e) => setDonationText(e.target.value)}
              />
            </label>
            <div className="inline-actions">
              <button className="btn btn-primary" type="submit" disabled={savingText}>
                {savingText ? '保存中…' : '保存文案'}
              </button>
            </div>
            <p className="muted small">
              最近更新：{formatTime(item.updated_at)}
              {item.updated_by_username ? ` · 维护人：${item.updated_by_username}` : ''}
            </p>
          </form>

          <div className="about-grid">
            {SLOTS.map((slot) => {
              const config = SLOT_CONFIG[slot];
              const asset = item[slot];
              const selected = selectedFiles[slot];
              return (
                <article className="card about-qr-card" key={slot}>
                  <h2>{config.title}</h2>
                  <div className="about-qr-stage">
                    {asset.present && asset.data_url ? (
                      <img className="about-qr-image" src={asset.data_url} alt={config.alt} />
                    ) : (
                      <div className="about-qr-placeholder">{config.placeholder}</div>
                    )}
                  </div>
                  {asset.present && (
                    <p className="muted small about-qr-meta">
                      {asset.mime || '—'} · {formatSize(asset.size)}
                      {asset.updated_at ? ` · 更新于 ${formatTime(asset.updated_at)}` : ''}
                    </p>
                  )}
                  <div className="about-upload-row">
                    <label className="field">
                      <span>选择图片（PNG/JPEG/WebP，≤5MB）</span>
                      <input
                        type="file"
                        accept="image/png,image/jpeg,image/webp"
                        aria-label={config.inputLabel}
                        onChange={(e) => handleFileChange(slot, e)}
                      />
                    </label>
                    {selected && <p className="muted small">已选择：{selected.name}</p>}
                    <div className="inline-actions">
                      <button
                        className="btn btn-primary btn-sm"
                        type="button"
                        onClick={() => uploadAsset(slot)}
                        disabled={uploadingSlot === slot}
                      >
                        {uploadingSlot === slot
                          ? '上传中…'
                          : `${asset.present ? '替换' : '上传'}${config.title}`}
                      </button>
                      {asset.present && (
                        <button
                          className="btn btn-ghost btn-sm"
                          type="button"
                          onClick={() => setConfirmSlot(slot)}
                          disabled={removingSlot === slot}
                        >
                          移除
                        </button>
                      )}
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        </>
      )}

      <ConfirmDialog
        open={confirmSlot !== null}
        title={confirmSlot ? `移除${SLOT_CONFIG[confirmSlot].title}` : '移除图片'}
        message={
          confirmSlot
            ? `确认移除${SLOT_CONFIG[confirmSlot].title}？移除后学生端关于页将显示占位文案。`
            : ''
        }
        confirmText="确认移除"
        onConfirm={confirmRemove}
        onCancel={() => setConfirmSlot(null)}
        busy={removingSlot !== null}
      />
    </div>
  );
}
