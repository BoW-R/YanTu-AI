/* 定位求助发布页面：面向登录学生发布保研定位求助内容。
   流程：查看站点接入方式与转接说明 → 填写标题/正文/备注 → 生成草稿预览（敏感信息提醒）
   → 显式确认 → 结果反馈 → 我的发布记录与人工回执补录。 */
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { apiFetch, ApiError, postJson } from '../api/client';
import type { DraftPreview, PublishConfirmResult, PublishRecordItem, SiteInfo } from '../api/adminTypes';
import type { VoteAccountStatus } from '../api/voteExploreTypes';
import {
  fetchVoteAccount,
  fetchVoteExplore,
  loginVoteSession,
  logoutVoteSession,
  registerVoteAccount,
} from '../api/voteExplore';
import StatusBadge from '../components/StatusBadge';
import SafeLink from '../components/SafeLink';
import SiteTransferPanel from '../components/SiteTransferPanel';
import VoteSiteAccountCard from '../components/VoteSiteAccountCard';
import { formatLocalDateTime } from '../utils/time';

/** 判断站点信息是否指示客户端内网页转接模式（缺省时返回 false，走既有兼容分支）。 */
function isTransferSiteInfo(info: SiteInfo | null): boolean {
  return Boolean(info && (info.transfer_only || info.transfer));
}

/** 校验站点账号状态响应形状，旧 mock 或异常响应返回 false 时降级而不阻塞发布流程。 */
function isVoteAccountStatus(data: unknown): data is VoteAccountStatus {
  if (!data || typeof data !== 'object') return false;
  const record = data as Record<string, unknown>;
  return typeof record.enabled === 'boolean' && typeof record.authenticated === 'boolean';
}

