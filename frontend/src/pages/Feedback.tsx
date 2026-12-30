/* 学生反馈页：提交文字反馈到服务器，并展示本人全部反馈的处理状态、管理员备注与是否已解决。 */
import { useEffect, useState, type ChangeEvent, type FormEvent } from 'react';
import { formatLocalDateTime } from '../utils/time';
import { apiFetch, ApiError } from '../api/client';
import type { FeedbackItem, FeedbackListResponse } from '../api/feedbackTypes';

function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalDateTime(value);
}

function statusClass(status: string): string {
  if (status === 'resolved') return 'pill-badge pill-ok';
  if (status === 'pending' || status === 'in_progress') return 'pill-badge pill-warn';
  return 'pill-badge';
}

/** 反馈页面组件：提交表单 + 本人反馈列表 + 刷新查询最新处理进度。 */
export default function Feedback() {
  const [items, setItems] = useState<FeedbackItem[]>([]);
  const [content, setContent] = useState('');
  const [files, setFiles] = useState<File[]>([]);
  const [previews, setPreviews] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  const load = async () => {
    setLoading(true);
    setError('');
    try {
      const result = await apiFetch<FeedbackListResponse>('/feedback/mine');
      setItems(result.items || []);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '加载反馈失败，请稍后重试');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    document.title = '反馈 · 研途智策';
    load();
  }, []);

  useEffect(() => {
    const urls = files.map((file) => URL.createObjectURL(file));
    setPreviews(urls);
    return () => urls.forEach((url) => URL.revokeObjectURL(url));
  }, [files]);

  const onPickFiles = (event: ChangeEvent<HTMLInputElement>) => {
    const picked = Array.from(event.target.files || []);
    if (picked.length === 0) return;
    const merged = [...files, ...picked].slice(0, 3);
    const invalid = merged.find((file) => !/^image\/(png|jpeg|webp|gif)$/i.test(file.type) || file.size > 5 * 1024 * 1024);
    if (invalid) {
      setError('仅支持 PNG / JPEG / WebP / GIF 图片，单张不超过 5MB，最多 3 张');
      return;
    }
    setError('');
    setFiles(merged);
    event.target.value = '';
  };

  const removeFile = (index: number) => {
    setFiles((prev) => prev.filter((_, idx) => idx !== index));
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setMessage('');
    const trimmed = content.trim();
    if (!trimmed) {
      setError('请填写反馈内容');
      return;
    }
    if (trimmed.length > 2000) {
      setError('反馈内容不能超过 2000 字');
      return;
    }
    setError('');
    setSubmitting(true);
    try {
      if (files.length === 0) {
        await apiFetch<{ item: FeedbackItem }>('/feedback', {
          method: 'POST',
          body: JSON.stringify({ content: trimmed }),
        });
      } else {
        const form = new FormData();
        form.append('content', trimmed);
        files.forEach((file) => form.append('images', file, file.name));
        await apiFetch<{ item: FeedbackItem }>('/feedback/with-image', { method: 'POST', body: form });
      }
      setContent('');
      setFiles([]);
      setMessage(files.length > 0 ? `反馈已提交（含 ${files.length} 张图片）` : '反馈已提交');
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '提交失败，请稍后重试');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="page feedback-page">
      <div className="page-head">
        <div>
          <h1>反馈</h1>
          <p className="muted">提交遇到的问题或建议，可在本页查看处理进度与是否已解决。</p>
        </div>
        <div className="page-head-actions">
          <button className="btn btn-secondary" type="button" onClick={() => load()} disabled={loading}>
            刷新
          </button>
        </div>
      </div>

      {(error || message) && (
        <div className="banner-stack">
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          {message && <div className="alert alert-success" role="status">{message}</div>}
        </div>
      )}

      <form className="card form-stack feedback-form" onSubmit={submit} aria-label="提交反馈表单">
        <h2>提交反馈</h2>
        <label className="field">
          <span>反馈内容</span>
          <textarea
            aria-label="反馈内容"
            rows={5}
            maxLength={2000}
            value={content}
            placeholder="请描述你遇到的问题或建议（最多 2000 字）"
            onChange={(e) => setContent(e.target.value)}
          />
        </label>
        <div className="feedback-image-field">
          <div className="feedback-image-field-head">
            <span>上传图片（可选）</span>
            <span className="muted small">最多 3 张，单张不超过 5MB，支持 PNG / JPEG / WebP / GIF</span>
          </div>
          <div className="feedback-image-upload-row">
            <label className="feedback-image-picker">
              <input
                type="file"
                accept="image/png,image/jpeg,image/webp,image/gif"
                multiple
                aria-label="上传反馈图片"
                onChange={onPickFiles}
              />
              <span>+ 添加图片</span>
            </label>
            {previews.length > 0 && (
              <div className="feedback-image-previews">
                {files.map((file, index) => (
                  <div className="feedback-image-preview" key={`${file.name}-${index}`}>
                    {previews[index] && <img src={previews[index]} alt={`反馈图片预览 ${index + 1}`} />}
                    <button type="button" aria-label={`移除图片 ${index + 1}`} onClick={() => removeFile(index)}>×</button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
        <div className="feedback-form-foot">
          <span className="muted small">{content.trim().length} / 2000</span>
          <button className="btn btn-primary" type="submit" disabled={submitting}>
            {submitting ? '提交中…' : '提交反馈'}
          </button>
        </div>
      </form>

      <section className="feedback-list" aria-label="我的反馈列表">
        <div className="section-head">
          <h2>我的反馈</h2>
          <span className="muted small">共 {items.length} 条</span>
        </div>
        {loading && <div className="page-loading">正在加载我的反馈…</div>}
        {!loading && items.length === 0 && (
          <div className="card muted">暂无反馈记录，提交后会显示在这里。</div>
        )}
        {!loading &&
          items.map((item) => (
            <article className="card feedback-card" key={item.id}>
              <div className="feedback-card-head">
                <div className="feedback-badges">
                  <span className={statusClass(item.status)}>{item.status_label}</span>
                  <span className={`pill-badge ${item.is_resolved ? 'pill-ok' : ''}`}>
                    {item.is_resolved ? '已解决' : '未解决'}
                  </span>
                </div>
                <span className="muted small">提交于 {formatTime(item.created_at)}</span>
              </div>
              <p className="feedback-content">{item.content}</p>
              {item.admin_note && <p className="feedback-note">管理员处理备注：{item.admin_note}</p>}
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
              <div className="feedback-meta muted small">
                <span>最近更新：{formatTime(item.updated_at)}</span>
                {item.resolved_at && <span>解决时间：{formatTime(item.resolved_at)}</span>}
              </div>
            </article>
          ))}
      </section>
    </div>
  );
}
