/* 运营控制台学生账户详情中的保研定位站点 Hash 管理区块：查看完整/设置替换/清除，不写浏览器存储。 */
import { useState, type FormEvent } from 'react';
import { adminDelete, adminFetch, adminPut } from '../api/adminClient';
import { ApiError } from '../api/client';
import ConfirmDialog from './ConfirmDialog';
import { formatLocalDateTime } from '../utils/time';

interface AdminVoteHashPanelProps {
  userId: string;
  initialStatus?: 'saved' | 'missing' | 'none';
  initialSavedAt?: string | null;
  initialMasked?: string | null;
  onChanged?: () => void;
}

interface HashInfo {
  saved: boolean;
  hash: string | null;
  source: string | null;
  source_label?: string | null;
  saved_at: string | null;
  notice?: string | null;
}

/** 管理员站点 Hash 管理面板。 */
export default function AdminVoteHashPanel({
  userId,
  initialStatus = 'none',
  initialSavedAt,
  initialMasked,
  onChanged,
}: AdminVoteHashPanelProps) {
  const [status, setStatus] = useState<'saved' | 'missing' | 'none'>(initialStatus);
  const [savedAt, setSavedAt] = useState<string | null>(initialSavedAt || null);
  const [masked, setMasked] = useState<string | null>(initialMasked || null);
  const [revealed, setRevealed] = useState<HashInfo | null>(null);
  const [newHash, setNewHash] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [confirmClear, setConfirmClear] = useState(false);
  const [copyHint, setCopyHint] = useState('');

  const reveal = async () => {
    setBusy(true);
    setError('');
    setMessage('');
    setCopyHint('');
    try {
      const info = await adminFetch<HashInfo>(`/admin/students/${userId}/vote-hash`);
      setRevealed(info);
      setStatus(info.saved ? 'saved' : 'none');
      setSavedAt(info.saved_at);
      if (!info.saved) setMessage('该学生尚未绑定站点 Hash');
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '查看站点 Hash 失败');
    } finally {
      setBusy(false);
    }
  };

  const save = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setMessage('');
    setCopyHint('');
    const value = newHash.trim();
    if (!value) {
      setError('请输入要绑定的站点 Hash');
      return;
    }
    setBusy(true);
    try {
      const res = await adminPut<{ ok: boolean; saved_at: string | null }>(`/admin/students/${userId}/vote-hash`, { hash: value });
      setNewHash('');
      setStatus('saved');
      setSavedAt(res.saved_at || null);
      setRevealed(null);
      setMessage('已保存学生站点 Hash（仅加密存储，响应不回显）');
      onChanged?.();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '设置站点 Hash 失败');
    } finally {
      setBusy(false);
    }
  };

  const clear = async () => {
    setBusy(true);
    setError('');
    setMessage('');
    setCopyHint('');
    try {
      await adminDelete(`/admin/students/${userId}/vote-hash`);
      setStatus('none');
      setSavedAt(null);
      setMasked(null);
      setRevealed(null);
      setConfirmClear(false);
      setMessage('已清除学生绑定的站点 Hash');
      onChanged?.();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '清除站点 Hash 失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="vote-hash-panel" aria-label="保研定位站点 Hash">
      <h3>保研定位站点 Hash</h3>
      <p className="muted small">
        状态：{status === 'saved' ? '已保存' : '未保存'}；保存时间：{savedAt ? formatLocalDateTime(savedAt) : '—'}
        {status === 'saved' && masked ? `；掩码：${masked}` : ''}
      </p>
      <div className="inline-actions">
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => void reveal()} disabled={busy}>
          查看完整 Hash
        </button>
        {status === 'saved' && (
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setConfirmClear(true)} disabled={busy}>
            清除
          </button>
        )}
      </div>
      {revealed?.hash && (
        <div className="vote-saved-hash">
          <code className="saved-hash-value">{revealed.hash}</code>
          <div className="inline-actions">
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={async () => {
                setCopyHint('');
                try {
                  if (!navigator.clipboard?.writeText) throw new Error('clipboard_unavailable');
                  await navigator.clipboard.writeText(revealed.hash || '');
                  setCopyHint('已复制站点 Hash');
                } catch {
                  setCopyHint('复制失败，请手动选择文本复制。');
                }
              }}
            >
              复制 Hash
            </button>
          </div>
          {copyHint && <div className="alert alert-info">{copyHint}</div>}
        </div>
      )}
      <form className="form-stack" onSubmit={save} aria-label="设置学生站点 Hash">
        <label className="field">
          <span>设置或替换站点 Hash（提交后清空输入）</span>
          <input
            type="password"
            autoComplete="off"
            value={newHash}
            onChange={(event) => setNewHash(event.target.value)}
            placeholder="粘贴站点 Hash"
            aria-label="设置学生站点 Hash 输入"
          />
        </label>
        <div className="inline-actions">
          <button type="submit" className="btn btn-primary btn-sm" disabled={busy}>
            {status === 'saved' ? '替换 Hash' : '设置 Hash'}
          </button>
        </div>
      </form>
      {message && <div className="alert alert-success">{message}</div>}
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      <ConfirmDialog
        open={confirmClear}
        title="确认清除站点 Hash"
        message="清除后学生保研定位页将不再展示已保存的 Hash，需重新注册或由管理员再次设置。"
        confirmText="确认清除"
        onConfirm={() => void clear()}
        onCancel={() => setConfirmClear(false)}
        busy={busy}
      />
    </section>
  );
}