/** 定位求助发布页面组件：管理站点信息、草稿预览、确认发布、结果与人工回执。 */
export default function HelpPublish() {
  const [siteInfo, setSiteInfo] = useState<SiteInfo | null>(null);
  const [records, setRecords] = useState<PublishRecordItem[]>([]);
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [contactNote, setContactNote] = useState('');
  const [preview, setPreview] = useState<DraftPreview | null>(null);
  const [result, setResult] = useState<PublishConfirmResult | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [receiptTarget, setReceiptTarget] = useState<string | null>(null);
  const [receiptUrl, setReceiptUrl] = useState('');
  const [receiptCode, setReceiptCode] = useState('');
  const [receiptNote, setReceiptNote] = useState('');
  const [voteAccount, setVoteAccount] = useState<VoteAccountStatus | null>(null);
  const [voteAccountLoading, setVoteAccountLoading] = useState(true);
  const [voteAccountError, setVoteAccountError] = useState('');
  const [voteAccountMessage, setVoteAccountMessage] = useState('');
  const [voteBusy, setVoteBusy] = useState(false);
  const transferRef = useRef<HTMLDivElement | null>(null);
  const transferMode = isTransferSiteInfo(siteInfo);

  const loadRecords = useCallback(async () => {
    try {
      const res = await apiFetch<{ items: PublishRecordItem[] }>('/positioning-help/records');
      setRecords(res.items || []);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '发布记录加载失败');
    }
  }, []);

  const loadVoteAccount = useCallback(async () => {
    setVoteAccountLoading(true);
    try {
      const data = await fetchVoteAccount();
      if (isVoteAccountStatus(data)) {
        setVoteAccount(data);
        setVoteAccountError('');
      } else {
        setVoteAccount(null);
      }
    } catch (err) {
      setVoteAccount(null);
      setVoteAccountError(err instanceof ApiError ? err.message : '站点账号状态加载失败');
    } finally {
      setVoteAccountLoading(false);
    }
  }, []);

  const syncVoteAccount = useCallback(async () => {
    const data = await fetchVoteAccount();
    setVoteAccount(isVoteAccountStatus(data) ? data : null);
  }, []);

  useEffect(() => {
    document.title = '定位求助发布 · 研途智策';
    apiFetch<SiteInfo>('/positioning-help/site-info')
      .then((info) => setSiteInfo(info))
      .catch((err) => setError(err instanceof ApiError ? err.message : '站点信息加载失败'));
    loadRecords();
    void loadVoteAccount();
  }, [loadRecords, loadVoteAccount]);

  const handleVoteLogin = async (hash: string) => {
    setVoteBusy(true);
    setVoteAccountError('');
    setVoteAccountMessage('');
    try {
      await loginVoteSession(hash);
      await syncVoteAccount();
      setVoteAccountMessage('已完成站点账号登录并同步状态');
    } catch (err) {
      setVoteAccountError(err instanceof ApiError ? err.message : '站点账号登录失败，请稍后重试');
      throw err;
    } finally {
      setVoteBusy(false);
    }
  };

  const handleVoteRegister = async () => {
    setVoteBusy(true);
    setVoteAccountError('');
    setVoteAccountMessage('');
    try {
      await registerVoteAccount();
      await syncVoteAccount();
      setVoteAccountMessage('已完成新用户注册并接入站点账号');
    } catch (err) {
      setVoteAccountError(err instanceof ApiError ? err.message : '站点账号注册失败，请稍后重试');
      throw err;
    } finally {
      setVoteBusy(false);
    }
  };

  const handleVoteLogout = async () => {
    setVoteBusy(true);
    setVoteAccountError('');
    setVoteAccountMessage('');
    let loggedOut = false;
    try {
      await logoutVoteSession();
      loggedOut = true;
      setVoteAccountMessage('已退出站点账号');
    } catch (err) {
      setVoteAccountError(err instanceof ApiError ? err.message : '退出站点账号失败');
    } finally {
      try {
        await syncVoteAccount();
      } catch {
        if (loggedOut) {
          setVoteAccount((prev) =>
            prev
              ? {
                  ...prev,
                  authenticated: false,
                  expires_at: null,
                  source: null,
                  created_at: null,
                  last_sync_at: null,
                  last_list_total: null,
                }
              : prev,
          );
        }
      }
      setVoteBusy(false);
    }
  };

  const handleVoteRefresh = async () => {
    setVoteBusy(true);
    setVoteAccountError('');
    setVoteAccountMessage('');
    if (transferMode) {
      // 转接模式只刷新本平台本地账号状态快照，不触发服务端拉取目标站点内容。
      try {
        await syncVoteAccount();
        setVoteAccountMessage('已刷新同步状态');
      } catch (err) {
        setVoteAccountError(err instanceof ApiError ? err.message : '刷新站点账号状态失败');
      } finally {
        setVoteBusy(false);
      }
      return;
    }
    let exploreError = '';
    try {
      if (voteAccount?.authenticated) {
        try {
          await fetchVoteExplore('time');
        } catch (err) {
          if (err instanceof ApiError) exploreError = err.message;
        }
      }
      await syncVoteAccount();
      if (exploreError) {
        setVoteAccountError(exploreError);
      } else {
        setVoteAccountMessage('已刷新站点账号状态');
      }
    } catch (err) {
      setVoteAccountError(err instanceof ApiError ? err.message : '刷新站点账号状态失败');
    } finally {
      setVoteBusy(false);
    }
  };

  const handleOpenTransfer = () => {
    const node = transferRef.current;
    if (!node) return;
    if (typeof node.scrollIntoView === 'function') {
      node.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  };

  const handleDraft = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    setMessage('');
    setResult(null);
    setCopied(false);
    setBusy(true);
    try {
      const data = await postJson<DraftPreview>('/positioning-help/drafts', {
        title: title.trim(),
        content: content.trim(),
        contact_note: contactNote.trim() || null,
      });
      setPreview(data);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '生成预览失败');
    } finally {
      setBusy(false);
    }
  };

  const handleConfirm = async () => {
    if (!preview) return;
    setError('');
    setBusy(true);
    try {
      const data = await postJson<PublishConfirmResult>(`/positioning-help/drafts/${preview.record_id}/confirm`, {
        confirm: true,
      });
      setResult(data);
      setPreview(null);
      setMessage(data.notice || '已处理确认请求');
      await loadRecords();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '确认发布失败');
    } finally {
      setBusy(false);
    }
  };

  const copyContent = async () => {
    const payload = result?.copy_content || (preview ? { title: preview.title, content: preview.content } : null);
    if (!payload) return;
    const text = `${payload.title}\n\n${payload.content}`;
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
    } catch {
      // 剪贴板不可用时退化为选中提示
      setMessage('浏览器不允许自动复制，请手动选择下方内容复制');
    }
  };

  const handleReceipt = async (recordId: string) => {
    setError('');
    setBusy(true);
    try {
      await postJson(`/positioning-help/records/${recordId}/receipt`, {
        external_url: receiptUrl.trim() || null,
        receipt_code: receiptCode.trim() || null,
        note: receiptNote.trim() || null,
      });
      setReceiptTarget(null);
      setReceiptUrl('');
      setReceiptCode('');
      setReceiptNote('');
      setMessage('已记录人工发布回执');
      await loadRecords();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '回执提交失败');
    } finally {
      setBusy(false);
    }
  };

  const disabledMode = siteInfo?.mode === 'disabled';
  return (
    <div className="page help-publish-page">
      <div className="page-head">
        <div>
          <h1>定位求助发布</h1>
          <p className="muted">
            填写并预览待发布内容，确认后在目标站点完成发布；发布记录留存可查。
          </p>
        </div>
      </div>

      <VoteSiteAccountCard
        account={voteAccount}
        loading={voteAccountLoading}
        busy={voteBusy}
        error={voteAccountError}
        message={voteAccountMessage}
        onLogin={handleVoteLogin}
        onRegister={handleVoteRegister}
        onLogout={handleVoteLogout}
        onRefresh={handleVoteRefresh}
        transferMode={transferMode}
        onOpenTransfer={handleOpenTransfer}
      />

      {transferMode && siteInfo && (
        <div ref={transferRef}>
          <SiteTransferPanel
            id="vote-site-transfer"
            title="站点账号登录与注册页转接"
            targetUrl={siteInfo.transfer?.target_url || siteInfo.site_url}
            defaultExpanded
          />
        </div>
      )}

      {siteInfo && (
        <div className="card site-info-card">
          <div className="kv-row">
            <span className="kv-label">目标站点</span>
            <span>
              <SafeLink href={siteInfo.site_url}>{siteInfo.site_url}</SafeLink>
            </span>
          </div>
          <div className="kv-row">
            <span className="kv-label">接入方式</span>
            <span>
              {transferMode
                ? '客户端内网页转接'
                : siteInfo.mode === 'api'
                  ? '公开接口提交'
                  : siteInfo.mode === 'manual'
                    ? '人工跳转'
                    : '暂不可用'}
            </span>
          </div>
          <div className="instructions">
            <strong>操作指引</strong>
            <ol>
              {siteInfo.instructions.map((item, idx) => (
                <li key={idx}>{item}</li>
              ))}
            </ol>
          </div>
        </div>
      )}

      {disabledMode ? (
        <div className="alert alert-warning">定位求助站点暂未开放，请稍后重试。</div>
      ) : (
        <form className="card form-stack" onSubmit={handleDraft}>
          <h2>填写定位求助内容</h2>
          <label className="field">
            <span>标题（1-120 字）</span>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              maxLength={120}
              required
              placeholder="例如：211 计科排名 10% 求定位建议"
              aria-label="求助标题"
            />
          </label>
          <label className="field">
            <span>正文（1-4000 字）</span>
            <textarea
              value={content}
              onChange={(e) => setContent(e.target.value)}
              rows={5}
              maxLength={4000}
              required
              placeholder="请描述本科院校、专业排名、科研经历与目标方向；请勿填写身份证号、完整手机号等敏感个人信息"
              aria-label="求助正文"
            />
          </label>
          <label className="field">
            <span>可选备注（不超过 500 字，公开展示时会脱敏）</span>
            <input value={contactNote} onChange={(e) => setContactNote(e.target.value)} maxLength={500} aria-label="求助备注" />
          </label>
          <button className="btn btn-primary" type="submit" disabled={busy}>
            {busy ? '生成预览中…' : '生成发布预览'}
          </button>
        </form>
      )}

      {error && <div className="alert alert-error">{error}</div>}
      {message && <div className="alert alert-success">{message}</div>}

      {preview && (
        <section className="card preview-card" aria-label="发布前内容预览">
          <h2>发布前内容预览（尚未提交）</h2>
          <div className="kv-row">
            <span className="kv-label">标题</span>
            <span>{preview.title}</span>
          </div>
          <div className="kv-row">
            <span className="kv-label">正文</span>
            <span className="pre-line">{preview.content}</span>
          </div>
          <div className="kv-row">
            <span className="kv-label">目标站点</span>
            <span>{preview.target_site_url}</span>
          </div>
          <div className="kv-row">
            <span className="kv-label">接入方式</span>
            <span>{preview.auto_submit ? '公开接口提交（确认后自动提交）' : '人工跳转（确认后不自动提交）'}</span>
          </div>
          {preview.sensitive_warnings.length > 0 && (
            <div className="alert alert-warning" role="alert">
              <strong>敏感信息提醒</strong>
              <ul>
                {preview.sensitive_warnings.map((w, idx) => (
                  <li key={idx}>{w}</li>
                ))}
              </ul>
            </div>
          )}
          <div className="inline-actions">
            <button className="btn btn-primary" onClick={handleConfirm} disabled={busy}>
              {preview.auto_submit ? '确认并提交到目标站点' : '确认内容（生成跳转指引）'}
            </button>
            <button className="btn btn-ghost" onClick={() => setPreview(null)} disabled={busy}>
              返回修改
            </button>
          </div>
        </section>
      )}

      {result && (
        <section className="card result-card" aria-label="发布结果">
          <h2>发布结果反馈</h2>
          <p>
            <StatusBadge status={result.record.status} label={result.record.status_label} />{' '}
            {result.auto_submitted ? '已通过目标站点接口自动提交。' : '未自动提交：需在目标站点人工完成发布。'}
          </p>
          {result.record.external_url && (
            <div className="kv-row">
              <span className="kv-label">外部链接</span>
              <span>
                <SafeLink href={result.record.external_url}>{result.record.external_url}</SafeLink>
              </span>
            </div>
          )}
          {result.record.receipt_code && (
            <div className="kv-row">
              <span className="kv-label">回执编号</span>
              <span>{result.record.receipt_code}</span>
            </div>
          )}
          {result.record.result_message && <p className="muted small">{result.record.result_message}</p>}
          {!result.auto_submitted && (
            <>
              <div className="inline-actions">
                <SafeLink className="btn btn-primary" href={result.target_site_url}>
                  打开目标站点人工发布
                </SafeLink>
                <button className="btn btn-secondary" onClick={copyContent}>
                  {copied ? '已复制待发布内容' : '复制待发布内容'}
                </button>
              </div>
              <div className="copy-box">
                <strong>{result.copy_content?.title || result.record.title}</strong>
                <p className="pre-line">{result.copy_content?.content || result.record.content_summary}</p>
              </div>
              <ol className="instructions-list">
                {result.instructions.map((item, idx) => (
                  <li key={idx}>{item}</li>
                ))}
              </ol>
            </>
          )}
        </section>
      )}

      <section className="card">
        <h2>我的发布记录</h2>
        {records.length === 0 && <p className="muted">暂无发布记录。</p>}
        <div className="records-list">
          {records.map((record) => (
            <article key={record.id} className="record-card" data-record-id={record.id}>
              <div className="record-head">
                <strong>{record.title}</strong>
                <StatusBadge status={record.status} label={record.status_label} />
              </div>
              <p className="muted small">{record.content_summary}</p>
              <div className="knowledge-meta">
                <span>模式：{record.mode_label}</span>
                <span>创建时间：{record.created_at ? formatLocalDateTime(record.created_at) : '未知'}</span>
                {record.confirmed_at && <span>确认时间：{formatLocalDateTime(record.confirmed_at)}</span>}
                {record.external_url && (
                  <span>
                    外部链接：
                    <SafeLink href={record.external_url}>{record.external_url}</SafeLink>
                  </span>
                )}
                {record.receipt_code && <span>回执编号：{record.receipt_code}</span>}
              </div>
              {record.result_message && <p className="small">{record.result_message}</p>}
              {record.mode === 'manual_redirect' && ['manual_pending', 'failed'].includes(record.status) && (
                <div>
                  {receiptTarget === record.id ? (
                    <div className="form-stack receipt-form">
                      <label className="field">
                        <span>外部链接（http/https，可选）</span>
                        <input value={receiptUrl} onChange={(e) => setReceiptUrl(e.target.value)} aria-label="回执外部链接" />
                      </label>
                      <label className="field">
                        <span>回执编号（可选）</span>
                        <input value={receiptCode} onChange={(e) => setReceiptCode(e.target.value)} aria-label="回执编号" />
                      </label>
                      <label className="field">
                        <span>备注（可选）</span>
                        <input value={receiptNote} onChange={(e) => setReceiptNote(e.target.value)} aria-label="回执备注" />
                      </label>
                      <div className="inline-actions">
                        <button className="btn btn-primary btn-sm" onClick={() => handleReceipt(record.id)} disabled={busy}>
                          提交人工回执
                        </button>
                        <button className="btn btn-ghost btn-sm" onClick={() => setReceiptTarget(null)}>
                          取消
                        </button>
                      </div>
                    </div>
                  ) : (
                    <button className="btn btn-secondary btn-sm" onClick={() => setReceiptTarget(record.id)}>
                      填写人工发布回执
                    </button>
                  )}
                </div>
              )}
            </article>
          ))}
        </div>
      </section>
    </div>
  );
}
